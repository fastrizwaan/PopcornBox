# db_stream_history.py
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

"""Per-title stream history and the working-stream list: identities, recording, forgetting and pruning played streams."""

import time
import copy


# Remembered streams ("working_stream_<id>_<season>_<episode>") are written for
# every played episode under each of its ids and were never removed: after two
# weeks they were 85% of the settings and data.json kept growing, making every
# database write slower. Keep the most recently saved ones.
_WORKING_STREAM_PREFIX = "working_stream_"


WORKING_STREAM_LIMIT = 300


def _prune_working_streams(settings, keep=(), limit=None):
    """Drop the oldest remembered streams beyond the limit; returns how many."""
    limit = _db.WORKING_STREAM_LIMIT if limit is None else limit
    keys = [k for k in settings if isinstance(k, str) and k.startswith(_WORKING_STREAM_PREFIX)]
    excess = len(keys) - limit
    if excess <= 0:
        return 0
    keep = set(keep)

    def saved_at(key):
        value = settings.get(key)
        try:
            return float(value.get("saved_at") or 0.0) if isinstance(value, dict) else 0.0
        except (TypeError, ValueError):
            return 0.0

    # The keys just written keep the stream's original saved_at (it drives
    # URL expiry checks), so they are exempt rather than ranked by it.
    candidates = sorted((k for k in keys if k not in keep), key=saved_at)
    for key in candidates[:excess]:
        settings.pop(key, None)
    return min(excess, len(candidates))


# Streams that played for a title ("stream_history_<id>_<season>_<episode>",
# newest first), so one that played days ago (another language, say) can be
# played again from Continue's dropdown.
_STREAM_HISTORY_PREFIX = "stream_history_"


STREAM_HISTORY_PER_ITEM = 8


STREAM_HISTORY_LIMIT = 300


def _stream_history_identity(stream):
    """What makes two saved streams the same file: a torrent's hash and file,
    else the URL without its query (signed links change it every time); a
    proxied link ("...?url=<file>") is the file it wraps."""
    if not isinstance(stream, dict):
        return None
    h = str(stream.get("hash") or stream.get("infoHash") or "").lower()
    if h:
        idx = stream.get("file_index") if stream.get("file_index") is not None else stream.get("fileIdx")
        return ("hash", h, idx)
    url = str(stream.get("url") or stream.get("magnet") or "").strip()
    if not url:
        return None
    import urllib.parse
    parsed = urllib.parse.urlsplit(url)
    inner = urllib.parse.parse_qs(parsed.query).get("url")
    if inner and inner[0].startswith(("http://", "https://")):
        parsed = urllib.parse.urlsplit(inner[0])
    return ("url", f"{parsed.netloc.lower()}{parsed.path.rstrip('/')}")


def _record_stream_history(settings, item_id, s_key, e_key, norm):
    """Put a stream that is playing first in its title's history."""
    ident = _stream_history_identity(norm)
    if not item_id or not ident:
        return
    key = f"{_STREAM_HISTORY_PREFIX}{item_id}_{s_key}_{e_key}"
    now = time.time()
    old = settings.get(key)
    old = [e for e in old if isinstance(e, dict)] if isinstance(old, list) else []
    same = next((e for e in old if _stream_history_identity(e) == ident), None)
    # first_played_at: when the file first played (a fresh link keeps it).
    first = same.get("first_played_at", same.get("played_at", now)) if same else now
    entry = dict(norm, played_at=now, first_played_at=first)
    old = [e for e in old if e is not same]
    settings[key] = [entry] + old[:STREAM_HISTORY_PER_ITEM - 1]
    keys = [k for k in settings if isinstance(k, str) and k.startswith(_STREAM_HISTORY_PREFIX)]
    excess = len(keys) - STREAM_HISTORY_LIMIT
    if excess > 0:
        def newest(k):
            v = settings.get(k)
            try:
                return float(v[0].get("played_at") or 0.0) if isinstance(v, list) and v and isinstance(v[0], dict) else 0.0
            except (TypeError, ValueError):
                return 0.0
        for k in sorted((k for k in keys if k != key), key=newest)[:excess]:
            settings.pop(k, None)


