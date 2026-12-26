# db_metadata.py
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

"""The metadata cache: genre listeners, release years, TMDb language fixes, cached metadata and ratings, and hydrating items from it."""

import json
import threading
import time
import logging
import re


_genre_listeners = []


_genre_listeners_lock = threading.Lock()


def register_genre_listener(callback):
    """Register a callback to be notified when new genres are added to the database."""
    with _genre_listeners_lock:
        if callback not in _genre_listeners:
            _genre_listeners.append(callback)


def unregister_genre_listener(callback):
    """Unregister a genre update callback."""
    with _genre_listeners_lock:
        if callback in _genre_listeners:
            _genre_listeners.remove(callback)


def _notify_genre_listeners():
    with _genre_listeners_lock:
        callbacks = list(_genre_listeners)
    for cb in callbacks:
        try:
            cb()
        except Exception as e:
            print(f"Error in genre listener callback: {e}")


def extract_clean_year(val_or_dict):
    """
    Extract a canonical 4-digit year string (e.g. '2019') from a string, integer,
    or item dictionary checking 'year', 'releaseInfo', and 'released'.
    """
    if not val_or_dict:
        return ""
    if isinstance(val_or_dict, dict):
        y = str(val_or_dict.get("year") or "").strip()
        if not y or not any(c.isdigit() for c in y):
            y = str(val_or_dict.get("releaseInfo") or "").strip()
        if not y or not any(c.isdigit() for c in y):
            y = str(val_or_dict.get("released") or "").strip()
    else:
        y = str(val_or_dict).strip()

    if not y:
        return ""
    import re
    m = re.search(r'\b(19\d\d|20\d\d)\b', y)
    if m:
        return m.group(1)
    if len(y) >= 4 and y[:4].isdigit():
        return y[:4]
    return ""


def record_tmdb_language_fix(kind, tmdb_id, wrong_code, right_code, item_ids=()):
    """Remember a title's real original language (TMDB listed it as
    wrong_code) and drop the wrong language tag from item_genres, so
    language filters stop listing it."""
    if not tmdb_id or not right_code:
        return
    key = f"{'tv' if kind == 'tv' else 'movie'}:{tmdb_id}"
    wrong_name = _db.LANGUAGE_CODE_MAP.get(str(wrong_code or "").lower())
    ids = [f"tmdb:{tmdb_id}", *[str(i) for i in item_ids if i]]
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            row = conn.execute("SELECT language FROM tmdb_language_fix WHERE tmdb_key = ?", (key,)).fetchone()
            if row and row[0] == right_code:
                return
            conn.execute(
                "INSERT OR REPLACE INTO tmdb_language_fix (tmdb_key, language, updated_at) VALUES (?, ?, ?)",
                (key, str(right_code), time.time()))
            if wrong_name:
                conn.executemany(
                    "DELETE FROM item_genres WHERE item_id = ? AND lower(genre) = lower(?)",
                    [(i, wrong_name) for i in ids])
            conn.commit()
    except Exception as e:
        logging.debug(f"record_tmdb_language_fix failed: {e}")


def get_tmdb_language_fixes(keys):
    """{"tv:<id>": code} for those of keys with a recorded fix."""
    keys = [str(k) for k in keys or () if k]
    if not keys:
        return {}
    out = {}
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            for i in range(0, len(keys), 500):
                chunk = keys[i:i + 500]
                q = "SELECT tmdb_key, language FROM tmdb_language_fix WHERE tmdb_key IN (%s)" % ",".join("?" * len(chunk))
                out.update({k: v for k, v in conn.execute(q, chunk).fetchall() if v})
    except Exception as e:
        logging.debug(f"get_tmdb_language_fixes failed: {e}")
    return out


def get_cached_metadata(item_id, media_type=None):
    if not item_id:
        return None
    if isinstance(item_id, (list, tuple, set)):
        for single_id in item_id:
            res = _db.get_cached_metadata(single_id, media_type)
            if res:
                return res
        return None
    try:
        with _db._cache_reader() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT data FROM metadata_cache WHERE id = ?", (str(item_id),))
            row = cursor.fetchone()
            if row and row[0]:
                data = _db.json.loads(row[0])
                if str(item_id).startswith("ctmdb."):
                    if not data.get("videos") or len(data.get("videos", [])) == 0 or str(data.get("title", "")).lower() == "media item":
                        return None
                # Sanitize legacy misclassified 'A' certification for kids/animation/family items
                if data.get("certification") == "A":
                    genres = data.get("genres") or data.get("genre") or []
                    if isinstance(genres, str):
                        glist = [g.strip().lower() for g in genres.split(",")]
                    else:
                        glist = [str(g).strip().lower() for g in genres]
                    if any(g in ("animation", "family", "kids", "children") for g in glist):
                        data["certification"] = ""
                return data
    except Exception as e:
        print(f"Error reading metadata cache: {e}")
    return None


