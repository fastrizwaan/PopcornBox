# api_routes.py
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

"""Which addon owns an item's route, alternative titles, and route-owner metadata for series and movies."""

import urllib.request
import urllib.parse
import urllib.error
import time
from . import database
from . import tmdb_helper
import concurrent.futures
import threading
import re
import unicodedata
from .stream_matching import clean_media_title


# Id schemes many addons share: an addon listing one of these does not own
# the title behind it.
_SHARED_ID_PREFIXES = ("tt", "imdb", "tmdb", "tvdb", "kitsu", "mal", "anilist", "anidb", "tvmaze", "trakt")
_SHARED_ID_RE = re.compile(r"(?:tt\d*|(?:" + "|".join(_SHARED_ID_PREFIXES[1:]) + r")(?::.*)?)$", re.IGNORECASE | re.DOTALL)


def addon_owns_item_id(addon, item_id):
    """True when `item_id` uses an id prefix only this addon issues (e.g.
    "abc:"). Its streams for that id are the opened card's own,
    whatever the host calls the files."""
    if not isinstance(addon, dict) or not isinstance(item_id, str):
        return False
    for prefix in declared_id_prefixes(addon):
        if _is_shared_id(prefix) or not item_id.startswith(prefix):
            continue
        # "oa" is as clear as "oa:" when the id goes on with a separator.
        if len(prefix) >= 3 or (len(prefix) == 2 and item_id[2:3] in tuple(":-_")):
            return True
    return False


def declared_id_prefixes(addon):
    """Every id prefix an addon's manifest names: for the whole addon, or
    for its "meta" and "stream" resources only."""
    entries = [addon, *(r for r in addon.get("resources") or []
                        if isinstance(r, dict) and r.get("name") in ("meta", "stream"))]
    return [p for entry in entries for p in entry.get("idPrefixes") or [] if isinstance(p, str)]


def _is_shared_id(value):
    """Whether an id, or an id prefix, is of a scheme many addons share:
    "tt", "tt0187634", "tmdb:"."""
    return bool(_SHARED_ID_RE.match(str(value).strip()))


def answers_for_own_id(addon, item_id):
    """True when a Stremio addon was asked with an id that only its own
    catalog can have given: one with its prefix, or, for an addon that names
    no prefixes, any id outside the shared schemes ("city-one")."""
    if not isinstance(addon, dict) or not isinstance(item_id, str) or not item_id:
        return False
    if addon_owns_item_id(addon, item_id):
        return True
    if not addon.get("manifest_url") or addon.get("raw_id") or _is_shared_id(item_id):
        return False
    prefixes = declared_id_prefixes(addon)
    return not prefixes or any(item_id.startswith(p) for p in prefixes if p)


def card_route_id(item_id):
    """`item_id` when it is a card's own route: a plugin's, or an id that an
    installed addon issues ("abc-55"). None for an id of a shared scheme."""
    if _api.is_custom_plugin_route_id(item_id):
        return item_id
    owned = any(addon_owns_item_id(a, item_id) for a in database.get_addons() if a.get("enabled", True))
    return item_id if owned else None


def route_owner_own_id(route_id, season=None, episode=None):
    """The id to ask the addon that owns `route_id` with: the card id itself,
    or for an episode the matching id from the addon's own episode list
    ("abc:<base64 of '...|1|1'>"). An entry without any episode list (a post
    holding whole seasons as one file) is asked with the card id; the season
    and episode are then checked on the streams' names. None when there is
    a list without this episode, or the addon's details could not be read."""
    if not isinstance(route_id, str) or not route_id:
        return None
    if season is None or episode is None:
        return route_id
    meta = _api._route_owner_addon_meta(route_id, "series") or {}
    if meta and not _has_numbered_episodes(meta):
        return route_id

    def listed(entry):
        for video in (entry or {}).get("videos") or []:
            try:
                if int(video.get("season")) == int(season) and int(video.get("episode") or video.get("number")) == int(episode):
                    return video.get("id") or None
            except (TypeError, ValueError):
                continue
        return None

    # Its own list first: the search for other posts' seasons asks a lot.
    return listed(meta) or (listed(_route_owner_series_meta(route_id, "series")) if meta else None)


