# plugins_types.py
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

"""What a scraper serves: platform tags, media types and content ids, anime-only checks, the title a self-test uses, and plugin catalog URLs, entries and items."""

import sys
import urllib.request
import urllib.error
import urllib.parse
from . import database
from . import tmdb_helper


def get_platform_tags():
    """Platform tags a Nuvio manifest uses to gate scraper availability."""
    tags = {"desktop", "jvm"}
    if sys.platform.startswith("linux"):
        tags.add("linux")
    elif sys.platform == "darwin":
        tags.add("macos")
    elif sys.platform.startswith("win"):
        tags.add("windows")
    return tags


def scraper_supported_on_this_platform(info):
    """Match Nuvio's supportedPlatforms/disabledPlatforms manifest filters."""
    if not isinstance(info, dict):
        return False
    supported = {str(t).strip().lower() for t in (info.get("supportedPlatforms") or []) if t}
    disabled = {str(t).strip().lower() for t in (info.get("disabledPlatforms") or []) if t}
    tags = get_platform_tags()
    if supported and tags.isdisjoint(supported):
        return False
    if not tags.isdisjoint(disabled):
        return False
    return True


def normalize_media_type(media_type):
    if not media_type:
        return "movie"
    m = str(media_type).lower().strip()
    if m in ("series", "show", "tvshow", "tv_show", "anime", "tv"):
        return "tv"
    return "movie"


def plugin_content_id(video_id, season=None, episode=None):
    """Extract normalized plugin content ID matching NuvioDesktop PluginContentIds."""
    trimmed = "" if video_id is None else str(video_id).strip()
    if not trimmed:
        return trimmed
    without_prefix = trimmed
    lower_trimmed = trimmed.lower()
    if lower_trimmed.startswith("tmdb:"):
        without_prefix = trimmed[5:]
    elif lower_trimmed.startswith("tmdb/"):
        without_prefix = trimmed[5:]
    if season is not None and episode is not None:
        episode_suffix = f":{season}:{episode}"
        if without_prefix.endswith(episode_suffix):
            without_prefix = without_prefix[: -len(episode_suffix)]
    base_id = without_prefix.split("/", 1)[0].strip()
    return base_id or trimmed


def js_plugin_media_type(media_type, supported_types, season=None, episode=None):
    """Map normalized media type to JS runtime mediaType matching NuvioDesktop."""
    norm = "" if media_type is None else str(media_type).strip().lower()
    supported = {str(t).strip().lower() for t in (supported_types or []) if t}
    if norm == "tv" and season is not None and episode is not None and "series" in supported:
        return "series"
    return media_type


def scraper_supports_type(scraper, media_type):
    supported = [normalize_media_type(t) for t in scraper.get("supported_types", ["movie", "tv"])]
    return normalize_media_type(media_type) in supported


def scraper_is_anime_only(scraper):
    """Identify anime-focused scrapers that should not serve general TV series."""
    if not isinstance(scraper, dict):
        return False
    raw_types = scraper.get("supported_types") or ["movie", "tv"]
    if isinstance(raw_types, str):
        raw_types = [raw_types]
    types = {str(value).strip().casefold() for value in raw_types if value}
    if "all" in types:
        return False
    anime_types = {"anime", "ova"}
    general_series_types = {"series", "tv", "show", "tvshow", "tv_show"}
    if types & anime_types and not types & general_series_types:
        return True

    identity = " ".join(
        str(scraper.get(key) or "")
        for key in ("name", "raw_id", "id", "description")
    ).casefold()
    anime_identity_markers = (
        "anime", "anilist", "myanimelist", "hianime", "animepahe", "animekai",
    )
    general_scope_markers = (
        "all media", "all genres", "general tv", "general series", "movies and tv",
        "movies, series", "all movies and series",
    )
    return (
        any(marker in identity for marker in anime_identity_markers)
        and not any(marker in identity for marker in general_scope_markers)
    )


def _pick_test_target(scraper):
    """Select an appropriate test (tmdb_id, media_type, season, episode) for *scraper*."""
    raw_types = [str(t).strip().lower() for t in (scraper.get("supported_types") or ["movie", "tv"])]
    norm_types = [normalize_media_type(t) for t in raw_types] or ["movie", "tv"]
    langs = {str(l).strip().lower() for l in (scraper.get("content_language") or []) if l}
    ident = " ".join([
        str(scraper.get("name") or ""),
        str(scraper.get("raw_id") or ""),
        str(scraper.get("description") or ""),
    ]).lower()

    has_movie = "movie" in norm_types
    has_tv = "tv" in norm_types

    is_anime = "anime" in raw_types or "anime" in ident or (langs == {"ja"} and has_tv)
    if is_anime:
        if has_tv:
            return "1429", "tv", 1, 1  # Attack on Titan S01E01
        return "129", "movie", None, None  # Spirited Away

    is_kdrama = (langs == {"ko"}) or "kdrama" in ident or "k-drama" in ident or "korean" in ident
    if is_kdrama:
        if has_tv:
            return "93405", "tv", 1, 1  # Squid Game S01E01
        return "496243", "movie", None, None  # Parasite

    is_indian = bool(langs & {"hi", "ta", "te", "ml", "bn"}) and not ("en" in langs)
    if not is_indian:
        is_indian = any(tok in ident for tok in ("hindi", "desi", "bollywood", "einthusan", "gram"))
    if is_indian:
        if has_movie:
            return "20453", "movie", None, None  # 3 Idiots
        return "79026", "tv", 1, 1  # Mirzapur S01E01

    if has_movie:
        return "603", "movie", None, None  # The Matrix
    return "1399", "tv", 1, 1  # Game of Thrones S01E01


