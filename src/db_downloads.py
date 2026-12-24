# db_downloads.py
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

"""Downloads: the download list, HTTP download status, pause/finish and batches."""

import time


def get_downloads():
    return _db._read_db().get("downloads", [])


def add_download(info_hash, name, magnet=None, file_index=None, item_id=None, media_type=None, season=None, episode=None, is_http=False, url=None, file_path=None, status=None, total_bytes=None, downloaded_bytes=None, headers=None, is_download_only=None, record_seconds=None, clip=None):
    with _db._db_lock:
        db = _db._read_db()
        downloads = db.setdefault("downloads", [])
        
        for d in downloads:
            if d.get("info_hash") == info_hash:
                if file_index is not None:
                    d["file_index"] = file_index
                if name and name != "Fetching metadata...":
                    d["name"] = name
                if item_id is not None:
                    d["item_id"] = item_id
                if media_type is not None:
                    d["media_type"] = media_type
                if season is not None:
                    d["season"] = season
                if episode is not None:
                    d["episode"] = episode
                if is_http is not None:
                    d["is_http"] = bool(is_http)
                if url is not None:
                    d["url"] = url
                if file_path is not None:
                    d["file_path"] = file_path
                if status is not None:
                    d["status"] = status
                if total_bytes is not None:
                    d["total_bytes"] = total_bytes
                if downloaded_bytes is not None:
                    d["downloaded_bytes"] = downloaded_bytes
                if isinstance(headers, dict) and headers:
                    d["headers"] = dict(headers)
                if is_download_only is not None:
                    d["is_download_only"] = bool(is_download_only)
                if record_seconds is not None:
                    d["record_seconds"] = int(record_seconds)
                
                # Move the updated download to the top of the list
                downloads.remove(d)
                downloads.insert(0, d)
                
                _db._write_db(db)
                return

        entry = {
            "info_hash": info_hash,
            "name": name,
            "magnet": magnet or "",
            "paused": False,
            "file_index": file_index,
            "item_id": item_id,
            "media_type": media_type,
            "season": season,
            "episode": episode,
            "is_http": bool(is_http),
            "url": url or "",
            "file_path": file_path or "",
            "status": status or ("downloading" if is_http else None),
            "total_bytes": total_bytes or 0,
            "downloaded_bytes": downloaded_bytes or 0,
            # When it was added: kept torrents expire by age (player.py).
            "added_at": time.time(),
        }
        if isinstance(headers, dict) and headers:
            entry["headers"] = dict(headers)
        if is_download_only is not None:
            entry["is_download_only"] = bool(is_download_only)
        if record_seconds is not None:
            entry["record_seconds"] = int(record_seconds)
        if clip is not None:
            entry["clip"] = dict(clip)
        downloads.insert(0, entry)
        _db._write_db(db)


def set_record_seconds(info_hash, seconds):
    """How long to record a live stream; None: it is an ordinary download."""
    with _db._db_lock:
        db = _db._read_db()
        for d in db.get("downloads", []):
            if d.get("info_hash") == info_hash:
                if seconds is None:
                    d.pop("record_seconds", None)
                else:
                    d["record_seconds"] = int(seconds)
                _db._write_db(db)
                return


def update_http_download_status(info_hash, status=None, file_path=None, downloaded_bytes=None, total_bytes=None,
                                total_seconds=None):
    with _db._db_lock:
        db = _db._read_db()
        for d in db.get("downloads", []):
            if d.get("info_hash") == info_hash:
                if status is not None:
                    d["status"] = status
                    if status == "finished" and not d.get("finished_at"):
                        d["finished_at"] = time.time()
                if file_path is not None:
                    d["file_path"] = file_path
                if downloaded_bytes is not None:
                    d["downloaded_bytes"] = downloaded_bytes
                if total_bytes is not None:
                    d["total_bytes"] = total_bytes
                if total_seconds is not None:
                    d["total_seconds"] = total_seconds
                _db._write_db(db)
                return


def set_download_paused(info_hash, paused):
    with _db._db_lock:
        db = _db._read_db()
        for d in db.get("downloads", []):
            if d.get("info_hash") == info_hash:
                d["paused"] = paused
        _db._write_db(db)