def get_metadata_needing_hydration(limit=150, min_age_days=7):
    """Find cached IMDb records with missing core/provider fields due for retry."""
    now = time.time()
    cutoff = now - max(0, int(min_age_days)) * 24 * 3600
    pending = []
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            rows = conn.execute(
                "SELECT id, media_type, data FROM metadata_cache "
                "WHERE id LIKE 'tt%' AND data IS NOT NULL AND data != '' "
                "ORDER BY updated_at ASC"
            ).fetchall()
            catalog_rows = conn.execute(
                "SELECT data FROM catalog_cache WHERE data IS NOT NULL AND data != '' "
                "ORDER BY updated_at ASC"
            ).fetchall()
        for item_id, media_type, raw in rows:
            try:
                meta = _db.json.loads(raw)
            except Exception:
                continue
            if not isinstance(meta, dict):
                continue
            basics_missing = not (
                (meta.get("title") or meta.get("name"))
                and meta.get("genres")
                and meta.get("year")
                and (meta.get("description") or meta.get("overview"))
                and (meta.get("medium_cover_image") or meta.get("poster"))
                and meta.get("language")
            )
            needs_tv_network = str(media_type or "movie").lower() in ("series", "anime", "tv", "tvshow")
            providers_missing = needs_tv_network and not meta.get("networks")
            stale_basics = basics_missing and float(meta.get("metadata_checked_at") or 0) < cutoff
            stale_providers = providers_missing and float(meta.get("networks_checked_at") or 0) < cutoff
            if stale_basics or stale_providers:
                pending.append((str(item_id), str(media_type or "movie")))
                if len(pending) >= max(1, int(limit)):
                    break
        pending_ids = {item_id for item_id, _ in pending}
        for (raw,) in catalog_rows:
            try:
                items = _db.json.loads(raw)
            except Exception:
                continue
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                item_id = str(item.get("imdb_id") or item.get("id") or "").strip()
                if not item_id.startswith("tt") or item_id in pending_ids:
                    continue
                basics_missing = not (
                    (item.get("title") or item.get("name"))
                    and item.get("genres")
                    and item.get("year")
                    and (item.get("description") or item.get("overview"))
                    and (item.get("medium_cover_image") or item.get("poster"))
                    and item.get("language")
                )
                needs_tv_network = str(item.get("type") or "movie").lower() in ("series", "anime", "tv", "tvshow")
                providers_missing = needs_tv_network and not item.get("networks")
                if basics_missing or providers_missing:
                    pending.append((item_id, str(item.get("type") or "movie")))
                    pending_ids.add(item_id)
                    if len(pending) >= max(1, int(limit)):
                        return pending
    except Exception as e:
        print(f"Error locating incomplete metadata: {e}")
    return pending


ITEM_RATING_CACHE_HOURS = 168


def get_cached_item_ratings(keys, max_age_hours=ITEM_RATING_CACHE_HOURS):
    """Age ratings saved by save_item_ratings, as {rating_key: dict}."""
    keys = [str(k) for k in (keys or []) if k]
    if not keys:
        return {}
    found = {}
    oldest = time.time() - max_age_hours * 3600
    try:
        with _db._cache_reader() as conn:
            cursor = conn.cursor()
            for i in range(0, len(keys), 500):
                chunk = keys[i:i + 500]
                placeholders = ",".join("?" for _ in chunk)
                cursor.execute(
                    f"SELECT rating_key, data, updated_at FROM item_ratings WHERE rating_key IN ({placeholders})",
                    chunk)
                for key, data, updated_at in cursor.fetchall():
                    if not data or (updated_at or 0) < oldest:
                        continue
                    try:
                        val = _db.json.loads(data)
                    except Exception:
                        continue
                    if isinstance(val, dict):
                        found[key] = val
    except Exception:
        pass
    return found


def save_item_ratings(ratings):
    """Save {rating_key: dict} age ratings (see get_cached_item_ratings)."""
    if not ratings:
        return
    now = time.time()
    rows = [(str(k), _db.json.dumps(v), now) for k, v in ratings.items() if k and isinstance(v, dict)]
    if not rows:
        return
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            conn.executemany(
                "INSERT OR REPLACE INTO item_ratings (rating_key, data, updated_at) VALUES (?, ?, ?)", rows)
            conn.commit()
    except Exception:
        pass


