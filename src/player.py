import subprocess
import os
import threading
import re
import atexit
import shutil
import tempfile
import time
import logging
import json
import glob

import gi
gi.require_version("GLib", "2.0")
from gi.repository import GLib

from .libtorrent_stream import TorrentStreamEngine, info_hash_from_magnet
from . import database
from . import api

# Global state for the streaming engines
_engines = {}
_launching_engines = set()
_streaming_hash = None
_engines_lock = threading.Lock()
# Per-torrent generation for the progress poller. Reusing an engine for the
# next episode calls launch_player_only() again; the previous poll loop must
# notice it has been superseded and exit instead of polling forever.
_progress_poll_gen = {}
# Bumped by stop_engine_explicit(). Launches snapshot the value and abort if it
# changed while the engine was starting, so a pause/delete issued during launch
# cannot be undone by the launch registering and unpausing the download.
_launch_cancel_gen = {}

_trailer_process = None
_trailer_lock = threading.Lock()


DOWNLOAD_BASE = os.path.join(str(database.BASE_DIR), "torrents")
os.makedirs(DOWNLOAD_BASE, exist_ok=True)


def torrent_download_dir(info_hash):
    """DOWNLOAD_BASE/<info_hash>, or None when the hash is not one plain
    folder name. A record without a hash ("" -> DOWNLOAD_BASE itself) or with
    a path in it must never let a delete reach other downloads."""
    name = str(info_hash or "").strip()
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\0" in name:
        return None
    return os.path.join(DOWNLOAD_BASE, name)

# Torrents are slower to start than HTTP links: metadata discovery has to find
# peers before any bytes arrive, and the first pieces can trickle in slowly.
TORRENT_METADATA_TIMEOUT_SECONDS = 120
TORRENT_BUFFER_STALL_TIMEOUT_SECONDS = 90


def _timeout_pref(key, fallback):
    """Seconds from Preferences; the module constants above are the defaults."""
    try:
        from . import app_prefs
        return app_prefs.get(key)
    except Exception:
        return fallback

def _is_engine_completed(stream_hash, engine, stats=None, dl_record=None):
    """Return True if a running torrent engine or its target file is complete."""
    if stats is None:
        try:
            stats = engine.stats()
        except Exception:
            stats = {}
    prog = stats.get("progress", 0)
    if isinstance(prog, (int, float)) and prog >= 1.0:
        return True

    if hasattr(engine, "target") and isinstance(engine.target, dict):
        t_size = engine.target.get("size", 0)
        if isinstance(t_size, (int, float)) and t_size > 0 and hasattr(engine, "_target_downloaded"):
            try:
                t_dl = engine._target_downloaded()
                if isinstance(t_dl, (int, float)) and t_dl >= t_size:
                    return True
            except Exception:
                pass

    if hasattr(engine, "_status"):
        try:
            st = engine._status()
            is_seed = getattr(st, "is_seeding", False)
            st_prog = getattr(st, "progress", 0)
            if (is_seed is True) or (isinstance(st_prog, (int, float)) and st_prog >= 1.0):
                return True
        except Exception:
            pass

    if dl_record is not None and dl_record.get("finished", False):
        return True

    if stats.get("filePath"):
        try:
            hash_dir = os.path.join(DOWNLOAD_BASE, stream_hash)
            target_path = os.path.join(hash_dir, stats.get("filePath"))
            tot_len = stats.get("totalLength", 0)
            if isinstance(tot_len, (int, float)) and tot_len > 0 and os.path.exists(target_path):
                if os.path.getsize(target_path) >= tot_len:
                    return True
        except Exception:
            pass

    return False


def stop_player(remove_torrent=False, keep_downloading=True, is_series=None, season=None, info_hash=None):
    """Stop the currently streaming video, unless it's fully downloaded, keep_downloading is True, or it's part of a season.

    ``info_hash`` pins the cleanup to a specific torrent so the call can run on a
    worker thread without racing a newly started stream that reassigns the
    module-level ``_streaming_hash``.
    """
    global _streaming_hash, _trailer_process
    from . import database
    
    with _engines_lock:
        stream_hash = info_hash or _streaming_hash
        if stream_hash:
            engine = _engines.get(stream_hash)
            if engine and engine.is_alive():
                stats = engine.stats()
                prog = stats.get("progress", 0)
                is_dl_only = getattr(engine, 'is_download_only', False)

                dl_record = None
                try:
                    for d in database.get_downloads():
                        if d.get("info_hash") == stream_hash:
                            dl_record = d
                            break
                except Exception:
                    pass

                # 1. Determine if the torrent or current target file is completed
                is_completed = _is_engine_completed(stream_hash, engine, stats=stats, dl_record=dl_record)

                if is_completed:
                    database.set_download_finished(stream_hash, True)

                # 2. Determine if the torrent is part of a season / series
                is_part_of_season = bool(is_series)
                if season is not None:
                    is_part_of_season = True

                eng_media_type = getattr(engine, 'media_type', None)
                eng_season = getattr(engine, 'season', None)
                if eng_season is not None or eng_media_type in ("series", "anime", "tv"):
                    is_part_of_season = True

                if not is_part_of_season and dl_record:
                    if dl_record.get("season") is not None or dl_record.get("media_type") in ("series", "anime", "tv"):
                        is_part_of_season = True

                # Check if torrent has multiple video files (season pack / multi-episode)
                files = []
                if hasattr(engine, '_files'):
                    try:
                        files = engine._files()
                    except Exception:
                        files = []
                if not files:
                    try:
                        files = database.get_torrent_files(stream_hash)
                    except Exception:
                        files = []

                video_exts = ('.mkv', '.mp4', '.avi', '.webm', '.mov', '.ts', '.m4v')
                video_files = [f for f in files if any(str(f.get("path", "")).lower().endswith(ext) for ext in video_exts)]
                if len(video_files) > 1:
                    is_part_of_season = True

                item_id = getattr(engine, 'item_id', None) or (dl_record.get("item_id") if dl_record else None)
                if not is_part_of_season and item_id:
                    try:
                        if database.get_series_pack_torrent(item_id):
                            is_part_of_season = True
                    except Exception:
                        pass

                # 3. Check if ANY video file in the torrent is already completed
                has_downloaded_file = False
                if video_files and hasattr(engine, 'handle') and engine.handle:
                    try:
                        fp = engine.handle.file_progress()
                        if isinstance(fp, (list, tuple)):
                            for f in video_files:
                                f_sz = f.get("size", 0)
                                f_idx = f.get("index")
                                if isinstance(f_sz, (int, float)) and f_sz > 0 and isinstance(f_idx, int) and 0 <= f_idx < len(fp):
                                    if isinstance(fp[f_idx], (int, float)) and fp[f_idx] >= f_sz:
                                        has_downloaded_file = True
                                        break
                    except Exception:
                        pass

                if not has_downloaded_file and video_files:
                    try:
                        hash_dir = os.path.join(DOWNLOAD_BASE, stream_hash)
                        if os.path.exists(hash_dir):
                            for f in video_files:
                                f_sz = f.get("size", 0)
                                f_p = os.path.join(hash_dir, str(f.get("path", "")))
                                if isinstance(f_sz, (int, float)) and f_sz > 0 and os.path.exists(f_p):
                                    if os.path.getsize(f_p) >= f_sz:
                                        has_downloaded_file = True
                                        break
                    except Exception:
                        pass

                # Only delete if remove_torrent requested, NOT download-only, NOT completed,
                # NOT part of a season (only separate incomplete torrents), and no completed files exist
                should_delete = (
                    remove_torrent
                    and not is_dl_only
                    and not is_completed
                    and not is_part_of_season
                    and not has_downloaded_file
                )

                if should_delete:
                    print(f"Stopping and deleting incomplete separate torrent: {stream_hash}")
                    info_hash_to_delete = stream_hash
                    # Abort any background launch still starting for this hash;
                    # otherwise it can re-register the torrent and recreate the
                    # directory this block is about to delete.
                    _launch_cancel_gen[info_hash_to_delete] = _launch_cancel_gen.get(info_hash_to_delete, 0) + 1
                    threading.Thread(target=engine.stop, daemon=True).start()
                    del _engines[info_hash_to_delete]
                    _progress_poll_gen.pop(info_hash_to_delete, None)
                    
                    database.remove_download(info_hash_to_delete)
                    
                    def _delete_files():
                        time.sleep(1.5) # Wait for libtorrent to release file locks
                        wait_for_pending_launch(info_hash_to_delete, timeout=15)
                        path = torrent_download_dir(info_hash_to_delete)
                        if path and os.path.exists(path):
                            try:
                                shutil.rmtree(path, ignore_errors=True)
                            except Exception as e:
                                print(f"Error deleting partial torrent {info_hash_to_delete}: {e}")
                    threading.Thread(target=_delete_files, daemon=True).start()
                else:
                    print(f"Leaving engine running / keeping torrent: {stream_hash} (progress={prog:.2f}, remove_torrent={remove_torrent}, is_download_only={is_dl_only}, completed={is_completed}, season={is_part_of_season}, has_completed_file={has_downloaded_file})")
                    if is_completed or prog >= 1.0:
                        database.set_download_finished(stream_hash, True)
                    elif remove_torrent and hasattr(engine, 'set_download_limit'):
                        engine.set_download_limit(_background_limit_bytes())
            if remove_torrent and _streaming_hash == stream_hash:
                _streaming_hash = None

    with _trailer_lock:
        if _trailer_process:
            print("Stopping trailer process...")
            try:
                _trailer_process.terminate()
                _trailer_process.wait(timeout=5)
            except Exception:
                try:
                    _trailer_process.kill()
                except Exception:
                    pass
            _trailer_process = None