def _has_numbered_episodes(meta):
    """True when an addon meta lists episodes with season and episode numbers."""
    for video in (meta or {}).get("videos") or []:
        if not isinstance(video, dict):
            continue
        try:
            int(video.get("season"))
            int(video.get("episode") or video.get("number"))
        except (TypeError, ValueError):
            continue
        return True
    return False


def _title_match_key(name, media_type="movie"):
    """Comparable form of a catalog name: cleaned ("Roktofolok [Hindi]" ->
    "Roktofolok"), case and punctuation dropped."""
    cleaned = clean_media_title(str(name or ""), media_type)[0] or str(name or "")
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", cleaned).casefold())


def tmdb_alternative_titles(tmdb_id, media_type="movie", limit=3):
    """Other names TMDb lists for a title ("Roktofolok": "Bloodlines", "Shraap")."""
    tmdb_id = str(tmdb_id or "").replace("tmdb:", "").split(":", 1)[0]
    if not tmdb_id.isdigit():
        return []
    kind = "tv" if media_type in ("series", "anime", "tv") else "movie"
    try:
        data = tmdb_helper._get_cached_request(
            f"https://api.themoviedb.org/3/{kind}/{tmdb_id}/alternative_titles"
            f"?api_key={tmdb_helper.get_tmdb_api_key()}") or {}
    except Exception:
        return []
    names = []
    for entry in data.get("results") or data.get("titles") or []:
        name = str((entry or {}).get("title") or "").strip()
        if name and name not in names:
            names.append(name)
    return names[:limit]


