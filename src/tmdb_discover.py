# tmdb_discover.py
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

"""TMDb discovery by network, streaming provider, country and genre."""

import urllib.parse
import concurrent.futures
from . import database, tmdb_networks


_NETWORK_COMPANY_SEARCH_NAMES = {
    "amazon prime": ("Amazon Studios", "Amazon MGM Studios"),
    "amazon prime video": ("Amazon Studios", "Amazon MGM Studios"),
    "apple tv+": ("Apple Studios", "Apple Original Films"),
    "disney+": ("Walt Disney Pictures", "Disney"),
    "hbo": ("HBO Films", "HBO"),
    "bbc": ("BBC Films", "BBC Studios"),
    "amazon mx player": ("Amazon MX Player", "Amazon MiniTV"),
    "mx player": ("MX Player",),
    "eros now": ("Eros Now", "Eros International"),
    "chaupal": ("Chaupal", "Bosna Digital Entertainment"),
}


# TMDb network IDs avoid ambiguous text matching for the Network dropdown.
_NETWORK_TMDB_IDS = {
    "netflix": 213,
    "amazon prime": 1024,
    "amazon prime video": 1024,
    "hbo": 49,
    "apple tv+": 2552,
    "disney+": 2739,
    "hulu": 453,
    "paramount+": 4330,
    "peacock": 3353,
    "bbc": 4,
    "showtime": 67,
    "starz": 318,
    "amazon mx player": 7774,
    "mx player": 2964,
    "eros now": 2716,
}


_NETWORK_COMPANY_IDS = {
    "netflix": 178464,
    "amazon prime": 20580,
    "amazon prime video": 20580,
    "hbo": 7429,
    "apple tv+": 194232,
    "disney+": 2,
}


# Indian OTT catalogs are availability catalogs, not production-network catalogs.
# Resolve these names against TMDb's regional watch-provider lists so provider IDs
# can change without confusing an OTT service with a TV network or studio.
_INDIA_WATCH_PROVIDER_ALIASES = {
    "jiohotstar": ("JioHotstar", "Jio Hotstar", "Disney+ Hotstar", "Hotstar"),
    "zee5": ("ZEE5", "Zee5"),
    "sonyliv": ("SonyLIV", "Sony Liv", "SonyLIV Amazon Channel"),
    "sun nxt": ("Sun Nxt", "Sun NXT"),
    "aha": ("aha", "aha Video"),
    "hoichoi": ("hoichoi", "Hoichoi"),
    "lionsgate play": ("Lionsgate Play",),
    "manoramamax": ("ManoramaMAX", "Manorama Max"),
    "chaupal": ("Chaupal",),
    "hungama play": ("Hungama Play", "Hungama"),
}


def _tmdb_india_watch_provider_id(network_name, media_type):
    """Resolve an Indian OTT provider by current TMDb name for movie or TV."""
    aliases = _INDIA_WATCH_PROVIDER_ALIASES.get(str(network_name or "").casefold().strip())
    if not aliases:
        return None
    api_key = _th.get_tmdb_api_key()
    if not api_key:
        return None
    kind = "tv" if str(media_type or "").lower() in ("tv", "series", "anime", "tvshow") else "movie"
    params = urllib.parse.urlencode({"api_key": api_key, "watch_region": "IN", "language": "en-US"})
    payload = _th._get_cached_request(
        f"https://api.themoviedb.org/3/watch/providers/{kind}?{params}",
        max_age_hours=24,
        timeout=5.0,
    ) or {}
    wanted = {str(alias).casefold().strip() for alias in aliases}
    for provider in payload.get("results") or []:
        name = str(provider.get("provider_name") or "").casefold().strip()
        if name in wanted and provider.get("provider_id"):
            return int(provider["provider_id"])
    return None


def is_india_watch_provider(network_name):
    """Whether a dropdown option is resolved as an India OTT availability provider."""
    return str(network_name or "").casefold().strip() in _INDIA_WATCH_PROVIDER_ALIASES


