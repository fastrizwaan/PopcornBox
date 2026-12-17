# db_progress.py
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

"""Playback progress: buffered saves and periodic flushes."""

import time


def save_progress(key, position):
    """Buffer progress in memory, flush to disk at most every 10 seconds."""
    should_flush = False
    with _db._db_lock:
        _db._progress_buffer[key] = position
        while len(_db._progress_buffer) > 1000:
            _db._progress_buffer.pop(next(iter(_db._progress_buffer)), None)
        now = time.time()
        if now - _db._progress_last_flush >= _db._PROGRESS_FLUSH_INTERVAL:
            _db._progress_last_flush = now
            should_flush = True
    if should_flush:
        flush_progress()


def flush_progress():
    """Write all buffered progress to disk immediately."""
    with _db._db_lock:
        if not _db._progress_buffer:
            return
        db = _db._read_db()
        progress = db.setdefault("progress", {})
        progress.update(_db._progress_buffer)
        if _db._write_db(db):
            _db._progress_buffer.clear()
            _db._progress_last_flush = time.time()


def get_progress(key):
    # Check in-memory buffer first (most recent), then disk
    with _db._db_lock:
        if key in _db._progress_buffer:
            return _db._progress_buffer[key]
        return _db._read_db().get("progress", {}).get(key, 0)


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