# A stream that fails within this long of first playing never worked: it
# leaves the history. One that played before stays (an expired link or a
# slow night is no reason to forget it).
STREAM_HISTORY_PROVEN_SECONDS = 600


def _forget_stream_history(settings, item_ids, s_key, e_key, stream):
    """Drop a stream that failed as soon as it was first tried from the
    title's history."""
    ident = _stream_history_identity(stream)
    if not ident:
        return False
    now = time.time()

    def unproven(e):
        try:
            return now - float(e.get("first_played_at", e.get("played_at")) or 0.0) < STREAM_HISTORY_PROVEN_SECONDS
        except (TypeError, ValueError):
            return False

    changed = False
    for mid in item_ids:
        key = f"{_STREAM_HISTORY_PREFIX}{mid}_{s_key}_{e_key}"
        old = settings.get(key)
        if not isinstance(old, list):
            continue
        kept = [e for e in old if isinstance(e, dict)
                and not (_stream_history_identity(e) == ident and unproven(e))]
        if len(kept) != len(old):
            changed = True
            if kept:
                settings[key] = kept
            else:
                del settings[key]
    return changed


def get_stream_history(item_ids, season=None, episode=None):
    """Streams that played for a title (an episode), newest first, one per
    file: the history saved under each of its ids, merged."""
    ids = [str(x) for x in (item_ids if isinstance(item_ids, (list, tuple, set)) else [item_ids]) if x]
    s_key = f"{season}" if season is not None else ""
    e_key = f"{episode}" if episode is not None else ""
    settings = _db._read_db().get("settings", {})
    entries = []
    for mid in ids:
        value = settings.get(f"{_STREAM_HISTORY_PREFIX}{mid}_{s_key}_{e_key}")
        if isinstance(value, list):
            entries.extend(e for e in value if isinstance(e, dict))

    def played_at(e):
        try:
            return float(e.get("played_at") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    out, seen = [], set()
    for e in sorted(entries, key=played_at, reverse=True):
        ident = _stream_history_identity(e)
        if ident and ident not in seen:
            seen.add(ident)
            out.append(copy.deepcopy(e))
    return out[:STREAM_HISTORY_PER_ITEM]


def _extract_all_item_ids(item_or_id):
    """Extract all potential string identifiers (id, imdb_id, item_id, tmdb_id, aliases, base IDs)."""
    ids = set()
    if isinstance(item_or_id, dict):
        for k in ("id", "imdb_id", "item_id", "tmdb_id"):
            val = item_or_id.get(k)
            if val is not None and str(val).strip():
                ids.add(str(val).strip())
        aliases = item_or_id.get("alias_ids")
        if isinstance(aliases, (list, tuple, set)):
            ids.update(str(x).strip() for x in aliases if x is not None and str(x).strip())
    elif item_or_id is not None:
        s_val = str(item_or_id).strip()
        if s_val:
            ids.add(s_val)

    # Strip prefixes / episode parts (e.g. 'tt12345:1:2' -> 'tt12345',
    # 'cinemeta:tt12345' -> 'tt12345', 'tmdb:123' -> '123'). Never add a bare
    # prefix ('tmdb', 'https', 'kitsu') or a lone season/episode number: those
    # are shared by unrelated titles, so every TMDB title matched every other
    # one (history kept a single TMDB title, favourites/seen bled across).
    base_ids = set()
    for i in list(ids):
        if ":" in i:
            parts = i.split(":")
            for part in parts:
                if part.startswith("tt") and part[2:].isdigit():
                    base_ids.add(part)
            if parts[0].lower() == "tmdb" and len(parts) > 1 and parts[1].isdigit():
                base_ids.add(parts[1])
    ids.update(base_ids)
    return ids


def _compact_stream_queue(item):
    """Keep the current and next stream of a stored item's failover queue
    (normalized for storage); returns True when the item changed."""
    q = item.get("stream_queue")
    if not isinstance(q, (list, tuple)) or len(q) <= 2:
        return False
    q = list(q)
    try:
        idx = int(item.get("stream_queue_index") or 0)
    except (TypeError, ValueError):
        idx = 0
    idx = max(0, min(idx, len(q) - 1))
    item["stream_queue"] = [_db._normalize_stream_for_storage(s) or s for s in q[idx:idx + 2]]
    item["stream_queue_index"] = 0
    return True


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
