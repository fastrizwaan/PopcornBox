# catalog_lanes.py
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

"""Worker threads for Home/Discover rows, separate per kind of provider, so slow CloudStream sites or plugins never hold up Stremio addons or TMDb."""

import concurrent.futures
import threading
import time

LANE_TMDB = "tmdb"
LANE_STREMIO = "stremio"
LANE_CLOUDSTREAM = "cloudstream"
LANE_PLUGIN = "plugin"

# Rows loading at once in each lane. Requests per host are limited separately (api_requests).
LANE_WORKERS = {
    LANE_TMDB: 3,
    LANE_STREMIO: 3,
    LANE_CLOUDSTREAM: 4,
    LANE_PLUGIN: 2,
}

# Live sites and scrapers: they may take up to 45 s, so nothing waits for them.
SLOW_LANES = frozenset((LANE_CLOUDSTREAM, LANE_PLUGIN))

# How long a batch still waits once only slow-lane rows are left.
SLOW_LANE_GRACE = 1.0

# Slow-lane rows left loading before the next batch waits for some to land.
MAX_LATE_SLOW_ROWS = 8


def lane_of(row) -> str:
    """The lane a catalog row loads in."""
    url = str(row.get("manifest_url") or "")
    source = str(row.get("_source") or "")
    if url.startswith("custom://catalog/cloudstream."):
        return LANE_CLOUDSTREAM
    if source in ("custom_plugin", "nuvio_plugin") or url.startswith(("custom://", "nuvio://")):
        return LANE_PLUGIN
    if source.startswith("tmdb_") or source == "genre_cache":
        return LANE_TMDB
    return LANE_STREMIO


class LanePools:
    """One thread pool per lane, shared by every batch of one feed request."""

    def __init__(self, req_id):
        self.req_id = req_id
        self.closed = False
        self._pools = {}
        self._lock = threading.Lock()

    def submit(self, lane, fn, *args):
        with self._lock:
            if self.closed:
                raise RuntimeError("cannot schedule new rows after shutdown")
            pool = self._pools.get(lane)
            if pool is None:
                pool = self._pools[lane] = concurrent.futures.ThreadPoolExecutor(
                    max_workers=LANE_WORKERS[lane], thread_name_prefix=f"catalog-{lane}")
            return pool.submit(fn, *args)

    def shutdown(self, wait=False, cancel_futures=False):
        with self._lock:
            self.closed = True
            pools = list(self._pools.values())
        for pool in pools:
            pool.shutdown(wait=wait, cancel_futures=cancel_futures)


def iter_batch(lane_by_future, timeout):
    """Yield a batch's futures as they finish. Returns at ``timeout`` seconds,
    or SLOW_LANE_GRACE after only slow-lane rows are left."""
    pending = set(lane_by_future)
    deadline = time.monotonic() + timeout
    grace_started = False
    while pending:
        if not grace_started and all(lane_by_future[f] in SLOW_LANES for f in pending):
            grace_started = True
            deadline = min(deadline, time.monotonic() + SLOW_LANE_GRACE)
        done, pending = concurrent.futures.wait(
            pending, timeout=max(0.0, deadline - time.monotonic()),
            return_when=concurrent.futures.FIRST_COMPLETED)
        if not done:
            return
        yield from done


def late_rows_hold_next_batch(slots) -> bool:
    """Whether rows still loading keep the next batch back: TMDb and addon rows
    do (it would compete for the same hosts), slow-lane rows only when many wait."""
    slow = 0
    for slot in slots:
        if not getattr(slot, "_awaiting_late_row", False):
            continue
        if getattr(slot, "_lane", None) not in SLOW_LANES:
            return True
        slow += 1
    return slow >= MAX_LATE_SLOW_ROWS