def set_download_finished(info_hash, finished):
    """Mark a download finished (or not). The torrent monitor calls this every
    10 s once a torrent is complete, so the database is only written when the
    flag actually changes."""
    with _db._db_lock:
        db = _db._read_db()
        changed = False
        for d in db.get("downloads", []):
            if d.get("info_hash") == info_hash:
                if d.get("finished") != finished:
                    d["finished"] = finished
                    changed = True
                if finished and not d.get("finished_at"):
                    d["finished_at"] = time.time()
                    changed = True
        if changed:
            _db._write_db(db)


def mark_download_episode_done(info_hash, season, episode):
    """Note a finished episode on its download: a season pack is one torrent
    record, which only names the episode it is on now."""
    with _db._db_lock:
        db = _db._read_db()
        for d in db.get("downloads", []):
            if d.get("info_hash") == info_hash:
                done = d.setdefault("episodes_done", [])
                if [season, episode] not in done:
                    done.append([season, episode])
                    _db._write_db(db)
                return


def get_season_queue():
    """Seasons being downloaded (season_downloads.py); do not modify in place."""
    return _db._read_db().get("season_downloads") or []


def save_season_queue(queue):
    with _db._db_lock:
        db = _db._read_db()
        db["season_downloads"] = queue
        _db._write_db(db)


# Upload/download totals only feed the seeding ratio: a running torrent
# updates them every 30 s in memory (any other save carries them to disk),
# but writes the database for them at most this often, and on exit.
DOWNLOAD_STATS_WRITE_INTERVAL = 300.0


_download_stats_unsaved = set()  # info hashes whose totals changed since the last write


def update_download_stats(info_hash, all_time_upload, all_time_download, force=False):
    """Keep cumulative upload/download bytes so the ratio survives app restarts.

    ``force`` writes now (app exit); otherwise the database is written at most
    every DOWNLOAD_STATS_WRITE_INTERVAL seconds for these totals."""
    with _db._db_lock:
        db = _db._read_db()
        for d in db.get("downloads", []):
            if d.get("info_hash") == info_hash:
                changed = False
                # Only update if the new values are strictly larger (never go backwards)
                if all_time_upload > d.get("all_time_upload", 0):
                    d["all_time_upload"] = int(all_time_upload)
                    changed = True
                if all_time_download > d.get("all_time_download", 0):
                    d["all_time_download"] = int(all_time_download)
                    changed = True
                if changed:
                    _download_stats_unsaved.add(info_hash)
                now = time.monotonic()
                if _download_stats_unsaved and (
                        force or now - _db._download_stats_written_at >= DOWNLOAD_STATS_WRITE_INTERVAL):
                    _db._download_stats_written_at = now
                    _download_stats_unsaved.clear()
                    _db._write_db(db)
                return


def remove_download(info_hash):
    with _db._db_lock:
        db = _db._read_db()
        downloads = db.get("downloads", [])
        db["downloads"] = [d for d in downloads if d.get("info_hash") != info_hash]
        _db._write_db(db)


def clear_downloads():
    with _db._db_lock:
        db = _db._read_db()
        db["downloads"] = []
        _db._write_db(db)


def retain_downloads(predicate):
    """Atomically keep only download records matching ``predicate``."""
    with _db._db_lock:
        db = _db._read_db()
        downloads = db.get("downloads", [])
        kept = [d for d in downloads if predicate(d)]
        if len(kept) != len(downloads):
            db["downloads"] = kept
            _db._write_db(db)


def add_downloads_batch(items):
    """Add multiple download records in a single database transaction."""
    if not items or not isinstance(items, (list, tuple)):
        return 0
    clean_items = []
    for it in items:
        if isinstance(it, dict) and (it.get("info_hash") or it.get("url")):
            c_it = {k: v for k, v in it.items() if not callable(v) and k != "_on_hydrated"}
            clean_items.append(c_it)
    if not clean_items:
        return 0

    added_count = 0
    with _db._db_lock:
        db = _db._read_db()
        downloads = list(db.setdefault("downloads", []))
        existing_keys = set()
        for d in downloads:
            if d.get("info_hash"):
                existing_keys.add(d["info_hash"])
            if d.get("url"):
                existing_keys.add(d["url"])

        for it in clean_items:
            key = it.get("info_hash") or it.get("url")
            if key and key not in existing_keys:
                downloads.append(it)
                existing_keys.add(key)
                added_count += 1

        if added_count > 0:
            db["downloads"] = downloads
            _db._write_db(db)
    return added_count


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
