# db_catalog_cache.py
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

"""The catalog cache in memory and on disk."""

import json
import threading
import time


_MEM_CATALOG_CACHE = {}


_MEM_CATALOG_LOCK = threading.Lock()


# Catalog rows are the cards themselves -- title, year, poster URL, genres,
# countries -- so they are kept forever, matching api.METADATA_CACHE_HOURS.
# Re-reading a stored row is free; re-asking an addon or TMDb for the same page
# costs the provider a request and the user a wait. Streams, subtitles and
# trailer resolvers keep their explicit TTLs because those do change.
CATALOG_CACHE_HOURS = None


def _cache_row_is_fresh(age_hours, max_age_hours):
    """False only when the row has a declared TTL and has aged past it."""
    return max_age_hours is None or age_hours < max_age_hours


def get_cached_catalog(cache_key, max_age_hours=CATALOG_CACHE_HOURS, allow_stale=True):
    if not cache_key:
        return None
    now = time.time()
    # 1. Fast in-memory check
    found_data = None
    with _MEM_CATALOG_LOCK:
        if cache_key in _MEM_CATALOG_CACHE:
            data, ts = _MEM_CATALOG_CACHE[cache_key]
            if allow_stale or _cache_row_is_fresh((now - ts) / 3600, max_age_hours):
                found_data = data
            elif not allow_stale:
                del _MEM_CATALOG_CACHE[cache_key]

    if found_data is not None:
        if _db.is_adult_content_hidden():
            from . import api
            # A copy: the filter trims the list it is given, and this one
            # is the cache's own.
            found_data = api.prefilter_kids_safe_items(list(found_data))
        from .api import is_hidden_unreleased
        return [it for it in found_data if not is_hidden_unreleased(it)]

    # 2. SQLite cache check
    try:
        raw_json = None
        updated_at = None
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute("SELECT data, updated_at FROM catalog_cache WHERE cache_key = ?", (str(cache_key),))
            row = cursor.fetchone()
            if row and row[0]:
                updated_at = row[1]
                if allow_stale or _cache_row_is_fresh((now - updated_at) / 3600, max_age_hours):
                    raw_json = row[0]
                elif not allow_stale:
                    try:
                        cursor.execute("DELETE FROM catalog_cache WHERE cache_key = ?", (str(cache_key),))
                        conn.commit()
                    except Exception:
                        pass

        if raw_json:
            data = _db.json.loads(raw_json)
            if not data:
                return None
            try:
                _db.hydrate_items_from_metadata(data)
            except Exception:
                pass
            with _MEM_CATALOG_LOCK:
                while len(_MEM_CATALOG_CACHE) >= 500:
                    _MEM_CATALOG_CACHE.pop(next(iter(_MEM_CATALOG_CACHE)), None)
                _MEM_CATALOG_CACHE[cache_key] = (data, updated_at)
            if _db.is_adult_content_hidden():
                from . import api
                data = api.prefilter_kids_safe_items(list(data))
            from .api import is_hidden_unreleased
            return [it for it in data if not is_hidden_unreleased(it)]
    except Exception as e:
        print(f"Error reading catalog cache: {e}")
    return None


def is_catalog_cache_fresh(cache_key, max_age_hours=CATALOG_CACHE_HOURS):
    """Return True if catalog exists in cache and was updated within max_age_hours.

    ``max_age_hours=None`` means catalog rows are kept forever, so any stored
    row counts as fresh; callers must not schedule a revalidation for it.
    """
    if not cache_key:
        return False
    now = time.time()
    with _MEM_CATALOG_LOCK:
        if cache_key in _MEM_CATALOG_CACHE:
            _, ts = _MEM_CATALOG_CACHE[cache_key]
            if ts and _cache_row_is_fresh((now - ts) / 3600, max_age_hours):
                return True
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute("SELECT updated_at FROM catalog_cache WHERE cache_key = ?", (str(cache_key),))
            row = cursor.fetchone()
            if row and row[0]:
                return _cache_row_is_fresh((now - row[0]) / 3600, max_age_hours)
    except Exception:
        pass
    return False


