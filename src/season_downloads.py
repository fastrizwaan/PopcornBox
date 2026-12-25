# season_downloads.py
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Season downloads: a saved queue that finds a stream for each episode and
downloads a few at a time.

The downloads themselves are ordinary ones (http_downloader, player) and show
on the Downloads page; this module only decides what to start next. One worker
thread runs while there is work."""

import copy
import logging
import os
import shutil
import threading
import time
import uuid

from . import api, app_prefs, database, download_hold, http_downloader, player
from .stream_types import is_player_page_url

logger = logging.getLogger(__name__)

WAITING, DOWNLOADING, DONE, FAILED = "waiting", "downloading", "done", "failed"

TICK_SECONDS = 3.0
MAX_CANDIDATES = 5           # streams tried per episode before giving up
STALL_SECONDS = 15 * 60      # no new bytes for this long: try another stream
LINK_MIN_LIFE = 60           # seconds a link must stay valid to be started

_lock = threading.RLock()
_wake = threading.Event()
_stop = threading.Event()
_thread = None
_notify = None               # callable(text): a toast, set by the window
_searching = None            # (batch id, episode) being looked up
_low_disk = False
_candidates = {}             # (batch id, episode) -> streams still to try
_search_aborts = {}          # batch id -> Event of its running search
_last_stream = {}            # batch id -> stream last started, for the same release
_progress = {}               # info hash -> (bytes, when they last changed)


# --- What to download ---------------------------------------------------------

def _num(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def is_aired(episode, today=None):
    """False only for an episode with a release date in the future."""
    released = str(episode.get("released") or episode.get("air_date") or episode.get("firstAired") or "")[:10]
    if len(released) != 10:
        return True
    return released <= (today or time.strftime("%Y-%m-%d", time.gmtime()))


def has_download(downloads, item_ids, season, episode):
    """Whether the Downloads list already has this episode: finished, or on
    its way. Torrents merely kept after watching, half loaded, do not count."""
    ids = {str(i) for i in item_ids if i}
    for d in downloads:
        if str(d.get("item_id") or "") not in ids:
            continue
        if [season, episode] in (d.get("episodes_done") or []):
            return True
        if _num(d.get("season")) != season or _num(d.get("episode")) != episode:
            continue
        if d.get("is_http"):
            status = d.get("status")
            if status in ("downloading", "paused"):
                return True
            if status == "finished" and http_downloader.find_existing(d.get("file_path"))[0]:
                return True
        elif d.get("finished") or d.get("is_download_only"):
            return True
    return False


def plan_season(episodes, season, item_ids, downloads=None, queued=None, today=None):
    """Split a season into ``{"wanted", "have", "unaired"}`` lists of episodes."""
    downloads = database.get_downloads() if downloads is None else downloads
    queued = queued_episodes(item_ids, season) if queued is None else queued
    plan = {"wanted": [], "have": [], "unaired": []}
    for ep in episodes or []:
        number = _num(ep.get("episode"))
        if number is None:
            continue
        if number in queued or has_download(downloads, item_ids, season, number):
            plan["have"].append(ep)
        elif not is_aired(ep, today):
            plan["unaired"].append(ep)
        else:
            plan["wanted"].append(ep)
    return plan


# --- The saved queue ------------------------------------------------------------

def snapshot():
    """A copy of the queue: the list of seasons, each with its episodes."""
    with _lock:
        return copy.deepcopy(database.get_season_queue())


def _edit(batch_id, change):
    """Apply ``change(batch)`` to a queued season and save; False when it was
    removed meanwhile."""
    with _lock:
        queue = copy.deepcopy(database.get_season_queue())
        batch = next((b for b in queue if b.get("id") == batch_id), None)
        if batch is None:
            return False
        change(batch)
        database.save_season_queue(queue)
        return True


def _set_episode(batch_id, number, **fields):
    def change(batch):
        for ep in batch["episodes"]:
            if ep["episode"] == number:
                ep.update(fields)
    return _edit(batch_id, change)


def queued_episodes(item_ids, season):
    ids = {str(i) for i in item_ids if i}
    return {
        ep["episode"] for b in snapshot()
        if b.get("season") == season and ids & set(b.get("item_ids") or [])
        for ep in b["episodes"] if ep["state"] in (WAITING, DOWNLOADING)
    }


def protected_hashes():
    """Downloads of seasons still in the queue: the storage limit must not
    delete the first episodes while the last ones are downloading."""
    return {ep["info_hash"] for b in database.get_season_queue()
            for ep in b.get("episodes", []) if ep.get("info_hash")}


def summary(batch):
    counts = {WAITING: 0, DOWNLOADING: 0, DONE: 0, FAILED: 0}
    for ep in batch.get("episodes", []):
        counts[ep.get("state")] = counts.get(ep.get("state"), 0) + 1
    counts["total"] = len(batch.get("episodes", []))
    return counts


def status():
    """What the worker is doing now, for the Downloads page."""
    return {"searching": _searching, "low_disk": _low_disk}


def add_season(title, item_ids, media_type, season, episodes, *, details=None, title_lang="",
               catalog_plugin_id=None, custom_plugin_route_id=None):
    """Queue ``episodes`` (the page's episode dicts) and start working."""
    details = details or {}
    ids = list(dict.fromkeys(str(i) for i in item_ids if i))
    if not ids or not episodes:
        return None
    batch = {
        "id": uuid.uuid4().hex[:12],
        "title": title,
        "item_ids": ids,
        "media_type": media_type,
        "season": season,
        "tmdb_id": details.get("tmdb_id"),
        "year": details.get("year"),
        "title_lang": title_lang or "",
        "catalog_plugin_id": catalog_plugin_id,
        "custom_plugin_route_id": custom_plugin_route_id,
        "episodes": [{
            "episode": int(ep["episode"]),
            "id": ep.get("id") or ids[0],
            "title": ep.get("title") or ep.get("name") or "",
            "state": WAITING,
        } for ep in episodes],
    }
    with _lock:
        database.save_season_queue(copy.deepcopy(database.get_season_queue()) + [batch])
    start()
    return batch["id"]


def remove_season(batch_id):
    """Drop a season from the queue. Episodes already downloading carry on as
    ordinary downloads."""
    with _lock:
        database.save_season_queue(
            [b for b in copy.deepcopy(database.get_season_queue()) if b.get("id") != batch_id])
        _forget(batch_id)
    _wake.set()


def retry_season(batch_id):
    def change(batch):
        for ep in batch["episodes"]:
            if ep["state"] == FAILED:
                ep["state"] = WAITING
                ep.pop("info_hash", None)
    _edit(batch_id, change)
    start()


def _forget(batch_id):
    abort = _search_aborts.pop(batch_id, None)
    if abort:
        abort.set()
    _last_stream.pop(batch_id, None)
    for key in [k for k in _candidates if k[0] == batch_id]:
        _candidates.pop(key, None)


# --- Picking a stream -----------------------------------------------------------

def stream_link(stream, title=""):
    """The http(s) or magnet link a stream downloads from, or ""."""
    url = stream.get("url") or stream.get("magnet") or ""
    sources = stream.get("sources")
    if not url and stream.get("hash"):
        return api.build_magnet(stream["hash"], title, sources=sources)
    if str(url).startswith("magnet:") and sources:
        return api.add_trackers_to_magnet(url, sources=sources)
    return url


def is_downloadable(stream):
    if not isinstance(stream, dict) or api.is_youtube_stream(stream):
        return False
    if stream.get("is_external") or stream.get("externalUrl"):
        return False
    url = str(stream_link(stream)).lower()
    if url.startswith("magnet:"):
        return not api.torrents_disabled()
    if not url.startswith(("http://", "https://")) or url.split("?", 1)[0].endswith(".torrent"):
        return False
    if is_player_page_url(url):
        return False
    return not api.is_stream_url_expired(stream_link(stream), buffer_seconds=LINK_MIN_LIFE)


def rank_streams(streams, batch, ep, previous=None):
    """The streams to try for an episode, best first: the order Play uses
    (Preferences), with the release of the episode before winning ties."""
    from .window_common import play_rank_key
    from .libtorrent_stream import info_hash_from_magnet
    season, number, name = batch["season"], ep["episode"], ep.get("title")
    previous_hash = info_hash_from_magnet(stream_link(previous)) if previous else None
    group = ((previous or {}).get("behaviorHints") or {}).get("bingeGroup")

    def same_release(s):
        if previous_hash and info_hash_from_magnet(stream_link(s)) == previous_hash:
            return 1
        return 1 if group and api.stream_matches_binge_group(s, group) else 0

    usable = [s for s in streams or [] if is_downloadable(s)
              and api.match_stream_to_episode(s, season, number, name, batch.get("title")) != api.MATCH_MISMATCH]
    usable.sort(key=lambda s: (play_rank_key(s, 0, sel_s=season, sel_e=number, ep_t=name,
                                             title_lang=batch.get("title_lang") or "")), reverse=True)
    if not usable:
        return []
    # Same release first, but only among streams of the best one's quality
    # and audio: a season should not mix releases, nor drop in quality.
    from .window_common import stream_quality_rank, is_direct_stream
    from .media_languages import stream_language_score, preferred_audio_rank_sets
    langs = preferred_audio_rank_sets()

    def tier(s):
        return (is_direct_stream(s), stream_quality_rank(s), stream_language_score(s, langs))

    best = tier(usable[0])
    usable.sort(key=lambda s: 0 if same_release(s) and tier(s) == best else 1)
    return usable[:MAX_CANDIDATES]


def _search(batch, ep):
    """Ask the providers for one episode; None when the search was cancelled."""
    global _searching
    abort = threading.Event()
    with _lock:
        _search_aborts[batch["id"]] = abort
        _searching = (batch["id"], ep["episode"])
    try:
        streams = api.get_torrents_streamed(
            ep.get("id"), batch["media_type"], season=batch["season"], episode=ep["episode"],
            abort_event=abort, title=batch.get("title"), ep_title=ep.get("title"),
            known_tmdb_id=batch.get("tmdb_id"), expected_year=batch.get("year"),
            catalog_plugin_id=batch.get("catalog_plugin_id"),
            custom_plugin_route_id=batch.get("custom_plugin_route_id"),
        )
    except Exception as e:
        logger.warning("Season download: search failed for %s E%s: %s", batch.get("title"), ep["episode"], e)
        streams = []
    finally:
        with _lock:
            _searching = None
            if _search_aborts.get(batch["id"]) is abort:
                _search_aborts.pop(batch["id"])
    if abort.is_set() or _stop.is_set():
        return None
    return rank_streams(streams, batch, ep, _last_stream.get(batch["id"]))


# --- Starting and following downloads ---------------------------------------------

def _enough_disk(stream):
    """False when the drive would fall below Preferences' free-space floor."""
    floor = max(1, int(app_prefs.get("torrent_keep_free_gb"))) * 1024 ** 3
    folder = http_downloader.get_downloads_dir()
    if not str(stream_link(stream)).startswith("http"):
        folder = player.DOWNLOAD_BASE
    while folder and not os.path.isdir(folder):
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        return True
    return free - api._declared_stream_bytes(stream) >= floor


def _online():
    """Offline, every search would come back empty and fail the whole season."""
    try:
        from gi.repository import Gio
        return Gio.NetworkMonitor.get_default().get_network_available()
    except Exception:
        return True


def _start_stream(batch, ep, stream):
    """Start one stream. Returns its info hash, "busy" when its torrent is
    playing or on another episode of this queue, or None when unusable."""
    season, number = batch["season"], ep["episode"]
    name = f"{batch['title']} S{season:02d}E{number:02d}"
    link = stream_link(stream, name)
    item_id, media_type = batch["item_ids"][0], batch["media_type"]
    if link.startswith(("http://", "https://")):
        return http_downloader.start_http_download(
            link, torrent=stream, headers=api.extract_stream_headers(stream, url=link),
            clean_title=name, item_id=item_id, media_type=media_type, season=season, episode=number)

    from .libtorrent_stream import info_hash_from_magnet
    info_hash = info_hash_from_magnet(link)
    if not info_hash:
        return None
    # A season pack is one torrent that follows one file at a time.
    for other in snapshot():
        for e in other["episodes"]:
            if e["state"] == DOWNLOADING and e.get("info_hash") == info_hash:
                return "busy"
    if player.get_active_info_hash() == info_hash:
        return "busy"
    index = _num(stream.get("file_index"))
    database.add_download(info_hash, name, link, index, item_id, media_type, season, number,
                          is_download_only=True)
    database.set_download_finished(info_hash, False)
    database.set_download_paused(info_hash, False)
    if player.torrent_episode_state(info_hash, index, season, number)["state"] == "stopped":
        player.download_magnet_background(link, index, item_id, media_type, season, number)
    return info_hash


def _start_episode(batch, ep):
    """Find and start a stream. False when this season must wait for now."""
    global _low_disk
    key = (batch["id"], ep["episode"])
    if key not in _candidates:
        found = _search(batch, ep)
        if found is None:
            return False
        _candidates[key] = found
        if not found:
            _candidates.pop(key)
            _set_episode(*key, state=FAILED, error="no_streams")
            return True
    while _candidates.get(key):
        stream = _candidates[key][0]
        if not is_downloadable(stream):   # its link expired while it waited
            _candidates[key].pop(0)
            if not _candidates[key]:
                _candidates.pop(key)      # all of them: look again next round
                return True
            continue
        _low_disk = not _enough_disk(stream)
        if _low_disk:
            return False
        with _lock:
            if not any(b["id"] == batch["id"] for b in database.get_season_queue()):
                return False              # removed while searching
            info_hash = _start_stream(batch, ep, stream)
            if info_hash == "busy":
                return False
            _candidates[key].pop(0)
            if info_hash:
                _last_stream[batch["id"]] = stream
                _progress.pop(info_hash, None)
                _set_episode(*key, state=DOWNLOADING, info_hash=info_hash,
                             file_index=_num(stream.get("file_index")))
                return True
    _candidates.pop(key, None)
    _set_episode(*key, state=FAILED, error="all_failed")
    return True


def _moving(info_hash, done):
    """False once a download has not gained a byte for STALL_SECONDS."""
    now = time.monotonic()
    last = _progress.get(info_hash)
    if last is None or done != last[0]:
        _progress[info_hash] = (done, now)
        return True
    return now - last[1] < STALL_SECONDS


def _check_http(record):
    info_hash = record["info_hash"]
    stats = http_downloader.get_http_download_stats(info_hash) or {}
    state = stats.get("status")
    if state == "finished":
        return DONE
    if state == "failed":
        return FAILED
    if state == "downloading":
        return DOWNLOADING if _moving(info_hash, stats.get("downloaded", 0)) else FAILED
    if record.get("status") == "failed":
        return FAILED
    if record.get("status") == "downloading":
        http_downloader.resume_http_download(record)   # the app closed on it
        return DOWNLOADING
    return "paused"


def _check_torrent(record, batch, ep):
    info_hash, season, number = record["info_hash"], batch["season"], ep["episode"]
    now = player.torrent_episode_state(info_hash, ep.get("file_index"), season, number)
    state = now["state"]
    ours = _num(record.get("season")) == season and _num(record.get("episode")) == number
    if state == "stopped":
        if [season, number] in (record.get("episodes_done") or []) or (record.get("finished") and ours):
            return DONE
        if record.get("paused"):
            return "paused"
        player.download_magnet_background(record.get("magnet"), ep.get("file_index"), record.get("item_id"),
                                          batch["media_type"], season, number)
        return DOWNLOADING
    if state == "missing":
        return FAILED
    if state == "starting":
        return DOWNLOADING if _moving(info_hash, -1) else FAILED
    if now["size"] > 0 and now["done"] >= now["size"]:
        return DONE
    if now["streaming"]:
        _progress.pop(info_hash, None)     # watching it: no hurry
        return DOWNLOADING
    if not now["on_target"]:
        player.point_torrent_at_episode(info_hash, now["index"], batch["item_ids"][0],
                                        batch["media_type"], season, number)
    return DOWNLOADING if _moving(info_hash, now["done"]) else FAILED


def _discard(record, batch, ep):
    """Drop a stream that did not work, before trying the next one."""
    info_hash = record["info_hash"]
    _progress.pop(info_hash, None)
    if record.get("is_http"):
        http_downloader.delete_http_download(info_hash, record.get("file_path"))
        return
    if player.get_active_info_hash() == info_hash:
        return
    # Its folder may hold other episodes, so only the download stops.
    player.stop_engine_explicit(info_hash)
    if not record.get("episodes_done") and not record.get("finished"):
        database.remove_download(info_hash)


def _follow(batch, ep):
    """Look after a started episode; True while it takes up a download slot."""
    key = (batch["id"], ep["episode"])
    record = next((d for d in database.get_downloads() if d.get("info_hash") == ep.get("info_hash")), None)
    if record is None:
        # Deleted from the Downloads page: the user does not want it.
        def drop(b):
            b["episodes"] = [e for e in b["episodes"] if e["episode"] != ep["episode"]]
        _edit(batch["id"], drop)
        _candidates.pop(key, None)
        return False
    record = dict(record)
    state = _check_http(record) if record.get("is_http") else _check_torrent(record, batch, ep)
    if state == DONE:
        database.mark_download_episode_done(record["info_hash"], batch["season"], ep["episode"])
        _progress.pop(record["info_hash"], None)
        _candidates.pop(key, None)
        _set_episode(*key, state=DONE)
        return False
    if state == FAILED:
        _discard(record, batch, ep)
        if key in _candidates and not _candidates[key]:
            _candidates.pop(key)
            _set_episode(*key, state=FAILED, error="all_failed", info_hash=None)
        elif key in _candidates:
            _set_episode(*key, state=WAITING, info_hash=None)
        else:
            # Started before a restart; its other streams are not known now.
            _set_episode(*key, state=FAILED, error="all_failed", info_hash=None)
        return False
    return state == DOWNLOADING


def _finish_batches():
    """Seasons with nothing left to do leave the queue; ones with episodes
    that could not be found stay, so they can be tried again."""
    from gettext import gettext as _
    for batch in snapshot():
        left = summary(batch)
        if left[WAITING] or left[DOWNLOADING] or left[FAILED]:
            continue
        remove_season(batch["id"])
        if left[DONE] and _notify:
            _notify(_("{title}: season {n} downloaded").format(title=batch["title"], n=batch["season"]))


def tick():
    """One round: follow what runs, start what fits. True while work is left."""
    global _low_disk
    if download_hold.active():
        # A stream plays: nothing starts, and what is slow has not stalled.
        _progress.clear()
        return True
    active = 0
    for batch in snapshot():
        for ep in batch["episodes"]:
            if ep["state"] == DOWNLOADING and _follow(batch, ep):
                active += 1
    _finish_batches()
    limit = max(1, int(app_prefs.get("season_parallel_downloads")))
    _low_disk = False
    for batch in snapshot() if _online() else []:
        for ep in batch["episodes"]:
            if ep["state"] != WAITING:
                continue
            if active >= limit or _stop.is_set():
                break
            if not _start_episode(batch, ep):
                break
            active = sum(summary(b)[DOWNLOADING] for b in snapshot())
    return any(summary(b)[WAITING] or summary(b)[DOWNLOADING] for b in snapshot())


def _run():
    global _thread
    while not _stop.is_set():
        _wake.clear()
        try:
            more = tick()
        except Exception:
            logger.exception("Season download queue")
            more = True
        with _lock:
            if not more and not _wake.is_set():
                _thread = None
                return
        _wake.wait(TICK_SECONDS)


def start():
    """Run the queue if it has work (also after a restart of the app)."""
    global _thread
    with _lock:
        _wake.set()
        if _thread is not None or _stop.is_set():
            return
        if not any(summary(b)[WAITING] or summary(b)[DOWNLOADING] for b in snapshot()):
            return
        _thread = threading.Thread(target=_run, name="SeasonDownloads", daemon=True)
        _thread.start()


def resume_at_startup():
    """Take up the saved queue. Torrents deleted on exit (Preferences > On
    Exit) are looked up again rather than taken for deleted by the user."""
    known = {d.get("info_hash") for d in database.get_downloads()}
    for batch in snapshot():
        for ep in batch["episodes"]:
            if ep["state"] == DOWNLOADING and ep.get("info_hash") not in known:
                _set_episode(batch["id"], ep["episode"], state=WAITING, info_hash=None)
    start()


def shut_down():
    """App exit: stop before the downloads do, so none is restarted."""
    _stop.set()
    with _lock:
        for abort in _search_aborts.values():
            abort.set()
    _wake.set()


def set_notifier(callback):
    global _notify
    _notify = callback
