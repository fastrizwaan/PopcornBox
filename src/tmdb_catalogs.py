# tmdb_catalogs.py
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

"""The built-in TMDb catalogs (popular/trending in the primary language, and the secondary language's): their definitions, on/off settings and pages."""

import urllib.parse
from . import database
from . import tmdb_languages


TMDB_BUILTIN_ADDON_ID = "popcornbox.catalog"


TMDB_BUILTIN_MANIFEST_URL = "builtin://popcornbox-catalog"


# The secondary-language addon (off by default, Hindi until the user picks
# another language): the main catalog's sections in that language.
# Its ids keep the "hindi" they started with, so saved settings stay valid.
TMDB_HINDI_ADDON_ID = tmdb_languages.SECONDARY_ADDON_ID


TMDB_HINDI_MANIFEST_URL = "builtin://popcornbox-hindi"


TMDB_SECONDARY_PREFIX = "hindi-"


# Not named after a language: the user picks it.
TMDB_SECONDARY_ADDON_NAME = "PopcornBox Secondary"


# Trending in one language: /trending takes no language, so /discover ranks by
# popularity what came out (movies) or aired (series) within these days.
TRENDING_WINDOW_DAYS = {"movie": 180, "tv": 30}


# Languages with many votes on TMDb, if fewer than English.
_WELL_VOTED_LANGUAGES = frozenset(("hi", "ko", "ja", "zh", "cn", "es", "fr", "de", "it", "pt", "ru", "tr"))


def _min_votes(kind, lang_code):
    """Votes a Top Rated title needs. At the general 300/100 a language such as
    Tamil has no titles at all."""
    if lang_code in ("", "en"):
        movie, series = 300, 100
    elif lang_code in _WELL_VOTED_LANGUAGES:
        movie, series = 100, 20
    else:
        movie, series = 20, 5
    return movie if kind == "movie" else series


def _catalog_key(catalog_id):
    return str(catalog_id or "").strip().lower().replace("_", "-")


def is_secondary_catalog(catalog_id):
    return _catalog_key(catalog_id).startswith(TMDB_SECONDARY_PREFIX)


def catalog_language_code(catalog_id, language=None, country=None, network=None, home_language=None):
    """The original-language code a built-in catalog is fetched in, "" for any.

    The secondary catalog is always in its own language, if it has one. The
    others are in every language, except on Home: its rows carry the primary
    language as ``home_language``, unless filtered by language, country or
    network."""
    if is_secondary_catalog(catalog_id):
        # In all languages it takes filters like the others, never the primary.
        home_language = tmdb_languages.secondary_language()
        if home_language:
            return home_language
    if language:
        return database.get_language_code(language) or ""
    if country or network:
        return ""
    return home_language or ""


def cinemeta_can_stand_in(catalog_id, home_language=None):
    """Whether Cinemeta's (mostly English) lists may replace this catalog when
    TMDb gives nothing."""
    return (home_language or "") in ("", "en") and not is_secondary_catalog(catalog_id)


def _catalog_kinds(media_type):
    mt = str(media_type or "all").strip().lower()
    if mt in ("movie", "movies", "film", "films"):
        return (("movie", "Movies"),)
    # Not "tv": in catalogs that means live channels, which TMDb has none of.
    if mt in ("series", "show", "shows", "tvshow", "tvshows"):
        return (("series", "Series"),)
    if mt in ("all", "movie_series", "movies_series", "movie+series", "movies+series", "discover", ""):
        return (("movie", "Movies"), ("series", "Series"))
    return ()


def _tmdb_catalog_entry(addon_id, addon_name, manifest_url, kind, catalog_id,
                        catalog_name, display_name, tmdb_sort):
    return {
        "_source": "tmdb_catalog",
        "addon_id": addon_id,
        "addon_name": addon_name,
        "media_type": kind,
        "catalog_id": catalog_id,
        "catalog_name": catalog_name,
        "display_name": display_name,
        "title": display_name,
        "manifest_url": manifest_url,
        "extraSupported": ["genre", "year", "language", "country", "network", "skip"],
        "tmdb_sort": tmdb_sort,
        "supports_pagination": True,
    }


# The sections of both built-in catalogs, in display order: (id, name, sort).
_SECTIONS = (
    ("popular", "Popular", "popular"),
    ("trending", "Trending", "trending"),
    ("new-on-streaming", "New on streaming", "date"),
    ("top-rated", "Top Rated", "rating"),
)