def hydrate_items_from_metadata(items, media_type=None):
    """
    Fast batch-hydrate catalog items in-place using SQLite metadata_cache and item_genres.
    Takes a list of item dicts and enriches any items missing genres/year/title/cover/desc/lang.
    Returns the number of items that were updated.
    """
    if not items or not isinstance(items, list):
        return 0

    mode = _db.rating_mode()
    to_hydrate = []
    id_to_items = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        iid = it.get("id") or it.get("imdb_id")
        if not iid:
            continue
        # Ensure clean year is extracted from releaseInfo / released
        clean_yr = extract_clean_year(it)
        if clean_yr and not it.get("year"):
            it["year"] = clean_yr

        has_genres = bool(it.get("genres"))
        has_year = bool(it.get("year"))
        has_desc = bool(it.get("description") or it.get("overview"))
        has_cover = bool(it.get("medium_cover_image") or it.get("poster"))
        has_title = bool(it.get("title") and it.get("title") != "Unknown")
        has_lang = bool(it.get("language"))
        has_cert = bool(it.get("certification") or it.get("contentRating") or it.get("rating"))

        if not (has_genres and has_year and has_desc and has_cover and has_title and has_lang and (not mode or (has_cert if mode == "kids" else it.get("us_certification")))):
            candidates = [str(iid)]
            if it.get("imdb_id") and str(it["imdb_id"]) not in candidates:
                candidates.append(str(it["imdb_id"]))
            for aid in (it.get("alias_ids") or []):
                if aid and str(aid) not in candidates:
                    candidates.append(str(aid))
            for cid in candidates:
                id_to_items.setdefault(cid, []).append(it)
            to_hydrate.append(it)

    if not id_to_items:
        return 0

    updated_items = set()

    try:
        with _db._cache_reader() as conn:
            cursor = conn.cursor()
            all_ids = list(id_to_items.keys())

            # 1. Batch query metadata_cache in chunks of 500
            for i in range(0, len(all_ids), 500):
                chunk = all_ids[i:i+500]
                placeholders = ",".join("?" for _ in chunk)
                cursor.execute(f"SELECT id, data FROM metadata_cache WHERE id IN ({placeholders})", chunk)
                for row_id, data_str in cursor.fetchall():
                    if not data_str:
                        continue
                    try:
                        meta = _db.json.loads(data_str)
                    except Exception:
                        continue
                    if not isinstance(meta, dict):
                        continue

                    target_items = id_to_items.get(str(row_id), [])
                    for it in target_items:
                        it_updated = False
                        if (not it.get("title") or it.get("title") == "Unknown") and (meta.get("title") or meta.get("name")):
                            t = meta.get("title") or meta.get("name")
                            if t and t != "Unknown":
                                it["title"] = t
                                it_updated = True
                        if not it.get("medium_cover_image") and not it.get("poster"):
                            cov = meta.get("medium_cover_image") or meta.get("poster")
                            if cov:
                                if _db.is_scraper_image_url(cov) and str(it.get("id", "")).startswith("tt"):
                                    cov = f"https://images.metahub.space/poster/medium/{it['id']}/img"
                                it["medium_cover_image"] = cov
                                it["poster"] = cov
                                it_updated = True
                        if not it.get("genres") and meta.get("genres"):
                            it["genres"] = list(meta["genres"])
                            it_updated = True
                        c_yr = extract_clean_year(meta) or meta.get("year")
                        if not it.get("year") and c_yr:
                            it["year"] = str(c_yr)
                            it_updated = True
                        desc = meta.get("description") or meta.get("overview")
                        if not it.get("description") and desc:
                            it["description"] = desc
                            it_updated = True
                        if not it.get("imdbRating") and meta.get("imdbRating"):
                            it["imdbRating"] = str(meta["imdbRating"])
                            it_updated = True
                        if not it.get("runtime") and meta.get("runtime"):
                            it["runtime"] = str(meta["runtime"])
                            it_updated = True
                        meta_lang = meta.get("language") or meta.get("original_language")
                        if meta_lang:
                            norm_lang = _db.normalize_imdb_genre(str(meta_lang))
                            if norm_lang:
                                if not it.get("language"):
                                    it["language"] = norm_lang
                                    it_updated = True
                        if not it.get("country") and meta.get("country"):
                            it["country"] = meta["country"]
                            it_updated = True
                        if not it.get("background") and meta.get("background"):
                            it["background"] = meta["background"]
                            it_updated = True
                        if not it.get("cast") and meta.get("cast"):
                            it["cast"] = list(meta["cast"])
                        for field in ("networks", "production_companies"):
                            if not it.get(field) and meta.get(field):
                                it[field] = list(meta[field])
                                it_updated = True
                        if not it.get("videos") and meta.get("videos"):
                            it["videos"] = meta["videos"]
                            it_updated = True
                        cert = meta.get("certification") or meta.get("contentRating") or meta.get("rating") or meta.get("mpaa") or meta.get("ageRating")
                        if cert == "A":
                            genres = it.get("genres") or meta.get("genres") or it.get("genre") or meta.get("genre") or []
                            if isinstance(genres, str):
                                glist = [g.strip().lower() for g in genres.split(",")]
                            else:
                                glist = [str(g).strip().lower() for g in genres]
                            if any(g in ("animation", "family", "kids", "children") for g in glist):
                                cert = ""
                        if cert and not it.get("certification"):
                            it["certification"] = cert
                            if meta.get("certification_country"):
                                it["certification_country"] = meta["certification_country"]
                            it_updated = True
                        if meta.get("us_certification") and not it.get("us_certification"):
                            it["us_certification"] = meta["us_certification"]
                            it_updated = True
                        if meta.get("contentRating") and not it.get("contentRating"):
                            it["contentRating"] = meta["contentRating"]
                            it_updated = True
                        if meta.get("adult") or meta.get("isAdult"):
                            it["adult"] = True
                            it_updated = True
                        if it_updated:
                            updated_items.add(id(it))

            # 2. For items still missing genres, year, or language, check item_genres table
            still_need_genres = [it for it in to_hydrate if not it.get("genres") or not it.get("year") or not it.get("language")]
            if still_need_genres:
                need_ids = []
                need_map = {}
                for it in still_need_genres:
                    iid = str(it.get("id") or it.get("imdb_id") or "")
                    if iid:
                        need_ids.append(iid)
                        need_map.setdefault(iid, []).append(it)
                if need_ids:
                    for i in range(0, len(need_ids), 500):
                        chunk = need_ids[i:i+500]
                        placeholders = ",".join("?" for _ in chunk)
                        cursor.execute(f"SELECT item_id, genre, year FROM item_genres WHERE item_id IN ({placeholders})", chunk)
                        for row_iid, genre_val, yr_val in cursor.fetchall():
                            for it in need_map.get(str(row_iid), []):
                                if genre_val and genre_val.strip():
                                    g_clean = genre_val.strip()
                                    if _db.is_language_genre(g_clean):
                                        if not it.get("language"):
                                            it["language"] = g_clean
                                            updated_items.add(id(it))
                                    else:
                                        if "genres" not in it or not it["genres"]:
                                            it["genres"] = [g_clean]
                                            updated_items.add(id(it))
                                        elif g_clean not in it["genres"]:
                                            it["genres"].append(g_clean)
                                            updated_items.add(id(it))
                                if yr_val and yr_val.strip() and not it.get("year"):
                                    it["year"] = yr_val.strip()
                                    updated_items.add(id(it))

            # 3. For items still missing country, check item_countries table
            still_need_country = [it for it in to_hydrate if not it.get("country")]
            if still_need_country:
                c_need_ids = []
                c_need_map = {}
                for it in still_need_country:
                    iid = str(it.get("id") or it.get("imdb_id") or "")
                    if iid:
                        c_need_ids.append(iid)
                        c_need_map.setdefault(iid, []).append(it)
                if c_need_ids:
                    for i in range(0, len(c_need_ids), 500):
                        chunk = c_need_ids[i:i+500]
                        placeholders = ",".join("?" for _ in chunk)
                        cursor.execute(f"SELECT item_id, country FROM item_countries WHERE item_id IN ({placeholders})", chunk)
                        for row_iid, c_val in cursor.fetchall():
                            for it in c_need_map.get(str(row_iid), []):
                                if c_val and not it.get("country"):
                                    it["country"] = c_val.strip()
                                    updated_items.add(id(it))

            # 4. Cross-inferences between India country and Hindi language
            for it in to_hydrate:
                if not it.get("language") and it.get("country") and "india" in str(it.get("country", "")).lower():
                    it["language"] = "Hindi"
                    updated_items.add(id(it))
                if not it.get("country") and it.get("language") == "Hindi":
                    it["country"] = "India"
                    updated_items.add(id(it))

    except Exception as e:
        print(f"Error in hydrate_items_from_metadata: {e}")

    return len(updated_items)