def find_addon_title_ids(addon, title, media_type="movie", year=None, season=None, episode=None,
                         limit=2, is_cancelled=None, alt_titles=None):
    """Ids `addon` lists `title` under, found by searching its own catalogs.

    Some addons answer only for their own ids ("abc:..."): asked for the
    TMDb id of "Roktofolok" they return nothing, though one of their
    catalogs has "Roktofolok [Hindi]" with streams. Entries must
    match the cleaned title exactly; a year in the entry's meta must be within
    one of `year`. For an episode, the entry's own episode id is used; an
    entry that lists no episodes serves its first one (one addon's
    "Roktofolok" plays S1E1 and has nothing for a built S1E2 id), so it is
    used for S1E1 only.

    `alt_titles` (TMDb's other names: Netflix lists "Roktofolok" as
    "Bloodlines") are searched too, but a match on one is kept only when the
    entry's meta states a year matching `year`: those names are often shared.
    """
    m_url = str(addon.get("manifest_url") or "")
    want = _title_match_key(title, "series")
    if not want or not m_url or m_url.startswith("builtin:"):
        return []
    cancelled = is_cancelled or (lambda: False)
    is_episode = season is not None and episode is not None
    req_type = "series" if is_episode or media_type in ("series", "anime") else "movie"
    query = clean_media_title(str(title), req_type)[0] or str(title)
    # name key -> search query; the title itself first.
    wanted = {want: query}
    for alt in alt_titles or []:
        key = _title_match_key(alt, "series")
        if key and key not in wanted:
            wanted[key] = clean_media_title(str(alt), req_type)[0] or str(alt)

    catalogs = []
    for c_type in dict.fromkeys((req_type, "other")):
        for cat_id in _api._get_search_catalogs_for_addon(addon, c_type, cache_only=False):
            catalogs.append((c_type, cat_id))
    if not catalogs:
        return []
    searches = [(c_type, cat_id, q) for q in wanted.values() for c_type, cat_id in catalogs]

    def _search(entry):
        c_type, cat_id, q = entry
        if cancelled():
            return []
        try:
            return _api.fetch_items(media_type=c_type, query=q, catalog_id=cat_id,
                               target_manifest_url=m_url, target_catalog_id=cat_id,
                               page=1, limit=25, title_only=True, timeout=6,
                               is_cancelled=cancelled) or []
        except Exception as e:
            print(f"[STREAM DEBUG] title search failed addon={addon.get('name')!r} catalog={cat_id!r}: {e}")
            return []

    candidates = []
    seen = set()
    # Catalog requests go through the catalog window (3 per host), so a
    # matching pool keeps this from queueing them one by one.
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        for items in pool.map(_search, searches):
            for item in items:
                item_id = str(item.get("id") or "")
                if not item_id or item_id in seen:
                    continue
                name = item.get("name") or item.get("title")
                keys = {_title_match_key(name, req_type), _title_match_key(name, "series")}
                if want in keys:
                    seen.add(item_id)
                    candidates.append((item_id, False))
                elif keys & set(wanted):
                    seen.add(item_id)
                    candidates.append((item_id, True))
    # Entries named exactly like the title before those found by another name.
    candidates.sort(key=lambda c: c[1])

    want_year = str(year or "")[:4]
    found = []
    for item_id, by_alt_title in candidates:
        if cancelled() or len(found) >= limit:
            break
        meta = _api._route_owner_addon_meta(item_id, req_type) or {}
        meta_year = re.search(r"(?:18|19|20)\d{2}", str(meta.get("year") or meta.get("releaseInfo") or ""))
        if by_alt_title and not (want_year.isdigit() and meta_year):
            print(f"[STREAM DEBUG] title search skipped id={item_id[:60]!r}: other name without a year to confirm")
            continue
        if want_year.isdigit() and meta_year and abs(int(meta_year.group(0)) - int(want_year)) > 1:
            print(f"[STREAM DEBUG] title search skipped id={item_id[:60]!r}: year {meta_year.group(0)} != {want_year}")
            continue
        if not is_episode:
            found.append(item_id)
            continue
        own = _api.route_owner_own_id(item_id, season, episode)
        if own and own != item_id:  # the entry's own id: it lists no episodes
            found.append(own)
        elif not meta.get("videos") and str(season) == "1" and str(episode) == "1":
            found.append(item_id)
    print(f"[STREAM DEBUG] title search addon={addon.get('name')!r} title={query!r} "
          f"catalogs={len(searches)} matches={len(candidates)} ids={[i[:48] for i in found]}")
    return found


def is_stand_in_title(name):
    """True for what an addon writes when it could not read a page's title."""
    return str(name or "").strip().casefold() in ("unknown", "unknown title", "untitled", "no title")


def _route_owner_addon_meta(route_id, media_type="movie"):
    """Metadata for `route_id` from the installed addon that declares its id
    prefix (e.g. "abc:"), or None.

    Ids with a colon are handled as scraper-plugin routes, which only know the
    catalog card's name. A Stremio addon behind such an id has its own meta
    with the year, so same-named films ("My Lucky Star": 2003, 2007, 2023,
    2024) are not all matched to whichever one TMDb lists first.
    """
    from . import database
    rid = str(route_id or "")
    if rid.startswith("cloudstream."):
        # A CloudStream provider's own card: its page gives name, year,
        # plot and the episode list.
        from . import cloudstream
        return cloudstream.route_meta(rid)
    if media_type in ("series", "anime", "tv"):
        from . import custom_plugins
        meta = custom_plugins.route_item_meta(rid)
        if meta:
            return meta
    for addon in database.get_addons():
        if not addon.get("enabled", True):
            continue
        if not addon_owns_item_id(addon, rid):
            continue
        if not _api.has_meta_resource(addon, item_id=rid):
            continue
        m_url = addon.get("manifest_url", "")
        if not m_url or m_url.startswith("builtin:"):
            continue
        base_url = m_url.rsplit("manifest.json", 1)[0] if "manifest.json" in m_url else m_url
        if not base_url.endswith("/"):
            base_url += "/"
        types = [media_type] + [t for t in (addon.get("types") or []) if t != media_type]
        for m_type in types[:4]:
            meta_url = f"{base_url}meta/{urllib.parse.quote(str(m_type), safe='')}/{urllib.parse.quote(rid, safe=':')}.json"
            try:
                data = _api._get_cached_request(meta_url, max_age_hours=_api.METADATA_CACHE_HOURS, timeout=4.0)
            except Exception:
                data = None
            meta = (data or {}).get("meta") if isinstance(data, dict) else None
            if isinstance(meta, dict) and is_stand_in_title(meta.get("name")):
                # The addon looked that name up too: year, plot, cast and artwork
                # are those of a film really called "Unknown Title".
                return {"id": rid, "type": meta.get("type") or m_type, "name": "", "videos": meta.get("videos") or []}
            if isinstance(meta, dict) and meta.get("name"):
                return meta
    return None


