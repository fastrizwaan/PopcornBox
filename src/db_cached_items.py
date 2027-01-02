# db_cached_items.py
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

"""Browsing the metadata cache: items by country, genre, year and search, and stored networks and years."""

import json
import re
import unicodedata


def get_cached_items_by_country(country, media_type=None, genre=None, year=None, sort_mode=None, limit=60, offset=0, language=None):
    """Retrieve catalog item dicts from SQLite cache matching a specific country and optional media_type/genre/year/sort_mode/language."""
    if not country or country in ("All", "All Countries", "Country", "all"):
        if genre and genre not in ("All", "All Genres", "Genre", "all"):
            return get_cached_items_by_genre(genre, media_type=media_type, year=year, sort_mode=sort_mode, limit=limit, offset=offset, language=language)
        if language and language not in ("All", "All Languages", "Language", "all"):
            return get_cached_items_by_genre(language, media_type=media_type, year=year, sort_mode=sort_mode, limit=limit, offset=offset)
        if year:
            return get_cached_items_by_year(year, media_type=media_type, genre=genre, sort_mode=sort_mode, limit=limit, offset=offset, language=language)
        return []
    items = []
    seen_ids = set()
    norm_c = _db.normalize_country_name(country)
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            query = """
                SELECT m.data
                FROM item_countries ic
                JOIN metadata_cache m ON ic.item_id = m.id
                WHERE ic.country = ? COLLATE NOCASE
            """
            params = [norm_c]
            if genre and genre not in ("All", "All Genres", "Genre", "all"):
                query += " AND m.id IN (SELECT item_id FROM item_genres WHERE genre = ? COLLATE NOCASE)"
                params.append(genre.strip())
            if language and language not in ("All", "All Languages", "Language", "all"):
                query += " AND m.id IN (SELECT item_id FROM item_genres WHERE genre = ? COLLATE NOCASE)"
                params.append(language.strip())
            if media_type and media_type not in ("all", "discover"):
                mt = str(media_type).lower()
                if mt == "movie":
                    query += " AND (ic.media_type IN ('movie', 'collections') OR ic.media_type IS NULL OR ic.media_type = '')"
                elif mt == "series":
                    query += " AND (ic.media_type IN ('series', 'tv', 'show') OR ic.media_type IS NULL OR ic.media_type = '')"
                elif mt == "anime":
                    query += " AND (ic.media_type = 'anime' OR ic.media_type IS NULL OR ic.media_type = '')"
                else:
                    query += " AND ic.media_type = ?"
                    params.append(mt)
            if year and str(year) not in ("All Years", "Year", "All", "all", "None"):
                yr_str = str(year).strip()
                query += " AND (ic.year LIKE ? OR json_extract(m.data, '$.year') LIKE ?)"
                params.extend([f"{yr_str}%", f"{yr_str}%"])

            query += """
                GROUP BY COALESCE(
                    NULLIF(json_extract(m.data, '$.id'), ''),
                    NULLIF(json_extract(m.data, '$.imdb_id'), ''),
                    m.id
                )
            """

            if sort_mode == "Recent":
                query += """
                    ORDER BY CASE WHEN ic.year GLOB '[1-2][0-9][0-9][0-9]' THEN ic.year ELSE '0000' END DESC,
                             COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                             m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            else:
                query += """
                    ORDER BY COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                             m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            params.extend([limit, offset])
            cursor.execute(query, params)
            for row in cursor.fetchall():
                if not row or not row[0]:
                    continue
                try:
                    it = _db.json.loads(row[0])
                    if isinstance(it, dict):
                        iid = it.get("id") or it.get("imdb_id")
                        if iid and iid not in seen_ids:
                            seen_ids.add(iid)
                            items.append(it)
                except Exception:
                    pass
    except Exception as e:
        print(f"Error fetching cached items by country: {e}")
    if items:
        _db.hydrate_items_from_metadata(items, media_type=media_type)
    return items