def stop_engine_explicit(info_hash):
    """Explicitly stop a background download."""
    global _streaming_hash
    from . import database
    with _engines_lock:
        # Cancel any launch still in flight for this hash, otherwise it can
        # register its engine and unpause the download after this stop.
        _launch_cancel_gen[info_hash] = _launch_cancel_gen.get(info_hash, 0) + 1
        eng = _engines.pop(info_hash, None)
        _progress_poll_gen.pop(info_hash, None)
        if _streaming_hash == info_hash:
            _streaming_hash = None
        if eng:
            print(f"Explicitly stopping engine: {info_hash}")
            stop_thread = threading.Thread(target=eng.stop, daemon=True)
            stop_thread.start()
        else:
            stop_thread = None
    database.set_download_paused(info_hash, True)
    return stop_thread

def wait_for_pending_launch(info_hash, timeout=15.0):
    """Block until any in-flight launch for info_hash has finished starting.

    A launch that is still constructing its engine is not yet in _engines, so
    stop_engine_explicit() cannot join it. Deleting the download directory
    before that launch aborts would let the engine reopen it and recreate files.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        with _engines_lock:
            if info_hash not in _launching_engines:
                return True
        time.sleep(0.05)
    return False

_cleanup_performed = False
_cleanup_lock = threading.Lock()

def cleanup_torrents_and_cache_on_exit():
    """Delete all torrent chunks/files and application disk cache on exiting the app."""
    global _cleanup_performed
    with _cleanup_lock:
        if _cleanup_performed:
            return
        _cleanup_performed = True

    try:
        from . import database
        if database._is_testing():
            import tempfile
            temp_root = tempfile.gettempdir()
            if DOWNLOAD_BASE and DOWNLOAD_BASE.startswith(temp_root) and os.path.exists(DOWNLOAD_BASE):
                for item in os.listdir(DOWNLOAD_BASE):
                    p = os.path.join(DOWNLOAD_BASE, item)
                    try:
                        if os.path.isdir(p):
                            shutil.rmtree(p, ignore_errors=True)
                        elif os.path.isfile(p):
                            os.remove(p)
                    except Exception:
                        pass
            return
    except Exception:
        pass

    from . import app_prefs, database
    try:
        policy = app_prefs.get("torrent_exit_cleanup")
    except Exception:
        policy = app_prefs.EXIT_CLEANUP_KEEP_ALL

    # 1. Stop active HTTP/HTTPS downloads cleanly before pruning/saving DB so
    # partial files are flushed and remain resumable on next launch.
    try:
        from . import http_downloader
        http_downloader.stop_all_http_downloads_on_exit(timeout=2.5)
    except Exception:
        pass

    # 2. Persist engine stats/completion and stop all active torrent engines cleanly
    with _engines_lock:
        active_engines = list(_engines.items())
        _engines.clear()

    threads = []
    for info_hash, engine in active_engines:
        try:
            if hasattr(engine, "_status"):
                status = engine._status()
                ul = getattr(status, "all_time_upload", 0) or 0
                dl = getattr(status, "all_time_download", 0) or 0
                if (isinstance(ul, (int, float)) and ul > 0) or (isinstance(dl, (int, float)) and dl > 0):
                    database.update_download_stats(info_hash, ul, dl, force=True)
        except Exception:
            pass
        try:
            if engine.is_alive() and _is_engine_completed(info_hash, engine):
                database.set_download_finished(info_hash, True)
        except Exception:
            pass
        try:
            t = threading.Thread(target=engine.stop, kwargs={"save_timeout": 1.0}, daemon=True)
            t.start()
            threads.append(t)
        except Exception:
            pass

    deadline = time.time() + 2.5
    for t in threads:
        remaining = max(0.0, deadline - time.time())
        t.join(timeout=remaining)

    def _clear_stream_caches_and_flush():
        try:
            from . import api
            api.clear_stream_url_cache()
        except Exception:
            pass
        try:
            database.clear_all_cached_streams_async()
        except Exception:
            pass
        try:
            if not database._is_testing():
                database.flush_writes(timeout=5.0)
        except Exception:
            pass

    if policy == app_prefs.EXIT_CLEANUP_KEEP_ALL:
        # Keep torrent data and download records; startup resumes them.
        # Preferences expiry/storage limits still prune old or oversized items.
        prune_kept_downloads()
        _clear_stream_caches_and_flush()
        return

    keep_hashes = set()
    if policy == app_prefs.EXIT_CLEANUP_KEEP_COMPLETED:
        keep_hashes = _completed_download_hashes()
        try:
            # Stream downloads and completed torrents stay listed.
            database.retain_downloads(
                lambda d: bool(d.get("is_http")) or d.get("info_hash") in keep_hashes
            )
        except Exception:
            pass

    # 3. Delete torrents folder contents according to exit policy
    for t_dir in _torrent_dirs():
        if t_dir and os.path.exists(t_dir):
            try:
                for item in os.listdir(t_dir):
                    if item in keep_hashes:
                        continue
                    item_path = os.path.join(t_dir, item)
                    try:
                        if os.path.isdir(item_path):
                            shutil.rmtree(item_path, ignore_errors=True)
                        elif os.path.isfile(item_path) or os.path.islink(item_path):
                            os.remove(item_path)
                    except Exception:
                        pass
            except Exception:
                pass

    # Kept downloads past their age limit, or eating the last free space, go too.
    prune_kept_downloads()

    # 4. Drop non-kept torrent records on delete_all, clear stream caches, and flush DB
    try:
        if policy != app_prefs.EXIT_CLEANUP_KEEP_COMPLETED:
            # Torrent records go with their data; stream downloads (finished
            # or resumable) keep theirs, as their files stay on disk.
            database.retain_downloads(lambda d: bool(d.get("is_http")))
    except Exception:
        pass
    _clear_stream_caches_and_flush()


def _torrent_dirs():
    """Torrent data folders this app instance owns: only DOWNLOAD_BASE, the
    folder next to the database whose Downloads list describes it.

    It used to also list the Flatpak's and ~/.local/share's torrents folders
    by hard-coded path. An instance running with other data (a second
    profile, a test copy) then cleaned up and pruned the real folder with
    its own records, deleting downloads it knew nothing about."""
    return [d for d in (DOWNLOAD_BASE,) if d and os.path.isdir(d)]


def plan_torrent_pruning(entries, now, keep_days, max_total_bytes, free_bytes=0, min_free_bytes=0):
    """Which kept torrents to delete.

    ``entries``: dicts with ``hash``, ``time`` (when it finished, else was
    added) and ``size`` in bytes. Torrents older than ``keep_days`` go (0
    keeps them forever); then, while the rest together use more than
    ``max_total_bytes`` (0: no limit) or the drive has less than
    ``min_free_bytes`` free (0: no floor), the oldest go. The newest is
    always kept, so a download larger than the limit on its own survives
    until a newer one replaces it. Returns the hashes to delete, oldest first.
    """
    doomed = []
    rest = sorted(entries, key=lambda e: e["time"])
    if keep_days > 0:
        cutoff = now - keep_days * 86400
        doomed = [e for e in rest if e["time"] <= cutoff]
        rest = [e for e in rest if e["time"] > cutoff]
    total = sum(e["size"] for e in rest)
    free = free_bytes + sum(e["size"] for e in doomed)
    for e in rest[:-1]:
        over_limit = max_total_bytes > 0 and total > max_total_bytes
        low_disk = min_free_bytes > 0 and free < min_free_bytes
        if not (over_limit or low_disk):
            break
        doomed.append(e)
        total -= e["size"]
        free += e["size"]
    return [e["hash"] for e in doomed]


def storage_limit_bytes(folders):
    """The Preferences > Downloads storage limit in bytes (0: no limit).
    A percentage is of the smallest drive among ``folders``."""
    from . import app_prefs
    mode = app_prefs.get("torrent_storage_limit")
    if mode == app_prefs.STORAGE_LIMIT_SIZE:
        return int(app_prefs.get("torrent_storage_limit_gb")) * 1024 ** 3
    if mode != app_prefs.STORAGE_LIMIT_PERCENT:
        return 0
    totals = []
    for folder in folders:
        try:
            totals.append(shutil.disk_usage(folder).total)
        except OSError:
            pass
    if not totals:
        return 0
    return int(min(totals) * int(app_prefs.get("torrent_storage_limit_percent")) / 100)


def _dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def prune_kept_downloads(exclude=()):
    """Delete kept torrent data and finished stream downloads that are too
    old or that the disk needs (Preferences > Downloads). Anything in
    ``exclude``, running torrent engines and stream downloads in progress are
    never touched. Returns the deleted hashes."""
    from . import app_prefs, database
    try:
        if database._is_testing() and not DOWNLOAD_BASE.startswith(tempfile.gettempdir()):
            return []
    except Exception:
        pass
    try:
        keep_days = int(app_prefs.get("torrent_keep_days"))
        limited = app_prefs.get("torrent_storage_limit") != app_prefs.STORAGE_LIMIT_OFF
        min_free = int(app_prefs.get("torrent_keep_free_gb")) * 1024 ** 3
    except Exception:
        return []
    if keep_days <= 0 and not limited and min_free <= 0:
        return []
    with _engines_lock:
        busy = set(_engines) | set(exclude)
    try:
        records = {str(d.get("info_hash")): d for d in database.get_downloads() if d.get("info_hash")}
    except Exception:
        records = {}
    entries, paths = [], {}
    for t_dir in _torrent_dirs():
        try:
            items = os.listdir(t_dir)
        except OSError:
            continue
        for item in items:
            path = os.path.join(t_dir, item)
            if item in busy or not os.path.isdir(path):
                continue
            # Only downloads this instance's Downloads list knows about; an
            # unknown folder is never ours to judge by age or space.
            rec = records.get(item)
            if rec is None or rec.get("is_http"):
                continue
            stamp = rec.get("finished_at") or rec.get("added_at")
            if not stamp:
                try:
                    stamp = os.path.getmtime(path)
                except OSError:
                    continue
            paths.setdefault(item, []).append(path)
            entries.append({"hash": item, "time": float(stamp), "size": _dir_size(path)})
    http_files = _finished_http_downloads(records, busy)
    for h, (path, stamp) in http_files.items():
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        entries.append({"hash": h, "time": float(stamp), "size": size})
    if not entries:
        return []
    # Torrent folders and stream files can sit on different drives; a
    # percentage limit uses the smallest of them.
    folders = [*{os.path.dirname(p) for ps in paths.values() for p in ps},
               *{os.path.dirname(p) for p, _t in http_files.values()}]
    try:
        max_total = storage_limit_bytes(folders) if limited else 0
    except Exception:
        max_total = 0
    # Free space where the downloads are; the tightest drive counts.
    frees = []
    for folder in folders:
        try:
            frees.append(shutil.disk_usage(folder).free)
        except OSError:
            pass
    free = min(frees) if frees else min_free
    doomed = plan_torrent_pruning(entries, time.time(), keep_days, max_total, free, min_free)
    for h in dict.fromkeys(doomed):
        if h in http_files:
            from . import http_downloader
            http_downloader.delete_http_download(h, http_files[h][0])
        else:
            for path in paths.get(h, []):
                shutil.rmtree(path, ignore_errors=True)
            try:
                database.remove_download(h)
            except Exception:
                pass
        logging.getLogger(__name__).info("Deleted kept download %s (age, storage limit or low disk space)", h)
    return list(dict.fromkeys(doomed))


def _finished_http_downloads(records, busy=()):
    """{hash: (file path, time)} for finished stream (HTTP) downloads whose
    file is in PopcornBox's downloads folder; never one still downloading."""
    from . import http_downloader
    try:
        root = os.path.realpath(http_downloader.get_downloads_dir())
    except Exception:
        return {}
    with http_downloader._downloads_lock:
        active = {h for h, t in http_downloader._active_downloads.items() if t.get("status") == "downloading"}
    out = {}
    for h, rec in records.items():
        if not rec.get("is_http") or h in busy or h in active:
            continue
        if rec.get("status") != "finished" and not rec.get("finished"):
            continue
        path = rec.get("file_path") or ""
        real = os.path.realpath(path) if path else ""
        if not real or not os.path.isfile(real) or os.path.commonpath([root, real]) != root:
            continue
        stamp = rec.get("finished_at") or rec.get("added_at")
        if not stamp:
            try:
                stamp = os.path.getmtime(real)
            except OSError:
                continue
        out[h] = (path, stamp)
    return out