def _video_season(video):
    try:
        return int((video or {}).get("season"))
    except (TypeError, ValueError, AttributeError):
        return None


_SIBLING_SEASONS_CACHE = {}


_SIBLING_SEASONS_LOCK = threading.Lock()


# Cards picked from the list of an addon's posts: shown as posted, without
# the seasons of its other posts.
_AS_POSTED = set()


def set_as_posted(route_id, as_posted):
    (_AS_POSTED.add if as_posted else _AS_POSTED.discard)(str(route_id))


def _route_owner_series_meta(route_id, media_type="series", catalog_id=None):
    """The owning addon's meta for `route_id`, with seasons it lacks filled
    in from the addon's other entries for the same title.

    Sites post a show in parts and the addon lists each post as an entry:
    one site has "Maxton Hall (Season 2 - 3)" and a separate "Season 1"
    post, so the first entry's episode list starts at S2. Entries whose own
    meta has the same name are searched for in the addon's catalogs (the
    card's catalog only, when known) and their episodes added for the missing
    seasons; each keeps its own id, so its streams come from that entry.
    """
    meta = _api._route_owner_addon_meta(route_id, media_type)
    if not _has_numbered_episodes(meta) or str(route_id) in _AS_POSTED:
        return meta
    seasons = {s for s in (_video_season(v) for v in meta.get("videos") or []) if s is not None and s > 0}
    if not seasons or not set(range(1, max(seasons) + 1)) - seasons:
        return meta
    rid = str(route_id)
    with _SIBLING_SEASONS_LOCK:
        cached = _SIBLING_SEASONS_CACHE.get(rid)
    if cached is not None and time.time() - cached[0] < 3600:
        return cached[1]

    from . import database
    addon = next((a for a in database.get_addons()
                  if a.get("enabled", True) and addon_owns_item_id(a, rid)), None)
    m_url = str((addon or {}).get("manifest_url") or "")
    name = str(meta.get("name") or "")
    want = _title_match_key(name, "series")
    merged = meta
    failed = []
    if addon and want and m_url and not m_url.startswith("builtin:"):
        query = clean_media_title(name, "series")[0] or name
        # The part before a subtitle ("Maxton Hall" of "Maxton Hall: The
        # World Between Us"): entries are often named by it alone.
        short = re.split(r"\s*[:–—]\s*|\s+-\s+", query, maxsplit=1)[0].strip()
        short_key = _title_match_key(short, "series") or want
        queries = list(dict.fromkeys(q for q in (query, short) if q))
        catalogs = []
        for c_type in dict.fromkeys(("series", "other")):
            for cat_id in _api._get_search_catalogs_for_addon(addon, c_type, cache_only=False):
                if not catalog_id or cat_id == catalog_id:
                    catalogs.append((c_type, cat_id))
        if not catalog_id:
            # Every catalog: one search each is enough. The short name, as
            # addon_posts asks, so either finds the other's answers cached.
            queries = queries[-1:]
        searches = [(c_type, cat_id, q) for q in queries for c_type, cat_id in catalogs]

        def _search(entry):
            c_type, cat_id, q = entry
            try:
                return _api.fetch_items(media_type=c_type, query=q, catalog_id=cat_id,
                                   target_manifest_url=m_url, target_catalog_id=cat_id,
                                   page=1, limit=25, title_only=True, timeout=6) or []
            except Exception as e:
                print(f"[METADATA] sibling search failed catalog={cat_id!r}: {e}")
                failed.append(cat_id)
                return []

        candidates = []
        if searches:
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                for items in pool.map(_search, searches):
                    for item in items:
                        item_id = str(item.get("id") or "")
                        label = re.sub(r"[\W_]+", "", unicodedata.normalize(
                            "NFKC", str(item.get("name") or item.get("title") or "")).casefold())
                        if item_id and item_id != rid and item_id not in candidates \
                                and addon_owns_item_id(addon, item_id) and short_key in label:
                            candidates.append(item_id)
        have = set(seasons)
        extra = []
        for item_id in candidates[:6]:
            other = _api._route_owner_addon_meta(item_id, media_type)
            if other is None:
                failed.append(item_id)
                continue
            if _title_match_key(other.get("name"), "series") != want:
                continue
            added = [v for v in other.get("videos") or []
                     if isinstance(v, dict) and v.get("id") and _video_season(v) is not None
                     and _video_season(v) not in have]
            if added:
                extra.extend(added)
                have |= {_video_season(v) for v in added}
                print(f"[METADATA] seasons {sorted({_video_season(v) for v in added})} "
                      f"from sibling entry {item_id[:48]!r}")
        if extra:
            merged = dict(meta)
            merged["videos"] = sorted(
                [*(meta.get("videos") or []), *extra],
                key=lambda v: (_video_season(v) or 0, int(v.get("episode") or v.get("number") or 0)
                               if str(v.get("episode") or v.get("number") or "0").isdigit() else 0))
    if merged is not meta or not failed:
        # A failed request (rate limit) is not "no other entries": retried.
        with _SIBLING_SEASONS_LOCK:
            _SIBLING_SEASONS_CACHE[rid] = (time.time(), merged)
    return merged


