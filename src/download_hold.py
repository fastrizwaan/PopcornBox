# download_hold.py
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

"""Torrents and downloads are slow while a stream plays (Preferences > Downloads).

Together they get streaming_download_limit_kbps: enough to keep their peers
and connections. FFmpeg cannot be slowed, so a download it does (a playlist)
stops and goes on by itself, also when the app was closed meanwhile.
Recordings of live streams, clips and the torrent being watched are left alone."""

import logging
import threading

from . import app_prefs, database

logger = logging.getLogger("PopcornBox.DownloadHold")

PREF = "streaming_download_limit_kbps"
LEAST = 5 * 1024  # bytes per second for each, however many there are
SAVED = "held_downloads"  # stream downloads stopped here, to be resumed

_lock = threading.Lock()       # the fields below
_sync_lock = threading.Lock()  # one round at a time
_wanted = False
_busy = False
_stop = False  # also stop what cannot be slowed down
_share = 0  # bytes per second for each torrent and download now; 0 = no limit


def enabled():
    return int(app_prefs.get(PREF) or 0) > 0


def share():
    return _share


def active():
    return _wanted


def set_active(on, stop=True):
    """Slow everything down, or let it go on. Cheap: called every other second,
    so what starts meanwhile is slow too; the work is done on a thread.
    ``stop``: also stop what cannot be slowed; not for a search, which is short."""
    global _wanted, _busy, _stop
    with _lock:
        if not on and not _wanted:
            return
        _wanted, _stop = bool(on), bool(stop)
        if _busy:
            return
        _busy = True
    threading.Thread(target=_work, name="HoldDownloads", daemon=True).start()


def _work():
    global _busy
    while True:
        on = _wanted
        try:
            _sync(on)
        except Exception:
            logger.exception("Holding downloads")
        with _lock:
            if on == _wanted:
                _busy = False
                return


def _sync(on):
    global _share
    from . import http_downloader, player
    with _sync_lock:
        moving = player.moving_torrents() + http_downloader.direct_downloads() if on else 0
        _share = max(LEAST, int(app_prefs.get(PREF) or 0) * 1024 // max(1, moving)) if on else 0
        player.slow_torrents(_share)
        saved = [h for h in database.get_setting(SAVED, []) or [] if h]
        if on and _stop:
            running = [h for h in http_downloader.holdable_downloads() if h not in saved]
            if running:
                # Saved first: closing the app now must not leave them stopped.
                database.set_setting(SAVED, saved + running)
            for info_hash in http_downloader.holdable_downloads():
                http_downloader.stop_http_download(info_hash)
        elif saved and not on:
            records = {d.get("info_hash"): d for d in database.get_downloads()}
            for info_hash in saved:
                record = records.get(info_hash)  # None: deleted meanwhile
                if record and record.get("status") in ("paused", "downloading"):
                    http_downloader.resume_http_download(record)
            database.set_setting(SAVED, [])


def is_held(info_hash):
    """Whether this download waits for the stream to end."""
    return _wanted and info_hash in (database.get_setting(SAVED, []) or [])


def restore_after_restart():
    """Downloads the app was closed on while they waited count as running
    again, so startup resumes them."""
    saved = database.get_setting(SAVED, []) or []
    if not saved:
        return
    paused = {d.get("info_hash") for d in database.get_downloads() if d.get("status") == "paused"}
    for info_hash in saved:
        if info_hash in paused:
            database.update_http_download_status(info_hash, status="downloading")
    database.set_setting(SAVED, [])