def forget_title(route_id):
    """Drop what is saved of a plugin card (details, rating, streams): it was
    taken for another title. That title's own entry goes too when it holds
    the card's details."""
    rid = str(route_id or "")
    if not rid:
        return
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cur = conn.cursor()
            row = cur.execute("SELECT data FROM metadata_cache WHERE id = ?", (rid,)).fetchone()
            imdb = str((_db.json.loads(row[0]) if row and row[0] else {}).get("imdb_id") or "")
            if imdb:
                other = cur.execute("SELECT data FROM metadata_cache WHERE id = ?", (imdb,)).fetchone()
                if other and (_db.json.loads(other[0]) or {}).get("id") == rid:
                    cur.execute("DELETE FROM metadata_cache WHERE id = ?", (imdb,))
            cur.execute("DELETE FROM metadata_cache WHERE id = ?", (rid,))
            cur.execute("DELETE FROM item_genres WHERE item_id = ?", (rid,))
            for table, column, prefix in (("stream_cache", "cache_key", f"{rid}:"),
                                          ("item_ratings", "rating_key", f"movie-by-name:{rid}"),
                                          ("item_ratings", "rating_key", f"tv-by-name:{rid}")):
                cur.execute(f"DELETE FROM {table} WHERE substr({column}, 1, ?) = ?", (len(prefix), prefix))
            conn.commit()
    except Exception as e:
        print(f"[DB] forgetting {rid[:80]!r} failed: {e}")