_NUVIO_CATALOG_PREFIX = "nuvio://catalog/"


def catalog_url(scraper_id: str) -> str:
    """Return the virtual catalog URI for an enabled Nuvio plugin provider."""
    return f"{_NUVIO_CATALOG_PREFIX}{urllib.parse.quote(str(scraper_id or ''), safe='')}"


def scraper_id_from_catalog_url(raw_url: str) -> str:
    """Extract the scraper ID from a nuvio://catalog/<id> URI."""
    if not isinstance(raw_url, str) or not raw_url.startswith(_NUVIO_CATALOG_PREFIX):
        return ""
    encoded = raw_url[len(_NUVIO_CATALOG_PREFIX):].split("/", 1)[0]
    return urllib.parse.unquote(encoded)


def _catalog_type_matches(scraper, media_type: str) -> bool:
    norm = str(media_type or "all").strip().lower()
    if norm in ("", "all"):
        return True
    if norm == "movie_series":
        return scraper_supports_type(scraper, "movie") or scraper_supports_type(scraper, "tv")
    if norm == "anime":
        raw_types = [str(t).lower() for t in (scraper.get("supported_types") or [])]
        langs = [str(l).lower() for l in (scraper.get("content_language") or [])]
        name_l = str(scraper.get("name") or "").lower()
        return "anime" in raw_types or "anime" in name_l or ("ja" in langs and "tv" in raw_types)
    return scraper_supports_type(scraper, norm)


def _scraper_app_media_type(scraper, requested_type: str = "all") -> str:
    req = str(requested_type or "all").strip().lower()
    if req in ("movie", "series", "anime"):
        return req
    raw_types = [str(t).lower() for t in (scraper.get("supported_types") or ["movie", "tv"])]
    if "anime" in raw_types and "movie" not in raw_types and "tv" not in raw_types:
        return "anime"
    if "movie" in raw_types and ("tv" in raw_types or "series" in raw_types):
        return "all"
    if "tv" in raw_types or "series" in raw_types:
        return "series"
    return "movie"


def _resolve_scraper_catalog_entries(scraper):
    """Return raw declared catalog dicts from manifest or JS-inspected capabilities."""
    declared = scraper.get("catalogs")
    if isinstance(declared, list) and declared:
        return declared
    caps = scraper.get("capabilities")
    if isinstance(caps, dict) and isinstance(caps.get("catalogs"), list) and caps.get("catalogs"):
        return caps["catalogs"]
    return []


def _normalize_plugin_catalog_item(raw, media_type, provider_name):
    """Normalize a raw plugin catalog item into PopcornBox's catalog card dictionary."""
    if not isinstance(raw, dict):
        return None
    item_title = str(raw.get("title") or raw.get("name") or "").strip()
    if not item_title:
        return None

    item_id = str(raw.get("id") or "").strip()
    if not item_id and (raw.get("tmdbId") or raw.get("tmdb_id")):
        item_id = f"tmdb:{raw.get('tmdbId') or raw.get('tmdb_id')}"
    if not item_id and (raw.get("imdbId") or raw.get("imdb_id")):
        item_id = str(raw.get("imdbId") or raw.get("imdb_id")).strip()
    if not item_id:
        return None

    if database.is_adult_content_hidden():
        try:
            from . import api
            if api.is_content_filtered(raw):
                return None
        except Exception:
            pass
    if tmdb_helper.is_hidden_unreleased(raw):
        return None

    poster = str(
        raw.get("poster")
        or raw.get("image")
        or raw.get("medium_cover_image")
        or raw.get("cover")
        or ""
    ).strip()
    background = str(
        raw.get("background")
        or raw.get("backdrop")
        or raw.get("banner")
        or poster
    ).strip()

    m_t = str(raw.get("type") or raw.get("mediaType") or raw.get("media_type") or media_type or "movie").lower()
    if m_t == "tv":
        m_t = "series"
    elif m_t in ("", "all"):
        m_t = "movie"

    rel_date = str(raw.get("release_date") or raw.get("releaseInfo") or "").strip()
    year_val = str(raw.get("year") or "").strip()
    if not year_val and len(rel_date) >= 4 and rel_date[:4].isdigit():
        year_val = rel_date[:4]

    rating = None
    raw_rating = raw.get("rating") if raw.get("rating") is not None else raw.get("imdbRating")
    if raw_rating not in (None, ""):
        try:
            rating = round(float(raw_rating), 1)
        except (TypeError, ValueError):
            rating = None

    genres = raw.get("genres")
    if not isinstance(genres, list):
        genres = []

    return {
        "id": item_id,
        "tmdb_id": str(raw.get("tmdbId") or raw.get("tmdb_id") or "") or (
            item_id.split(":", 1)[1] if item_id.startswith("tmdb:") else ""
        ),
        "title": item_title,
        "name": item_title,
        "type": m_t,
        "media_type": m_t,
        "poster": poster,
        "medium_cover_image": poster,
        "background": background,
        "year": year_val,
        "release_date": rel_date,
        "rating": rating,
        "imdbRating": f"{rating:.1f}" if rating is not None else "",
        "description": str(raw.get("description") or raw.get("overview") or "").strip(),
        "overview": str(raw.get("overview") or raw.get("description") or "").strip(),
        "genres": [str(g) for g in genres if g],
        "nuvio_provider_name": provider_name,
    }
