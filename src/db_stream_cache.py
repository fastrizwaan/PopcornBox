# db_stream_cache.py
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

"""The stream cache: cached streams and gaps, partial and full saves, trailer streams and subtitles."""

import json
import time


def get_cached_streams(cache_key, max_age_hours=24, return_age=False):
    if not cache_key:
        return (None, None) if return_age else None
    with _db._stream_cache_clear_pending_lock:
        if _db._stream_cache_clear_pending:
            return (None, None) if return_age else None
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute("SELECT data, updated_at FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
            row = cursor.fetchone()
            if row and row[0]:
                updated_at = row[1]
                try:
                    age = max(0.0, time.time() - float(updated_at)) if updated_at is not None else float("inf")
                except (ValueError, TypeError):
                    age = float("inf")
                if age / 3600 < max_age_hours:
                    raw_streams = _db.json.loads(row[0])
                    if isinstance(raw_streams, list):
                        clean = []
                        has_warning = False
                        for s in raw_streams:
                            if isinstance(s, dict) and updated_at is not None:
                                s.setdefault("saved_at", updated_at)
                            s_str = str(s).lower()
                            if "ratelimit" in s_str or "muitas requisi" in s_str or "aguarde 5 minutos" in s_str or "(banned)" in s_str:
                                has_warning = True
                                continue
                            clean.append(s)
                        if has_warning:
                            if clean:
                                cursor.execute("UPDATE stream_cache SET data = ? WHERE cache_key = ?", (_db.json.dumps(clean), str(cache_key)))
                            else:
                                cursor.execute("DELETE FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
                            conn.commit()
                            res = clean if clean else None
                            return (res, age) if return_age else res
                        return (clean, age) if return_age else clean
                    return (raw_streams, age) if return_age else raw_streams
    except Exception as e:
        print(f"Error reading stream cache: {e}")
    return (None, None) if return_age else None


def save_cached_streams(cache_key, streams, updated_at=None):
    if not cache_key or streams is None:
        return
    try:
        now = time.time()
        cache_updated_at = now if updated_at is None else float(updated_at)
        for s in streams:
            if isinstance(s, dict):
                s.setdefault("saved_at", now)
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO stream_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                (str(cache_key), _db.json.dumps(streams), cache_updated_at)
            )
            conn.commit()
    except Exception as e:
        print(f"Error saving stream cache: {e}")


def _stream_gaps_key(cache_key):
    return f"{cache_key}:gaps"


def save_stream_cache_gaps(cache_key, provider_names, started_at):
    """Record which providers a stream lookup gave up on (timed out), or clear
    the record with an empty list. An older lookup that finishes late never
    replaces the record of a newer one."""
    if not cache_key:
        return
    try:
        names = sorted({str(n) for n in (provider_names or []) if n})
        started_at = float(started_at if started_at is not None else time.time())
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            key = _stream_gaps_key(cache_key)
            cursor.execute("SELECT updated_at FROM stream_cache WHERE cache_key = ?", (key,))
            row = cursor.fetchone()
            if row and float(row[0] or 0) > started_at:
                return
            cursor.execute(
                "INSERT OR REPLACE INTO stream_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                (key, _db.json.dumps(names), started_at),
            )
            conn.commit()
    except Exception as e:
        print(f"Error saving stream cache gaps: {e}")


def get_stream_cache_gaps(cache_key):
    """Providers the last saved lookup for this key gave up on ([] if none)."""
    if not cache_key:
        return []
    try:
        with _db._cache_db_lock:
            cursor = _db._get_cache_db().cursor()
            cursor.execute("SELECT data FROM stream_cache WHERE cache_key = ?", (_stream_gaps_key(cache_key),))
            row = cursor.fetchone()
        names = _db.json.loads(row[0]) if row and row[0] else []
        return [str(n) for n in names] if isinstance(names, list) else []
    except Exception as e:
        print(f"Error reading stream cache gaps: {e}")
        return []


def _is_torrent_stream(stream):
    if not isinstance(stream, dict):
        return False
    if stream.get("is_torrent") is True or stream.get("stream_type") == "torrent":
        return True
    if stream.get("infoHash") or stream.get("info_hash"):
        return True
    url = str(stream.get("url") or stream.get("stream_url") or stream.get("magnet") or "").strip()
    url_l = url.lower()
    if url_l.startswith("magnet:"):
        return True
    if url_l.split("?", 1)[0].endswith(".torrent"):
        return True
    if stream.get("is_http") is False and (int(stream.get("seeders") or 0) > 0 or int(stream.get("seeds") or 0) > 0):
        return True
    return False


def _is_direct_stream(stream):
    if not isinstance(stream, dict):
        return False
    if _is_torrent_stream(stream):
        return False
    if stream.get("is_http") is True or stream.get("stream_type") in ("direct", "hls", "dash", "live"):
        return True
    url = str(stream.get("url") or stream.get("stream_url") or "").strip().lower()
    if url.startswith(("http://", "https://")):
        return True
    return False


def save_cached_streams_partial(cache_key, source_cache_key, streams, source_scope, started_at=None, abort_event=None, preserved_streams=None):
    """Atomically replace one source category while preserving the other cached category."""
    if not cache_key or not source_cache_key or streams is None or source_scope not in ("direct", "torrent"):
        return None
    try:
        now = time.time()
        started_at = float(started_at if started_at is not None else now)
        selected = [dict(s) for s in streams if isinstance(s, dict)]
        for stream in selected:
            stream.setdefault("saved_at", now)

        def matches_scope(stream):
            if source_scope == "direct":
                return _is_direct_stream(stream)
            elif source_scope == "torrent":
                return _is_torrent_stream(stream)
            return True

        with _db._cache_db_lock:
            if abort_event and abort_event.is_set():
                return None
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute("SELECT updated_at FROM stream_cache WHERE cache_key = ?", (str(source_cache_key),))
            source_row = cursor.fetchone()
            # A later-started refresh for this category has already committed.
            # Do not let an older, slower provider response replace it.
            if source_row and float(source_row[0] or 0) > started_at:
                cursor.execute("SELECT data FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
                aggregate_row = cursor.fetchone()
                return _db.json.loads(aggregate_row[0]) if aggregate_row and aggregate_row[0] else []
            cursor.execute("SELECT data FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
            row = cursor.fetchone()
            previous = _db.json.loads(row[0]) if row and row[0] else []
            preserved = [s for s in previous if isinstance(s, dict) and not matches_scope(s)]
            # A provider-scoped cache may be new while matching cards only
            # exist in the global cache. Seed its hidden category from those
            # matching cards on the first scoped refresh.
            if not preserved and preserved_streams:
                preserved = [
                    dict(s) for s in preserved_streams
                    if isinstance(s, dict) and not matches_scope(s)
                ]
            merged = preserved + selected
            cursor.execute(
                "INSERT OR REPLACE INTO stream_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                (str(cache_key), _db.json.dumps(merged), now - 7201),
            )
            cursor.execute(
                "INSERT OR REPLACE INTO stream_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                (str(source_cache_key), _db.json.dumps(selected), started_at),
            )
            conn.commit()
        return merged
    except Exception as e:
        print(f"Error saving partial stream cache: {e}")
        return None


def save_cached_streams_full(cache_key, direct_cache_key, torrent_cache_key, streams, started_at=None, abort_event=None):
    """Atomically save a complete result without overwriting newer source refreshes."""
    if not cache_key or not direct_cache_key or not torrent_cache_key or streams is None:
        return None
    try:
        now = time.time()
        started_at = float(started_at if started_at is not None else now)
        candidates = [dict(s) for s in streams if isinstance(s, dict)]
        for stream in candidates:
            stream.setdefault("saved_at", now)

        def is_direct(stream):
            return _is_direct_stream(stream)

        def is_torrent(stream):
            return _is_torrent_stream(stream)

        with _db._cache_db_lock:
            if abort_event and abort_event.is_set():
                return None
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute("SELECT updated_at FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
            aggregate_row = cursor.fetchone()
            # A newer complete lookup has already won; an older lookup must not
            # replace its result just because slower providers finished later.
            if aggregate_row and float(aggregate_row[0] or 0) > started_at:
                cursor.execute("SELECT data FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
                data_row = cursor.fetchone()
                return _db.json.loads(data_row[0]) if data_row and data_row[0] else []

            cursor.execute("SELECT updated_at FROM stream_cache WHERE cache_key = ?", (str(direct_cache_key),))
            direct_row = cursor.fetchone()
            cursor.execute("SELECT updated_at FROM stream_cache WHERE cache_key = ?", (str(torrent_cache_key),))
            torrent_row = cursor.fetchone()
            newer_direct = bool(direct_row and float(direct_row[0] or 0) > started_at)
            newer_torrent = bool(torrent_row and float(torrent_row[0] or 0) > started_at)

            if newer_direct or newer_torrent:
                cursor.execute("SELECT data FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
                data_row = cursor.fetchone()
                previous = _db.json.loads(data_row[0]) if data_row and data_row[0] else []
                if newer_direct:
                    candidates = [s for s in candidates if not is_direct(s)] + [s for s in previous if isinstance(s, dict) and is_direct(s)]
                if newer_torrent:
                    candidates = [s for s in candidates if is_direct(s)] + [s for s in previous if isinstance(s, dict) and not is_direct(s)]

            direct_streams = [s for s in candidates if is_direct(s)]
            torrent_streams = [s for s in candidates if is_torrent(s)]
            if not newer_direct:
                cursor.execute(
                    "INSERT OR REPLACE INTO stream_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                    (str(direct_cache_key), _db.json.dumps(direct_streams), started_at),
                )
            if not newer_torrent:
                cursor.execute(
                    "INSERT OR REPLACE INTO stream_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                    (str(torrent_cache_key), _db.json.dumps(torrent_streams), started_at),
                )
            cursor.execute(
                "INSERT OR REPLACE INTO stream_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                (str(cache_key), _db.json.dumps(candidates), now),
            )
            conn.commit()
        return candidates
    except Exception as e:
        print(f"Error saving full stream cache: {e}")
        return None


def delete_cached_metadata(item_id):
    if not item_id:
        return
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM metadata_cache WHERE id = ?", (str(item_id),))
            conn.commit()
    except Exception as e:
        print(f"Error deleting cached metadata: {e}")


def delete_cached_streams(cache_key):
    if not cache_key:
        return
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
            conn.commit()
    except Exception as e:
        print(f"Error deleting cached streams: {e}")


_TRAILER_CACHE_PREFIX = "v2:"


def _googlevideo_url_expired(url):
    if "googlevideo.com" not in str(url).lower():
        return False
    try:
        import urllib.parse
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        exp = qs.get("expire", [None])[0]
        return bool(exp) and float(exp) <= time.time()
    except Exception:
        return False


def get_cached_trailer_stream(youtube_id, max_age_hours=24):
    """Returns (video_url, audio_url, user_agent) tuple or None."""
    if not youtube_id:
        return None
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute("SELECT stream_url, user_agent, updated_at FROM trailer_stream_cache WHERE youtube_id = ?", (str(youtube_id),))
            row = cursor.fetchone()
        if not row or not row[0]:
            return None
        stored, ua, updated_at = row[0], row[1] or "", row[2]
        # Entries without the version prefix are the old low-resolution
        # android muxed streams; re-resolve those.
        if not stored.startswith(_TRAILER_CACHE_PREFIX):
            return None
        data = _db.json.loads(stored[len(_TRAILER_CACHE_PREFIX):])
        video_url = data.get("video") or ""
        audio_url = data.get("audio") or None
        if not video_url or not ua:
            return None
        if _googlevideo_url_expired(video_url) or (audio_url and _googlevideo_url_expired(audio_url)):
            return None
        if (time.time() - updated_at) / 3600 < max_age_hours:
            return (video_url, audio_url, ua)
    except Exception as e:
        print(f"Error reading trailer stream cache: {e}")
    return None


def save_cached_trailer_stream(youtube_id, stream_url, user_agent="", audio_url=None):
    if not youtube_id or not stream_url:
        return
    stored = _TRAILER_CACHE_PREFIX + _db.json.dumps({"video": str(stream_url), "audio": str(audio_url) if audio_url else None})
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO trailer_stream_cache (youtube_id, stream_url, user_agent, updated_at) VALUES (?, ?, ?, ?)",
                (str(youtube_id), stored, str(user_agent or ""), time.time())
            )
            conn.commit()
    except Exception as e:
        print(f"Error saving trailer stream cache: {e}")


def get_cached_subtitles(cache_key, max_age_hours=24):
    if not cache_key:
        return None
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute("SELECT data, updated_at FROM subtitle_cache WHERE cache_key = ?", (str(cache_key),))
            row = cursor.fetchone()
            if row and row[0]:
                updated_at = row[1]
                if (time.time() - updated_at) / 3600 < max_age_hours:
                    return _db.json.loads(row[0])
    except Exception as e:
        print(f"Error reading subtitle cache: {e}")
    return None


def save_cached_subtitles(cache_key, subtitles):
    if not cache_key or subtitles is None:
        return
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO subtitle_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                (str(cache_key), _db.json.dumps(subtitles), time.time())
            )
            conn.commit()
    except Exception as e:
        print(f"Error saving subtitle cache: {e}")


def delete_cached_subtitles(cache_key):
    if not cache_key:
        return
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM subtitle_cache WHERE cache_key = ?", (str(cache_key),))
            conn.commit()
    except Exception as e:
        print(f"Error deleting cached subtitles: {e}")


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
