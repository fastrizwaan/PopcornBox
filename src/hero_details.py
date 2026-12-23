# hero_details.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Extra facts for the Home hero banner: runtime, age rating, release status,
IMDb rating and language.

Catalog rows only carry the basics (type, year, TMDB rating, genres), so the
rest is looked up per banner title: one TMDB details request (runtime,
status, certification, IMDb id) and, for the IMDb rating, the title's
Cinemeta entry. Both go through api._get_cached_request, which keeps the
responses on disk, so later launches fill the banner straight from cache.
"""

import re
import threading

from gi.repository import GLib

# Preferred region for the age rating: what the banner shows first.
CERT_COUNTRIES = ("US", "GB")
DETAILS_CACHE_HOURS = 24 * 7

_memo = {}
_memo_lock = threading.Lock()


def format_runtime(minutes):
    """109 -> '1h 49m', 45 -> '45m', 120 -> '2h'."""
    try:
        minutes = int(minutes)
    except (TypeError, ValueError):
        return ""
    if minutes <= 0:
        return ""
    h, m = divmod(minutes, 60)
    if not h:
        return f"{m}m"
    return f"{h}h {m}m" if m else f"{h}h"


def pick_certification(data, c_type):
    """US (else GB, else any) age rating from a TMDB details response."""
    by_country = {}
    if c_type == "tv":
        for r in (data.get("content_ratings") or {}).get("results") or []:
            if isinstance(r, dict) and r.get("rating"):
                by_country.setdefault(r.get("iso_3166_1"), str(r["rating"]).strip())
    else:
        for r in (data.get("release_dates") or {}).get("results") or []:
            if not isinstance(r, dict):
                continue
            for rd in r.get("release_dates") or []:
                cert = str((rd or {}).get("certification") or "").strip()
                if cert:
                    by_country.setdefault(r.get("iso_3166_1"), cert)
                    break
    for country in CERT_COUNTRIES:
        if by_country.get(country):
            return by_country[country]
    return next(iter(by_country.values()), "")


def _tmdb_vote(data):
    try:
        vote = float(data.get("vote_average") or 0)
    except (TypeError, ValueError):
        return ""
    return f"{vote:.1f}" if vote > 0 else ""


def parse_tmdb_details(data, c_type):
    """The banner's facts from a TMDB /movie or /tv response."""
    if not isinstance(data, dict):
        return {}
    from .tmdb_helper import tmdb_original_language
    runtime = data.get("runtime")
    if not runtime and data.get("episode_run_time"):
        runtime = (data.get("episode_run_time") or [None])[0]
    out = {
        "runtime": format_runtime(runtime),
        "runtime_min": int(runtime) if isinstance(runtime, (int, float)) and runtime > 0 else None,
        "certification": pick_certification(data, c_type),
        "status": str(data.get("status") or "").strip(),
        "imdb_id": (data.get("external_ids") or {}).get("imdb_id") or data.get("imdb_id") or "",
        "language": tmdb_original_language(data),
        "tmdb_rating": _tmdb_vote(data),
    }
    if c_type == "tv" and data.get("number_of_seasons"):
        n = int(data["number_of_seasons"])
        out["seasons"] = f"{n} Season" + ("" if n == 1 else "s")
    return {k: v for k, v in out.items() if v}


def _tmdb_ref(item):
    """(tmdb id, 'movie'|'tv') for a catalog item, when it names one. An
    explicit ``tmdb_id`` wins over a numeric catalog ``id``, which may be
    the source site's own number."""
    media = str(item.get("type") or item.get("media_type") or "movie").lower()
    c_type = "tv" if media in ("series", "tv", "anime", "tvshow") else "movie"
    for key in ("tmdb_id", "id", "raw_id"):
        value = str(item.get(key) or "")
        m = re.match(r"^(?:tmdb:)?(\d+)$", value)
        if m:
            return m.group(1), c_type
    return None, c_type


