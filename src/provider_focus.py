# provider_focus.py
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

"""Which providers are worth asking for a title: anime sites for anime, not for a live-action film.

A plugin says what kinds it has (CloudStream's types: "Anime", "AnimeMovie",
"Movie"...). Its "Movie" often means anime films only, so what it is about is
read from all its types together, and from its name where they leave it open."""

import re

ANIME = "anime"
ANIMATION = "animation"      # cartoons, and mostly anime too
LIVE_ACTION = "live_action"
AUDIO = "audio"
GENERAL = "general"

_ANIME_TYPES = {"anime", "animemovie", "ova"}
_AUDIO_TYPES = {"music", "audio", "audiobook", "podcast"}
_SERIES_TYPES = {"tvseries", "asiandrama", "documentary", "series", "tv"}
_SAYS_NOTHING = {"nsfw", "others", "torrent"}
_ANIME_LANGUAGES = {"ja", "zh", "cn"}  # as appearance.is_anime_item, "cn" being TMDb's Cantonese


def provider_types(scraper) -> set:
    types = getattr(scraper, "content_types", None) or getattr(scraper, "media_types", None)
    return {str(t).strip().lower() for t in types} if isinstance(types, (list, tuple, set)) else set()


def provider_focus(scraper) -> str:
    """What a custom or CloudStream plugin is about."""
    types = provider_types(scraper)
    name = str(getattr(scraper, "name", "") or "")
    if types & _AUDIO_TYPES and not types & _SERIES_TYPES:
        return AUDIO
    known = types - _SAYS_NOTHING
    if not known:
        return AUDIO if types and re.search(r"audio\s*book|podcast", name, re.I) else GENERAL
    if known & _ANIME_TYPES and known <= _ANIME_TYPES | {"movie"}:
        return ANIME
    if known <= _ANIME_TYPES | {"cartoon"}:
        return ANIMATION
    if "cartoon" in known and known <= _ANIME_TYPES | {"cartoon", "movie"} and re.search(r"anim|toon", name, re.I):
        return ANIMATION
    return GENERAL


def title_kind(media_type, tmdb_data=None) -> str:
    """ANIME, ANIMATION, LIVE_ACTION, or "" when it is not known."""
    if str(media_type or "").strip().lower() == "anime":
        return ANIME
    genres = (tmdb_data or {}).get("genres") if isinstance(tmdb_data, dict) else None
    if not genres:
        return ""
    if not any(isinstance(g, dict) and g.get("id") == 16 for g in genres):
        return LIVE_ACTION
    return ANIME if str(tmdb_data.get("original_language") or "").lower() in _ANIME_LANGUAGES else ANIMATION


def sort_out(scrapers, kind, always=()) -> tuple:
    """(to ask, to ask after those, not to ask) for a title of ``kind``.

    ``always``: names asked whatever they are about (the opened card's
    provider, the one that worked last time)."""
    always = {str(n).strip().casefold() for n in always if n}
    first, later, skipped = [], [], []
    for scraper in scrapers:
        focus = provider_focus(scraper)
        if str(getattr(scraper, "name", "") or "").strip().casefold() in always:
            first.append(scraper)
        elif focus == AUDIO:
            skipped.append(scraper)
        elif kind == LIVE_ACTION:
            (skipped if focus in (ANIME, ANIMATION) else first).append(scraper)
        elif kind == ANIMATION:
            (skipped if focus == ANIME else first).append(scraper)
        elif kind == ANIME:
            # A general site may have a well-known anime film without saying so.
            types = provider_types(scraper)
            has_anime = (bool(types & _ANIME_TYPES) or not types - _SAYS_NOTHING
                         or not getattr(scraper, "content_types", None))
            (first if has_anime else later).append(scraper)
        else:
            (later if focus in (ANIME, ANIMATION) else first).append(scraper)
    return first, later, skipped
