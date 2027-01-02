"""
HTTP / Direct Stream Downloader for PopcornBox.
Handles downloading direct HTTP/HTTPS/HLS video streams to PopcornBox's sandboxed
downloads directory in background threads, with progress tracking, pause/resume,
and cancellation.
"""

from gettext import gettext as _
import os
import re
import sys
import time
import shutil
import socket
import hashlib
import logging
import threading
import subprocess
import tempfile
import urllib.request
import urllib.error
import urllib.parse
import http.client
from pathlib import Path
from gi.repository import GLib

from . import database
from . import api
from . import download_checks
from . import download_hold
from . import growing_file
from . import hls_proxy
from . import live_recorder
from . import media_languages
from . import subtitle_sidecars

logger = logging.getLogger("PopcornBox.HttpDownloader")

RESUME_BEFORE = 2.0  # seconds

_downloads_lock = threading.Lock()
_active_downloads = {}


def get_downloads_dir():
    """Return the sandboxed downloads directory inside PopcornBox's data dir."""
    d = os.path.join(str(database.BASE_DIR), "downloads")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


_PLAYLIST_START = b"\xef\xbb\xbf#EXTM3U"  # the byte order mark is rare

_VIDEO_EXT_SWAP = {".mp4": ".mkv", ".mkv": ".mp4"}

_FFMPEG_FORMAT_BY_EXT = {
    ".mp4": "mp4",
    ".m4v": "mp4",
    ".mov": "mov",
    ".mkv": "matroska",
    ".webm": "webm",
    ".ts": "mpegts",
    ".avi": "avi",
}


def _ffmpeg_output_format(dest_path):
    """Return the FFmpeg muxer name for ``dest_path`` so writing to ``.part``
    still selects the real container format instead of exiting with 234."""
    _, ext = os.path.splitext(str(dest_path or "").lower())
    return _FFMPEG_FORMAT_BY_EXT.get(ext, "mp4")


_FFMPEG_HLS_EXTRA_FLAGS = {}


def _ffmpeg_hls_demuxer_flags(ffmpeg_bin):
    """Return FFmpeg 8+ HLS demuxer flags needed for extensionless/disguised segments."""
    key = str(ffmpeg_bin or "")
    if key in _FFMPEG_HLS_EXTRA_FLAGS:
        return list(_FFMPEG_HLS_EXTRA_FLAGS[key])
    flags = []
    if key:
        try:
            out = subprocess.check_output(
                [key, "-h", "demuxer=hls"],
                stderr=subprocess.STDOUT,
                text=True,
                timeout=3,
            )
            if "allowed_segment_extensions" in out:
                flags += ["-allowed_segment_extensions", "ALL"]
            if "extension_picky" in out:
                flags += ["-extension_picky", "0"]
        except Exception:
            pass
    _FFMPEG_HLS_EXTRA_FLAGS[key] = flags
    return list(flags)


def _ffmpeg_segment_retries(ffmpeg_bin):
    """FFmpeg leaves a segment out after one failure, unless told otherwise."""
    key = f"{ffmpeg_bin} retries"
    if key not in _FFMPEG_HLS_EXTRA_FLAGS:
        try:
            out = subprocess.check_output([str(ffmpeg_bin), "-h", "demuxer=hls"], stderr=subprocess.STDOUT,
                                          text=True, timeout=3)
            _FFMPEG_HLS_EXTRA_FLAGS[key] = ["-seg_max_retry", "5"] if "seg_max_retry" in out else []
        except Exception:
            _FFMPEG_HLS_EXTRA_FLAGS[key] = []
    return list(_FFMPEG_HLS_EXTRA_FLAGS[key])


def path_variants(file_path):
    """The recorded path and its .mp4/.mkv twin: the worker renames the file
    to match the server's Content-Type once the download starts."""
    if not file_path:
        return []
    root, ext = os.path.splitext(file_path)
    out = [file_path]
    twin = _VIDEO_EXT_SWAP.get(ext.lower())
    if twin:
        out.append(root + twin)
    return out


def find_existing(file_path):
    """(final file, partial .part file) that exist on disk for a recorded
    path, checking the .mp4/.mkv twin too; None where missing."""
    final = next((p for p in path_variants(file_path) if os.path.isfile(p)), None)
    part = next((p + ".part" for p in path_variants(file_path) if os.path.isfile(p + ".part")), None)
    return final, part


def unfinished_length(path):
    """Seconds the whole video will last when ``path`` is a stream download
    that is not complete; 0 for any other file. The file itself only tells
    how much has been written, which would pass for the end of the film."""
    path = str(path or "")
    if not path.endswith(".part"):
        return 0.0
    twins = set(path_variants(path[:-len(".part")]))
    record = next((d for d in database.get_downloads() if d.get("file_path") in twins), None)
    return float((record or {}).get("total_seconds") or 0.0)


def get_http_download_stats(info_hash):
    """
    Return statistics for an HTTP download matching the shape expected by DownloadItemRow.
    Returns:
        dict with keys: name, filePath, downloaded, totalLength, progress,
        downloadSpeed, uploadSpeed, status ("downloading"|"finished"|"paused"|"failed"), error
        or None if not found.
    """
    with _downloads_lock:
        task = _active_downloads.get(info_hash)
        if task:
            tot = task.get("total_length", 0) or 0
            dl = task.get("downloaded", 0) or 0
            explicit_prog = task.get("progress")
            rec_len = task.get("record_seconds") or 0
            if rec_len and task.get("status") != "finished":
                explicit_prog = task.get("recorded_seconds", 0.0) / rec_len
            if explicit_prog is not None:
                prog = max(0.0, min(1.0, float(explicit_prog)))
            else:
                prog = max(0.0, min(1.0, dl / tot)) if tot > 0 else 0.0
            return {
                "name": task.get("name"),
                "filePath": task.get("file_path"),
                "downloaded": dl,
                "totalLength": tot,
                "progress": prog,
                "downloadSpeed": task.get("speed", 0.0),
                "uploadSpeed": 0.0,
                "status": task.get("status", "downloading"),
                "error": task.get("error"),
                "recordSeconds": rec_len,
                "recordedSeconds": task.get("recorded_seconds", 0.0),
            }

    # If not active in memory, check database and disk
    for d in database.get_downloads():
        if d.get("info_hash") == info_hash:
            title = d.get("name") or _("Download")
            final, part = find_existing(d.get("file_path"))
            file_path = final or (part[:-5] if part else d.get("file_path"))
            if final:
                size = os.path.getsize(file_path)
                return {
                    "name": title,
                    "filePath": file_path,
                    "downloaded": size,
                    "totalLength": size,
                    "progress": 1.0,
                    "downloadSpeed": 0.0,
                    "uploadSpeed": 0.0,
                    "status": "finished",
                    "error": None,
                }
            elif part:
                # Not running: stopped by the user, or interrupted when the
                # app closed (startup resumes those). Either way, not moving.
                resume_extra = os.path.getsize(part + ".resume") if os.path.isfile(part + ".resume") else 0
                size = os.path.getsize(part) + resume_extra
                tot = d.get("total_bytes") or 0
                prog = min(1.0, size / tot) if tot > 0 else 0.0
                return {
                    "name": title,
                    "filePath": file_path + ".part",
                    "downloaded": size,
                    "totalLength": tot,
                    "progress": prog,
                    "downloadSpeed": 0.0,
                    "uploadSpeed": 0.0,
                    "status": "paused",
                    "error": None,
                }
            else:
                return {
                    "name": title,
                    "filePath": file_path or "",
                    "downloaded": d.get("downloaded_bytes", 0),
                    "totalLength": d.get("total_bytes", 0),
                    "progress": 0.0,
                    "downloadSpeed": 0.0,
                    "uploadSpeed": 0.0,
                    "status": ("paused" if d.get("status") == "downloading"
                               else d.get("status") or "not_downloaded"),
                    "error": None,
                }
    return None


