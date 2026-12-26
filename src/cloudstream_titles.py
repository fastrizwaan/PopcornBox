# cloudstream_titles.py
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

"""Turning CloudStream provider data into PopcornBox items: content types, AniList ids and artwork, quality labels, clean titles, episodes and playable data."""

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from . import database
from .cloudstream_repos import USER_AGENT


logger = logging.getLogger("PopcornBox.CloudStream")


_SERIES_TYPES = {"TvSeries", "Anime", "OVA", "Cartoon", "AsianDrama", "Documentary"}


_LIVE_TYPES = {"Live"}


ANIME_TYPES = {"Anime", "AnimeMovie", "OVA"}


def is_anime_page(loaded) -> bool:
    """Whether a provider's page is of an anime: by its type, or an AniList / MyAnimeList id."""
    return bool(str(loaded.get("type") or "") in ANIME_TYPES
                or _sync_id(loaded, "anilist", "mal", "myanimelist"))


def popcorn_type(cs_type, fallback="movie") -> str:
    t = str(cs_type or "")
    if t in ("Movie", "AnimeMovie", "Torrent"):
        return "movie"
    if t in _SERIES_TYPES:
        return "series"
    if t in _LIVE_TYPES:
        return "tv"
    return fallback


def _is_anime_row(section_name, types) -> bool:
    """Whether a row belongs on the Anime page too: all rows of a provider of anime (and
    films), those named so of one that also has series, cartoons or channels."""
    if not types & ANIME_TYPES:
        return False
    if types <= ANIME_TYPES | {"Movie", "NSFW", "Others"}:
        return True
    return bool(re.search(r"\b(animes?|donghua)\b", str(section_name or ""), re.I))


def _section_type(section_name, types):
    name = str(section_name or "").lower()
    # A live provider's rows are channel groups, also those named "Movies" or
    # "Sports TV"; one that also has films names its channel rows.
    if types and types <= _LIVE_TYPES:
        return "tv"
    if types and types & _LIVE_TYPES and re.search(r"\b(live|channels?|iptv)\b", name):
        return "tv"
    if re.search(r"\b(movies?|films?)\b", name):
        return "movie"
    if re.search(r"\b(series|shows?|tv|seasons?|episodes?|dramas?|anime)\b", name):
        return "series"
    if types and types <= (_SERIES_TYPES | {"NSFW", "Others"}):
        return "series"
    if types and types <= {"Movie", "AnimeMovie", "Torrent", "NSFW", "Others"}:
        return "movie"
    # "Latest Updated", "Top Rated", "Ongoing"...: both kinds. Rows keep each card by its own type.
    return "movie_series"


ANILIST_URL = "https://graphql.anilist.co"


ANILIST_CACHE_SECONDS = 7 * 24 * 3600


_ANILIST = {}


_ANILIST_LOCK = threading.Lock()


_ANILIST_QUERY = """query ($id: Int, $mal: Int) {
  Media(id: $id, idMal: $mal, type: ANIME) {
    title { english romaji native }
    synonyms
    description(asHtml: false)
    bannerImage
    coverImage { extraLarge large }
    averageScore
    genres
    seasonYear
    startDate { year }
    trailer { id site }
  }
}"""


def _sync_id(loaded, *names):
    sync = loaded.get("sync") or {}
    pairs = list(sync.items()) if isinstance(sync, dict) else []
    for _key, value in list(pairs):
        # CloudStream keeps all of a page's ids as one JSON text: '{"AniList":"21","Mal":"21"}'.
        if isinstance(value, str) and value.lstrip().startswith("{"):
            try:
                pairs.extend(json.loads(value).items())
            except (ValueError, AttributeError):
                pass
    for key, value in pairs:
        if str(key).lower() in names and str(value).strip().isdigit():
            return int(str(value).strip())
    return None