def _search_tmdb_entity_id(kind, query):
    api_key = _th.get_tmdb_api_key()
    if not api_key or not query:
        return None
    params = urllib.parse.urlencode({"api_key": api_key, "query": query})
    payload = _th._get_cached_request(
        f"https://api.themoviedb.org/3/search/{kind}?{params}",
        max_age_hours=_th.METADATA_CACHE_HOURS,
        timeout=5.0,
    ) or {}
    results = payload.get("results") or []
    query_folded = query.casefold().strip()
    for result in results:
        name = str(result.get("name") or "").casefold().strip()
        if name == query_folded and result.get("id"):
            return int(result["id"])
    return int(results[0]["id"]) if results and results[0].get("id") else None


def network_filter_ids(network_name, films=True):
    """(TV network ids for with_networks, company id for with_companies) of a
    Network filter entry; None for what it has not. ``films=False`` skips the
    company search of networks that have ids for their series."""
    folded = str(network_name or "").casefold().strip()
    listed = tmdb_networks.find(folded)
    if listed:
        return listed.ids, _company_of_network(listed) if films else None
    network_id = _NETWORK_TMDB_IDS.get(folded)
    company_id = _NETWORK_COMPANY_IDS.get(folded)
    if not company_id and (not is_india_watch_provider(folded) or folded in _NETWORK_COMPANY_SEARCH_NAMES):
        for company_name in _NETWORK_COMPANY_SEARCH_NAMES.get(folded, (str(network_name).strip(),)):
            company_id = _search_tmdb_entity_id("company", company_name)
            if company_id:
                break
    return network_id, company_id


def _company_of_network(network):
    """The production company with exactly the network's name and country, or
    None: a near match would list another company's films."""
    api_key = _th.get_tmdb_api_key()
    params = urllib.parse.urlencode({"api_key": api_key, "query": network.name})
    payload = _th._get_cached_request(
        f"https://api.themoviedb.org/3/search/company?{params}",
        max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0) or {}
    for result in payload.get("results") or []:
        if (str(result.get("name") or "").casefold().strip() == network.name.casefold()
                and (result.get("origin_country") or "") == network.country and result.get("id")):
            return int(result["id"])
    return None