def _completed_download_hashes():
    """Info hashes of downloads recorded as finished (torrent or HTTP)."""
    from . import database
    hashes = set()
    try:
        for d in database.get_downloads():
            h = d.get("info_hash")
            if h and (d.get("finished") or d.get("status") in ("finished", "completed")):
                hashes.add(str(h))
    except Exception:
        pass
    return hashes


def _background_limit_bytes():
    """Bytes/s cap for a torrent left downloading after playback (0 = none)."""
    from . import app_prefs
    try:
        return max(0, int(app_prefs.get("torrent_background_limit_kbps"))) * 1024
    except Exception:
        return 2 * 1024 * 1024


def exit_player():
    from . import database
    database.flush_progress()

    # Persist upload/download stats for all running engines before stopping
    with _engines_lock:
        for info_hash, engine in list(_engines.items()):
            try:
                status = engine._status()
                ul = getattr(status, "all_time_upload", 0) or 0
                dl = getattr(status, "all_time_download", 0) or 0
                if ul > 0 or dl > 0:
                    database.update_download_stats(info_hash, ul, dl, force=True)
            except Exception:
                pass

    cleanup_torrents_and_cache_on_exit()


atexit.register(exit_player)

# Startup resume waits for the app to be ready: at least this long after
# the window shows, then until ``is_ready()`` holds (Home built), at most
# STARTUP_RESUME_MAX_WAIT.
STARTUP_RESUME_MIN_DELAY = 5
STARTUP_RESUME_MAX_WAIT = 60
_resume_scheduled = False


