# title_identity.py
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


"""Which TMDb title a plugin or addon card is.

Such a card has a name and maybe a year, and several titles can share both.
Strongest first: the title the user picked, an id on the card's own page, a
same-name search that one title clearly wins. When none does, nothing is
guessed: the page shows the site's own details and offers "Wrong title?"."""

import json
import re
import threading
import time
import urllib.parse
import urllib.request

from . import database

# What a card's saved details were matched by (their "match_source").
CHOSEN = "chosen"    # the user picked it
PAGE = "page"        # an id on the card's own page
SEARCH = "search"    # the one title of that name, or the clear winner
UNCLEAR = "unclear"  # several fit: the site's own details are shown

SETTING = "title_matches"
OWN = "own"  # the user's choice: the site's own details
_CLEAR_VOTES = 50   # a well-known title among namesakes nobody has voted on
_CLEAR_TIMES = 20


# -- the user's choice (kept in data.json: clearing the cache keeps it) --

def chosen(route_id):
    """(tmdb id, 'movie' | 'tv') the user picked for the card, OWN, or None."""
    value = (database.get_setting(SETTING, {}) or {}).get(str(route_id or ""))
    if value == OWN:
        return OWN
    match = re.fullmatch(r"(movie|tv):(\d+)", str(value or ""))
    return (match.group(2), match.group(1)) if match else None


def choose(route_id, tmdb_id=None, kind="movie"):
    """Remember the user's title for the card (OWN details without an id) and
    drop what was saved for the old one."""
    saved = dict(database.get_setting(SETTING, {}) or {})
    saved[str(route_id)] = f"{kind}:{tmdb_id}" if tmdb_id else OWN
    database.set_setting(SETTING, saved)
    database.forget_title(route_id)


# -- what is known --

def is_sure(meta):
    """Whether saved details of a card are of the right title for certain."""
    return isinstance(meta, dict) and meta.get("match_source") in (CHOSEN, PAGE)


def known(route_id):
    """(tmdb id, 'movie' | 'tv') already found for the card, OWN, or None.
    Reads only what is saved."""
    picked = chosen(route_id)
    if picked:
        return picked
    meta = database.get_cached_metadata(str(route_id or ""))
    if not isinstance(meta, dict) or meta.get("match_source") not in (CHOSEN, PAGE, SEARCH):
        return None
    tmdb_id = str(meta.get("tmdb_id") or "")
    if not tmdb_id.isdigit():
        return None
    kind = meta.get("tmdb_type")
    if kind not in ("movie", "tv"):
        kind = "tv" if meta.get("type") in ("series", "anime", "tv") else "movie"
    return tmdb_id, kind


# -- same names --

def _title_key(value):
    return " ".join(re.findall(r"\w+", str(value or "").casefold()))


def same_name_titles(name, media_type, year=""):
    """TMDb results called exactly ``name`` from ``year`` (any year when
    unknown), most popular first; None when TMDb could not be asked."""
    from . import tmdb_helper
    kind = "tv" if media_type in ("series", "anime", "tv", "tvshow") else "movie"
    api_key = tmdb_helper.get_tmdb_api_key()
    if not api_key:
        return None
    url = (f"https://api.themoviedb.org/3/search/{kind}?api_key={api_key}"
           f"&query={urllib.parse.quote(name)}&include_adult=true")
    if year:
        # Without it a common name's film can be past the first page.
        url += f"&{'first_air_date_year' if kind == 'tv' else 'year'}={year}"
    data = tmdb_helper._get_cached_request(url, max_age_hours=168, timeout=5.0)
    if not isinstance(data, dict):
        return None
    out = []
    for res in data.get("results") or []:
        names = (res.get(k) for k in ("title", "name", "original_title", "original_name"))
        date = str(res.get("release_date") or res.get("first_air_date") or "")
        if (res.get("id") and _title_key(name) in {_title_key(n) for n in names if n}
                and (not year or not date or date[:4] == str(year))):
            out.append(res)
    return out


def clear_winner(results, literal, language_hints=(), anime=False):
    """The TMDb result a card is, or None when several fit equally well.

    ``results`` share the card's name and year; ``literal`` tells whether one
    is spelled exactly like the card."""
    if len(results) < 2:
        return results[0] if results else None

    def rank(res):
        return (bool(anime) and 16 not in (res.get("genre_ids") or []),  # TMDb's Animation
                bool(language_hints) and res.get("original_language") not in language_hints,
                not literal(res))

    top = min(map(rank, results))
    best = [r for r in results if rank(r) == top]
    if len(best) == 1:
        return best[0]
    best.sort(key=lambda r: r.get("vote_count") or 0, reverse=True)
    votes = [r.get("vote_count") or 0 for r in best[:2]]
    if votes[0] >= _CLEAR_VOTES and votes[0] >= _CLEAR_TIMES * max(1, votes[1]):
        return best[0]
    return None


# -- anime ids --

_ANIME_IDS = {}
_ANIME_LOCK = threading.Lock()
_ANIME_IDS_URL = "https://arm.haglund.dev/api/v2/ids"


def anime_ids(anilist_id=None, mal_id=None):
    """{"imdb_id", "tmdb_id", "season"} of an AniList / MyAnimeList entry, {}
    when it has none, None when it could not be asked. AniList has an entry
    per season; ``season`` is which one of TMDb's it is (None: all of them)."""
    if not (anilist_id or mal_id) or database._is_testing():
        return {}
    key = ("anilist", anilist_id) if anilist_id else ("myanimelist", mal_id)
    with _ANIME_LOCK:
        hit = _ANIME_IDS.get(key)
    if hit and time.time() - hit[0] < 24 * 3600:
        return hit[1]
    try:
        req = urllib.request.Request(f"{_ANIME_IDS_URL}?source={key[0]}&id={int(key[1])}",
                                     headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=6.0) as resp:
            data = json.loads(resp.read(200_000) or b"null") or {}
    except Exception as e:
        print(f"[MATCH] anime ids of {key} not found: {type(e).__name__}")
        return None
    ids = {"imdb_id": data.get("imdb") or "", "tmdb_id": str(data.get("themoviedb") or ""),
           "season": data.get("themoviedb-season")}
    with _ANIME_LOCK:
        _ANIME_IDS[key] = (time.time(), ids)
    return ids


_LATER_PART = re.compile(r"\b(?:part|cour)\s*(?:[2-9]|ii+)\b|\b(?:season|s)\s*(?:[2-9]|\d{2})\b|\b\d(?:nd|rd|th)\s+season\b"
                         r"|\bfinal\s+(?:season|chapters?)\b", re.IGNORECASE)


def is_later_season(name, ids=None):
    """Whether an anime page is of one later season or part of a show: its
    episode 1 is not the show's, so the show's episode list does not fit it."""
    season = (ids or {}).get("season")
    return bool((isinstance(season, int) and season > 1) or _LATER_PART.search(str(name or "")))