def get_default_tmdb_catalogs(media_type="all"):
    """Return the built-in TMDb movie and series catalogs in display order."""
    return [
        _tmdb_catalog_entry(
            TMDB_BUILTIN_ADDON_ID, "PopcornBox Catalog", TMDB_BUILTIN_MANIFEST_URL,
            kind, catalog_id, catalog_name, f"{catalog_name} - {label}", tmdb_sort,
        )
        for kind, label in _catalog_kinds(media_type)
        for catalog_id, catalog_name, tmdb_sort in _SECTIONS
    ]


def get_hindi_tmdb_catalogs(media_type="all"):
    """Return the secondary language's catalogs: the same sections as the main
    catalog's, movies then series."""
    language = tmdb_languages.secondary_language_name()
    return [
        _tmdb_catalog_entry(
            TMDB_HINDI_ADDON_ID, TMDB_SECONDARY_ADDON_NAME, TMDB_HINDI_MANIFEST_URL,
            # Own ids and names: Home's banner picks its source rows by them
            # and would take these rows for the main ones.
            kind, TMDB_SECONDARY_PREFIX + catalog_id, f"{language} {catalog_name}",
            f"{language} {catalog_name} - {label}", tmdb_sort,
        )
        for kind, label in _catalog_kinds(media_type)
        for catalog_id, catalog_name, tmdb_sort in _SECTIONS
    ]


def get_builtin_tmdb_catalogs(manifest_url, media_type="all"):
    """The catalogs of the built-in TMDb addon at manifest_url, if it is one."""
    if manifest_url == TMDB_BUILTIN_MANIFEST_URL:
        return get_default_tmdb_catalogs(media_type)
    if manifest_url == TMDB_HINDI_MANIFEST_URL:
        return get_hindi_tmdb_catalogs(media_type)
    return []


def builtin_catalogs_enabled(addons, addon_id, manifest_url):
    """Whether the built-in addon is installed with itself and its catalogs on."""
    addon = next((a for a in addons or []
                  if a.get("id") == addon_id or a.get("manifest_url") == manifest_url), None)
    return bool(addon and addon.get("enabled", True) and addon.get("catalogs_enabled", True))


def builtin_catalog_turned_off(addons):
    """Whether PopcornBox Catalog (TMDb) is installed but switched off.

    Missing counts as not turned off, so profiles and tests without the
    built-in addon keep the TMDb defaults.
    """
    addon = next((a for a in addons or []
                  if a.get("id") == TMDB_BUILTIN_ADDON_ID
                  or a.get("manifest_url") == TMDB_BUILTIN_MANIFEST_URL), None)
    return bool(addon) and not builtin_catalogs_enabled([addon], TMDB_BUILTIN_ADDON_ID, TMDB_BUILTIN_MANIFEST_URL)


