# tmdb_search.py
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

"""TMDb search: titles, direct IMDb/TMDb id queries, people, and filling in movie runtimes."""

import re
import urllib.parse
import concurrent.futures
from . import database


def fetch_title_search_page(query, media_type="all", page=1, limit=50, resolve_runtimes=True):
    """Fetch one cache-first TMDb title-search page for movies and/or series.

    Search results are converted to the app's regular card shape. The caller
    controls paging so network requests happen only as the user scrolls.

    Movie runtimes (used to drop shorts) cost one paced detail request per
    movie. With ``resolve_runtimes=False`` only cached runtimes are used, so the
    page returns as soon as the search itself answers; movies left without a
    "runtime" can then be checked with ``resolve_movie_runtimes``.
    """
    query = str(query or "").strip()
    if not query:
        return [], 0
    try:
        page = max(1, int(page or 1))
    except (TypeError, ValueError):
        page = 1
    if page > _th._MAX_TITLE_SEARCH_PAGES:
        return [], 0

    mt = str(media_type or "all").strip().lower()
    if mt in ("all", "discover", "none", "", "movie_series", "movies_series", "movie+series", "movies+series"):
        kinds = [("movie", "movie"), ("tv", "series")]
    elif mt in ("movie", "movies", "film", "films"):
        kinds = [("movie", "movie")]
    elif mt in ("series", "show", "shows", "tvshow", "tvshows"):
        kinds = [("tv", "series")]
    else:
        return [], 0

    api_key = _th.get_tmdb_api_key()
    if not api_key:
        return [], 0
    urls = []
    for kind, app_type in kinds:
        params = {"api_key": api_key, "query": query, "page": page, "include_adult": "false"}
        urls.append((kind, app_type, "https://api.themoviedb.org/3/search/"
                     f"{kind}?{urllib.parse.urlencode(params)}"))

    # Search the response cache first, then request only missing URLs.
    cached, missing = [], []
    for kind, app_type, url in urls:
        try:
            data = _th._get_cached_request(url, max_age_hours=_th.METADATA_CACHE_HOURS,
                                       cache_only=True, timeout=5.0)
        except Exception:
            data = None
        if data:
            cached.append((kind, app_type, data))
        else:
            missing.append((kind, app_type, url))

    fetched = []
    if missing:
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(missing)) as executor:
                futures = [(kind, app_type, executor.submit(
                    _th._get_cached_request, url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0))
                    for kind, app_type, url in missing]
                for kind, app_type, future in futures:
                    try:
                        fetched.append((kind, app_type, future.result() or {}))
                    except Exception:
                        fetched.append((kind, app_type, {}))
        except RuntimeError:
            pass

    # TMDb's website uses a unified title search. Its multi-search can return
    # fuzzy matches that the separate movie/TV endpoints miss (for example,
    # "trublood" finding "True Blood"). Keep the focused endpoints as the
    # primary path, then try the same unified search only when they yield no
    # usable movie or TV cards.
    has_usable_title = any(
        entry.get("id") and entry.get("poster_path")
        for _kind, _app_type, data in cached + fetched
        for entry in (data or {}).get("results", []) or []
        if _kind != "multi" or entry.get("media_type") in ("movie", "tv")
    )
    if not has_usable_title and mt in ("all", "discover", "none", "", "movie_series", "movies_series", "movie+series", "movies+series"):
        params = {"api_key": api_key, "query": query, "page": page, "include_adult": "false"}
        multi_url = "https://api.themoviedb.org/3/search/multi?" + urllib.parse.urlencode(params)
        try:
            multi_data = _th._get_cached_request(
                multi_url, max_age_hours=_th.METADATA_CACHE_HOURS,
                cache_only=True, timeout=5.0,
            )
            if not multi_data:
                multi_data = _th._get_cached_request(
                    multi_url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0,
                )
        except Exception:
            multi_data = None
        if multi_data:
            fetched.append(("multi", "", multi_data))

    # TMDB's text-search payload omits runtime, so resolve movie durations in
    # parallel. Results are cached by URL; failures stay visible because their
    # duration is unknown. TV entries deliberately skip this lookup.
    movie_ids = {
        str(entry.get("id"))
        for _kind, _app_type, data in cached + fetched
        for entry in ((data or {}).get("results", []) or [])
        if entry.get("id") and (
            (_kind == "movie" and _app_type == "movie")
            or (_kind == "multi" and entry.get("media_type") == "movie")
        )
    }
    movie_runtime_by_id = {}
    if api_key and movie_ids:
        def _fetch_movie_runtime(tmdb_id):
            url = f"https://api.themoviedb.org/3/movie/{tmdb_id}?api_key={api_key}"
            try:
                detail = _th._get_cached_request(
                    url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0,
                    cache_only=not resolve_runtimes,
                ) or {}
                return tmdb_id, _th._runtime_minutes(detail.get("runtime"))
            except Exception:
                return tmdb_id, None

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(12, len(movie_ids))) as executor:
                for tmdb_id, runtime in executor.map(_fetch_movie_runtime, movie_ids):
                    if runtime is not None:
                        movie_runtime_by_id[tmdb_id] = runtime
        except RuntimeError:
            pass

    total_pages = 0
    items, seen_ids = [], set()
    for _kind, app_type, data in cached + fetched:
        try:
            total_pages = max(total_pages, int((data or {}).get("total_pages") or 0))
        except (TypeError, ValueError):
            pass
        for entry in (data or {}).get("results", []) or []:
            if _kind == "multi":
                media_kind = entry.get("media_type")
                if media_kind not in ("movie", "tv"):
                    continue
                app_type = "movie" if media_kind == "movie" else "series"
            tmdb_id = entry.get("id")
            poster_path = entry.get("poster_path")
            if not tmdb_id or not poster_path:
                continue
            runtime = movie_runtime_by_id.get(str(tmdb_id)) if app_type == "movie" else None
            if runtime is not None and runtime < _th.MIN_TMDB_MOVIE_RUNTIME_MINUTES:
                continue
            item_id = f"tmdb:{tmdb_id}"
            if item_id in seen_ids:
                continue
            seen_ids.add(item_id)
            title = (entry.get("title") or entry.get("name") or
                     entry.get("original_title") or entry.get("original_name") or "Unknown")
            release_date = entry.get("release_date") or entry.get("first_air_date") or ""
            backdrop_path = entry.get("backdrop_path")
            genre_ids = [gid for gid in (entry.get("genre_ids") or []) if gid in _th.TMDB_GENRES]
            rating = entry.get("vote_average")
            poster = f"https://image.tmdb.org/t/p/w300{poster_path}"
            items.append({
                "id": item_id, "raw_id": tmdb_id, "title": title, "name": title,
                "type": app_type, "media_type": app_type,
                "poster": poster, "medium_cover_image": poster,
                "background": f"https://image.tmdb.org/t/p/w780{backdrop_path}" if backdrop_path else "",
                "year": release_date[:4] if len(release_date) >= 4 else "",
                "rating": round(float(rating), 1) if rating else None,
                "vote_count": entry.get("vote_count", 0), "popularity": entry.get("popularity", 0.0),
                "release_date": release_date, "overview": (entry.get("overview") or "").strip(),
                "genres": [_th.TMDB_GENRES[gid] for gid in genre_ids], "genre_ids": genre_ids,
                "original_language": entry.get("original_language") or "",
                "language": database.LANGUAGE_CODE_MAP.get(str(entry.get("original_language") or "").lower(), ""),
                **({"runtime": f"{int(runtime)} min"} if runtime is not None else {}),
            })

    q_clean = re.sub(r"[\'’]", "", query.lower()).strip()
    q_words = re.findall(r"\w+", q_clean)
    q_phrase_re = (
        re.compile(r"(?<!\w)" + r"\W+".join(re.escape(w) for w in q_words) + r"(?!\w)")
        if len(q_words) >= 2
        else None
    )

    def _tmdb_search_rank(item):
        t_clean = re.sub(r"[\'’]", "", str(item.get("title") or "").lower()).strip()
        t_words = re.findall(r"\w+", t_clean)
        if t_words == q_words:
            tier = 0
        elif q_phrase_re and q_phrase_re.search(t_clean):
            tier = 1
        elif q_words and all(re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", t_clean) for w in q_words):
            tier = 2
        else:
            tier = 3
        return (tier, -float(item.get("popularity") or 0.0))

    items.sort(key=_tmdb_search_rank)
    return items[:limit], min(total_pages, _th._MAX_TITLE_SEARCH_PAGES)


_IMDB_ID_RE = re.compile(r"(?:^|imdb\.com/(?:[a-z]{2}/)?title/)(tt\d{5,10})\b", re.I)


_TMDB_URL_RE = re.compile(r"themoviedb\.org/(movie|tv)/(\d+)", re.I)


_TMDB_ID_RE = re.compile(r"^tmdb[:\s]+(?:(movie|tv|series)[:\s]+)?(\d+)$", re.I)


def parse_direct_id_query(query):
    """A search for one title by id, like Stremio's: an IMDb id or IMDb URL,
    a TMDb URL, or "tmdb:<id>" / "tmdb:movie:<id>" / "tmdb:tv:<id>".

    Returns ("imdb", "tt…", None), ("tmdb", "<id>", "movie"|"tv"|None), or
    None for an ordinary text search. A bare number is not an id: "1917"
    and "300" are titles.
    """
    q = str(query or "").strip()
    if not q:
        return None
    m = _TMDB_URL_RE.search(q)
    if m:
        return ("tmdb", m.group(2), m.group(1).lower())
    m = _TMDB_ID_RE.match(q)
    if m:
        kind = (m.group(1) or "").lower() or None
        return ("tmdb", m.group(2), "tv" if kind == "series" else kind)
    m = _IMDB_ID_RE.search(q)
    if m and (q.lower().startswith("tt") or "imdb.com" in q.lower()):
        return ("imdb", m.group(1).lower(), None)
    return None


def _tmdb_card_from_details(data, kind):
    """App card for a TMDb movie or TV details response."""
    if not isinstance(data, dict) or not data.get("id"):
        return None
    app_type = "series" if kind == "tv" else "movie"
    title = (data.get("title") or data.get("name") or data.get("original_title")
             or data.get("original_name") or "Unknown")
    release_date = data.get("release_date") or data.get("first_air_date") or ""
    poster_path = data.get("poster_path")
    backdrop_path = data.get("backdrop_path")
    poster = f"https://image.tmdb.org/t/p/w300{poster_path}" if poster_path else ""
    genres = [g.get("name") for g in (data.get("genres") or []) if isinstance(g, dict) and g.get("name")]
    rating = data.get("vote_average")
    imdb_id = data.get("imdb_id") or (data.get("external_ids") or {}).get("imdb_id")
    card = {
        "id": f"tmdb:{data['id']}", "raw_id": data["id"], "title": title, "name": title,
        "type": app_type, "media_type": app_type,
        "poster": poster, "medium_cover_image": poster,
        "background": f"https://image.tmdb.org/t/p/w780{backdrop_path}" if backdrop_path else "",
        "year": release_date[:4] if len(release_date) >= 4 else "",
        "rating": round(float(rating), 1) if rating else None,
        "vote_count": data.get("vote_count", 0), "popularity": data.get("popularity", 0.0),
        "release_date": release_date, "overview": (data.get("overview") or "").strip(),
        "genres": genres,
        "original_language": data.get("original_language") or "",
        "language": database.LANGUAGE_CODE_MAP.get(str(data.get("original_language") or "").lower(), ""),
    }
    if imdb_id:
        card["imdb_id"] = imdb_id
    return card


def fetch_direct_id_items(query):
    """Cards for a search that names one title by IMDb or TMDb id or URL
    (see parse_direct_id_query); [] when the id is unknown or not an id."""
    parsed = parse_direct_id_query(query)
    api_key = _th.get_tmdb_api_key()
    if not parsed or not api_key:
        return []
    source, ident, kind = parsed
    if source == "imdb":
        tmdb_id, found_kind = _th.find_tmdb_by_imdb(ident, "movie")
        if not tmdb_id:
            return []
        targets = [(tmdb_id, found_kind)]
    else:
        # A bare TMDb id names a movie and a show alike: offer both.
        targets = [(ident, kind)] if kind else [(ident, "movie"), (ident, "tv")]
    items = []
    for tmdb_id, t_kind in targets:
        try:
            url = (f"https://api.themoviedb.org/3/{t_kind}/{tmdb_id}"
                   f"?api_key={api_key}&append_to_response=external_ids")
            data = _th._get_cached_request(url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0)
        except Exception:
            data = None
        card = _tmdb_card_from_details(data, t_kind)
        if card:
            if source == "imdb" and not card.get("imdb_id"):
                card["imdb_id"] = ident
            items.append(card)
    return items


def _person_word_matches(q_word, n_words, allow_prefix=False):
    """A typed word names a word of the person's name: equal, one slip away
    ("reaves" for Reeves), or, for the word still being typed after a first
    one, the start of it ("keanu reev")."""
    import difflib
    for n in n_words:
        if q_word == n:
            return True
        if allow_prefix and len(q_word) >= 3 and n.startswith(q_word):
            return True
        if len(q_word) >= 4 and difflib.SequenceMatcher(None, q_word, n).ratio() >= 0.8:
            return True
    return False


def _person_name_matches(query, name):
    """True when every word of the query names a word of the person's name."""
    q_words = re.findall(r"\w+", str(query or "").casefold())
    n_words = re.findall(r"\w+", str(name or "").casefold())
    if not q_words or not n_words:
        return False
    last = len(q_words) - 1
    return all(
        _person_word_matches(w, n_words, allow_prefix=(last > 0 and i == last))
        for i, w in enumerate(q_words)
    )


# TMDb lists hundreds of near-unknown people for a common name; below this
# popularity a match is noise ("Batman", an extra called "Dark").
_MIN_PERSON_POPULARITY = 0.4


_MAX_PERSON_CARDS = 8


def _person_card(person):
    prof = person.get("profile_path")
    photo = f"https://image.tmdb.org/t/p/w300{prof}" if prof else ""
    known = [str(w.get("title") or w.get("name") or "").strip()
             for w in (person.get("known_for") or []) if isinstance(w, dict)]
    return {
        "id": f"person:{person['id']}", "person_id": person["id"],
        "title": person.get("name") or "", "name": person.get("name") or "",
        "type": "person", "media_type": "person",
        "poster": photo, "medium_cover_image": photo,
        "overview": ", ".join(k for k in known if k),
        "known_for_department": person.get("known_for_department") or "",
        "popularity": person.get("popularity", 0.0),
    }


def fetch_person_cards(query):
    """Cards (type "person") for the people a search names, best known first.

    Every word of the query must name a word of the person's name; the last
    word of a longer query may be half typed, and a word one slip away still
    counts ("keanu reaves"), retried by its first word when TMDb finds no one.
    Clicking a card opens the person's page with their whole filmography.
    """
    query = str(query or "").strip()
    api_key = _th.get_tmdb_api_key()
    if not query or not api_key or parse_direct_id_query(query):
        return []

    def _search(text):
        params = urllib.parse.urlencode({"api_key": api_key, "query": text, "include_adult": "false"})
        try:
            data = _th._get_cached_request(f"https://api.themoviedb.org/3/search/person?{params}",
                                       max_age_hours=24, timeout=5.0)
        except Exception:
            data = None
        return [p for p in ((data or {}).get("results") or []) if isinstance(p, dict) and p.get("id")]

    q_words = re.findall(r"\w+", query.casefold())
    results = _search(query)
    if not results and len(q_words) >= 2:
        results = _search(q_words[0])
    people = [
        p for p in results
        if _person_name_matches(query, p.get("name"))
        and float(p.get("popularity") or 0.0) >= _MIN_PERSON_POPULARITY
        and p.get("profile_path")
    ]
    people.sort(key=lambda p: float(p.get("popularity") or 0.0), reverse=True)
    return [_person_card(p) for p in people[:_MAX_PERSON_CARDS]]


def resolve_movie_runtimes(tmdb_ids, is_cancelled=None):
    """Fetch movie runtimes (minutes) by TMDb id through the polite window.

    Meant for a background thread: requests stay paced per host, and the
    remaining ones are skipped once ``is_cancelled()`` turns true. Returns
    ``(runtimes, complete)``, where ``runtimes`` maps each id string to its
    runtime or None when TMDb has none, and ``complete`` says every id was tried.
    """
    ids = [str(i) for i in dict.fromkeys(tmdb_ids or []) if i]
    api_key = _th.get_tmdb_api_key()
    if not ids or not api_key:
        return {}, not ids

    def _cancelled():
        return bool(is_cancelled and is_cancelled())

    def _one(tmdb_id):
        if _cancelled():
            return tmdb_id, None, False
        url = f"https://api.themoviedb.org/3/movie/{tmdb_id}?api_key={api_key}"
        try:
            detail = _th._get_cached_request(
                url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0,
                is_cancelled=is_cancelled,
            ) or {}
        except Exception:
            return tmdb_id, None, True
        return tmdb_id, _th._runtime_minutes(detail.get("runtime")), True

    runtimes, complete = {}, True
    try:
        # The catalog window admits three requests per host at a time, so more
        # workers would only queue inside it.
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(ids))) as executor:
            from .api import carry_request_priority
            for tmdb_id, runtime, tried in executor.map(carry_request_priority(_one), ids):
                if tried:
                    runtimes[tmdb_id] = runtime
                else:
                    complete = False
    except RuntimeError:
        complete = False
    return runtimes, complete and not _cancelled()


# Names that tests patch on tmdb_helper (or that tmdb_helper rebinds) are looked up
# there at call time. Imported last: tmdb_helper imports this module first.
from . import tmdb_helper as _th  # noqa: E402