def save_cached_metadata(item_id, media_type, details=None):
    if not item_id:
        return
    if isinstance(media_type, dict) and details is None:
        details, media_type = media_type, media_type.get("type") or "movie"
    if not details:
        return
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            now = time.time()
            if isinstance(details, dict):
                # Keep richer existing fields for addon metadata, but treat
                # verified TMDB responses as authoritative to avoid carrying a
                # mismatched title/backdrop into the refreshed record.
                if str(details.get("metadata_source", "")).lower() != "tmdb":
                    try:
                        cursor.execute("SELECT data FROM metadata_cache WHERE id = ?", (str(item_id),))
                        row = cursor.fetchone()
                        if row and row[0]:
                            existing_meta = _db.json.loads(row[0])
                            if isinstance(existing_meta, dict):
                                if (existing_meta.get("type") in ("series", "anime") and details.get("type") == "movie"
                                        and existing_meta.get("videos") and not details.get("videos")):
                                    # A catalog's type is a guess; its page had episodes.
                                    details["type"] = media_type = existing_meta["type"]
                                for k, v in existing_meta.items():
                                    if k not in details or not details[k]:
                                        details[k] = v
                    except Exception:
                        pass

                if details.get("name") and not details.get("title"):
                    details["title"] = details["name"]
                if details.get("title") and not details.get("name"):
                    details["name"] = details["title"]
                if details.get("poster") and not details.get("medium_cover_image"):
                    details["medium_cover_image"] = details["poster"]
                if details.get("medium_cover_image") and not details.get("poster"):
                    details["poster"] = details["medium_cover_image"]
                clean_yr = extract_clean_year(details)
                if clean_yr and not details.get("year"):
                    details["year"] = clean_yr
            data_json = _db.json.dumps(details)
            cursor.execute(
                "INSERT OR REPLACE INTO metadata_cache (id, media_type, data, updated_at) VALUES (?, ?, ?, ?)",
                (str(item_id), str(media_type or "movie"), data_json, now)
            )
            imdb_id = details.get("imdb_id") if isinstance(details, dict) else None
            if imdb_id and str(imdb_id) != str(item_id):
                cursor.execute(
                    "INSERT OR REPLACE INTO metadata_cache (id, media_type, data, updated_at) VALUES (?, ?, ?, ?)",
                    (str(imdb_id), str(media_type or "movie"), data_json, now)
                )

            # Extract and store genres and year into item_genres table
            from .api import is_adult_item
            is_adult = is_adult_item(details) if details else False

            genres = _db._extract_metadata_genres(details, media_type)

            year_val = extract_clean_year(details)

            has_new = False
            if not is_adult:
                ids_to_index = [str(item_id)]
                if imdb_id and str(imdb_id) not in ids_to_index:
                    ids_to_index.append(str(imdb_id))
                for alias_id in details.get("alias_ids") or []:
                    if alias_id and str(alias_id) not in ids_to_index:
                        ids_to_index.append(str(alias_id))

                for iid in ids_to_index:
                    if genres:
                        for norm_g in genres:
                            cursor.execute(
                                """
                                INSERT INTO item_genres (item_id, media_type, genre, year)
                                VALUES (?, ?, ?, ?)
                                ON CONFLICT(item_id, genre) DO UPDATE SET
                                    year = CASE WHEN excluded.year != '' THEN excluded.year ELSE item_genres.year END,
                                    media_type = excluded.media_type
                                """,
                                (iid, str(media_type or "movie"), norm_g, year_val)
                            )
                            if cursor.rowcount > 0:
                                has_new = True
                        # Remove empty genre placeholder if real genres now exist
                        cursor.execute("DELETE FROM item_genres WHERE item_id = ? AND genre = ''", (iid,))

                    item_lang = details.get("language")
                    if item_lang:
                        for l_sub in str(item_lang).split(","):
                            l_sub = l_sub.strip()
                            if l_sub and l_sub.lower() != "english":
                                norm_lang = _db.normalize_imdb_genre(l_sub, media_type=media_type)
                                if norm_lang:
                                    cursor.execute(
                                        """
                                        INSERT INTO item_genres (item_id, media_type, genre, year)
                                        VALUES (?, ?, ?, ?)
                                        ON CONFLICT(item_id, genre) DO UPDATE SET
                                            year = CASE WHEN excluded.year != '' THEN excluded.year ELSE item_genres.year END,
                                            media_type = excluded.media_type
                                        """,
                                        (iid, str(media_type or "movie"), norm_lang, year_val)
                                    )
                                    if cursor.rowcount > 0:
                                        has_new = True

                    countries = _db._extract_metadata_countries(details)
                    if countries:
                        for norm_c in countries:
                            cursor.execute(
                                """
                                INSERT INTO item_countries (item_id, media_type, country, year)
                                VALUES (?, ?, ?, ?)
                                ON CONFLICT(item_id, country) DO UPDATE SET
                                    year = CASE WHEN excluded.year != '' THEN excluded.year ELSE item_countries.year END,
                                    media_type = excluded.media_type
                                """,
                                (iid, str(media_type or "movie"), norm_c, year_val)
                            )
                            if cursor.rowcount > 0:
                                has_new = True

                    if not genres and year_val:
                        cursor.execute(
                            """
                            INSERT INTO item_genres (item_id, media_type, genre, year)
                            VALUES (?, ?, ?, ?)
                            ON CONFLICT(item_id, genre) DO UPDATE SET
                                year = CASE WHEN excluded.year != '' THEN excluded.year ELSE item_genres.year END,
                                media_type = excluded.media_type
                            """,
                            (iid, str(media_type or "movie"), "", year_val)
                        )
                        if cursor.rowcount > 0:
                            has_new = True

            # Update matching items inside in-memory catalog cache (_MEM_CATALOG_CACHE)
            try:
                with _db._MEM_CATALOG_LOCK:
                    for _ckey, (c_items, _ctime) in _db._MEM_CATALOG_CACHE.items():
                        if isinstance(c_items, list):
                            for cit in c_items:
                                if isinstance(cit, dict):
                                    cit_id = cit.get("id") or cit.get("imdb_id")
                                    if cit_id and str(cit_id) == str(item_id):
                                        if genres and not cit.get("genres"):
                                            cit["genres"] = list(genres)
                                        if year_val and not cit.get("year"):
                                            cit["year"] = str(year_val)
                                        if details.get("title") and (not cit.get("title") or cit.get("title") == "Unknown"):
                                            cit["title"] = details["title"]
                                        if (details.get("medium_cover_image") or details.get("poster")) and not cit.get("medium_cover_image"):
                                            cov = details.get("medium_cover_image") or details.get("poster")
                                            cit["medium_cover_image"] = cov
                                            cit["poster"] = cov
                                        if (details.get("description") or details.get("overview")) and not cit.get("description"):
                                            cit["description"] = details.get("description") or details.get("overview")
                                        if details.get("language") and not cit.get("language"):
                                            cit["language"] = details["language"]
                                        if details.get("country") and not cit.get("country"):
                                            cit["country"] = details["country"]
            except Exception:
                pass


            conn.commit()
            if has_new:
                _db.invalidate_dropdown_caches()
                _db._notify_genre_listeners()
    except Exception as e:
        print(f"Error saving metadata cache: {e}")


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