def save_cached_catalog(cache_key, items):
    if not cache_key or not items:
        return
    if _db.is_adult_content_hidden():
        from . import api
        items = [it for it in items if not api.is_adult_item(it)]
    from .api import is_hidden_unreleased
    items = [it for it in items if not is_hidden_unreleased(it)]
    if not items:
        return

    # Pre-enrich items with any existing metadata from metadata_cache
    try:
        _db.hydrate_items_from_metadata(items)
    except Exception:
        pass

    now = time.time()
    with _MEM_CATALOG_LOCK:
        while len(_MEM_CATALOG_CACHE) >= 500:
            _MEM_CATALOG_CACHE.pop(next(iter(_MEM_CATALOG_CACHE)), None)
        _MEM_CATALOG_CACHE[cache_key] = (items, now)

    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            # Index items and genres into metadata_cache and item_genres for instant DB genre filtering
            try:
                meta_batch = []
                genre_batch = []
                enriched_count = 0
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    iid = it.get("id") or it.get("imdb_id")
                    if not iid:
                        continue
                    mtype = it.get("type") or "movie"
                    clean_yr = _db.extract_clean_year(it)
                    if clean_yr and not it.get("year"):
                        it["year"] = clean_yr
                    genres = _db._extract_metadata_genres(it, mtype)

                    # If this catalog item lacks genres or year, check if metadata_cache already has rich data
                    if not genres or not clean_yr:
                        try:
                            candidates = [str(iid)]
                            if it.get("imdb_id") and str(it["imdb_id"]) not in candidates:
                                candidates.append(str(it["imdb_id"]))
                            for aid in (it.get("alias_ids") or []):
                                if str(aid) not in candidates:
                                    candidates.append(str(aid))

                            for cid in candidates:
                                cur = cursor.execute("SELECT data FROM metadata_cache WHERE id = ?", (cid,))
                                row = cur.fetchone()
                                if row and row[0]:
                                    d = _db.json.loads(row[0])
                                    item_enriched = False
                                    if not genres:
                                        genres = _db._extract_metadata_genres(d, mtype)
                                    if genres:
                                        it["genres"] = genres
                                        item_enriched = True
                                    if not clean_yr:
                                        d_yr = _db.extract_clean_year(d)
                                        if d_yr:
                                            clean_yr = d_yr
                                            it["year"] = clean_yr
                                            item_enriched = True
                                    desc = d.get("description") or d.get("overview")
                                    if desc and not it.get("description"):
                                        it["description"] = desc
                                        item_enriched = True
                                    if not it.get("imdbRating") and d.get("imdbRating"):
                                        it["imdbRating"] = str(d["imdbRating"])
                                    if not it.get("runtime") and d.get("runtime"):
                                        it["runtime"] = str(d["runtime"])
                                    if not it.get("background") and d.get("background"):
                                        it["background"] = d["background"]
                                    if not it.get("cast") and d.get("cast"):
                                        it["cast"] = list(d["cast"])
                                    if not it.get("videos") and d.get("videos"):
                                        it["videos"] = d["videos"]
                                    if d.get("videos") and d.get("type") in ("series", "anime") and mtype == "movie":
                                        # The list's type was a guess; its page had episodes.
                                        it["type"] = mtype = d["type"]
                                    if item_enriched:
                                        enriched_count += 1
                                    break
                        except Exception:
                            pass

                    ids_to_batch = [str(iid)]
                    if it.get("imdb_id") and str(it["imdb_id"]) not in ids_to_batch:
                        ids_to_batch.append(str(it["imdb_id"]))
                    for alias_id in it.get("alias_ids") or []:
                        if alias_id and str(alias_id) not in ids_to_batch:
                            ids_to_batch.append(str(alias_id))

                    for bid in ids_to_batch:
                        meta_batch.append((bid, str(mtype), _db.json.dumps(it), now))
                        for norm in genres:
                            genre_batch.append((bid, str(mtype), norm, clean_yr))
                        if not genres and clean_yr:
                            genre_batch.append((bid, str(mtype), "", clean_yr))

                if meta_batch:
                    cursor.executemany("INSERT OR REPLACE INTO metadata_cache VALUES (?, ?, ?, ?)", meta_batch)
                if genre_batch:
                    cursor.executemany("""
                        INSERT INTO item_genres (item_id, media_type, genre, year)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(item_id, genre) DO UPDATE SET
                            year = CASE WHEN excluded.year != '' THEN excluded.year ELSE item_genres.year END,
                            media_type = excluded.media_type
                    """, genre_batch)
                    _db.invalidate_dropdown_caches()
                    _db._notify_genre_listeners()

                # Save fully enriched items JSON into catalog_cache
                cursor.execute(
                    "INSERT OR REPLACE INTO catalog_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                    (str(cache_key), _db.json.dumps(items), now)
                )
            except Exception:
                pass
            conn.commit()
    except Exception as e:
        print(f"Error saving catalog cache: {e}")


def clear_all_cached_catalogs():
    with _MEM_CATALOG_LOCK:
        _MEM_CATALOG_CACHE.clear()
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM catalog_cache")
            conn.commit()
    except Exception as e:
        print(f"Error clearing all cached catalogs: {e}")


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