def identified(item):
    """``item`` under its title's own ids, when it is a provider's card whose
    IMDb / TMDB match is already saved (the details page's); else ``item``."""
    from . import database
    from .stream_matching import is_custom_plugin_route_id
    route = item.get("id")
    if str(item.get("imdb_id") or "").startswith("tt") or not is_custom_plugin_route_id(route):
        return item
    saved = database.get_cached_metadata(route) or {}
    tt = str(saved.get("imdb_id") or "").split(":")[0]
    tt = tt if tt.startswith("tt") else ""
    tmdb_id = str(saved.get("tmdb_id") or "")
    tmdb_id = tmdb_id if tmdb_id.isdigit() else ""
    if not tt and not tmdb_id:
        return item
    out = {**item, "id": tt or f"tmdb:{tmdb_id}", "imdb_id": tt, "tmdb_id": tmdb_id}
    if saved.get("tmdb_type") in ("movie", "tv"):
        # The card's own type may be a guess ("other").
        out["type"] = "series" if saved["tmdb_type"] == "tv" else "movie"
    if saved.get("metadata_source") == "tmdb":
        out.pop("imdbRating", None)  # TMDB's score, not IMDb's
    return out


def _memo_key(item):
    """Memo key: the same id can name a movie and a series (tmdb:1399), and a
    fuller item (one that gained TMDB / IMDb ids) deserves a new lookup."""
    tmdb_id, c_type = _tmdb_ref(item)
    # A caller's own imdbRating is taken as is (and may be TMDB's score on a
    # Home card): a caller without one must not be handed that result.
    return (c_type, str(item.get("id") or item.get("imdb_id") or item.get("title") or ""),
            str(tmdb_id or ""), str(item.get("imdb_id") or ""), str(item.get("imdbRating") or "").strip())


def known(item):
    """The facts already looked up for ``item`` this session, or {}."""
    with _memo_lock:
        return dict(_memo.get(_memo_key(item)) or {})


def fetch(item):
    """Blocking (worker thread). The banner facts for ``item``; {} if none."""
    from . import api, tmdb_helper
    key = _memo_key(item)
    with _memo_lock:
        if key in _memo:
            return dict(_memo[key])
    facts = {}
    tmdb_id, c_type = _tmdb_ref(item)
    imdb_id = str(item.get("imdb_id") or "")
    tt = next((str(v).split(":")[0] for v in (item.get("id"), item.get("imdb_id")) if str(v or "").startswith("tt")), "")
    if not tmdb_id and tt:
        imdb_id = tt
        try:
            # TMDB says whether the IMDb id is a movie or a series.
            tmdb_id, c_type = tmdb_helper.resolve_tmdb_ref(imdb_id, "series" if c_type == "tv" else "movie",
                                                           item.get("title") or item.get("name"), year=item.get("year"))
        except Exception:
            tmdb_id = None
    api_key = tmdb_helper.get_tmdb_api_key()
    if tmdb_id and api_key:
        url = (f"https://api.themoviedb.org/3/{c_type}/{tmdb_id}?api_key={api_key}"
               "&append_to_response=external_ids,release_dates,content_ratings")
        try:
            parsed = parse_tmdb_details(api._get_cached_request(url, max_age_hours=DETAILS_CACHE_HOURS,
                                                                 timeout=5.0), c_type)
            if parsed:
                facts.update(parsed)
                facts["tmdb_id"] = str(tmdb_id)
                facts["tmdb_type"] = c_type
        except Exception:
            pass
    imdb_id = facts.get("imdb_id") or imdb_id
    rating = str(item.get("imdbRating") or "").strip()
    if not rating and imdb_id.startswith("tt"):
        kind = "series" if c_type == "tv" else "movie"
        try:
            res = api._get_cached_request(f"https://v3-cinemeta.strem.io/meta/{kind}/{imdb_id}.json",
                                          max_age_hours=DETAILS_CACHE_HOURS, timeout=5.0)
            rating = str(((res or {}).get("meta") or {}).get("imdbRating") or "").strip()
        except Exception:
            rating = ""
    if rating:
        facts["imdb_rating"] = rating
    if facts:
        # Nothing found (no ids yet, or the lookups failed): ask again next time.
        with _memo_lock:
            _memo[key] = dict(facts)
    return facts


# Lookups for titles whose catalog sent no real backdrop (improve).
LOOKUP_THREADS = 3
LOOKUP_ATTEMPTS = 10

_NO_SYNOPSIS = ("No synopsis available.", "Synopsis temporarily unavailable.", "HD")
_THUMB_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})\.\w+$")


def hero_url(item):
    from .home_hero import hero_backdrop_url
    return hero_backdrop_url(item)


def has_backdrop(item):
    """Whether ``item`` has a picture made for a banner. Some catalogs send
    their poster, or a thumbnail of it ("...-185x278.jpg"), as background."""
    url = hero_url(item)
    if not url or url in (item.get("medium_cover_image"), item.get("poster")):
        return False
    size = _THUMB_SIZE_RE.search(url.split("?")[0])
    return not size or (int(size.group(1)) > int(size.group(2)) and int(size.group(1)) >= 780)