def fetch_network_catalog_page(network_name, media_type="all", page=1, limit=36,
                              genre=None, year=None, language=None, country=None,
                              sort_mode=None):
    """Fetch one network or Indian OTT provider's TMDb catalog page.

    Broadcast networks use TV-network IDs and movie-company IDs. Indian OTT
    services use availability providers for region IN. Returns ``(items, pages)``.
    """
    try:
        page = max(1, int(page or 1))
    except (TypeError, ValueError):
        page = 1
    if page > _th._MAX_NETWORK_PAGES:
        return [], 0

    api_key = _th.get_tmdb_api_key()
    if not api_key or not network_name:
        return [], 0

    name = str(network_name).strip()
    use_watch_provider = is_india_watch_provider(name)

    mt = str(media_type or "all").strip().lower()
    if mt in ("all", "movie_series", "movie+series", "movies_series"):
        kinds = ("movie", "tv")
    elif mt in ("movie", "movies", "film", "films"):
        kinds = ("movie",)
    elif mt in ("series", "show", "shows", "tv", "tvshow", "tvshows", "anime"):
        kinds = ("tv",)
    else:
        return [], 0
    network_id, company_id = network_filter_ids(name, films="movie" in kinds)

    from datetime import date
    today = date.today().isoformat()
    # Popular unless newest is asked for, matching Discover's default sort.
    recent_first = str(sort_mode or "").strip().lower() in ("recent", "new", "latest")
    items = []
    total_pages = 0
    for kind in kinds:
        watch_provider_id = (
            _tmdb_india_watch_provider_id(name, kind)
            if use_watch_provider else None
        )
        use_provider_for_kind = bool(use_watch_provider and watch_provider_id)
        # TV titles can be linked either to an actual network or to a company.
        # Movies only have production-company credits in Discover.
        company_filter = company_id
        tv_network_filter = network_id if kind == "tv" else None
        if not use_provider_for_kind and kind == "tv" and not tv_network_filter and not company_filter:
            continue
        if not use_provider_for_kind and kind == "movie" and not company_filter:
            continue
        params = {
            "api_key": api_key,
            "sort_by": ("first_air_date.desc" if kind == "tv" else "primary_release_date.desc") if recent_first else "popularity.desc",
            "include_adult": "false",
            "page": page,
        }
        if _th.hide_unreleased_enabled():
            params["primary_release_date.lte" if kind == "movie" else "first_air_date.lte"] = today
        if kind == "movie":
            params["with_runtime.gte"] = _th.MIN_TMDB_MOVIE_RUNTIME_MINUTES
        if use_provider_for_kind:
            params.update({
                "with_watch_providers": watch_provider_id,
                "watch_region": "IN",
            })
        else:
            if kind == "tv" and tv_network_filter:
                params["with_networks"] = tv_network_filter
            else:
                params["with_companies"] = company_filter
        genre_id = _tmdb_genre_id(genre, kind) if genre else None
        if genre_id:
            params["with_genres"] = genre_id
        elif genre:
            target_kw = str(genre).strip().lower()
            kw_table = _TMDB_TV_KEYWORDS if kind == "tv" else _TMDB_EXTRA_KEYWORDS
            if target_kw in kw_table:
                params["with_keywords"] = kw_table[target_kw]
        if year:
            params["first_air_date_year" if kind == "tv" else "primary_release_year"] = year
        if language:
            lang_code = database.get_language_code(language)
            if lang_code:
                params["with_original_language"] = lang_code
        if country:
            country_code = database.get_country_iso_code(country)
            if country_code:
                params["with_origin_country"] = country_code
        params.update(_th.rating_discover_params(kind))
        payload = _th._get_cached_request(
            f"https://api.themoviedb.org/3/discover/{kind}?{urllib.parse.urlencode(params)}",
            max_age_hours=24,
            timeout=5.0,
        ) or {}
        total_pages = max(total_pages, int(payload.get("total_pages") or 0))
        for entry in payload.get("results") or []:
            tmdb_id = entry.get("id")
            poster_path = entry.get("poster_path")
            if not tmdb_id or not poster_path:
                continue
            if _th.is_hidden_unreleased(entry, today_str=today):
                continue
            if database.is_adult_content_hidden():
                from . import api
                if api.is_content_filtered(entry):
                    continue
            title = entry.get("title") or entry.get("name") or entry.get("original_title") or entry.get("original_name") or "Unknown"
            released = entry.get("release_date") or entry.get("first_air_date") or ""
            if released and released > today:
                continue
            poster = f"https://image.tmdb.org/t/p/w300{poster_path}"
            items.append({
                "id": f"tmdb:{tmdb_id}",
                "raw_id": tmdb_id,
                # TMDb filtered this list for the rating mode in use.
                "rating_mode": database.rating_mode(),
                "title": title,
                "name": title,
                "type": "movie" if kind == "movie" else "series",
                "media_type": "movie" if kind == "movie" else "series",
                "poster": poster,
                "medium_cover_image": poster,
                "background": f"https://image.tmdb.org/t/p/w780{entry['backdrop_path']}" if entry.get("backdrop_path") else "",
                "year": released[:4] if len(released) >= 4 else "",
                "rating": round(float(entry.get("vote_average") or 0), 1),
                "vote_count": entry.get("vote_count", 0),
                "popularity": entry.get("popularity", 0.0),
                "release_date": released,
                "overview": (entry.get("overview") or "").strip(),
                "networks": ([{"id": network_id, "name": name}] if kind == "tv" and network_id and not use_provider_for_kind else []),
                "watch_providers": ([{"provider_id": watch_provider_id, "provider_name": name, "region": "IN"}] if use_provider_for_kind else []),
            })
    if recent_first:
        items.sort(key=lambda item: str(item.get("release_date") or ""), reverse=True)
    else:
        items.sort(key=lambda item: item.get("popularity", 0), reverse=True)
    items = _th._apply_language_fixes(items, database.get_language_code(language) if language else None)
    return items[:max(1, int(limit or 36))], min(total_pages, _th._MAX_NETWORK_PAGES)


_TMDB_MOVIE_GENRES = {
    28: "Action", 12: "Adventure", 16: "Animation", 35: "Comedy", 80: "Crime",
    99: "Documentary", 18: "Drama", 10751: "Family", 14: "Fantasy", 36: "History",
    27: "Horror", 10402: "Music", 9648: "Mystery", 10749: "Romance",
    878: "Science Fiction", 10770: "TV Movie", 53: "Thriller", 10752: "War",
    37: "Western",
}