def get_cached_items_by_genre(genre, media_type=None, year=None, sort_mode=None, limit=60, offset=0, language=None, country=None):
    """Retrieve catalog item dicts from SQLite cache matching a specific genre and optional media_type/year/sort_mode/language/country."""
    if not genre or genre in ("All", "All Genres", "Genre", "all"):
        if country and country not in ("All", "All Countries", "Country", "all"):
            return get_cached_items_by_country(country, media_type=media_type, year=year, sort_mode=sort_mode, limit=limit, offset=offset, language=language)
        if language and language not in ("All", "All Languages", "Language", "all"):
            return get_cached_items_by_genre(language, media_type=media_type, year=year, sort_mode=sort_mode, limit=limit, offset=offset, country=country)
        if year:
            return get_cached_items_by_year(year, media_type=media_type, sort_mode=sort_mode, limit=limit, offset=offset, country=country)
        return []
    items = []
    seen_ids = set()
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            query = """
                SELECT m.data
                FROM item_genres ig
                JOIN metadata_cache m ON ig.item_id = m.id
                WHERE ig.genre = ? COLLATE NOCASE
            """
            params = [genre.strip()]
            if language and language not in ("All", "All Languages", "Language", "all") and language.strip().lower() != genre.strip().lower():
                query += " AND m.id IN (SELECT item_id FROM item_genres WHERE genre = ? COLLATE NOCASE)"
                params.append(language.strip())
            if country and country not in ("All", "All Countries", "Country", "all"):
                query += " AND m.id IN (SELECT item_id FROM item_countries WHERE country = ? COLLATE NOCASE)"
                params.append(_db.normalize_country_name(country))
            if media_type and media_type not in ("all", "discover"):
                mt = str(media_type).lower()
                if mt == "movie":
                    query += " AND (ig.media_type IN ('movie', 'collections') OR ig.media_type IS NULL OR ig.media_type = '')"
                elif mt == "series":
                    query += " AND (ig.media_type IN ('series', 'tv', 'show') OR ig.media_type IS NULL OR ig.media_type = '')"
                elif mt == "anime":
                    query += " AND (ig.media_type = 'anime' OR ig.media_type IS NULL OR ig.media_type = '')"
                else:
                    query += " AND ig.media_type = ?"
                    params.append(mt)
            if year:
                yr_str = str(year).strip()
                query += " AND (ig.year LIKE ? OR json_extract(m.data, '$.year') LIKE ?)"
                params.extend([f"{yr_str}%", f"{yr_str}%"])
            else:
                from datetime import date
                query += " AND (ig.year IS NULL OR ig.year = '' OR CAST(ig.year AS INTEGER) <= ?)"
                params.append(date.today().year)

            # Deduplicate rows that point to the same underlying IMDb/TMDB
            # item. Keep this after all WHERE predicates; placing it in the
            # initial query string makes subsequent media/year filters invalid.
            query += """
                GROUP BY COALESCE(
                    NULLIF(json_extract(m.data, '$.id'), ''),
                    NULLIF(json_extract(m.data, '$.imdb_id'), ''),
                    m.id
                )
            """

            if sort_mode == "Recent":
                query += """
                    ORDER BY CASE WHEN ig.year GLOB '[1-2][0-9][0-9][0-9]' THEN ig.year ELSE '0000' END DESC,
                             COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                             m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            else:
                query += """
                    ORDER BY COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                             m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            params.extend([limit, offset])
            cursor.execute(query, params)
            for row in cursor.fetchall():
                if not row or not row[0]:
                    continue
                try:
                    it = _db.json.loads(row[0])
                    if isinstance(it, dict):
                        iid = it.get("id") or it.get("imdb_id")
                        if iid and iid not in seen_ids:
                            seen_ids.add(iid)
                            items.append(it)
                except Exception:
                    pass
    except Exception as e:
        print(f"Error fetching cached items by genre: {e}")
    if items:
        _db.hydrate_items_from_metadata(items, media_type=media_type)
    return items


