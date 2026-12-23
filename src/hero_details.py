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


# Lookups for titles whose catalog sent no real backdrop (complete_items).
LOOKUP_THREADS = 3
LOOKUP_ATTEMPTS = 10
LOOKUP_SECONDS = 8

_NO_SYNOPSIS = ("No synopsis available.", "Synopsis temporarily unavailable.", "HD")
_THUMB_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})\.\w+$")


def has_backdrop(item):
    """Whether ``item`` has a picture made for a banner. Some catalogs send
    their poster, or a thumbnail of it ("...-185x278.jpg"), as background."""
    from .home_hero import hero_backdrop_url
    url = hero_backdrop_url(item)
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


def complete_items(items, limit):
    """Blocking (worker thread). Up to ``limit`` of ``items`` with a real
    backdrop: their own, the one saved by their details page, or, while there
    are too few, looked up as that page does (which saves it for next time)."""
    from . import api, database
    done, missing = [], []
    for item in items:
        if len(done) >= limit:
            return done
        if has_backdrop(item):
            done.append(item)
            continue
        saved = database.get_cached_metadata(item.get("id") or item.get("imdb_id"))
        full = with_details(item, saved)
        if full is None:
            missing.append(item)
        elif _allowed(full, saved):
            done.append(full)
    if len(done) >= limit or not missing or database._is_testing():
        return done

    queue = iter(missing[:LOOKUP_ATTEMPTS])
    lock, finished = threading.Lock(), threading.Event()
    running = [LOOKUP_THREADS]

    def work():
        try:
            while not finished.is_set():
                with lock:
                    item = next(queue, None)
                if item is None:
                    return
                try:
                    details = api.fetch_movie_details(
                        item.get("id") or item.get("imdb_id"), str(item.get("type") or "movie"),
                        title=item.get("catalog_title") or item.get("title") or item.get("name"),
                        poster=item.get("medium_cover_image") or item.get("poster"),
                        prefer_tmdb=True, expected_year=item.get("year"))
                    full = with_details(item, details)
                    if full is None or not _allowed(full, details):
                        continue
                except Exception as e:
                    print(f"[HERO] details lookup failed for {item.get('title')!r}: {e}")
                    continue
                with lock:
                    if not finished.is_set():
                        done.append(full)
                        if len(done) >= limit:
                            finished.set()
        finally:
            with lock:
                running[0] -= 1
                if running[0] == 0:
                    finished.set()

    for _i in range(LOOKUP_THREADS):
        threading.Thread(target=work, daemon=True, name="HeroLookup").start()
    finished.wait(LOOKUP_SECONDS)
    with lock:
        finished.set()  # what is still running only saves its details for next time
        return list(done)


def complete_items_async(items, limit, on_ready):
    """complete_items() on a worker thread; on_ready(items) on the main loop."""
    def worker():
        try:
            found = complete_items(items, limit)
        except Exception as e:
            print(f"[HERO] completing the banner's titles failed: {e}")
            found = []
        GLib.idle_add(lambda: on_ready(found) and False)

    threading.Thread(target=worker, daemon=True, name="HeroComplete").start()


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