def anilist_media(anilist_id=None, mal_id=None):
    """AniList's entry by AniList or MyAnimeList id (cached for a week), or None."""
    if not anilist_id and not mal_id:
        return None
    key = ("al", anilist_id) if anilist_id else ("mal", mal_id)
    with _ANILIST_LOCK:
        hit = _ANILIST.get(key)
        if hit and time.time() - hit[0] < ANILIST_CACHE_SECONDS:
            return hit[1]
    if database._is_testing():
        return None
    variables = {"id": anilist_id} if anilist_id else {"mal": mal_id}
    try:
        req = urllib.request.Request(
            ANILIST_URL, method="POST",
            data=json.dumps({"query": _ANILIST_QUERY, "variables": variables}).encode(),
            headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            media = (json.loads(resp.read(1_000_000)).get("data") or {}).get("Media")
    except Exception as e:
        logger.debug(f"AniList lookup failed for {key}: {e}")
        return None  # not remembered: may work next time
    with _ANILIST_LOCK:
        if len(_ANILIST) > 2000:
            _ANILIST.clear()
        _ANILIST[key] = (time.time(), media)
    return media


def _add_anilist(meta, loaded):
    """Fill what an anime page leaves out from AniList (as Stream Goat does): its English title (also
    used to find the title on TMDb), banner, cover, score, synopsis, genres and year."""
    media = anilist_media(_sync_id(loaded, "anilist"), _sync_id(loaded, "mal", "myanimelist"))
    if not isinstance(media, dict):
        return
    titles = media.get("title") or {}
    aliases = [t for t in (titles.get("english"), titles.get("romaji"), *(media.get("synonyms") or [])[:3])
               if isinstance(t, str) and t.strip() and t.strip() != meta.get("name")]
    if aliases:
        meta["aliases"] = list(dict.fromkeys(a.strip() for a in aliases))
    cover = (media.get("coverImage") or {})
    if not meta.get("poster"):
        meta["poster"] = cover.get("extraLarge") or cover.get("large") or ""
    if media.get("bannerImage") and (not meta.get("background") or meta["background"] == meta.get("poster")):
        meta["background"] = media["bannerImage"]
    if not meta.get("description") and media.get("description"):
        meta["description"] = re.sub(r"<[^>]+>", "", media["description"]).strip()
    if not meta.get("imdbRating") and media.get("averageScore"):
        meta["imdbRating"] = f"{media['averageScore'] / 10:.1f}"
    if not meta.get("genres") and media.get("genres"):
        meta["genres"] = list(media["genres"])
    if not meta.get("year"):
        year = media.get("seasonYear") or (media.get("startDate") or {}).get("year")
        meta["year"] = str(year or "")
    trailer = media.get("trailer") or {}
    if not meta.get("trailer") and trailer.get("site") == "youtube" and trailer.get("id"):
        meta["trailer"] = f"https://www.youtube.com/watch?v={trailer['id']}"


def _quality_label(q):
    try:
        q = int(q)
    except (TypeError, ValueError):
        return ""
    if q == 400:
        return ""  # CloudStream's Qualities.Unknown
    if q >= 2000:
        return "2160p"
    if q >= 1400:
        return "1440p"
    if q >= 1000:
        return "1080p"
    if q >= 700:
        return "720p"
    if q >= 460:
        return "480p"
    if q >= 300:
        return "360p"
    return "" if q <= 0 else f"{q}p"


def _master_qualities(url, headers, timeout=4.0) -> list:
    """The resolutions a master playlist offers, best first (["1080p", "720p"]);
    [] when it is no master playlist or does not answer."""
    from . import api
    from .hls_inspect import _parse_master_variants, _remote_request
    from .stream_matching import quality_from_resolution
    headers = dict(headers or {})
    if not any(k.lower() == "user-agent" for k in headers):
        headers["User-Agent"] = api.DEFAULT_BROWSER_USER_AGENT
    try:
        with urllib.request.urlopen(_remote_request(url, headers), timeout=timeout, context=api._SSL_CONTEXT) as resp:
            text = resp.read(256 * 1024).decode("utf-8", errors="replace")
    except Exception as e:
        logger.debug(f"Could not read the playlist's resolutions: {e}")
        return []
    if not text.lstrip("\ufeff \r\n").startswith("#EXTM3U"):
        return []
    sizes = sorted(((v["width"], v["height"]) for v in _parse_master_variants(text) if v["height"]), reverse=True)
    return list(dict.fromkeys(quality_from_resolution(w, h)[0] for w, h in sizes))


def _clean_title(name):
    try:
        from .stream_matching import clean_media_title
        return clean_media_title(str(name or ""), "movie")[0] or str(name or "")
    except Exception:
        return str(name or "")


_RE_LINK_EPISODE = re.compile(r"(?<![a-z0-9])(?:s(\d{1,2})[ ._-]?e|(\d{1,2})x)(\d{1,4})(?!\d)", re.IGNORECASE)


def _with_named_seasons(eps):
    """Some plugins send a page of several seasons as one, so numbers repeat.
    When every episode's link names its season ("show-2x1") and those are all
    different, the links' seasons are taken; else ``eps`` is left as it is."""
    given = [(e.get("season"), e.get("episode")) for e in eps]
    if (len(set(given)) == len(given) or len({season for season, _n in given}) != 1
            or not all(isinstance(number, int) for _s, number in given)):
        return eps
    named = []
    for ep in eps:
        seasons = {int(m[1] or m[2]) for m in _RE_LINK_EPISODE.finditer(str(ep["data"])) if int(m[3]) == ep["episode"]}
        if len(seasons) != 1:
            return eps
        named.append((seasons.pop(), ep["episode"]))
    if len(set(named)) != len(named):
        return eps
    return [dict(ep, season=season) for ep, (season, _n) in zip(eps, named)]


def _episodes(loaded):
    """Episodes with numbers: a missing season is 1, a missing episode number
    is the position in the list. Dubbed entries win over subbed duplicates
    only when no subbed one exists (CloudStream lists both for anime)."""
    out, seen = [], set()
    counters = {}
    eps = _with_named_seasons([e for e in loaded.get("episodes") or [] if isinstance(e, dict) and e.get("data")])
    ordered = sorted(eps, key=lambda e: 0 if str(e.get("dub") or "") in ("", "None", "Subbed") else 1)
    for ep in ordered:
        season = ep.get("season") if isinstance(ep.get("season"), int) else 1
        counters[season] = counters.get(season, 0) + 1
        number = ep.get("episode") if isinstance(ep.get("episode"), int) else counters[season]
        if (season, number) in seen:
            continue
        seen.add((season, number))
        out.append(dict(ep, season=season, episode=number))
    out.sort(key=lambda e: (e["season"], e["episode"]))
    return out


def _playable_data(loaded, season, episode):
    kind = loaded.get("kind")
    if kind in ("movie", "live"):
        return loaded.get("data")
    if kind == "torrent":
        return loaded.get("magnet") or loaded.get("torrent")
    if kind == "series":
        eps = _episodes(loaded)
        if not eps:
            return None
        if season is None or episode is None:
            return eps[0]["data"] if len(eps) == 1 else None
        for ep in eps:
            if ep["season"] == int(season) and ep["episode"] == int(episode):
                return ep["data"]
        # One-season sites number episodes only: S1 is the whole list.
        seasons = {ep["season"] for ep in eps}
        if len(seasons) == 1 and int(season) == 1:
            for ep in eps:
                if ep["episode"] == int(episode):
                    return ep["data"]
    return None
