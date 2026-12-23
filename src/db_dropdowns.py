# db_dropdowns.py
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

"""Discover dropdown options (countries, years, sort, languages, genres) and their background scans and caches."""

import threading
import time


_DROPDOWN_CACHE_LOCK = threading.Lock()


_GENRES_CACHE = {}


_SORT_OPTIONS_CACHE = {}


_YEARS_CACHE = {}


_COUNTRIES_CACHE = {}


_LANGUAGES_CACHE = {}


def _clear_dropdown_caches():
    with _DROPDOWN_CACHE_LOCK:
        _GENRES_CACHE.clear()
        _SORT_OPTIONS_CACHE.clear()
        _YEARS_CACHE.clear()
        _COUNTRIES_CACHE.clear()
        _LANGUAGES_CACHE.clear()


def invalidate_dropdown_caches():
    _clear_dropdown_caches()
    with _DROPDOWN_CACHE_LOCK:
        for state in _DROPDOWN_SCANS.values():
            state["dirty"] = True


# Scans of the whole metadata cache behind the language and year dropdowns.
# They ran on the UI thread each time new metadata arrived, which at start-up
# is constantly: one language scan parses every cached item's JSON and froze
# the window for seconds. They now run on a worker; the dropdowns use the
# last answer (plus their fixed entries) and refresh when a new one differs.
_DROPDOWN_SCANS = {}


_DROPDOWN_RESCAN_SECONDS = 30.0


def _background_dropdown_scan(key, scan):
    """The last result of ``scan()`` for ``key``, None before the first one
    finishes. Starts a scan on a worker thread when none has run, or when new
    metadata arrived and the last scan is older than _DROPDOWN_RESCAN_SECONDS.
    A result that differs from the previous clears the dropdown caches and
    tells the genre listeners, which rebuild the dropdowns."""
    with _DROPDOWN_CACHE_LOCK:
        state = _DROPDOWN_SCANS.setdefault(key, {"value": None, "running": False, "at": 0.0, "dirty": True})
        value = state["value"]
        # Tests switch databases between cases: they always scan afresh.
        start = not state["running"] and (
            value is None or _db._is_testing()
            or (state["dirty"] and time.monotonic() - state["at"] >= _DROPDOWN_RESCAN_SECONDS))
        if start:
            state["running"] = True
            state["dirty"] = False

    def run():
        try:
            new = scan()
        except Exception as e:
            print(f"Error scanning dropdown values ({key}): {e}")
            new = None
        with _DROPDOWN_CACHE_LOCK:
            state["running"] = False
            state["at"] = time.monotonic()
            changed = new is not None and new != state["value"]
            if new is not None:
                state["value"] = new
        if changed:
            _clear_dropdown_caches()
            _db._notify_genre_listeners()
        return new

    if start:
        if _db._is_testing():
            # Tests read the dropdowns right after saving metadata.
            return run()
        threading.Thread(target=run, daemon=True, name=f"dropdown-scan-{key}").start()
    return value


DEFAULT_CANONICAL_COUNTRIES = [
    "United States", "United Kingdom", "India", "Japan", "South Korea",
    "France", "Germany", "Canada", "Australia", "Spain", "Italy",
    "China", "Hong Kong", "Taiwan", "Russia", "Brazil", "Mexico",
    "Sweden", "Denmark", "Norway", "Finland", "Netherlands", "Belgium",
    "Ireland", "New Zealand", "Turkey", "Poland", "Thailand",
    "Indonesia", "Philippines", "Argentina", "Colombia", "South Africa",
    "Egypt", "Nigeria", "Pakistan"
]


def _preferred_first(kind, names):
    """A copy of ``names`` with the user's own countries or languages first."""
    from . import preferred_order
    return preferred_order.countries_first(names) if kind == "countries" else preferred_order.languages_first(names)


def get_available_countries(media_type=None):
    """Return distinct canonical countries present in item_countries or fallback list."""
    mt = (media_type or "all").lower()
    with _DROPDOWN_CACHE_LOCK:
        if mt in _COUNTRIES_CACHE:
            return _preferred_first("countries", _COUNTRIES_CACHE[mt])

    countries = set(DEFAULT_CANONICAL_COUNTRIES)
    try:
        with _db._cache_reader() as conn:
            cursor = conn.cursor()
            if mt not in ("all", "discover"):
                if mt in ("movie_series", "movies_series", "movie+series", "movies+series"):
                    cursor.execute("SELECT DISTINCT country FROM item_countries WHERE country != '' AND media_type IN ('movie', 'series')")
                else:
                    cursor.execute("SELECT DISTINCT country FROM item_countries WHERE country != '' AND media_type = ?", (mt,))
            else:
                cursor.execute("SELECT DISTINCT country FROM item_countries WHERE country != ''")
            for row in cursor.fetchall():
                if row and row[0]:
                    norm = _db.normalize_country_name(row[0].strip())
                    if len(norm) > 3:  # a code no name is known for is no use
                        countries.add(norm)
    except Exception as e:
        print(f"Error reading available countries: {e}")

    priority = {
        "United States": 0, "United Kingdom": 1, "India": 2, "Japan": 3,
        "South Korea": 4, "France": 5, "Germany": 6, "Canada": 7, "Australia": 8
    }
    res = sorted(list(countries), key=lambda c: (priority.get(c, 99), c.lower()))
    with _DROPDOWN_CACHE_LOCK:
        _COUNTRIES_CACHE[mt] = list(res)
    return _preferred_first("countries", res)