def sanitize_stream_url(url):
    """Sanitize stream URL by removing surrounding quotes and unescaping HTML entities."""
    if not url or not isinstance(url, str):
        return url
    url = url.strip().strip("'\"")
    url = url.replace("&amp;", "&")
    return url


def generate_clean_filename(torrent, clean_title, url):
    """Compute a safe, sanitized filename with proper video extension."""
    raw_fn = str((torrent.get("filename") if isinstance(torrent, dict) else "") or "").strip()
    raw_base, raw_ext = os.path.splitext(raw_fn)
    raw_ext = raw_ext.lower()
    valid_exts = (".mp4", ".mkv", ".webm", ".avi", ".ts", ".mov", ".m4v")

    if raw_ext in valid_exts and len(raw_fn) > len(raw_ext) and not any(tag in raw_fn for tag in ("Download [", "Server :", "10Gbps")):
        filename = raw_fn
    else:
        url_lower = (url or "").lower()
        torrent_title = str(torrent.get("stream_title", "") if isinstance(torrent, dict) else "")
        if ".mkv" in url_lower or "mkv" in raw_fn.lower() or "mkv" in torrent_title.lower():
            ext = ".mkv"
        elif ".webm" in url_lower:
            ext = ".webm"
        elif ".ts" in url_lower:
            ext = ".ts"
        elif ".m3u8" in url_lower:
            ext = ".mp4"
        else:
            ext = ".mp4"
        filename = f"{clean_title}{ext}"

    filename = re.sub(r'[\\/*?:"<>|]', "", filename).strip() or "video.mp4"
    return filename


def recording_filename(clean_title):
    """A channel is recorded more than once: the name says when."""
    name = re.sub(r'[\\/*?:"<>|\x00-\x1f]', "", str(clean_title or "")).strip()[:80].strip()
    return f"{name or 'recording'} {time.strftime('%Y-%m-%d %H-%M')}.mkv"


def start_http_download(url, torrent=None, headers=None, clean_title=None, item_id=None, media_type=None, season=None, episode=None, window=None, record_seconds=None):
    """Initiate an HTTP download and record it in database.

    ``record_seconds``: a live stream, recorded for that long (live_recorder.py)."""
    url = sanitize_stream_url(url)
    if not url:
        return None
    clean_url, _variant_pin = hls_proxy.split_variant_pin(url)
    # Stream URLs come from addons and scrapers; urllib and FFmpeg would also
    # read file:// and other local schemes, so only remote HTTP(S) downloads.
    if not api._is_remote_http_url(clean_url):
        logger.warning("Refusing to download non-HTTP stream URL")
        return None

    if not clean_title:
        clean_title = "video"
        if season is not None and episode is not None:
            try:
                clean_title = f"{clean_title} S{int(season):02d}E{int(episode):02d}"
            except (ValueError, TypeError):
                clean_title = f"{clean_title} S{season}E{episode}"

    taken = set()
    if record_seconds:
        already = active_recording(url)
        if already:
            return already
        # Two streams of one channel started in the same minute.
        taken = {d.get("file_path") for d in database.get_downloads()}
        filename = recording_filename(clean_title)
    else:
        filename = generate_clean_filename(torrent or {}, clean_title, url)
    download_dir = get_downloads_dir()

    base_name, ext = os.path.splitext(filename)
    dest_path = os.path.join(download_dir, filename)
    counter = 1
    while os.path.exists(dest_path) or dest_path in taken:
        dest_path = os.path.join(download_dir, f"{base_name} ({counter}){ext}")
        counter += 1

    info_hash = "http_" + hashlib.sha1((url + dest_path).encode("utf-8")).hexdigest()[:16]
    disp_name = os.path.basename(dest_path)

    saved_headers = {}
    if isinstance(headers, dict) and headers:
        saved_headers = dict(headers)
    elif isinstance(torrent, dict):
        saved_headers = api.extract_stream_headers(torrent, url=url)

    known_total = api._declared_stream_bytes(torrent) if isinstance(torrent, dict) else 0

    database.add_download(
        info_hash=info_hash,
        name=clean_title or disp_name,
        magnet="",
        file_index=None,
        item_id=item_id,
        media_type=media_type,
        season=season,
        episode=episode,
        is_http=True,
        url=url,
        file_path=dest_path,
        status="downloading",
        total_bytes=known_total or None,
        headers=saved_headers or None,
        record_seconds=record_seconds,
    )

    if window and hasattr(window, "_show_toast"):
        if record_seconds:
            window._show_toast(_("Recording {name} for {time}").format(
                name=clean_title, time=live_recorder.duration_label(record_seconds)), timeout=6)
        else:
            window._show_toast(_("Downloading {name} in background...").format(name=disp_name), timeout=6)

    with _downloads_lock:
        existing = _active_downloads.get(info_hash)
        if existing and existing.get("status") == "downloading":
            return info_hash

    _start_worker_thread(
        info_hash, url, dest_path,
        headers=saved_headers or None, torrent=torrent,
        clean_title=clean_title, window=window, known_total=known_total,
        record_seconds=record_seconds,
    )
    return info_hash


def _is_active(info_hash):
    with _downloads_lock:
        return (_active_downloads.get(info_hash) or {}).get("status") == "downloading"


def _is_current_task(info_hash, task):
    """True when ``task`` is still the active entry for ``info_hash``."""
    with _downloads_lock:
        return _active_downloads.get(info_hash) is task


def _lookup_total_bytes(info_hash, torrent=None, known_total=0):
    """Best known byte size from ``known_total``, ``torrent`` metadata, or DB."""
    if known_total and int(known_total) > 0:
        return int(known_total)
    if isinstance(torrent, dict):
        declared = api._declared_stream_bytes(torrent)
        if declared > 0:
            return declared
    try:
        for d in database.get_downloads():
            if d.get("info_hash") == info_hash:
                tot = d.get("total_bytes") or 0
                if tot > 0:
                    return int(tot)
                break
    except Exception:
        pass
    return 0