def schedule_background_resume(is_ready=None):
    """Start init_background_downloads() once the app is ready (main thread;
    polls cheaply every 2 s). Only the first call counts."""
    global _resume_scheduled
    if _resume_scheduled:
        return
    _resume_scheduled = True
    waited = [0]

    def check():
        waited[0] += 2
        if waited[0] < STARTUP_RESUME_MIN_DELAY:
            return GLib.SOURCE_CONTINUE
        ready = True
        if callable(is_ready):
            try:
                ready = bool(is_ready())
            except Exception:
                ready = True
        if ready or waited[0] >= STARTUP_RESUME_MAX_WAIT:
            init_background_downloads()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    GLib.timeout_add_seconds(2, check)


# Startup resume (see schedule_background_resume): seconds between one
# torrent finishing its start-up and the next one starting, and how long to
# wait for a torrent to start before moving on.
RESUME_GAP_SECONDS = 3.0
RESUME_START_TIMEOUT = 60.0


def plan_startup_resume(downloads, max_downloads, max_seeding):
    """Torrents to resume at startup, in order: unfinished downloads first
    (up to ``max_downloads``), then finished ones to seed (``max_seeding``).
    Paused ones and stream (HTTP) downloads are left alone."""
    unfinished, seeding = [], []
    for d in downloads:
        if d.get("is_http") or d.get("paused", False):
            continue
        if not str(d.get("magnet", "")).startswith("magnet:"):
            continue
        (seeding if d.get("finished", False) else unfinished).append(d)
    return unfinished[:max(0, int(max_downloads))] + seeding[:max(0, int(max_seeding))]


def plan_http_resume(downloads, limit):
    """Stream (HTTP) downloads interrupted by closing the app: still marked
    "downloading" with no worker. Ones the user paused, finished or failed
    are left alone."""
    out = [d for d in downloads
           if d.get("is_http") and d.get("status") == "downloading" and not d.get("paused", False)]
    return out[:max(0, int(limit))]