_TMDB_TV_GENRES = {
    10759: "Action & Adventure", 16: "Animation", 35: "Comedy", 80: "Crime", 99: "Documentary",
    18: "Drama", 10751: "Family", 9648: "Mystery", 10765: "Sci-Fi & Fantasy",
    10766: "Soap", 10767: "Talk", 10768: "War & Politics", 10762: "Kids",
    10763: "News", 10764: "Reality", 37: "Western",
}


_TMDB_TV_KEYWORDS = {
    "musical": "4344",
    "music": "6027",
    "sport": "6075",
    "sports": "6075",
    "biography": "5565",
}


_TMDB_EXTRA_KEYWORDS = {
    "biography": "5565",
    "sport": "6075",
    "sports": "6075",
}


def _tmdb_genre_id(genre_name, kind):
    if not genre_name:
        return None
    target = str(genre_name).strip().lower()
    table = _TMDB_MOVIE_GENRES if kind == "movie" else _TMDB_TV_GENRES
    for gid, name in table.items():
        if name.lower() == target:
            return gid
    if target in ("sci-fi", "scifi", "sci fi", "science fiction"):
        return 878 if kind == "movie" else 10765
    if target in ("music", "musical") and kind == "movie":
        return 10402
    if kind == "tv":
        if target in ("action", "adventure", "action & adventure"):
            return 10759
        if target in ("fantasy", "sci-fi & fantasy"):
            return 10765
        if target in ("reality", "reality-tv", "reality tv"):
            return 10764
        if target in ("talk", "talk-show", "talk show"):
            return 10767
        if target in ("war", "politics", "war & politics"):
            return 10768
    return None


def tmdb_can_filter_genre(genre, media_type):
    """True when a TMDb discover request for ``media_type`` can filter by
    ``genre`` (a genre id or a keyword stands for it). TV has no History,
    Horror, Romance, Thriller... genre: a movie genre on a series catalog
    would come back unfiltered."""
    kind = "tv" if str(media_type or "").strip().lower() in ("series", "tv", "show", "shows", "tvshow") else "movie"
    if _tmdb_genre_id(genre, kind):
        return True
    kw_table = _TMDB_TV_KEYWORDS if kind == "tv" else _TMDB_EXTRA_KEYWORDS
    return str(genre or "").strip().lower() in kw_table


def fetch_country_catalog(country, media_type="all", genre=None, year=None,
                          sort_mode=None, language=None, limit=36, page=1):
    """Fetch country-specific titles from TMDb's discover endpoint.

    Country filtering in the catalog UI is metadata-based, and most Stremio
    addons cannot filter by country at all. TMDb can, via
    ``with_origin_country``. Returns item dicts shaped like the ones produced
    by ``fetch_company_details``, or ``[]`` when the country has no known ISO
    code or the requests fail.
    """
    items, _total_pages = _th.fetch_country_catalog_page(
        country=country, media_type=media_type, genre=genre, year=year,
        sort_mode=sort_mode, language=language, limit=limit, page=page,
    )
    return items