_FFMPEG_HAS_HYBRID_MP4 = {}


def _growing_mp4_args(ffmpeg_bin, out_fmt):
    """FFmpeg output options that make a half-written MP4 playable.

    A plain MP4 gets its index last: until then no player opens it, and after
    a crash the download starts over. In fragments it plays from the start;
    "hybrid" ones (FFmpeg 7.1+) end up as an ordinary MP4. FFmpeg does not
    convert AAC from MPEG-TS by itself in this mode, so that is asked for;
    with other audio it refuses to start, and the caller writes a plain MP4."""
    if out_fmt not in ("mp4", "mov"):
        return []
    key = str(ffmpeg_bin or "")
    if key not in _FFMPEG_HAS_HYBRID_MP4:
        try:
            out = subprocess.check_output([key, "-h", "muxer=mp4"], stderr=subprocess.STDOUT, text=True, timeout=3)
            _FFMPEG_HAS_HYBRID_MP4[key] = "hybrid_fragmented" in out
        except Exception:
            _FFMPEG_HAS_HYBRID_MP4[key] = False
    flags = "+frag_keyframe+delay_moov+default_base_moof"
    if _FFMPEG_HAS_HYBRID_MP4[key]:
        flags += "+hybrid_fragmented"
    return ["-bsf:a", "aac_adtstoasc", "-movflags", flags]