def get_cached_items_by_year(year, media_type=None, genre=None, sort_mode=None, limit=80, offset=0, language=None, country=None):
    """Retrieve catalog item dicts from SQLite cache matching a specific release year and optional media_type/genre/language/country."""
    if not year or str(year) in ("All Years", "Year", "All", "all", "None"):
        return []
    yr_str = str(year).strip()
    if not (yr_str.isdigit() and len(yr_str) == 4):
        return []
    items = []
    seen_ids = set()
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()

            effective_genre = genre
            if (not effective_genre or effective_genre in ("All", "All Genres", "Genre", "all")) and language and language not in ("All", "All Languages", "Language", "all"):
                effective_genre = language

            if effective_genre and str(effective_genre) not in ("All", "All Genres", "Genre", "all"):
                query = """
                    SELECT m.data
                    FROM item_genres ig
                    JOIN metadata_cache m ON ig.item_id = m.id
                    WHERE lower(ig.genre) = lower(?)
                      AND (ig.year = ? OR json_extract(m.data, '$.year') = ? OR json_extract(m.data, '$.year') = ?)
                """
                params = [effective_genre.strip(), yr_str, yr_str, int(yr_str)]
                if language and language not in ("All", "All Languages", "Language", "all") and language.strip().lower() != effective_genre.strip().lower():
                    query += " AND m.id IN (SELECT item_id FROM item_genres WHERE genre = ? COLLATE NOCASE)"
                    params.append(language.strip())
                if country and country not in ("All", "All Countries", "Country", "all"):
                    query += " AND m.id IN (SELECT item_id FROM item_countries WHERE country = ? COLLATE NOCASE)"
                    params.append(_db.normalize_country_name(country))
                if media_type and media_type not in ("all", "discover"):
                    mt = str(media_type).lower()
                    if mt == "movie":
                        query += " AND (ig.media_type IN ('movie', 'collections') OR ig.media_type IS NULL OR ig.media_type = '')"
                    elif mt == "series":
                        query += " AND (ig.media_type IN ('series', 'tv', 'show') OR ig.media_type IS NULL OR ig.media_type = '')"
                    elif mt == "anime":
                        query += " AND (ig.media_type = 'anime' OR ig.media_type IS NULL OR ig.media_type = '')"
                    else:
                        query += " AND ig.media_type = ?"
                        params.append(mt)
            else:
                query = """
                    SELECT m.data
                    FROM metadata_cache m
                    WHERE (json_extract(m.data, '$.year') = ? OR json_extract(m.data, '$.year') = ?
                           OR m.id IN (SELECT item_id FROM item_genres WHERE year = ?))
                """
                params = [yr_str, int(yr_str), yr_str]
                if language and language not in ("All", "All Languages", "Language", "all"):
                    query += " AND m.id IN (SELECT item_id FROM item_genres WHERE genre = ? COLLATE NOCASE)"
                    params.append(language.strip())
                if country and country not in ("All", "All Countries", "Country", "all"):
                    query += " AND m.id IN (SELECT item_id FROM item_countries WHERE country = ? COLLATE NOCASE)"
                    params.append(_db.normalize_country_name(country))
                if media_type and media_type not in ("all", "discover"):
                    mt = str(media_type).lower()
                    if mt == "movie":
                        query += " AND (m.media_type IN ('movie', 'collections') OR m.media_type IS NULL OR m.media_type = '')"
                    elif mt == "series":
                        query += " AND (m.media_type IN ('series', 'tv', 'show') OR m.media_type IS NULL OR m.media_type = '')"
                    elif mt == "anime":
                        query += " AND (m.media_type = 'anime' OR m.media_type IS NULL OR m.media_type = '')"
                    else:
                        query += " AND m.media_type = ?"
                        params.append(mt)

            if sort_mode == "Recent":
                query += """
                    ORDER BY COALESCE(json_extract(m.data, '$.year'), 0) DESC,
                             COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                             m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            else:
                query += """
                    ORDER BY COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                             m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            params.extend([limit, offset])
            cursor.execute(query, params)
            for row in cursor.fetchall():
                if not row or not row[0]:
                    continue
                try:
                    it = _db.json.loads(row[0])
                    if isinstance(it, dict):
                        iid = it.get("id") or it.get("imdb_id")
                        if iid and iid not in seen_ids:
                            seen_ids.add(iid)
                            items.append(it)
                except Exception:
                    pass
    except Exception as e:
        print(f"Error fetching cached items by year: {e}")
    if items:
        _db.hydrate_items_from_metadata(items, media_type=media_type)
    return items


def _normalized_search_text(value):
    normalized = unicodedata.normalize("NFKD", str(value or "").casefold())
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def _normalized_search_tokens(value):
    normalized = _normalized_search_text(value)
    return re.findall(r"[^\W_]+", normalized, flags=re.UNICODE)