def fetch_country_catalog_page(country=None, media_type="all", genre=None, year=None,
                               sort_mode=None, language=None, limit=50, page=1,
                               exclude_ids=None):
    """One TMDb discover page for a country and/or an original language.

    Returns ``(items, total_pages)``. The deeper pages are what turn a country or
    language selection into a real browse instead of a single page of results,
    and each one costs a request per media type, so the caller only asks for the
    next page when the user reaches the bottom.
    """
    try:
        page = max(1, int(page or 1))
    except (TypeError, ValueError):
        page = 1
    if page > _th._MAX_DISCOVER_PAGES:
        return [], 0

    iso = database.get_country_iso_code(country) if country else None
    api_key = _th.get_tmdb_api_key()
    if not api_key:
        return [], 0

    mt = str(media_type or "all").strip().lower()
    if mt in ("all", "discover", "none", "", "movie_series", "movies_series", "movie+series", "movies+series"):
        kinds = ["movie", "tv"]
    elif mt in ("movie", "movies", "film", "films"):
        kinds = ["movie"]
    elif mt in ("series", "show", "shows", "tvshow", "tvshows"):
        kinds = ["tv"]
    else:
        return [], 0

    lang_code = database.get_language_code(language) if language else None
    if genre and not lang_code and database.is_language_genre(genre):
        lang_code = database.get_language_code(genre)
        genre = None
    if not iso and not lang_code:
        return [], 0

    country_name = (database.normalize_country_name(country) or str(country).strip()) if country else None
    language_name = language or (database.LANGUAGE_CODE_MAP.get(lang_code) if lang_code else None)
    skip_ids = set(exclude_ids or ())

    from datetime import date
    today = date.today().isoformat()
    # Popular unless newest is asked for, matching Discover's default sort.
    recent_first = str(sort_mode or "").strip().lower() in ("recent", "new", "latest")

    def _sort_by(kind):
        if recent_first:
            return "primary_release_date.desc" if kind == "movie" else "first_air_date.desc"
        if sort_mode == "Featured":
            return "vote_average.desc"
        return "popularity.desc"

    def _url(kind, origin_lang=None):
        params = {
            "api_key": api_key,
            "sort_by": _sort_by(kind),
            "include_adult": "false",
            "page": page,
        }
        if _th.hide_unreleased_enabled():
            params["primary_release_date.lte" if kind == "movie" else "first_air_date.lte"] = today
        if kind == "movie":
            params["with_runtime.gte"] = _th.MIN_TMDB_MOVIE_RUNTIME_MINUTES
        if iso and not origin_lang:
            params["with_origin_country"] = iso
            if lang_code:
                params["with_original_language"] = lang_code
        else:
            # Language-only request: with_origin_country AND with_original_language
            # would drop the titles that omit the country field entirely, which is
            # exactly the gap this fan-out exists to fill.
            params["with_original_language"] = origin_lang or lang_code
        gid = _tmdb_genre_id(genre, kind)
        if gid:
            params["with_genres"] = gid
        elif genre:
            target_kw = str(genre).strip().lower()
            kw_table = _TMDB_TV_KEYWORDS if kind == "tv" else _TMDB_EXTRA_KEYWORDS
            if target_kw in kw_table:
                params["with_keywords"] = kw_table[target_kw]
        if year and str(year).strip().isdigit():
            params["primary_release_year" if kind == "movie" else "first_air_date_year"] = str(year).strip()
        if sort_mode == "Featured":
            params["vote_count.gte"] = 100
        params.update(_th.rating_discover_params(kind))
        return f"https://api.themoviedb.org/3/discover/{kind}?" + urllib.parse.urlencode(params)

    # Countries whose cinema spans several languages (India, Pakistan, Nigeria)
    # label titles per language instead of per origin country, so a handful of
    # extra language-wide pages is what actually fills the grid. Cached forever
    # upstream, and each filter combination only pays for it once. Deeper pages
    # stay on the primary query so scrolling never multiplies the requests.
    fanout_langs = [] if (lang_code or page > 1 or not iso) else database.get_fetch_languages(country)[:_th._MAX_COUNTRY_LANG_PAGES]
    requests = [(kind, _url(kind)) for kind in kinds]
    requests += [(kind, _url(kind, lang)) for lang in fanout_langs for kind in kinds]

    # Cached pages answer first and cost nothing. Read every URL through the
    # cache before asking for anything, then fetch only the pages this filter does
    # not already have: a filter the user has browsed fills the row from disk
    # without opening a single request. The final item order follows the selected
    # sort mode (newest release date by default); reading cache first only avoids
    # a request and does not change the ordering.
    cached_pages = []
    missing = []
    for kind, url in requests:
        try:
            page_data = _th._get_cached_request(
                url, max_age_hours=_th.METADATA_CACHE_HOURS, cache_only=True, timeout=5.0)
        except Exception:
            page_data = None
        if page_data:
            cached_pages.append((kind, page_data))
        else:
            missing.append((kind, url))

    fetched_pages = []
    if missing:
        try:
            # TMDb answers one filter with up to eight discover URLs. api.py lets a
            # host keep three requests in flight and paces their starts, so the pool
            # is sized to that window: enough to finish the fan-out inside the
            # discover batch deadline, never more than the window allows, and the
            # two primary URLs are submitted first so they take the first slots.
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(missing))) as executor:
                futures = [
                    (kind, executor.submit(
                        _th._get_cached_request, url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0))
                    for kind, url in missing]
                for kind, future in futures:
                    try:
                        fetched_pages.append((kind, future.result() or {}))
                    except Exception:
                        fetched_pages.append((kind, {}))
        except RuntimeError:
            pass

    raw = {}
    for kind, page_data in cached_pages + fetched_pages:
        raw.setdefault(kind, []).append(page_data)

    total_pages = 0
    for pages in raw.values():
        for page_data in pages:
            try:
                total_pages = max(total_pages, int((page_data or {}).get("total_pages") or 0))
            except (TypeError, ValueError):
                continue
    total_pages = min(total_pages, _th._MAX_DISCOVER_PAGES)

    items = []
    seen_ids = set()
    for kind in kinds:
        app_type = "movie" if kind == "movie" else "series"
        for page_data in (raw.get(kind) or []):
            for entry in (page_data or {}).get("results", []) or []:
                mid = entry.get("id")
                poster_path = entry.get("poster_path")
                if not mid or not poster_path or mid in seen_ids:
                    continue
                if skip_ids and f"tmdb:{mid}" in skip_ids:
                    continue
                if _th.is_hidden_unreleased(entry, today_str=today):
                    continue
                if database.is_adult_content_hidden():
                    from . import api
                    if api.is_content_filtered(entry):
                        continue
                rel_date = entry.get("release_date") or entry.get("first_air_date") or ""
                if rel_date and rel_date > today:
                    continue
                seen_ids.add(mid)
                title = (
                    entry.get("title") or entry.get("name")
                    or entry.get("original_title") or entry.get("original_name")
                    or "Unknown"
                )
                year_str = rel_date[:4] if len(rel_date) >= 4 else ""
                poster = f"https://image.tmdb.org/t/p/w300{poster_path}"
                backdrop_path = entry.get("backdrop_path")
                genre_ids = [g for g in (entry.get("genre_ids") or []) if g in _th.TMDB_GENRES]
                vote_average = entry.get("vote_average")
                item_genres = [_th.TMDB_GENRES[g] for g in genre_ids]
                if genre and str(genre).strip():
                    target_kw = str(genre).strip().lower()
                    kw_table = _TMDB_TV_KEYWORDS if kind == "tv" else _TMDB_EXTRA_KEYWORDS
                    if target_kw in kw_table and not _tmdb_genre_id(genre, kind):
                        norm_g = database.normalize_imdb_genre(genre, media_type=app_type)
                        if norm_g and norm_g not in item_genres:
                            item_genres.append(norm_g)
                items.append({
                    "id": f"tmdb:{mid}",
                    "raw_id": mid,
                    # TMDb filtered this list for the rating mode in use.
                    "rating_mode": database.rating_mode(),
                    "title": title,
                    "name": title,
                    "type": app_type,
                    "media_type": app_type,
                    "poster": poster,
                    "medium_cover_image": poster,
                    "background": f"https://image.tmdb.org/t/p/w780{backdrop_path}" if backdrop_path else "",
                    "year": year_str,
                    "rating": round(float(vote_average), 1) if vote_average else None,
                    "vote_count": entry.get("vote_count", 0),
                    "popularity": entry.get("popularity", 0.0),
                    "release_date": rel_date,
                    "overview": (entry.get("overview") or "").strip(),
                    "country": country_name or "",
                    "countries": [country_name] if country_name else [],
                    "language": database.LANGUAGE_CODE_MAP.get(str(entry.get("original_language") or "").lower()) or language_name or "",
                    "genres": item_genres,
                    "genre_ids": genre_ids,
                    "original_language": entry.get("original_language") or "",
                })

    if recent_first:
        items.sort(key=lambda it: str(it.get("release_date") or ""), reverse=True)
    else:
        items.sort(key=lambda it: (it.get("popularity", 0.0), it.get("vote_count", 0)), reverse=True)
    items = _th._apply_language_fixes(items, lang_code)
    return items[:limit], total_pages


# Names that tests patch on tmdb_helper (or that tmdb_helper rebinds) are looked up
# there at call time. Imported last: tmdb_helper imports this module first.
from . import tmdb_helper as _th  # noqa: E402