def _wait_until_started(info_hash, timeout=RESUME_START_TIMEOUT):
    """Block (worker thread) until a background launch has registered or
    given up, so torrents start one after another, not all at once."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with _engines_lock:
            if info_hash in _engines or info_hash not in _launching_engines:
                return
        time.sleep(0.5)


def init_background_downloads():
    """Resume kept torrents in the background, one at a time.

    Runs on a worker thread: first the cleanup pass (expired downloads, low
    disk space), then each torrent is started and given time to settle
    before the next. While something is streaming, resuming waits.
    """
    def _init():
        from . import app_prefs, database
        # Expired or space-hungry kept downloads go before anything resumes.
        prune_kept_downloads()
        queue = plan_startup_resume(database.get_downloads(),
                                    app_prefs.get("torrent_max_resumed_downloads"),
                                    app_prefs.get("torrent_max_seeding"))
        for d in queue:
            while True:
                with _engines_lock:
                    streaming = _streaming_hash is not None
                if not streaming:
                    break
                time.sleep(5.0)
            current = {x.get("info_hash"): x for x in database.get_downloads()}.get(d.get("info_hash"))
            if current is None or current.get("paused", False):
                continue  # deleted or paused meanwhile
            download_magnet_background(d["magnet"], d.get("file_index"), d.get("item_id"),
                                       d.get("media_type"), d.get("season"), d.get("episode"))
            h = info_hash_from_magnet(d["magnet"])
            if h:
                _wait_until_started(h)
            time.sleep(RESUME_GAP_SECONDS)

        # Then stream downloads the app was closed in the middle of.
        from . import http_downloader
        for d in plan_http_resume(database.get_downloads(),
                                  app_prefs.get("torrent_max_resumed_downloads")):
            while True:
                with _engines_lock:
                    streaming = _streaming_hash is not None
                if not streaming:
                    break
                time.sleep(5.0)
            try:
                http_downloader.resume_http_download(d)
            except Exception as e:
                logging.getLogger(__name__).warning(f"Could not resume download {d.get('info_hash')}: {e}")
            time.sleep(RESUME_GAP_SECONDS)

    threading.Thread(target=_init, name="ResumeDownloads", daemon=True).start()


def get_player_cmd():
    import shutil
    import subprocess
    import os
    
    # Priority 1: Bundled Flatpak MPV
    if os.path.exists("/app/bin/mpv"):
        return ["/app/bin/mpv", "--force-window=immediate"]
        
    # Priority 2 & 3: Native System Players
    if shutil.which("mpv"):
        return ["mpv", "--force-window=immediate"]
    if shutil.which("vlc"):
        return ["vlc"]
        
    # Priority 4 & 5: External Flatpak Players
    if shutil.which("flatpak"):
        if subprocess.run(["flatpak", "info", "io.mpv.Mpv"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            return ["flatpak", "run", "io.mpv.Mpv", "--force-window=immediate"]
            
    return ["flatpak", "run", "org.videolan.VLC"]

def get_active_info_hash():
    """Return the info hash of the currently playing engine, or None."""
    with _engines_lock:
        return _streaming_hash

def get_engine_stats(info_hash):
    """Return the stats of the engine for the given info hash, or None."""
    with _engines_lock:
        engine = _engines.get(info_hash)
        if engine and engine.is_alive():
            return engine.stats()
    return None

def download_magnet_background(magnet_link, file_index=None, item_id=None, media_type=None, season=None, episode=None):
    """Launch libtorrent with the given magnet link in the background."""
    from .libtorrent_stream import info_hash_from_magnet
    from . import database
    
    info_hash = info_hash_from_magnet(magnet_link)
    if not info_hash: return
    
    with _engines_lock:
        engine = _engines.get(info_hash)
        if engine and engine.is_alive():
            engine.is_download_only = True
            database.set_download_paused(info_hash, False)
            if hasattr(engine, 'resume'):
                engine.resume()
            if item_id: engine.item_id = item_id
            if media_type: engine.media_type = media_type
            if season is not None: engine.season = season
            if episode is not None: engine.episode = episode
            if engine.file_index != file_index:
                if hasattr(engine, 'prefetch_additional_file'):
                    engine.prefetch_additional_file(file_index)
            return
        # Reserve the hash before starting a worker. Concurrent resume requests
        # otherwise create independent sessions writing into the same directory.
        if info_hash in _launching_engines:
            return
        _launching_engines.add(info_hash)
        launch_gen = _launch_cancel_gen.get(info_hash, 0)
            
    def launch():
        global _streaming_hash
        engine = None
        try:
            engine = TorrentStreamEngine(magnet_link, DOWNLOAD_BASE, file_index, item_id, media_type, season, episode)
            engine.is_download_only = True
            engine.start()
            
            # Throttle the background download to 2MB/s so it doesn't freeze the active stream
            if hasattr(engine, 'set_download_limit'):
                engine.set_download_limit(_background_limit_bytes())
                
            with _engines_lock:
                cancelled = _launch_cancel_gen.get(info_hash, 0) != launch_gen
                existing = _engines.get(info_hash)
                superseded = existing is not None and existing is not engine
                if not cancelled and not superseded:
                    _engines[info_hash] = engine
                    # Unpause under the same lock that stop_engine_explicit()
                    # uses, so a stop cannot be overwritten by this launch.
                    database.set_download_paused(info_hash, False)
            if cancelled:
                print(f"Background engine {info_hash} launch was cancelled by an explicit stop; stopping it")
                engine.stop()
                return
            if superseded:
                # Playback or another launcher claimed this torrent while the
                # background engine was starting. Stop it instead of clobbering
                # the registered engine (which would leave an orphan torrent).
                print(f"Background engine {info_hash} superseded before registration; stopping it")
                engine.stop()
                return
            time.sleep(5.0) # Wait for fast-resume data to load
            if engine.is_alive():
                stats = engine.stats()
                if stats.get("progress", 0) >= 1.0 and stats.get("ratio", 0) >= 1.5:
                    with _engines_lock:
                        # Playback may have reused this engine (clearing
                        # is_download_only) while we slept; never auto-pause an
                        # engine that is now streaming.
                        auto_pause = (
                            _engines.get(info_hash) is engine
                            and getattr(engine, "is_download_only", False)
                            and _streaming_hash != info_hash
                        )
                        if auto_pause:
                            _engines.pop(info_hash, None)
                    if auto_pause:
                        print(f"Background engine {info_hash} already reached 1.5x ratio. Pausing.")
                        engine.stop()
                        database.set_download_paused(info_hash, True)
                
        except Exception as e:
            print(f"Error launching background download: {e}")
            with _engines_lock:
                if engine is not None and _engines.get(info_hash) is engine:
                    _engines.pop(info_hash, None)
                    if _streaming_hash == info_hash:
                        _streaming_hash = None
            if engine is not None:
                try:
                    engine.stop()
                except Exception:
                    pass
        finally:
            with _engines_lock:
                _launching_engines.discard(info_hash)

    try:
        threading.Thread(target=launch, daemon=True).start()
    except Exception:
        with _engines_lock:
            _launching_engines.discard(info_hash)
        raise

def _start_progress_poller(info_hash, progress_callback):
    """Start the single active stats poller for an engine.

    Bumping the generation retires any poller started for a previous
    playback of the same torrent (season-pack episode reuse).
    """
    with _engines_lock:
        poll_gen = _progress_poll_gen.get(info_hash, 0) + 1
        _progress_poll_gen[info_hash] = poll_gen

    def poll():
        while True:
            with _engines_lock:
                if _progress_poll_gen.get(info_hash) != poll_gen:
                    return
                eng = _engines.get(info_hash)
            if not eng or not eng.is_alive() or _streaming_hash != info_hash:
                return
            try:
                stats = eng.stats()
                if stats:
                    stats["status"] = "Downloading"
                    if progress_callback: GLib.idle_add(progress_callback, stats)
            except Exception:
                return
            time.sleep(1)

    threading.Thread(target=poll, daemon=True).start()


def play_magnet(magnet_link, player="mpv", progress_callback=None, file_index=None, item_id=None, media_type=None, season=None, episode=None, is_download=False):
    global _streaming_hash
    import gi
    from gi.repository import GLib
    from .libtorrent_stream import info_hash_from_magnet
    from . import database
    
    info_hash = info_hash_from_magnet(magnet_link)
    if not info_hash: return

    with _engines_lock:
        # Snapshot before doing any launch work so an explicit stop issued
        # while the engine is starting is observed when it finishes.
        launch_gen = _launch_cancel_gen.get(info_hash, 0)
    
    def launch_player_only(engine):
        with _engines_lock:
            if _engines.get(info_hash) is not engine:
                return
        if progress_callback: GLib.idle_add(progress_callback, {"status": "Launching media player..."})
        if not engine or not engine.is_alive():
            if progress_callback: GLib.idle_add(progress_callback, {"status": "Engine died. Retrying...", "closed": True})
            return
            
        # Remove any bandwidth limits when moving to foreground
        if hasattr(engine, 'set_download_limit'):
            engine.set_download_limit(0)
            
        media_url = engine.media_url()
        import glob, os.path
        stats = engine.stats()
        hash_dir = os.path.join(DOWNLOAD_BASE, engine.info_hash)
        sub_file = None
        
        if stats and stats.get("filePath"):
            target_path = os.path.join(hash_dir, stats.get("filePath"))
            subtitle_stem = os.path.splitext(target_path)[0]
            for suffix in (".srt", ".eng.srt"):
                expected_sub = subtitle_stem + suffix
                if os.path.exists(expected_sub):
                    sub_file = expected_sub
                    break
                
            total_size = stats.get("totalLength", 0)
            if total_size > 0 and engine._target_downloaded() == total_size:
                media_url = target_path
                print(f"File is fully downloaded, playing local file directly: {media_url}")
                
        if not sub_file and os.path.exists(hash_dir):
            srts = glob.glob(os.path.join(glob.escape(hash_dir), '**', '*.srt'), recursive=True)
            if srts: sub_file = srts[0]
                
        if progress_callback:
            GLib.idle_add(progress_callback, {"status": "Playing!", "url": media_url, "sub_file": sub_file})

        _start_progress_poller(info_hash, progress_callback)

    stop_player(remove_torrent=False)

    with _engines_lock:
        to_stop = [h for h in _engines if h != info_hash]
        for h in to_stop:
            eng = _engines[h]
            try:
                stats = eng.stats()
                
                # We want a max of 10 seeding background engines, otherwise we kill them to save memory
                active_count = sum(1 for e in _engines.values() if e.is_alive())
                if stats.get("progress", 0) >= 1.0 and active_count <= 10:
                    print(f"Leaving 100% seeded engine running: {h}")
                    continue
                
                if stats.get("progress", 0) >= 1.0:
                    print(f"Stopping 100% seeded engine to save resources (limit reached): {h}")
                
                print(f"Stopping background engine: {h}")
                threading.Thread(target=eng.stop, daemon=True).start()
                database.set_download_paused(h, True)
            except Exception:
                pass
            if h in _engines:
                del _engines[h]
            _progress_poll_gen.pop(h, None)

        global _streaming_hash
        _streaming_hash = info_hash

    with _engines_lock:
        engine = _engines.get(info_hash)
        if engine and engine.is_alive():
            target_file_index = file_index
            if target_file_index is None and season is not None and episode is not None:
                try:
                    if hasattr(engine, '_files'):
                        files_data = [{"name": f["path"], "size": f["size"]} for f in engine._files()]
                        found = api.find_episode_file_index(files_data, season, episode)
                        if found is not None:
                            target_file_index = found
                except Exception as e:
                    print(f"Error resolving file_index: {e}")

            if target_file_index is not None:
                target_file_index = int(target_file_index)
                engine.season = season
                engine.episode = episode
                if engine.file_index != target_file_index:
                    print(f"Switching engine target file from index {engine.file_index} to {target_file_index} for S{season}E{episode}")
                    engine.switch_target_file(target_file_index)
            elif season is not None and episode is not None:
                engine.season = season
                engine.episode = episode

            print("Reusing existing libtorrent engine")
            if is_download:
                engine.is_download_only = True
            if item_id:
                engine.item_id = item_id
            if media_type:
                engine.media_type = media_type
            if season is not None:
                engine.season = season
            if episode is not None:
                engine.episode = episode
            _streaming_hash = info_hash
            database.set_download_paused(info_hash, False)
            t_name = engine._get_torrent_name() if hasattr(engine, '_get_torrent_name') else "Torrent"
            active_file_idx = target_file_index if target_file_index is not None else getattr(engine, 'file_index', file_index)
            database.add_download(info_hash, t_name, magnet_link, active_file_idx, item_id, media_type, season, episode)
            if hasattr(engine, 'resume'):
                engine.resume()
                def resume_stream():
                    print("Phase 3: Waiting for playable buffer (reused engine)...")
                    last_nonzero_time = time.time()
                    for i in range(1500):
                        with _engines_lock:
                            if _streaming_hash != info_hash or _engines.get(info_hash) is not engine:
                                return
                        if not engine or not engine.is_alive():
                            return
                        try:
                            stats = engine.stats()
                        except Exception:
                            return
                        downloaded = stats.get("downloaded", 0)
                        buffered = stats.get("bufferedFromStart", downloaded)
                        
                        stats["status"] = "Verifying / Buffering..."
                        if progress_callback: GLib.idle_add(progress_callback, stats)
                            
                        if downloaded > 0 or buffered > 0:
                            last_nonzero_time = time.time()
                        try:
                            if engine.is_buffering_finished():
                                break
                        except Exception:
                            break
                        if (time.time() - last_nonzero_time) > _timeout_pref("torrent_buffer_stall_timeout_seconds", TORRENT_BUFFER_STALL_TIMEOUT_SECONDS):
                            break
                        time.sleep(0.5)
                    if engine and engine.is_alive():
                        launch_player_only(engine)
                threading.Thread(target=resume_stream, daemon=True).start()
                if progress_callback: GLib.idle_add(progress_callback, {"status": "Resuming stream..."})
                return
            else:
                if hasattr(engine, 'switch_target_file'):
                    print(f"Switching active file index to {file_index} in existing engine")
                    engine.item_id = item_id
                    engine.media_type = media_type
                    engine.season = season
                    engine.episode = episode
                    engine.switch_target_file(file_index)
                    _streaming_hash = info_hash
                    database.set_download_paused(info_hash, False)
                    if hasattr(engine, 'resume'):
                        engine.resume()
                    def resume_stream():
                        print("Phase 3: Waiting for playable buffer (existing engine)...")
                        last_nonzero_time = time.time()
                        for i in range(300):
                            with _engines_lock:
                                if _streaming_hash != info_hash or _engines.get(info_hash) is not engine:
                                    return
                            if not engine or not engine.is_alive():
                                return
                            try:
                                stats = engine.stats()
                            except Exception:
                                return
                            downloaded = stats.get("downloaded", 0)
                            buffered = stats.get("bufferedFromStart", downloaded)
                            
                            stats["status"] = "Verifying / Buffering..."
                            if progress_callback: GLib.idle_add(progress_callback, stats)
                                
                            if downloaded > 0 or buffered > 0:
                                last_nonzero_time = time.time()
                            try:
                                if engine.is_buffering_finished():
                                    break
                            except Exception:
                                break
                            if (time.time() - last_nonzero_time) > _timeout_pref("torrent_buffer_stall_timeout_seconds", TORRENT_BUFFER_STALL_TIMEOUT_SECONDS):
                                print(f"Torrent resume buffering timed out after {_timeout_pref('torrent_buffer_stall_timeout_seconds', TORRENT_BUFFER_STALL_TIMEOUT_SECONDS)}s for {info_hash}")
                                if progress_callback:
                                    GLib.idle_add(progress_callback, {"ready": False, "status": f"Error: Buffering timeout ({_timeout_pref('torrent_buffer_stall_timeout_seconds', TORRENT_BUFFER_STALL_TIMEOUT_SECONDS)}s)", "closed": True})
                                return
                            time.sleep(0.5)
                        if engine and engine.is_alive():
                            launch_player_only(engine)
                    threading.Thread(target=resume_stream, daemon=True).start()
                    if progress_callback: GLib.idle_add(progress_callback, {"status": "Resuming stream..."})
                    return
                else:
                    # stop() can block for seconds on HTTP shutdown and resume
                    # data; run it off the UI thread instead of holding the
                    # engines lock across it.
                    threading.Thread(target=engine.stop, daemon=True).start()
                    del _engines[info_hash]
                    engine = None

    def launch(attempt=1):
        global _streaming_hash
        engine = None
        try:
            if progress_callback: GLib.idle_add(progress_callback, {"status": f"Initializing stream engine (Attempt {attempt})..."})
            if attempt == 1:
                # Make room for the new torrent if the disk is nearly full.
                prune_kept_downloads(exclude=(info_hash,))
            engine = TorrentStreamEngine(magnet_link, DOWNLOAD_BASE, file_index, item_id, media_type, season, episode)
            if is_download:
                engine.is_download_only = True
            engine.start()
            
            previous = None
            with _engines_lock:
                cancelled = _launch_cancel_gen.get(info_hash, 0) != launch_gen
                if not cancelled:
                    previous = _engines.get(info_hash)
                    _engines[info_hash] = engine
                    _streaming_hash = info_hash
                    # Keep the unpause atomic with respect to
                    # stop_engine_explicit(), which bumps launch_gen under this
                    # same lock before writing paused=True.
                    database.set_download_paused(info_hash, False)
            if cancelled:
                print(f"Playback launch for {info_hash} was cancelled by an explicit stop; stopping it")
                engine.stop()
                return
            if previous is not None and previous is not engine:
                # A new playback launch owns this hash now; retire the old
                # session so it cannot keep downloading in the background.
                print(f"Stopping superseded engine for {info_hash}")
                threading.Thread(target=previous.stop, daemon=True).start()
                
            def monitor_ready():
                if progress_callback: GLib.idle_add(progress_callback, {"status": "Fetching metadata..."})
                start_meta_time = time.time()
                while engine.is_alive() and not engine.wait_ready(timeout=1.0):
                    with _engines_lock:
                        if _engines.get(info_hash) != engine: return
                    if _streaming_hash != info_hash: return
                    if (time.time() - start_meta_time) > _timeout_pref("torrent_metadata_timeout_seconds", TORRENT_METADATA_TIMEOUT_SECONDS):
                        print(f"Torrent metadata fetch timed out after {_timeout_pref('torrent_metadata_timeout_seconds', TORRENT_METADATA_TIMEOUT_SECONDS)}s for {info_hash}")
                        if progress_callback:
                            GLib.idle_add(progress_callback, {"ready": False, "status": f"Error: Metadata timeout ({_timeout_pref('torrent_metadata_timeout_seconds', TORRENT_METADATA_TIMEOUT_SECONDS)}s)", "closed": True})
                        return
                    stats = engine.stats()
                    if progress_callback: GLib.idle_add(progress_callback, stats)
                        
                if getattr(engine, "error", None):
                    if progress_callback:
                        GLib.idle_add(progress_callback, engine.stats())
                    return

                with _engines_lock:
                    if _engines.get(info_hash) != engine or not engine.is_alive(): return
                if _streaming_hash != info_hash: return
                    
                print("Phase 3: Waiting for playable buffer...")
                last_nonzero_time = time.time()
                for i in range(600):
                    with _engines_lock:
                        if _engines.get(info_hash) != engine or not engine.is_alive(): return
                    if _streaming_hash != info_hash: return
                    
                    stats = engine.stats()
                    downloaded = stats.get("downloaded", 0)
                    buffered = stats.get("bufferedFromStart", downloaded)
                    
                    stats["status"] = "Verifying / Buffering..."
                    if progress_callback: GLib.idle_add(progress_callback, stats)
                        
                    if downloaded > 0 or buffered > 0: last_nonzero_time = time.time()
                    
                    if engine.is_buffering_finished():
                        break
                    if (time.time() - last_nonzero_time) > _timeout_pref("torrent_buffer_stall_timeout_seconds", TORRENT_BUFFER_STALL_TIMEOUT_SECONDS):
                        print(f"Torrent buffering timed out after {_timeout_pref('torrent_buffer_stall_timeout_seconds', TORRENT_BUFFER_STALL_TIMEOUT_SECONDS)}s for {info_hash}")
                        if progress_callback:
                            GLib.idle_add(progress_callback, {"ready": False, "status": f"Error: Buffering timeout ({_timeout_pref('torrent_buffer_stall_timeout_seconds', TORRENT_BUFFER_STALL_TIMEOUT_SECONDS)}s)", "closed": True})
                        return
                    time.sleep(0.5)
                    
                with _engines_lock:
                    if _engines.get(info_hash) != engine or not engine.is_alive(): return
                if _streaming_hash != info_hash: return
                launch_player_only(engine)
                
            threading.Thread(target=monitor_ready, daemon=True).start()
            
        except Exception as e:
            print(f"Error launching player: {e}")
            with _engines_lock:
                if engine is not None and _engines.get(info_hash) is engine:
                    del _engines[info_hash]
                # Only clear shared playback state when no engine (including a
                # newer launch for the same info hash) is registered.
                if info_hash not in _engines:
                    _progress_poll_gen.pop(info_hash, None)
                    if _streaming_hash == info_hash:
                        _streaming_hash = None
            if engine is not None:
                try:
                    threading.Thread(target=engine.stop, daemon=True).start()
                except Exception:
                    pass
                try:
                    database.set_download_paused(info_hash, True)
                except Exception:
                    pass
            # "ready": False lets the window fail over to the next stream;
            # without it the loading screen would stay up forever.
            if progress_callback: GLib.idle_add(progress_callback, {"status": f"Error: {e}", "ready": False})

    threading.Thread(target=launch, daemon=True).start()
    return None

def extract_youtube_id(url_or_id):
    """Extract standard 11-character YouTube video ID from various URL patterns or raw ID."""
    if not url_or_id:
        return ""
    s = str(url_or_id).strip()
    import re
    if s.startswith("yt_id:"):
        parts = s.split(":")
        for p in reversed(parts):
            p_clean = p.strip()
            if len(p_clean) == 11 and re.match(r'^[a-zA-Z0-9_-]{11}$', p_clean):
                return p_clean
        s = parts[-1].strip()

    if re.match(r'^[a-zA-Z0-9_-]{11}$', s):
        return s
    patterns = [
        r'(?:v=|v\/|vi=|vi\/|youtu\.be\/|embed\/|shorts\/|e\/|watch\?.*v=)([a-zA-Z0-9_-]{11})',
        r'^([a-zA-Z0-9_-]{11})$'
    ]
    for pattern in patterns:
        m = re.search(pattern, s)
        if m:
            return m.group(1)
    if "v=" in s:
        return s.split("v=")[-1].split("&")[0]
    elif "youtu.be/" in s:
        return s.split("youtu.be/")[-1].split("?")[0]
    elif "embed/" in s:
        return s.split("embed/")[-1].split("?")[0]
    elif "/" in s and not s.startswith("http"):
        return s.split("/")[-1]
    return s


# YouTube clients tried by safe mode, in order. "visionos" serves 1080p DASH
# without needing PO tokens or the JS challenge solver; "default" is
# yt-dlp's own client set; "android" only offers 360p muxed streams, so it
# is the last resort.
YOUTUBE_SAFE_MODE_CLIENTS = ("visionos", "default", "android")

# Prefer plain https DASH (direct googlevideo URLs mpv opens without the
# HLS proxy), then any 1080p pair, then whatever muxed stream exists.
YOUTUBE_SAFE_MODE_FORMAT = (
    "bestvideo[height<=1080][protocol=https]+bestaudio[protocol=https]"
    "/bestvideo[height<=1080]+bestaudio"
    "/best[height<=1080]/best"
)


def youtube_safe_mode_ytdl_raw_options():
    """ytdl-raw-options for MPV's ytdl_hook in safe mode.

    The client list contains commas, which would split the key-value list,
    so the value uses MPV's %len% quoting.
    """
    value = "youtube:player_client=" + ",".join(YOUTUBE_SAFE_MODE_CLIENTS)
    return f"no-playlist=,extractor-args=%{len(value)}%{value}"


def _find_yt_dlp():
    yt_dlp_bin = shutil.which("yt-dlp")
    if not yt_dlp_bin:
        for p in ["/app/bin/yt-dlp", "/usr/bin/yt-dlp", "/usr/local/bin/yt-dlp", os.path.expanduser("~/.local/bin/yt-dlp")]:
            if os.path.exists(p):
                return p
    return yt_dlp_bin or shutil.which("youtube-dl")


def _run_yt_dlp_json(yt_dlp_bin, watch_url, client, timeout):
    """Run yt-dlp for one player client; returns the info dict or None."""
    import json
    cmd = [
        yt_dlp_bin,
        "-j",
        "--no-warnings",
        "--no-playlist",
        "--no-cache-dir",
        "--no-update",
        "--socket-timeout", "6",
    ]
    if client and client != "default":
        cmd += ["--extractor-args", f"youtube:player_client={client}"]
    cmd += ["-f", YOUTUBE_SAFE_MODE_FORMAT, watch_url]
    run_env = dict(os.environ)
    try:
        from . import doh
        run_env.update(doh.get_doh_env())
    except Exception:
        pass
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=run_env)
    except Exception as e:
        print(f"[Trailer] yt-dlp ({client}) execution error: {e}")
        return None
    if res.returncode != 0 or not res.stdout.strip():
        err = (res.stderr or "").strip().splitlines()
        print(f"[Trailer] yt-dlp ({client}) failed: {err[-1] if err else res.returncode}")
        return None
    try:
        return json.loads(res.stdout.strip().splitlines()[0])
    except Exception as e:
        print(f"[Trailer] yt-dlp ({client}) JSON parse error: {e}")
        return None


def _streams_from_info(info):
    """Returns (video_url, audio_url, user_agent) from a yt-dlp info dict."""
    ua = (info.get("http_headers") or {}).get("User-Agent", "")
    req_formats = info.get("requested_formats") or []
    if req_formats:
        v_url = req_formats[0].get("url", "")
        a_url = req_formats[1].get("url", "") if len(req_formats) > 1 else ""
        ua = (req_formats[0].get("http_headers") or {}).get("User-Agent", "") or ua
        if v_url:
            return (v_url, a_url or None, ua)
    direct_url = info.get("url", "")
    if direct_url:
        return (direct_url, None, ua)
    return (None, None, "")


def resolve_youtube_url(clean_id_or_url, watch_url=None):
    """
    Multi-tier resolution for YouTube streams:
    1. SQLite trailer_stream_cache (up to 4 hours TTL)
    2. Local yt-dlp binary, trying YOUTUBE_SAFE_MODE_CLIENTS in order
    Returns (video_url, audio_url, user_agent) or (None, None, "").
    """
    clean_id = extract_youtube_id(clean_id_or_url)
    if not clean_id:
        clean_id = str(clean_id_or_url or "").strip()

    if not watch_url:
        if clean_id.startswith("http://") or clean_id.startswith("https://"):
            watch_url = clean_id
        elif clean_id:
            watch_url = f"https://www.youtube.com/watch?v={clean_id}"
        else:
            return (None, None, "")

    from . import database
    cacheable = bool(clean_id) and not clean_id.startswith("http")
    # 1. Check SQLite trailer stream cache
    if cacheable:
        cached = database.get_cached_trailer_stream(clean_id, max_age_hours=4)
        if cached:
            cached_video, cached_audio, cached_ua = cached
            if cached_video:
                return (cached_video, cached_audio, cached_ua or "")

    # 2. Try yt-dlp binary if available
    yt_dlp_bin = _find_yt_dlp()
    if yt_dlp_bin:
        for client in YOUTUBE_SAFE_MODE_CLIENTS:
            info = _run_yt_dlp_json(yt_dlp_bin, watch_url, client, timeout=12)
            if not info:
                continue
            v_url, a_url, ua = _streams_from_info(info)
            if v_url:
                print(f"[Trailer] yt-dlp ({client}) resolved {info.get('format_id', '')} {info.get('resolution', '')}")
                if cacheable:
                    database.save_cached_trailer_stream(clean_id, v_url, ua, audio_url=a_url)
                return (v_url, a_url, ua)

    return (None, None, "")


def play_trailer(youtube_id, progress_callback=None):
    """Resolve and play trailer directly in the inbuilt player."""
    clean_id = extract_youtube_id(youtube_id)
    if not clean_id:
        clean_id = str(youtube_id or "").strip()

    if clean_id.startswith("http://") or clean_id.startswith("https://"):
        watch_url = clean_id
    elif clean_id:
        watch_url = f"https://www.youtube.com/watch?v={clean_id}"
    else:
        if progress_callback:
            from gi.repository import GLib
            GLib.idle_add(progress_callback, {"status": "Trailer unavailable", "closed": True})
        return None

    def launch():
        from gi.repository import GLib

        # Attempt direct MPV playback first
        if progress_callback:
            GLib.idle_add(progress_callback, {
                "status": "Loading trailer in player...",
                "url": watch_url,
                "audio_url": None,
                "user_agent": "",
                "is_trailer": True,
                "is_direct": False,
                "youtube_id": clean_id,
            })

    threading.Thread(target=launch, daemon=True).start()
    return None