def _verified_route_imdb(route_id, title=None, media_type="movie"):
    """The IMDb id a custom plugin card's post page links to, when TMDB's
    title for it agrees with the card's: a reused post (the saved link now
    holds another title) must not relabel the card. None otherwise."""
    from . import custom_plugins
    try:
        tt = custom_plugins.route_page_imdb_id(route_id)
    except Exception:
        tt = None
    if not tt:
        return None
    want = clean_media_title(title or "", media_type)[0] if title else ""
    if not want:
        return tt
    try:
        tmdb_id, kind = tmdb_helper.resolve_tmdb_ref(tt, media_type)
        api_key = tmdb_helper.get_tmdb_api_key()
        data = _api._get_cached_request(f"https://api.themoviedb.org/3/{kind}/{tmdb_id}?api_key={api_key}",
                                   max_age_hours=_api.METADATA_CACHE_HOURS, timeout=5.0) if tmdb_id and api_key else None
    except Exception:
        data = None
    if not isinstance(data, dict):
        return tt  # TMDB does not know it yet: the page's own link stands
    names = [data.get(k) for k in ("title", "name", "original_title", "original_name") if data.get(k)]

    def key(value):
        return " ".join(re.findall(r"[^\W_]+", str(value or "").casefold()))

    if any(key(n) == key(want) or tmdb_helper.is_similar_title(want, n) for n in names):
        return tt
    print(f"[METADATA] route page links {tt} ({names[:1]}), not {want!r}: ignored")
    return None


# Names that tests patch on api (or that api rebinds) are looked up
# there at call time. Imported last: api imports this module first.
from . import api as _api  # noqa: E402