def get_available_years(media_type=None):
    """Return distinct release years (stored + recent years) in descending order, capped at current year."""
    mt = (media_type or "all").lower()
    with _DROPDOWN_CACHE_LOCK:
        if mt in _YEARS_CACHE:
            return list(_YEARS_CACHE[mt])
    import datetime
    current_year = datetime.datetime.now().year
    scan_type = None if mt in ("all", "discover") else mt
    stored_years = _background_dropdown_scan(
        f"years:{scan_type or 'all'}", lambda: frozenset(_db.get_stored_years(media_type=scan_type, _private=True))) or ()
    stored_years = {y for y in stored_years if y.isdigit() and int(y) <= current_year}
    for y in range(current_year, 2014, -1):
        stored_years.add(str(y))
    res = sorted(list(stored_years), reverse=True)
    with _DROPDOWN_CACHE_LOCK:
        _YEARS_CACHE[mt] = list(res)
    return res


def get_available_sort_options(media_type=None):
    """Return options for the Sort/Year dropdown: Popular, Featured, Recent, followed by years."""
    mt = (media_type or "all").lower()
    with _DROPDOWN_CACHE_LOCK:
        if mt in _SORT_OPTIONS_CACHE:
            return list(_SORT_OPTIONS_CACHE[mt])
    opts = ["Popular", "Featured", "Recent"] + get_available_years(media_type)
    with _DROPDOWN_CACHE_LOCK:
        _SORT_OPTIONS_CACHE[mt] = list(opts)
    return opts


def get_available_languages():
    """Return canonical languages present in the local metadata DB.

    Falls back to the canonical language set so the language filter is always
    usable, even before any item metadata has been cached locally. The DB part
    comes from a background scan (_background_dropdown_scan).
    """
    with _DROPDOWN_CACHE_LOCK:
        if "all" in _LANGUAGES_CACHE:
            return _preferred_first("languages", _LANGUAGES_CACHE["all"])

    languages = set(_db.ALL_LANGUAGE_GENRES)
    languages.update(_background_dropdown_scan("languages", _db._scan_stored_languages) or ())
    result = sorted(languages, key=lambda language: (language.lower() != "english", language.lower()))
    with _DROPDOWN_CACHE_LOCK:
        _LANGUAGES_CACHE["all"] = list(result)
    return _preferred_first("languages", result)


def _scan_stored_languages():
    """Language genres found in item_genres and in cached items' language fields."""
    languages = set()
    seen = {}

    def add_language(value):
        if isinstance(value, dict):
            value = value.get("name") or value.get("id")
        if isinstance(value, list):
            for part in value:
                add_language(part)
            return
        if not isinstance(value, str):
            return
        for part in value.split(","):
            part = part.strip()
            if not part:
                continue
            if part in seen:
                continue
            normalized = _db.normalize_imdb_genre(part)
            if normalized is None and "-" in part:
                normalized = _db.normalize_imdb_genre(part.split("-", 1)[0])
            seen[part] = normalized
            if normalized and _db.is_language_genre(normalized):
                languages.add(normalized)

    with _db._private_cache_reader() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT DISTINCT genre FROM item_genres WHERE genre != ''")
        for (genre,) in cursor.fetchall():
            add_language(genre)

        # English is intentionally not duplicated into item_genres by the
        # metadata writer, so also read language fields from cached items.
        cursor.execute("SELECT DISTINCT json_extract(data, '$.language') FROM metadata_cache WHERE json_valid(data)")
        for (language,) in cursor.fetchall():
            add_language(language)
    return frozenset(languages)


def get_available_genres(media_type=None, include_years=False):
    """
    Get strict canonical narrative IMDb genres for media_type ('movie', 'series', 'anime', or 'all').
    Languages are excluded and provided separately via get_available_languages().
    """
    mt = (media_type or "all").lower()
    if mt == "anime":
        genres = list(_db.DEFAULT_ANIME_GENRES)
    elif mt in ("series", "tvshow"):
        genres = list(_db.IMDB_SERIES_GENRES)
    elif mt == "movie":
        genres = list(_db.IMDB_MOVIE_GENRES)
    else:  # all / discover
        genres = sorted(list(set(_db.IMDB_MOVIE_GENRES + _db.IMDB_SERIES_GENRES)))

    sorted_genres = sorted(list(set(genres)), key=lambda s: s.lower())

    if include_years:
        return sorted_genres, get_available_years(media_type)
    return sorted_genres


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