def _probe_media_duration(path):
    """Return media duration in seconds via ffprobe, or 0.0 when unreadable."""
    if not path or not os.path.isfile(path) or os.path.getsize(path) <= 0:
        return 0.0
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 0.0
    try:
        out = subprocess.check_output(
            [
                ffprobe, "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
        val = float(out)
        return val if val > 0 else 0.0
    except Exception:
        return 0.0


def _sum_m3u8_duration(playlist_text):
    """Sum ``#EXTINF:`` durations in a media playlist string."""
    total = 0.0
    for line in (playlist_text or "").splitlines():
        s = line.strip()
        if s.startswith("#EXTINF:"):
            try:
                total += float(s[8:].split(",", 1)[0].strip())
            except (ValueError, IndexError):
                pass
    return total


def _probe_hls_duration(session, req_headers):
    """Total VOD duration in seconds from an ``HlsSession``, or 0.0."""
    if session is None:
        return 0.0
    dur = float(getattr(session, "total_duration", 0.0) or 0.0)
    if dur > 0:
        return dur
    if getattr(session, "is_master_proxy", False) and getattr(session, "master_sanitized_text", ""):
        lines = session.master_sanitized_text.splitlines()
        variant_url = None
        for idx, line in enumerate(lines):
            if line.strip().startswith("#EXT-X-STREAM-INF:") and idx + 1 < len(lines):
                cand = lines[idx + 1].strip()
                if cand and not cand.startswith("#"):
                    variant_url = cand
                    break
        if variant_url and api._is_remote_http_url(variant_url):
            try:
                ssl_ctx = getattr(api, "_SSL_CONTEXT", None)
                req = urllib.request.Request(variant_url, headers=dict(req_headers or {}))
                with urllib.request.urlopen(req, timeout=5.0, context=ssl_ctx) as resp:
                    text = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
                return _sum_m3u8_duration(text)
            except Exception:
                pass
    return 0.0


def _segment_start(session, position):
    """Where the segment to go on with starts. From a little before: the times
    of a playlist are not exact. What is there twice then is taken out
    (_joined_at)."""
    return session.actual_offset_for(max(0.0, position - RESUME_BEFORE))


class _MergeRetryError(RuntimeError):
    """Raised when a resumed HLS continuation could not be merged cleanly."""


def _is_transient_download_error(exc):
    """True for network/FFmpeg errors worth retrying automatically."""
    if isinstance(exc, _MergeRetryError):
        return True
    if isinstance(exc, download_checks.NotAVideo):
        return False
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (408, 429, 500, 502, 503, 504)
    if isinstance(exc, (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError)):
        return True
    if isinstance(exc, RuntimeError) and "requires ffmpeg" not in str(exc):
        return True
    return False


def _joined_at(part_path, extra_path):
    """See where_to_join(): what was not finished is there in both files."""
    try:
        with open(extra_path + ".at", encoding="utf-8") as f:
            return download_checks.where_to_join(part_path, extra_path, float(f.read()))
    except (OSError, ValueError):
        return None


def _concat_media_files(part_path, extra_path, out_fmt, timeout=300):
    """Append ``extra_path`` onto ``part_path`` with FFmpeg concat demuxer,
    falling back to MPEG-TS remuxing if container metadata differs."""
    if not os.path.isfile(extra_path) or os.path.getsize(extra_path) <= 0:
        try:
            if os.path.exists(extra_path):
                os.remove(extra_path)
        except OSError:
            pass
        return True
    if not os.path.isfile(part_path) or os.path.getsize(part_path) <= 0:
        os.replace(extra_path, part_path)
        return True

    part_dur = _probe_media_duration(part_path)
    extra_dur = _probe_media_duration(extra_path)
    if extra_dur <= 0.05 and part_dur > 0.05:
        try:
            os.remove(extra_path)
        except OSError:
            pass
        return True
    if part_dur <= 0.05 and extra_dur > 0.05:
        os.replace(extra_path, part_path)
        return True

    list_path = part_path + ".concat.txt"
    merged_path = part_path + ".merged"
    ts1_path = part_path + ".ts1"
    ts2_path = part_path + ".ts2"
    cut, begin = _joined_at(part_path, extra_path) or (None, None)
    if cut is not None and cut + download_checks.complete_until(extra_path) - begin <= part_dur:
        for old in (extra_path, extra_path + ".at"):  # stopped before it had anything new
            if os.path.exists(old):
                os.remove(old)
        return True
    try:
        def _esc(p):
            return p.replace("'", "'\\''")
        with open(list_path, "w", encoding="utf-8") as lf:
            lf.write(f"file '{_esc(part_path)}'\n" + (f"outpoint {cut - 0.001:.3f}\n" if cut else "")
                     + f"file '{_esc(extra_path)}'\n" + (f"inpoint {begin:.3f}\n" if cut else ""))
        res = subprocess.run(
            [
                "ffmpeg", "-y",
                "-f", "concat", "-safe", "0",
                "-i", list_path,
                "-c", "copy",
                "-f", out_fmt,
                merged_path,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )
        if res.returncode == 0 and os.path.isfile(merged_path) and os.path.getsize(merged_path) > 0:
            os.replace(merged_path, part_path)
            try:
                os.remove(extra_path)
            except OSError:
                pass
            return True

        # Fallback for MP4/MOV: remux both halves through MPEG-TS so differing
        # container timebases or parameter sets concatenate cleanly.
        if out_fmt in ("mp4", "mov", "mpegts"):
            r1 = subprocess.run(
                ["ffmpeg", "-y", "-i", part_path, *(["-t", f"{cut:.3f}"] if cut else []),
                 "-c", "copy", "-f", "mpegts", ts1_path],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=timeout,
            )
            r2 = subprocess.run(
                ["ffmpeg", "-y", *(["-ss", f"{begin:.3f}"] if cut else []), "-i", extra_path,
                 "-c", "copy", "-f", "mpegts", ts2_path],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=timeout,
            )
            if r1.returncode == 0 and r2.returncode == 0:
                r3 = subprocess.run(
                    ["ffmpeg", "-y", "-i", f"concat:{ts1_path}|{ts2_path}", "-c", "copy", "-f", out_fmt, merged_path],
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=timeout,
                )
                if r3.returncode == 0 and os.path.isfile(merged_path) and os.path.getsize(merged_path) > 0:
                    os.replace(merged_path, part_path)
                    try:
                        os.remove(extra_path)
                    except OSError:
                        pass
                    return True
                logger.warning(f"HLS TS concat fallback failed: {(r3.stderr or '')[-300:].strip()}")
            else:
                logger.warning(f"HLS concat failed: {(res.stderr or '')[-300:].strip()}")
        else:
            logger.warning(f"HLS concat failed: {(res.stderr or '')[-300:].strip()}")
    except Exception as e:
        logger.warning(f"Could not concat HLS resume segment: {e}")
    finally:
        done = [] if os.path.exists(extra_path) else [extra_path + ".at"]
        for tmp in (list_path, merged_path, ts1_path, ts2_path, *done):
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
    return False


def _parse_ffmpeg_progress(proc_stdout, on_out_time_us):
    """Read FFmpeg ``-progress pipe:1`` key/value lines and report ``out_time_us``."""
    if proc_stdout is None:
        return
    try:
        while True:
            line = proc_stdout.readline()
            if not line or not isinstance(line, (bytes, str)):
                break
            text = line.decode("utf-8", errors="ignore") if isinstance(line, bytes) else line
            text = text.strip()
            if text.startswith("out_time_us="):
                val = text.split("=", 1)[1].strip()
                if val.isdigit():
                    on_out_time_us(int(val))
    except Exception:
        pass


def _finalize_http_download(info_hash, task, part_path, target_dest_path, disp_name, window):
    """Move ``part_path`` to ``target_dest_path`` and record finished status."""
    if os.path.exists(part_path):
        if os.path.exists(target_dest_path):
            os.remove(target_dest_path)
        os.rename(part_path, target_dest_path)

    final_size = os.path.getsize(target_dest_path) if os.path.exists(target_dest_path) else 0
    if task and _is_current_task(info_hash, task):
        task["status"] = "finished"
        task["downloaded"] = final_size
        task["total_length"] = final_size
        task["progress"] = 1.0
        task["speed"] = 0.0

    database.update_http_download_status(
        info_hash,
        status="finished",
        file_path=target_dest_path,
        downloaded_bytes=final_size,
        total_bytes=final_size,
    )

    logger.info(f"HTTP download completed: {target_dest_path}")
    if window and hasattr(window, "_show_toast"):
        GLib.idle_add(lambda: window._show_toast(_("Download complete: {name}").format(name=disp_name), timeout=6))


def _start_worker_thread(info_hash, url, dest_path, headers=None, torrent=None, clean_title=None, window=None, known_total=0, record_seconds=None):
    all_headers = {}
    if headers:
        all_headers.update(headers)
    elif isinstance(torrent, dict):
        all_headers.update(api.extract_stream_headers(torrent, url=url))

    if isinstance(url, str):
        try:
            parsed = urllib.parse.urlparse(url)
            params = urllib.parse.parse_qs(parsed.query)
            for k_target in ["User-Agent", "Referer", "Origin", "Cookie"]:
                for p_key, p_val in params.items():
                    if p_key.lower() == k_target.lower() and p_val:
                        all_headers[k_target] = p_val[0]
        except Exception:
            pass

    if not any(k.lower() == "user-agent" for k in all_headers):
        all_headers["User-Agent"] = api.DEFAULT_BROWSER_USER_AGENT

    _final, existing_part = find_existing(dest_path)
    initial_part_bytes = 0
    if existing_part and os.path.exists(existing_part):
        initial_part_bytes = os.path.getsize(existing_part)
        if os.path.isfile(existing_part + ".resume"):
            initial_part_bytes += os.path.getsize(existing_part + ".resume")
    known_total = _lookup_total_bytes(info_hash, torrent=torrent, known_total=known_total)

    abort_event = threading.Event()
    task = {
        "abort_event": abort_event,
        "url": url,
        "file_path": existing_part[:-5] if existing_part else dest_path,
        "downloaded": initial_part_bytes,
        "total_length": known_total,
        "progress": None,
        "speed": 0.0,
        "status": "downloading",
        "error": None,
        "name": clean_title or os.path.basename(dest_path),
        "record_seconds": record_seconds or 0,
        "recorded_seconds": 0.0,
    }
    with _downloads_lock:
        prev_task = _active_downloads.get(info_hash)
        if prev_task and prev_task.get("abort_event"):
            prev_task["abort_event"].set()
        _active_downloads[info_hash] = task

    def _save_subtitles(video, extracted=(), headers=None):
        """Once for each start of the download."""
        if task.get("subtitles_asked"):
            return
        task["subtitles_asked"] = True
        listed = torrent.get("subtitles") if isinstance(torrent, dict) else None
        subtitle_sidecars.save_in_background(
            info_hash, video, [*(extracted or ()), *(listed if isinstance(listed, list) else ())], headers)

    def _run_attempt():
        # Resume from whichever partial file exists (.mp4/.mkv twin).
        _final, existing_part = find_existing(dest_path)
        part_path = existing_part or dest_path + ".part"
        target_dest_path = part_path[:-5]
        disp_name = os.path.basename(target_dest_path)
        clean_url, variant_pin = hls_proxy.split_variant_pin(url)

        ssl_ctx = getattr(api, "_SSL_CONTEXT", None)
        req_headers = dict(all_headers)

        disk_part_bytes = os.path.getsize(part_path) if os.path.exists(part_path) else 0
        # Never send a large byte Range when fetching an .m3u8 playlist:
        # the playlist text itself is only a few KB, so the server would
        # answer 416 and wipe initial_bytes.
        is_hls_url = hls_proxy.is_hls_stream(clean_url)
        initial_bytes = 0 if is_hls_url else disk_part_bytes
        if initial_bytes > 0:
            req_headers["Range"] = f"bytes={initial_bytes}-"

        req = urllib.request.Request(clean_url, headers=req_headers)
        try:
            resp = urllib.request.urlopen(req, timeout=30, context=ssl_ctx)
        except urllib.error.HTTPError as he:
            if he.code == 416 and initial_bytes > 0:
                cr = (he.headers.get("Content-Range") or "") if he.headers else ""
                m_416 = re.search(r'/(\d+)', cr)
                total_416 = int(m_416.group(1)) if m_416 else known_total
                if total_416 > 0 and initial_bytes == total_416:
                    _finalize_http_download(info_hash, task, part_path, target_dest_path, disp_name, window)
                    return
                # Range not satisfiable; reset and retry full download
                req_headers.pop("Range", None)
                initial_bytes = 0
                req = urllib.request.Request(clean_url, headers=req_headers)
                resp = urllib.request.urlopen(req, timeout=30, context=ssl_ctx)
            elif he.code == 428 and any(k.lower() == 'user-agent' for k in req_headers):
                req_headers = {k: v for k, v in req_headers.items() if k.lower() != 'user-agent'}
                req = urllib.request.Request(clean_url, headers=req_headers)
                resp = urllib.request.urlopen(req, timeout=30, context=ssl_ctx)
            elif he.code in (401, 403):
                req_headers = {k: v for k, v in req_headers.items() if k.lower() != 'user-agent'}
                req_headers['User-Agent'] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                req = urllib.request.Request(clean_url, headers=req_headers)
                resp = urllib.request.urlopen(req, timeout=30, context=ssl_ctx)
            else:
                raise

        content_type = (resp.headers.get("Content-Type") or "").lower()
        final_url, _pin = hls_proxy.split_variant_pin(resp.geturl() or clean_url)

        # Align extension with server Content-Type if necessary
        old_part_path = part_path
        if ("matroska" in content_type or "mkv" in content_type) and target_dest_path.endswith(".mp4"):
            target_dest_path = target_dest_path[:-4] + ".mkv"
            part_path = target_dest_path + ".part"
            disp_name = os.path.basename(target_dest_path)
        elif ("mp4" in content_type) and target_dest_path.endswith(".mkv"):
            target_dest_path = target_dest_path[:-4] + ".mp4"
            part_path = target_dest_path + ".part"
            disp_name = os.path.basename(target_dest_path)

        if task:
            task["file_path"] = target_dest_path
        if part_path != old_part_path and os.path.exists(old_part_path):
            # Keep what is already downloaded under the new name.
            os.replace(old_part_path, part_path)
            if os.path.isfile(old_part_path + ".resume"):
                os.replace(old_part_path + ".resume", part_path + ".resume")
                if os.path.isfile(old_part_path + ".resume.at"):
                    os.replace(old_part_path + ".resume.at", part_path + ".resume.at")
        # Record the real path now: after a crash or app exit the
        # Downloads list must still find the partial file.
        database.update_http_download_status(info_hash, file_path=target_dest_path)

        is_playlist = ".m3u8" in clean_url.lower() or ".m3u8" in final_url.lower() or "mpegurl" in content_type
        head, disguised, dash = b"", False, None
        if not is_playlist and resp.status != 206:
            # Some hosts give a playlist neither the name nor the type of one
            # ("text/plain"): saved as it is, it passed for the whole film.
            head = resp.read(download_checks.HEAD_BYTES) or b""
            is_playlist = disguised = head.startswith((b"#EXTM3U", _PLAYLIST_START))
            if b"<mpd" in head.lower():
                dash = (head + (resp.read(8 * 1024 * 1024) or b"")).decode("utf-8", "replace")
            elif not is_playlist and (reason := download_checks.not_a_video(head)):
                resp.close()
                raise download_checks.NotAVideo(reason)

        if is_playlist or dash:
            resp.close()
            dash_length = download_checks.dash_length(dash) if dash else 0.0
            ffmpeg_bin = shutil.which("ffmpeg")
            if ffmpeg_bin:
                out_fmt = _ffmpeg_output_format(target_dest_path)
                resume_temp = part_path + ".resume"
                if os.path.isfile(resume_temp):
                    if not _concat_media_files(part_path, resume_temp, out_fmt, timeout=300):
                        try:
                            os.remove(resume_temp)
                        except OSError:
                            pass

                upstream_headers = {k: v for k, v in req_headers.items() if k.lower() != "range"}
                headers_arg = "".join(f"{k}: {v}\r\n" for k, v in upstream_headers.items())
                ffmpeg_input = final_url
                hls_session_id = None
                session = None
                if dash and (one := download_checks.dash_of_one_quality(dash, final_url)) != dash:
                    sid = hls_proxy.new_session_id()
                    session = hls_proxy.HlsSession(sid, final_url, headers=upstream_headers)
                    session.is_master_proxy, session.master_sanitized_text = True, one
                elif isinstance(resp, http.client.HTTPResponse) and not dash:
                    try:
                        sid = hls_proxy.new_session_id()
                        reading = hls_proxy.HlsSession(
                            sid,
                            final_url,
                            headers=upstream_headers,
                            variant_pin=variant_pin,
                            audio_languages=[*media_languages._parse_preferred_audio_languages(), "en"],
                        )
                        reading.for_download = True
                        session = reading.fetch_and_parse(timeout=10.0)
                    except Exception as hls_err:
                        logger.debug(f"HLS proxy prep fallback to direct URL: {hls_err}")
                        session = None

                _save_subtitles(target_dest_path, getattr(session, "extracted_subtitles", None), upstream_headers)
                total_duration = dash_length or _probe_hls_duration(session, upstream_headers)
                if not total_duration and session is not None and session.routed_media:
                    try:
                        hls_proxy._sessions[sid] = session
                        total_duration = session.media_child(session.video_media or 0).total_duration
                    except Exception as e:
                        logger.debug(f"Length of the video not known: {e}")
                if total_duration > 0:
                    database.update_http_download_status(info_hash, total_seconds=total_duration)
                part_duration = download_checks.complete_until(part_path)
                if total_duration > 0 and part_duration >= total_duration - 1.5 and part_duration > 1.0:
                    if session is not None:
                        hls_proxy.close_session(sid)
                    _finalize_http_download(info_hash, task, part_path, target_dest_path, disp_name, window)
                    return

                if dash and part_duration > 0:
                    # It cannot be entered at an exact time: from the beginning.
                    os.remove(part_path)
                    part_duration = 0.0
                resuming_hls = part_duration > 1.0
                joined_at = None
                write_path = resume_temp if resuming_hls else part_path
                base_bytes = os.path.getsize(part_path) if resuming_hls and os.path.exists(part_path) else 0
                base_secs = part_duration if resuming_hls else 0.0
                ss_before_input = None

                if session is not None:
                    if session.is_master_proxy:
                        hls_proxy._sessions[sid] = session
                        hls_session_id = sid
                        ffmpeg_input = hls_proxy.get_master_proxy_url(sid)
                        if resuming_hls:
                            ss_before_input = part_duration
                            pictures = session.media_child(session.video_media) if session.routed_media else None
                            if pictures is not None and pictures.is_plain:
                                joined_at = _segment_start(pictures, part_duration)
                                # Told to seek, FFmpeg at times reads only the
                                # sound from then on, and writes nothing.
                                session.media_offset, ss_before_input = joined_at + 0.001, None
                    elif (session.is_plain or session.is_fmp4 or session.is_segment_proxy or resuming_hls) and session.segments:
                        if session.is_plain:
                            session.read_ahead()
                        hls_proxy._sessions[sid] = session
                        hls_session_id = sid
                        joined_at = _segment_start(session, part_duration) if resuming_hls else None
                        ffmpeg_input = hls_proxy.get_sliced_url(sid, offset=(joined_at or 0.0) + 0.001)
                    elif session.url:
                        ffmpeg_input = session.url
                        if resuming_hls:
                            ss_before_input = part_duration
                elif resuming_hls:
                    ss_before_input = part_duration

                if joined_at is not None:
                    with open(write_path + ".at", "w", encoding="utf-8") as f:
                        f.write(f"{joined_at:.3f}")
                    base_secs = joined_at
                growing_args = [] if task.get("plain_mp4") else _growing_mp4_args(ffmpeg_bin, out_fmt)
                input_args = [
                    "-allowed_extensions", "ALL",
                    *([] if dash else [*_ffmpeg_hls_demuxer_flags(ffmpeg_bin), *_ffmpeg_segment_retries(ffmpeg_bin)]),
                    "-protocol_whitelist", "http,https,httpproxy,tcp,tls,crypto",
                ]
                if headers_arg:
                    input_args += ["-headers", headers_arg]
                if dash:
                    input_args += ["-f", "dash"]
                cmd = ["ffmpeg", "-y", "-loglevel", "warning", *input_args]
                if ss_before_input is not None:
                    cmd += ["-ss", f"{ss_before_input:.3f}"]
                if disguised:
                    cmd += ["-f", "hls"]  # FFmpeg goes by the name and type too
                cmd += [
                    "-i", ffmpeg_input,
                    "-c", "copy",
                    "-progress", "pipe:1",
                    "-nostats",
                    *growing_args,
                    "-f", out_fmt,
                    write_path,
                ]
                # Keep stderr out of an unread pipe: once the pipe fills,
                # FFmpeg blocks while the worker waits for it to exit.
                out_time_us = [0]
                proc = None
                lost = hole = False
                log = tempfile.TemporaryFile()
                try:
                    task["by_ffmpeg"] = True
                    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log)
                    reader = threading.Thread(
                        target=_parse_ffmpeg_progress,
                        args=(proc.stdout, lambda us: out_time_us.__setitem__(0, us)),
                        daemon=True,
                    )
                    reader.start()

                    last_sample_t = time.monotonic()
                    last_sample_bytes = base_bytes
                    if total_duration > 0 and base_secs > 0:
                        init_prog = max(0.0, min(0.999, base_secs / total_duration))
                        task["progress"] = init_prog
                        if base_bytes > 0 and init_prog >= 0.01:
                            task["total_length"] = int(base_bytes / init_prog)
                    task["downloaded"] = base_bytes

                    while proc.poll() is None:
                        lost = session is not None and session.lost()
                        hole = download_checks.lost_a_piece(log)
                        if abort_event.is_set() or lost or hole:
                            proc.terminate()
                            try:
                                proc.wait(timeout=1.5)
                            except Exception:
                                try:
                                    proc.kill()
                                except Exception:
                                    pass
                                try:
                                    proc.wait(timeout=1.5)
                                except Exception:
                                    pass
                            break
                        cur_bytes = os.path.getsize(write_path) if os.path.exists(write_path) else 0
                        total_dl = base_bytes + cur_bytes
                        now = time.monotonic()
                        dt = now - last_sample_t
                        if dt >= 0.5:
                            task["speed"] = max(0.0, (total_dl - last_sample_bytes) / dt)
                            last_sample_t = now
                            last_sample_bytes = total_dl
                        task["downloaded"] = total_dl
                        if total_duration > 0:
                            cur_secs = base_secs + (out_time_us[0] / 1_000_000.0)
                            prog = max(0.0, min(0.999, cur_secs / total_duration))
                            task["progress"] = prog
                            if prog >= 0.01 and total_dl > 0:
                                task["total_length"] = int(total_dl / prog)
                        abort_event.wait(0.5)
                    reader.join(timeout=1.0)
                    hole = hole or download_checks.lost_a_piece(log)
                finally:
                    log.close()
                    try:
                        if proc and getattr(proc, "stdout", None):
                            proc.stdout.close()
                    except Exception:
                        pass
                    if hls_session_id:
                        hls_proxy.close_session(hls_session_id)

                if abort_event.is_set():
                    if resuming_hls and os.path.isfile(write_path) and os.path.getsize(write_path) > 0:
                        _concat_media_files(
                            part_path, write_path, out_fmt,
                            timeout=2.0 if task.get("exiting") else 60,
                        )
                    dl_size = os.path.getsize(part_path) if os.path.exists(part_path) else 0
                    if resuming_hls and os.path.isfile(write_path):
                        dl_size += os.path.getsize(write_path)
                    est_total = task.get("total_length") or 0
                    if _is_current_task(info_hash, task):
                        task["downloaded"] = dl_size
                        if task.get("exiting"):
                            database.update_http_download_status(
                                info_hash,
                                file_path=target_dest_path,
                                downloaded_bytes=dl_size,
                                total_bytes=est_total or None,
                            )
                        else:
                            task["status"] = "paused"
                            database.update_http_download_status(
                                info_hash,
                                status="paused",
                                file_path=target_dest_path,
                                downloaded_bytes=dl_size,
                                total_bytes=est_total or None,
                            )
                    return

                if hole:
                    # Where it is cannot be told: once more from the beginning.
                    for p_tmp in {write_path, part_path}:
                        if os.path.exists(p_tmp):
                            os.remove(p_tmp)
                    raise IOError(_("parts of the video could not be downloaded"))
                if lost:
                    raise IOError(_("the site stopped sending the video"))
                if proc.returncode != 0 and growing_args and out_time_us[0] <= 0:
                    # Nothing written: this stream may not fit the options
                    # that keep the file playable. Once more without them.
                    logger.info(f"FFmpeg wrote nothing (status {proc.returncode}); writing a plain MP4")
                    task["plain_mp4"] = True
                    return _run_attempt()
                if proc.returncode != 0:
                    raise RuntimeError(f"FFmpeg exited with status {proc.returncode}")
                if resuming_hls and os.path.isfile(write_path):
                    if not _concat_media_files(part_path, write_path, out_fmt, timeout=300):
                        for p_tmp in (write_path, part_path):
                            try:
                                if os.path.exists(p_tmp):
                                    os.remove(p_tmp)
                            except OSError:
                                pass
                        raise _MergeRetryError("Failed to merge resumed HLS segment")
                if total_duration > 0 and not (session is not None and session.is_plain):
                    # Of a list read here every segment has been given to ffmpeg.
                    written = download_checks.complete_until(part_path)
                    # The lengths in a HLS playlist are often rounded up.
                    enough = total_duration - 30 if dash else total_duration * 0.95 - 10
                    if 0 < written < enough:
                        raise IOError(_("the site stopped sending the video"))
            else:
                raise RuntimeError("HLS (.m3u8) stream requires ffmpeg to download")
        else:
            # Direct HTTP stream
            _save_subtitles(target_dest_path, headers={k: v for k, v in req_headers.items() if k.lower() != "range"})
            content_range = resp.headers.get("Content-Range")
            content_length = resp.headers.get("Content-Length")
            total_length = 0
            if content_range:
                # bytes start-end/total
                m = re.search(r'/(\d+)', content_range)
                if m:
                    total_length = int(m.group(1))
            if not total_length and content_length:
                try:
                    cl = int(content_length)
                except (TypeError, ValueError):
                    cl = 0
                if cl > 0:
                    # A 200 (Range ignored) sends the whole file from byte 0.
                    resumed = initial_bytes if resp.status == 206 else 0
                    total_length = resumed + cl
            if not total_length and known_total > 0:
                total_length = known_total

            task["total_length"] = total_length
            task["progress"] = None
            if total_length:
                database.update_http_download_status(info_hash, total_bytes=total_length)

            mode = "ab" if (initial_bytes > 0 and resp.status == 206) else "wb"
            downloaded = initial_bytes if mode == "ab" else 0
            task["downloaded"] = downloaded

            chunk_size = 256 * 1024
            speed_window_start = time.time()
            bytes_since_window = 0
            use_read1 = isinstance(resp, http.client.HTTPResponse) and hasattr(resp, "read1")

            def _abort_io():
                try:
                    fp = getattr(resp, "fp", None)
                    raw = getattr(fp, "raw", None)
                    sock = getattr(raw, "_sock", None)
                    if sock is not None:
                        sock.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass

            task["abort_io"] = _abort_io
            try:
                with resp, open(part_path, mode) as out_f:
                    out_f.write(head)
                    downloaded += len(head)
                    while not abort_event.is_set():
                        limit = download_hold.share()  # a stream plays
                        size = min(chunk_size, 16 * 1024) if limit else chunk_size
                        try:
                            chunk = resp.read1(size) if use_read1 else resp.read(size)
                        except OSError:
                            if abort_event.is_set():
                                break
                            raise
                        if not chunk:
                            break
                        out_f.write(chunk)
                        downloaded += len(chunk)
                        bytes_since_window += len(chunk)
                        task["downloaded"] = downloaded
                        now = time.time()
                        elapsed = now - speed_window_start
                        if elapsed >= 0.5:
                            out_f.flush()
                            task["speed"] = bytes_since_window / elapsed
                            bytes_since_window = 0
                            speed_window_start = now
                        if limit:
                            abort_event.wait(len(chunk) / limit)
                    out_f.flush()
            finally:
                task["abort_io"] = None

            if abort_event.is_set():
                if _is_current_task(info_hash, task):
                    task["downloaded"] = downloaded
                    if task.get("exiting"):
                        database.update_http_download_status(
                            info_hash,
                            file_path=target_dest_path,
                            downloaded_bytes=downloaded,
                            total_bytes=total_length,
                        )
                    else:
                        task["status"] = "paused"
                        database.update_http_download_status(
                            info_hash,
                            status="paused",
                            file_path=target_dest_path,
                            downloaded_bytes=downloaded,
                            total_bytes=total_length,
                        )
                return
            if total_length and downloaded < total_length:
                # HTTPResponse.read(n) returns b"" when the server closes
                # early instead of raising: keep the .part for a resume
                # rather than passing a truncated file off as complete.
                raise IOError(f"connection closed after {downloaded} of {total_length} bytes")

        _finalize_http_download(info_hash, task, part_path, target_dest_path, disp_name, window)

    def _record():
        """Record a live stream. False: it has an end, download it instead."""
        nonlocal dest_path
        part_path = dest_path + ".part"
        try:
            outcome = live_recorder.record(
                task, hls_proxy.split_variant_pin(url)[0], dict(all_headers), part_path, _probe_media_duration,
                hls_flags=_ffmpeg_hls_demuxer_flags(shutil.which("ffmpeg")),
                ssl_ctx=getattr(api, "_SSL_CONTEXT", None),
            )
            if outcome == "file":
                task["record_seconds"] = 0
                database.set_record_seconds(info_hash, None)
                dest_path = os.path.join(os.path.dirname(dest_path),
                                         generate_clean_filename(torrent or {}, os.path.basename(dest_path)[:-4], url))
                return False
            if outcome == "stopped":
                if _is_current_task(info_hash, task):
                    task["status"] = "paused"
                    # Not taken up at the next start: another programme is on.
                    database.update_http_download_status(
                        info_hash, status="paused", downloaded_bytes=task["downloaded"])
            else:
                _finalize_http_download(info_hash, task, part_path, dest_path, os.path.basename(dest_path), window)
        except Exception as e:
            logger.error(f"Recording failed: {e}")
            if _is_current_task(info_hash, task):
                task["status"] = "failed"
                task["error"] = str(e)
                task["speed"] = 0.0
                database.update_http_download_status(info_hash, status="failed")
        return True

    def _worker():
        if prev_task:
            prev_thread = prev_task.get("thread")
            if prev_thread and prev_thread.is_alive() and prev_thread is not threading.current_thread():
                prev_thread.join(timeout=3.0)

        if record_seconds and _record():
            return

        transient_failures = 0
        merge_retries = 0
        total_attempts = 0
        _f0, part0 = find_existing(dest_path)
        last_disk_bytes = os.path.getsize(part0) if part0 and os.path.exists(part0) else 0

        while not abort_event.is_set():
            total_attempts += 1
            try:
                _run_attempt()
                return
            except Exception as e:
                if abort_event.is_set():
                    if not _is_current_task(info_hash, task) or task.get("exiting"):
                        return
                    task["status"] = "paused"
                    task["speed"] = 0.0
                    database.update_http_download_status(info_hash, status="paused")
                    return

                _f, cur_part = find_existing(dest_path)
                cur_bytes = os.path.getsize(cur_part) if cur_part and os.path.exists(cur_part) else 0
                made_progress = cur_bytes > last_disk_bytes
                last_disk_bytes = cur_bytes

                if isinstance(e, _MergeRetryError):
                    merge_retries += 1
                    if merge_retries <= 1 and total_attempts < 6:
                        logger.warning(f"HLS merge failed; retrying fresh download: {e}")
                        task["speed"] = 0.0
                        task["downloaded"] = 0
                        task["progress"] = None
                        if abort_event.wait(0.5):
                            continue
                        continue
                elif _is_transient_download_error(e) and total_attempts < 6:
                    if made_progress:
                        transient_failures = 0
                    else:
                        transient_failures += 1
                    max_no_progress = 1 if (isinstance(e, IOError) and cur_bytes > 0) else 2
                    if transient_failures <= max_no_progress:
                        backoff = min(3.0, 0.5 * (2 ** max(0, transient_failures - 1)))
                        logger.warning(f"HTTP download interrupted ({e}); retrying in {backoff:.1f}s")
                        task["speed"] = 0.0
                        if abort_event.wait(backoff):
                            continue
                        continue

                logger.error(f"HTTP download failed: {e}")
                if _is_current_task(info_hash, task):
                    task["status"] = "failed"
                    task["error"] = str(e)
                    task["speed"] = 0.0
                    database.update_http_download_status(info_hash, status="failed")
                if window and hasattr(window, "_show_toast"):
                    err_msg = str(e)
                    GLib.idle_add(lambda: window._show_toast(_("Download failed: {error}").format(error=err_msg), timeout=6))
                return

    t = threading.Thread(target=_worker, name=f"HttpDownload-{info_hash}", daemon=True)
    with _downloads_lock:
        if _active_downloads.get(info_hash) is task:
            task["thread"] = t
    t.start()


def stop_http_download(info_hash):
    """Signal an active HTTP download to pause."""
    abort_io = None
    stopped = False
    with _downloads_lock:
        task = _active_downloads.get(info_hash)
        if task and task.get("abort_event"):
            task["abort_event"].set()
            task["status"] = "paused"
            task["speed"] = 0.0
            abort_io = task.get("abort_io")
            stopped = True
    if callable(abort_io):
        abort_io()
    return stopped


def _running(by_ffmpeg):
    # A clip has no "record_seconds", a recording more than 0.
    with _downloads_lock:
        return [h for h, t in _active_downloads.items()
                if t.get("status") == "downloading" and t.get("abort_event") and t.get("record_seconds") == 0
                and bool(t.get("by_ffmpeg")) is by_ffmpeg]


def holdable_downloads():
    """Running downloads that cannot be slowed down, but stop and go on later."""
    return _running(True)


def direct_downloads():
    """How many downloads run that follow download_hold.share()."""
    return len(_running(False))


def active_recording(url):
    """The recording running for this stream link: its key, or None."""
    url = sanitize_stream_url(url)
    with _downloads_lock:
        for key, task in _active_downloads.items():
            if (url and task.get("url") == url and task.get("record_seconds")
                    and task.get("status") == "downloading" and not task.get("finish")):
                return key
    return None


def playable_url(info_hash, file_path):
    """What to play for a download: the file, or while it is still being
    written a link that waits for the rest at its end. None without a file."""
    final, part = find_existing(file_path)
    if final or not part:
        return final
    with _downloads_lock:
        task = _active_downloads.get(info_hash)
    if not task or task.get("status") != "downloading":
        return part

    def still_growing():
        # After an interruption the rest goes to another file until the end.
        return (task.get("status") == "downloading" and os.path.exists(part)
                and not os.path.exists(part + ".resume") and len(live_recorder.pieces(part)) < 2)

    return growing_file.url_for(part, still_growing)


def set_record_seconds(info_hash, seconds):
    """Record a live stream for longer or shorter, also while it runs. A time
    already reached ends the recording and keeps it."""
    with _downloads_lock:
        task = _active_downloads.get(info_hash)
        if task and task.get("record_seconds"):
            task["record_seconds"] = int(seconds)
    database.set_record_seconds(info_hash, seconds)


def finish_recording(info_hash):
    """End a recording now and keep it as a finished file."""
    with _downloads_lock:
        task = _active_downloads.get(info_hash)
        if task and task.get("record_seconds") and task.get("status") == "downloading":
            task["finish"] = True
            return True
    return False


def stop_all_http_downloads_on_exit(timeout=2.5):
    """Stop active HTTP/HTTPS downloads cleanly on exit so partial data is
    flushed and interrupted downloads remain marked 'downloading' to resume at
    next startup."""
    threads = []
    abort_ios = []
    with _downloads_lock:
        for task in _active_downloads.values():
            t = task.get("thread")
            ev = task.get("abort_event")
            if task.get("status") == "downloading" or (t and t.is_alive()):
                task["exiting"] = True
                task["speed"] = 0.0
                if ev:
                    ev.set()
                cb = task.get("abort_io")
                if callable(cb):
                    abort_ios.append(cb)
                if t and t.is_alive():
                    threads.append(t)

    for cb in abort_ios:
        cb()

    deadline = time.monotonic() + max(0.0, timeout)
    for t in threads:
        remaining = max(0.0, deadline - time.monotonic())
        t.join(timeout=remaining)


def resume_http_download(download_dict, window=None):
    """Resume a paused or failed HTTP download."""
    if download_dict.get("clip"):
        from . import clips
        return clips.cut_again(download_dict, window)
    info_hash = download_dict.get("info_hash")
    url = download_dict.get("url")
    dest_path = download_dict.get("file_path")
    if not info_hash or not url or not dest_path:
        return False
    if not api._is_remote_http_url(url):
        return False

    with _downloads_lock:
        existing = _active_downloads.get(info_hash)
        if existing and existing.get("status") == "downloading":
            return True

    title = download_dict.get("name") or os.path.basename(dest_path)
    headers = download_dict.get("headers") if isinstance(download_dict.get("headers"), dict) else None
    known_total = int(download_dict.get("total_bytes") or 0)
    _start_worker_thread(
        info_hash, url, dest_path,
        headers=headers, clean_title=title, window=window, known_total=known_total,
        record_seconds=download_dict.get("record_seconds"),
    )
    return True


def delete_http_download(info_hash, file_path=None):
    """Stop download worker if active, remove files, and remove from database."""
    stop_http_download(info_hash)
    with _downloads_lock:
        _active_downloads.pop(info_hash, None)

    if not file_path:
        for d in database.get_downloads():
            if d.get("info_hash") == info_hash:
                file_path = d.get("file_path")
                break

    if file_path:
        try:
            for variant in path_variants(file_path):
                if not str(info_hash).startswith("clip_"):
                    subtitle_sidecars.remove_for(variant)
                for candidate in (
                    variant,
                    variant + ".part",
                    variant + ".part.resume",
                    variant + ".part.resume.at",
                    variant + ".part.merged",
                    variant + ".part.concat.txt",
                    *live_recorder.pieces(variant + ".part"),
                ):
                    if os.path.exists(candidate):
                        os.remove(candidate)
        except Exception as e:
            logger.warning(f"Error removing HTTP download files for {info_hash}: {e}")

    if str(info_hash).startswith("clip_"):
        from . import clips
        clips.forget_thumbnail(info_hash)
    database.remove_download(info_hash)