def with_details(item, details):
    """A copy of ``item`` with the artwork and facts of its details page; its
    ids stay, so it opens as the catalog's own card. None without a backdrop."""
    if not isinstance(details, dict):
        return None
    out = dict(item)
    for key in ("background", "genres", "year", "certification"):
        if details.get(key):
            out[key] = details[key]
    synopsis = details.get("description") or details.get("overview")
    if synopsis and synopsis not in _NO_SYNOPSIS:
        out["description"] = synopsis
    covers = {**out, "poster": details.get("poster") or out.get("poster")}
    return out if has_backdrop(covers) else None


def _allowed(item, details):
    """Not hidden by Kids Safe Mode or the adult filter, now its rating is known."""
    from . import api, database
    return not (database.is_adult_content_hidden() and any(
        api.is_adult_item(x) or api.is_content_filtered(x) for x in (item, details)))


def saved_version(item):
    """``item`` with the artwork its details page saved, or None."""
    from . import database
    saved = database.get_cached_metadata(item.get("id") or item.get("imdb_id"))
    full = with_details(item, saved)
    return full if full is not None and _allowed(full, saved) else None


def improve(shown, spares, on_result):
    """Blocking (worker thread). Better versions of the banner's titles that
    have no real backdrop: saved by their details page, or looked up as that
    page does (which saves them for next time). ``on_result(item, better)``
    is called as each one is found; ``better`` is one of ``spares`` when the
    title has no artwork anywhere, and None when it must not be shown."""
    from . import api, database
    todo = [it for it in shown if not has_backdrop(it)]
    if not todo:
        return
    lock = threading.Lock()
    queue, attempts = iter(todo), iter(range(LOOKUP_ATTEMPTS))
    others = []

    def resolve(item):
        """(better version or None, whether it must not be shown)"""
        if has_backdrop(item):
            return item, False
        details = database.get_cached_metadata(item.get("id") or item.get("imdb_id"))
        if with_details(item, details) is None:
            with lock:
                if next(attempts, None) is None:
                    return None, False
            details = api.fetch_movie_details(
                item.get("id") or item.get("imdb_id"), str(item.get("type") or "movie"),
                title=item.get("catalog_title") or item.get("title") or item.get("name"),
                poster=item.get("medium_cover_image") or item.get("poster"),
                prefer_tmdb=True, expected_year=item.get("year"))
        full = with_details(item, details)
        if isinstance(details, dict) and details and not _allowed(full or item, details):
            return None, True
        return full, False

    def next_spare():
        with lock:
            return others.pop(0) if others else None

    def work():
        while True:
            with lock:
                item = next(queue, None)
            if item is None:
                return
            candidate = item
            while candidate is not None:
                try:
                    better, hidden = resolve(candidate)
                except Exception as e:
                    print(f"[HERO] details lookup failed for {candidate.get('title')!r}: {e}")
                    better, hidden = None, False
                if better is not None or (hidden and candidate is item):
                    on_result(item, better)
                    break
                candidate = next_spare()

    # Spares that need no lookup go first.
    ready = [it for it in spares if has_backdrop(it) or saved_version(it) is not None]
    others = ready + [it for it in spares if not any(it is r for r in ready)]
    threads = [threading.Thread(target=work, daemon=True, name="HeroLookup")
               for _i in range(min(LOOKUP_THREADS, len(todo)))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def improve_async(shown, spares, on_result):
    """improve() on worker threads; on_result runs on the main loop."""
    from . import database
    if database._is_testing():
        return  # no network lookups from unit tests
    threading.Thread(
        target=improve, daemon=True, name="HeroImprove",
        args=(shown, spares, lambda item, better: GLib.idle_add(
            lambda: on_result(item, better) and False))).start()


def fetch_all_async(items, on_ready):
    """fetch() each item in turn on one worker thread; on_ready(item, facts)
    runs on the main loop as each one arrives."""
    from . import database
    if database._is_testing():
        return  # no network lookups from unit tests

    def worker():
        for item in items:
            facts = fetch(identified(item))
            if facts:
                GLib.idle_add(lambda it=item, f=facts: on_ready(it, f) and False)

    threading.Thread(target=worker, daemon=True, name="HeroDetails").start()