def fetch_default_tmdb_catalog_page(
    catalog_id,
    media_type="movie",
    page=1,
    limit=50,
    region=None,
    genre=None,
    year=None,
    language=None,
    country=None,
    network=None,
    sort_by=None,
    home_language=None,
):
    """Fetch one page from the built-in TMDb Popular, Trending, Top Rated or New on streaming catalog.

    Supports filtering by genre, year, language, country, network, and sorting by sort_by.
    """
    catalog_key = _catalog_key(catalog_id).removeprefix(TMDB_SECONDARY_PREFIX)
    if catalog_key in ("new", "new-on-streaming", "new-on-streaming-movies", "new-on-streaming-series"):
        sort_mode = "streaming"
    elif catalog_key in ("top-rated", "top_rated", "toprated", "featured"):
        sort_mode = "rating"
    elif catalog_key in ("trending", "trending-movies", "trending-series"):
        sort_mode = "trending"
    elif catalog_key in ("popular", "popular-movies", "popular-series"):
        sort_mode = "popular"
    else:
        sort_mode = "popular"

    try:
        page = max(1, int(page or 1))
    except (TypeError, ValueError):
        page = 1
    if page > _th._MAX_DISCOVER_PAGES:
        return [], 0

    mt = str(media_type or "movie").strip().lower()
    if mt in ("movie", "movies", "film", "films"):
        kind, app_type = "movie", "movie"
    elif mt in ("series", "show", "shows", "tv", "tvshow", "tvshows"):
        kind, app_type = "tv", "series"
    else:
        return [], 0

    api_key = _th.get_tmdb_api_key()
    if not api_key:
        return [], 0

    lang_code = catalog_language_code(catalog_id, language, country, network, home_language)
    # Trending in the catalog's own language, with no filter that replaces it.
    recent_only = bool(sort_mode == "trending" and lang_code and not sort_by
                       and (not language or (is_secondary_catalog(catalog_id)
                                             and tmdb_languages.secondary_language())))

    from datetime import date, timedelta
    today = date.today().isoformat()
    watch_region = str(region or database.get_setting("tmdb_watch_region", "IN") or "IN").strip().upper()

    has_extra_filters = bool(genre or year or language or lang_code or country or network or sort_by)

    # Pure trending query with no extra filters can use the dedicated /trending
    # endpoint. It takes no rating filter, so Kids mode and R-Rated & 18+
    # Only ask /discover instead.
    if sort_mode == "trending" and not has_extra_filters and not _th.rating_discover_params(kind):
        url = f"https://api.themoviedb.org/3/trending/{kind}/week?api_key={api_key}&page={page}"
    else:
        sort_by_param = "popularity.desc"
        if sort_by:
            s_clean = str(sort_by).strip().lower()
            if s_clean in ("popularity", "popular"):
                sort_by_param = "popularity.desc"
            elif s_clean in ("release date", "release_date", "recent", "date", "year"):
                sort_by_param = "primary_release_date.desc" if kind == "movie" else "first_air_date.desc"
            elif s_clean in ("rating", "top rated", "top_rated", "featured"):
                sort_by_param = "vote_average.desc"
            elif s_clean in ("title", "name"):
                sort_by_param = "title.asc" if kind == "movie" else "name.asc"
        elif sort_mode == "streaming":
            sort_by_param = "primary_release_date.desc" if kind == "movie" else "first_air_date.desc"
        elif sort_mode == "rating":
            sort_by_param = "vote_average.desc"

        params = {
            "api_key": api_key,
            "include_adult": "false",
            "page": page,
            "sort_by": sort_by_param,
        }
        if _th.hide_unreleased_enabled():
            params["primary_release_date.lte" if kind == "movie" else "first_air_date.lte"] = today
        if kind == "movie":
            params["with_runtime.gte"] = _th.MIN_TMDB_MOVIE_RUNTIME_MINUTES
        if sort_mode == "streaming" and not sort_by:
            params["watch_region"] = watch_region
            params["with_watch_monetization_types"] = "flatrate|free|ads"
            if kind == "movie":
                params["region"] = watch_region
                params["with_release_type"] = "4"
        elif sort_mode == "rating" or (sort_by and str(sort_by).strip().lower() in ("rating", "top rated", "top_rated", "featured")):
            params["vote_count.gte"] = _min_votes(kind, lang_code)

        if genre:
            gid = _th._tmdb_genre_id(genre, kind)
            if gid:
                params["with_genres"] = gid
            else:
                target_kw = str(genre).strip().lower()
                kw_table = _th._TMDB_TV_KEYWORDS if kind == "tv" else _th._TMDB_EXTRA_KEYWORDS
                if target_kw in kw_table:
                    params["with_keywords"] = kw_table[target_kw]

        if recent_only and not year:
            since = (date.today() - timedelta(days=TRENDING_WINDOW_DAYS[kind])).isoformat()
            params["primary_release_date.gte" if kind == "movie" else "air_date.gte"] = since
            params["primary_release_date.lte" if kind == "movie" else "air_date.lte"] = today
            if kind == "tv" and not genre:
                params["without_genres"] = "10763,10767"  # nightly news and talk shows would fill it

        if year:
            y_str = str(year).strip()
            if y_str.isdigit() and len(y_str) == 4:
                params["primary_release_year" if kind == "movie" else "first_air_date_year"] = y_str

        if lang_code:
            params["with_original_language"] = lang_code

        if country:
            country_code = database.get_country_iso_code(country)
            if country_code:
                params["with_origin_country"] = country_code

        if network:
            folded = str(network).strip().lower()
            net_id = _th._NETWORK_TMDB_IDS.get(folded)
            watch_provider_id = _th._tmdb_india_watch_provider_id(network, kind)
            if watch_provider_id:
                params["with_watch_providers"] = watch_provider_id
                params["watch_region"] = "IN"
            elif kind == "tv" and net_id:
                params["with_networks"] = net_id
            else:
                company_id = _th._NETWORK_COMPANY_IDS.get(folded)
                if not company_id:
                    company_names = _th._NETWORK_COMPANY_SEARCH_NAMES.get(folded, (str(network).strip(),))
                    for company_name in company_names:
                        company_id = _th._search_tmdb_entity_id("company", company_name)
                        if company_id:
                            break
                if company_id:
                    params["with_companies"] = company_id
                else:
                    return [], 0

        params.update(_th.rating_discover_params(kind))
        if database.is_kids_safe_mode() and kind == "movie":
            params["without_genres"] = "27"

        url = f"https://api.themoviedb.org/3/discover/{kind}?" + urllib.parse.urlencode(params)

    page_data = {}
    # No answer at all is usually the request window refusing the slot while
    # the row's own age-rating lookups hold it, not TMDb: ask once more rather
    # than leave the row empty, unless the host has been marked offline.
    from .api import _is_host_marked_offline, _TMDB_API_HOST
    for _attempt in range(2):
        try:
            page_data = _th._get_cached_request(url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0) or {}
        except Exception:
            page_data = {}
        if page_data or _is_host_marked_offline(_TMDB_API_HOST):
            break

    try:
        total_pages = min(int(page_data.get("total_pages") or 0), _th._MAX_DISCOVER_PAGES)
    except (TypeError, ValueError):
        total_pages = 0

    # A country filter went to TMDb as with_origin_country, so every result is
    # from that country. Record it on the items: discover results carry no
    # country field, and the local country filter drops items it cannot place.
    country_tag = (
        database.normalize_country_name(country)
        if country and database.get_country_iso_code(country) else ""
    )

    items = []
    seen_ids = set()
    for entry in page_data.get("results", []) or []:
        tmdb_id = entry.get("id")
        poster_path = entry.get("poster_path")
        if not tmdb_id or not poster_path or tmdb_id in seen_ids or _th.is_hidden_unreleased(entry, today_str=today):
            continue
        if database.is_adult_content_hidden():
            from . import api
            if api.is_content_filtered(entry):
                continue
        release_date = str(entry.get("release_date") or entry.get("first_air_date") or "")
        if release_date and release_date > today:
            continue
        seen_ids.add(tmdb_id)
        title = (
            entry.get("title") or entry.get("name")
            or entry.get("original_title") or entry.get("original_name") or "Unknown"
        )
        genre_ids = [gid for gid in (entry.get("genre_ids") or []) if gid in _th.TMDB_GENRES]
        vote_average = entry.get("vote_average")
        try:
            rating = round(float(vote_average), 1) if vote_average else None
        except (TypeError, ValueError):
            rating = None
        backdrop_path = entry.get("backdrop_path")
        poster = f"https://image.tmdb.org/t/p/w300{poster_path}"
        items.append({
            "id": f"tmdb:{tmdb_id}",
            "raw_id": tmdb_id,
            # TMDb filtered this list for the rating mode in use.
            "rating_mode": database.rating_mode(),
            "title": title,
            "name": title,
            "type": app_type,
            "media_type": app_type,
            "poster": poster,
            "medium_cover_image": poster,
            "background": f"https://image.tmdb.org/t/p/w780{backdrop_path}" if backdrop_path else "",
            "year": release_date[:4] if len(release_date) >= 4 else "",
            "rating": rating,
            "vote_count": entry.get("vote_count", 0),
            "popularity": entry.get("popularity", 0.0),
            "release_date": release_date,
            "overview": (entry.get("overview") or "").strip(),
            "description": (entry.get("overview") or "").strip(),
            "country": country_tag,
            "countries": [country_tag] if country_tag else [],
            "language": database.LANGUAGE_CODE_MAP.get(str(entry.get("original_language") or "").lower()) or "",
            "genres": [_th.TMDB_GENRES[gid] for gid in genre_ids],
            "genre_ids": genre_ids,
            "original_language": entry.get("original_language") or "",
        })

    if sort_by:
        s_clean = str(sort_by).strip().lower()
        if s_clean in ("release date", "release_date", "recent", "date", "year"):
            items.sort(key=lambda item: str(item.get("release_date") or ""), reverse=True)
        elif s_clean in ("rating", "top rated", "top_rated", "featured"):
            items.sort(key=lambda item: (item.get("rating") or 0.0, item.get("vote_count", 0)), reverse=True)
        elif s_clean in ("title", "name"):
            items.sort(key=lambda item: str(item.get("title") or "").casefold())
        else:
            items.sort(key=lambda item: (item.get("popularity", 0.0), item.get("vote_count", 0)), reverse=True)
    elif sort_mode == "streaming":
        items.sort(key=lambda item: str(item.get("release_date") or ""), reverse=True)
    elif sort_mode == "rating":
        items.sort(key=lambda item: (item.get("rating") or 0.0, item.get("vote_count", 0)), reverse=True)
    else:
        items.sort(key=lambda item: (item.get("popularity", 0.0), item.get("vote_count", 0)), reverse=True)
    items = _th._apply_language_fixes(items, lang_code or None)
    return items[:limit], total_pages


# Names that tests patch on tmdb_helper (or that tmdb_helper rebinds) are looked up
# there at call time. Imported last: tmdb_helper imports this module first.
from . import tmdb_helper as _th  # noqa: E402