def _search_text_matches(query_tokens, text, require_phrase=False):
    text_tokens = _normalized_search_tokens(text)
    if not query_tokens:
        return False
    if require_phrase and len(query_tokens) > 1:
        phrase = re.compile(
            r"(?<!\w)" + r"\W+".join(re.escape(word) for word in query_tokens) + r"(?!\w)"
        )
        if phrase.search(" ".join(text_tokens)):
            return True
    elif all(word in text_tokens for word in query_tokens):
        return True
    compact_query = "".join(query_tokens)
    if len(compact_query) <= 1:
        return False
    for start in range(len(text_tokens)):
        joined = ""
        for token in text_tokens[start:]:
            joined += token
            if joined == compact_query:
                return True
            if len(joined) >= len(compact_query):
                break
    return False


def _escape_like(value):
    return str(value or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# Virtual catalog URLs of plugin sources (custom/Nuvio plugins, legacy CloudStream).
PLUGIN_CATALOG_URL_PREFIXES = ("custom://", "nuvio://", "cloudstream://")


def get_cached_items_by_search(query, media_type=None, genre=None, year=None, sort_mode=None, limit=60, offset=0, title_only=False, language=None, country=None, exclude_plugins=False, allowed_manifest_url=None):
    """Retrieve catalog item dicts from SQLite cache matching a search keyword and optional media_type/genre/year/language/country.

    With exclude_plugins, items cached from plugin catalogs are left out, except
    those of allowed_manifest_url (the plugin catalog the user picked)."""
    if not query or not str(query).strip():
        return []
    q_str = _normalized_search_text(str(query).strip())
    q_clean_tokens = _normalized_search_tokens(q_str)
    sql_patterns = [f"%{_escape_like(q_str)}%"]
    compact_query = "".join(q_clean_tokens)
    if len(compact_query) >= 2:
        compact_pattern = f"%{_escape_like(compact_query)}%"
        if compact_pattern not in sql_patterns:
            sql_patterns.append(compact_pattern)
    if len(q_clean_tokens) >= 2:
        token_pattern = "%" + "%".join(_escape_like(token) for token in q_clean_tokens) + "%"
        if token_pattern not in sql_patterns:
            sql_patterns.append(token_pattern)
    items = []
    seen_ids = set()
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            conn.create_function("popcorn_search_normalize", 1, _normalized_search_text)
            cursor = conn.cursor()
            search_fields = ["$.title", "$.name"]
            if not title_only:
                search_fields.extend(["$.description", "$.overview", "$.genres"])
            search_clauses = []
            cond_params = []
            for field in search_fields:
                for pattern in sql_patterns:
                    search_clauses.append(
                        f"popcorn_search_normalize(json_extract(m.data, '{field}')) LIKE ? ESCAPE '\\'"
                    )
                    cond_params.append(pattern)
            search_condition = "(" + " OR ".join(search_clauses) + ")"

            effective_genre = genre
            if (not effective_genre or effective_genre in ("All", "All Genres", "Genre", "all")) and language and language not in ("All", "All Languages", "Language", "all"):
                effective_genre = language

            if effective_genre and str(effective_genre) not in ("All", "All Genres", "Genre", "all"):
                sql = f"""
                    SELECT m.data
                    FROM item_genres ig
                    JOIN metadata_cache m ON ig.item_id = m.id
                    WHERE lower(ig.genre) = lower(?)
                      AND {search_condition}
                """
                params = [effective_genre.strip()] + cond_params
                if language and language not in ("All", "All Languages", "Language", "all") and language.strip().lower() != effective_genre.strip().lower():
                    sql += " AND m.id IN (SELECT item_id FROM item_genres WHERE lower(genre) = lower(?))"
                    params.append(str(language).strip())
                if country and country not in ("All", "All Countries", "Country", "all"):
                    sql += " AND m.id IN (SELECT item_id FROM item_countries WHERE lower(country) = lower(?))"
                    params.append(_db.normalize_country_name(country))
            else:
                sql = f"""
                    SELECT m.data
                    FROM metadata_cache m
                    WHERE {search_condition}
                """
                params = list(cond_params)
                if language and language not in ("All", "All Languages", "Language", "all"):
                    sql += " AND m.id IN (SELECT item_id FROM item_genres WHERE lower(genre) = lower(?))"
                    params.append(str(language).strip())
                if country and country not in ("All", "All Countries", "Country", "all"):
                    sql += " AND m.id IN (SELECT item_id FROM item_countries WHERE lower(country) = lower(?))"
                    params.append(_db.normalize_country_name(country))

            if media_type and media_type not in ("all", "discover"):
                mt = str(media_type).lower()
                if mt == "movie":
                    sql += " AND (m.media_type IN ('movie', 'collections') OR m.media_type IS NULL OR m.media_type = '')"
                elif mt == "series":
                    sql += " AND (m.media_type IN ('series', 'tv', 'show') OR m.media_type IS NULL OR m.media_type = '')"
                elif mt == "anime":
                    sql += " AND (m.media_type = 'anime' OR m.media_type IS NULL OR m.media_type = '')"
                elif mt in ("movie_series", "movies_series", "movie+series", "movies+series"):
                    # The Discover "Movies+Series" filter searches these media
                    # types (and anime when available); don't compare their rows
                    # against the synthetic filter label itself.
                    sql += " AND (m.media_type IN ('movie', 'series', 'tv', 'show', 'anime', 'collections') OR m.media_type IS NULL OR m.media_type = '')"
                else:
                    sql += " AND m.media_type = ?"
                    params.append(mt)

            if year and str(year) not in ("All Years", "Year", "All", "all", "None"):
                yr_str = str(year).strip()
                sql += " AND (json_extract(m.data, '$.year') LIKE ?)"
                params.append(f"{yr_str}%")

            if exclude_plugins:
                plugin_cond = " OR ".join(
                    ["COALESCE(json_extract(m.data, '$.is_custom_plugin'), 0) = 1"]
                    + ["COALESCE(json_extract(m.data, '$.manifest_url'), '') LIKE ?"] * len(PLUGIN_CATALOG_URL_PREFIXES)
                )
                plugin_params = [f"{prefix}%" for prefix in PLUGIN_CATALOG_URL_PREFIXES]
                if allowed_manifest_url:
                    sql += f" AND (NOT ({plugin_cond}) OR json_extract(m.data, '$.manifest_url') = ?)"
                    params.extend(plugin_params + [str(allowed_manifest_url)])
                else:
                    sql += f" AND NOT ({plugin_cond})"
                    params.extend(plugin_params)

            if sort_mode == "Recent":
                sql += """
                    ORDER BY 
                        CASE WHEN popcorn_search_normalize(json_extract(m.data, '$.title')) LIKE ? ESCAPE '\\' OR popcorn_search_normalize(json_extract(m.data, '$.name')) LIKE ? ESCAPE '\\' THEN 0 ELSE 1 END,
                        COALESCE(json_extract(m.data, '$.year'), 0) DESC,
                        COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                        m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            else:
                sql += """
                    ORDER BY 
                        CASE WHEN popcorn_search_normalize(json_extract(m.data, '$.title')) LIKE ? ESCAPE '\\' OR popcorn_search_normalize(json_extract(m.data, '$.name')) LIKE ? ESCAPE '\\' THEN 0 ELSE 1 END,
                        COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                        m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            sql_limit = max(int(limit or 60) * 4, 250)
            params.extend([sql_patterns[0], sql_patterns[0], sql_limit, 0])
            cursor.execute(sql, params)

            def _whole_word_match(text_val, require_phrase_for_multi=False):
                if not q_clean_tokens:
                    return q_str in str(text_val or "").casefold()
                return _search_text_matches(
                    q_clean_tokens, text_val, require_phrase=require_phrase_for_multi
                )

            ranked_items = []
            # Titles that contain the query only inside a word ("ubhu" in
            # "Maatrubhumi"). Whole words come first ("man" finds Spider-Man,
            # not Romance), so these are used only when no title has the
            # query as a word.
            partial_items = []
            q_partial = compact_query if len(compact_query) >= 3 else ""

            def _partial_title_hit(text_val):
                return bool(q_partial) and q_partial in "".join(_normalized_search_tokens(text_val))

            rows = cursor.fetchall()
            row_errors = []
            for row in rows:
                if not row or not row[0]:
                    continue
                try:
                    it = _db.json.loads(row[0])
                    if isinstance(it, dict):
                        iid = it.get("id") or it.get("imdb_id")
                        if iid and iid not in seen_ids:
                            raw_title = str(it.get("title") or it.get("name") or "")
                            title_hit = _whole_word_match(raw_title, require_phrase_for_multi=False)
                            if title_only:
                                if title_hit:
                                    seen_ids.add(iid)
                                    t_tokens = _normalized_search_tokens(raw_title)
                                    if t_tokens == q_clean_tokens:
                                        rank = 0
                                    elif len(q_clean_tokens) > 1 and _search_text_matches(q_clean_tokens, raw_title, require_phrase=True):
                                        rank = 1
                                    else:
                                        rank = 2
                                    ranked_items.append((rank, it))
                                elif _partial_title_hit(raw_title):
                                    seen_ids.add(iid)
                                    partial_items.append(it)
                            else:
                                desc = str(it.get("description") or it.get("overview") or "")
                                genres = str(it.get("genres") or "")
                                if title_hit:
                                    seen_ids.add(iid)
                                    t_tokens = _normalized_search_tokens(raw_title)
                                    rank = 0 if t_tokens == q_clean_tokens else (1 if (len(q_clean_tokens) > 1 and _search_text_matches(q_clean_tokens, raw_title, require_phrase=True)) else 2)
                                    ranked_items.append((rank, it))
                                elif _whole_word_match(desc, require_phrase_for_multi=True) or _whole_word_match(genres, require_phrase_for_multi=False):
                                    seen_ids.add(iid)
                                    ranked_items.append((3, it))
                                elif _partial_title_hit(raw_title):
                                    seen_ids.add(iid)
                                    partial_items.append(it)
                except Exception as row_exc:
                    row_errors.append(row_exc)
            word_count = len(ranked_items)
            ranked_items.sort(key=lambda pair: pair[0])
            if not any(rank <= 2 for rank, _it in ranked_items):
                ranked_items += [(4, it) for it in partial_items]
            items = [pair[1] for pair in ranked_items[offset:offset + limit]]
            from .app_log import debug_log
            debug_log(
                f"local search '{query}'",
                f"{len(rows)} rows, {word_count} word matches, {len(partial_items)} part-of-word, "
                f"{len(row_errors)} row errors" + (f" (first: {row_errors[0]!r})" if row_errors else ""),
            )
    except Exception as e:
        from .app_log import debug_log
        debug_log(f"local search '{query}' failed", repr(e))
    if items:
        _db.hydrate_items_from_metadata(items, media_type=media_type)
    return items


def get_stored_networks(media_type=None):
    """Return TV network names present in permanent metadata, excluding studios."""
    names = set()
    try:
        with _db._cache_reader() as conn:
            query = "SELECT data FROM metadata_cache WHERE data IS NOT NULL AND data != ''"
            params = ()
            if media_type in ("movie", "series", "anime", "tv"):
                query += " AND media_type IN (?, ?)"
                params = ("movie", media_type) if media_type == "movie" else ("series", media_type)
            for (raw,) in conn.execute(query, params).fetchall():
                try:
                    meta = _db.json.loads(raw)
                except Exception:
                    continue
                for entity in meta.get("networks", []) or []:
                    name = entity.get("name") if isinstance(entity, dict) else entity
                    if name and str(name).strip():
                        names.add(str(name).strip())
    except Exception as e:
        print(f"Error reading stored networks: {e}")
    return sorted(names, key=str.casefold)


def get_stored_years(media_type=None, _private=False):
    """Return distinct 4-digit release years stored in item_genres (not exceeding current year).
    ``_private`` reads through a connection of its own (background scans)."""
    years = set()
    try:
        import datetime
        current_year = datetime.datetime.now().year
        with (_db._private_cache_reader() if _private else _db._cache_reader()) as conn:
            cursor = conn.cursor()
            query = "SELECT DISTINCT year FROM item_genres WHERE year IS NOT NULL AND length(year) = 4 AND year GLOB '[1-2][0-9][0-9][0-9]' AND CAST(year AS INTEGER) <= ?"
            params = [current_year]
            if media_type and media_type not in ("all", "discover"):
                if str(media_type).lower() in ("movie_series", "movies_series", "movie+series", "movies+series"):
                    query += " AND media_type IN ('movie', 'series')"
                else:
                    query += " AND media_type = ?"
                    params.append(str(media_type))
            cursor.execute(query, tuple(params))
            for row in cursor.fetchall():
                if row and row[0]:
                    y = row[0].strip()
                    if y.isdigit() and len(y) == 4 and int(y) <= current_year:
                        years.add(y)
    except Exception as e:
        print(f"Error reading stored years: {e}")
    return sorted(list(years), reverse=True)


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
