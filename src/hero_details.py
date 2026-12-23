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
