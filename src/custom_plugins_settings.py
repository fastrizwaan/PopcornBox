# custom_plugins_settings.py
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

"""Custom plugin settings: the master switch, which scrapers are enabled, their stream/catalog capabilities, and BaseCustomScraper."""

from . import database


class BaseCustomScraper:
    """Base class that custom plugins can inherit from."""
    id: str = "custom.base"
    name: str = "Base Custom Scraper"
    version: str = "1.0.0"
    description: str = ""
    author: str = ""
    media_types: list = ["movie", "series"]
    # Optional browsable sections. Each dict: {"id", "name", "type": "movie"|"series",
    # "genres": [...], "years": [...], "supports_pagination": bool}. Genre/year
    # filters are only offered for sections that list their options.
    catalog_sections: list = []
    # Optional: "id" if get_streams looks titles up strictly by IMDb/TMDB ID (never by
    # title text). Such streams are listed above title-searched sources.
    lookup: str = None
    # Optional: restrict what the plugin is used for, e.g. ["stream"] or ["catalog"].
    # When omitted, capabilities are detected from get_streams / catalog_sections.
    capabilities: list = None

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None, title=None, year=None, tmdb_id=None):
        """
        Fetch streams for the given item.
        Returns a list of dicts with keys:
          - 'name': str (e.g. 'Example 1080p')
          - 'title': str (e.g. '1080p.BluRay | 👤 1420 | 1.85 GB')
          - 'infoHash': str (hex hash) OR 'magnet': str OR 'url': str
          - 'fileIdx': optional int
        """
        raise NotImplementedError

    def get_catalog_items(self, catalog_id, media_type="movie", genre=None, page=1, query=None):
        """
        Optional catalog fetch method. Returns a list of dicts:
        [
            {
                "id": "tt1234567",
                "title": "Movie Title",
                "year": "2024",
                "medium_cover_image": "https://...",
                "type": "movie"  # or "series"
            }
        ]
        """
        return []


def is_custom_plugins_enabled() -> bool:
    """Return whether custom plugins are globally enabled."""
    return bool(database.get_setting("custom_plugins_enabled", True))


def set_custom_plugins_enabled(enabled: bool):
    """Enable or disable custom plugins globally."""
    database.set_setting("custom_plugins_enabled", bool(enabled))
    database.clear_all_cached_streams_async()


def is_scraper_enabled(scraper_id: str) -> bool:
    """Check if a specific custom scraper is enabled."""
    disabled = database.get_setting("disabled_custom_scrapers", [])
    if not isinstance(disabled, list):
        disabled = []
    return str(scraper_id) not in disabled


CAPABILITY_STREAM = "stream"


CAPABILITY_CATALOG = "catalog"


ALL_CAPABILITIES = (CAPABILITY_STREAM, CAPABILITY_CATALOG)


def get_scraper_capabilities(scraper) -> list[str]:
    """Return the capabilities ("stream", "catalog") a loaded scraper provides.

    An explicit `capabilities` attribute wins; otherwise a plugin is a stream
    source when it implements get_streams, and a catalog source when it declares
    non-empty catalog_sections and implements get_catalog_items.
    """
    declared = getattr(scraper, "capabilities", None)
    if isinstance(declared, str):
        declared = [declared]
    if isinstance(declared, (list, tuple, set)):
        wanted = {str(c).strip().lower() for c in declared}
        return [c for c in ALL_CAPABILITIES if c in wanted]

    caps = []
    get_streams = getattr(type(scraper), "get_streams", None)
    if callable(get_streams) and get_streams is not BaseCustomScraper.get_streams:
        caps.append(CAPABILITY_STREAM)
    sections = getattr(scraper, "catalog_sections", None)
    if sections and isinstance(sections, (list, tuple)) and callable(getattr(scraper, "get_catalog_items", None)):
        caps.append(CAPABILITY_CATALOG)
    return caps


def _disabled_capabilities() -> dict:
    value = database.get_setting("disabled_custom_scraper_capabilities", {})
    return value if isinstance(value, dict) else {}


def is_capability_enabled(scraper_id: str, capability: str) -> bool:
    """Check whether a scraper's stream or catalog role is switched on."""
    return capability not in (_disabled_capabilities().get(str(scraper_id)) or [])


def _set_disabled_capabilities(scraper_id: str, disabled: set):
    all_disabled = dict(_disabled_capabilities())
    if disabled:
        all_disabled[str(scraper_id)] = sorted(disabled)
    else:
        all_disabled.pop(str(scraper_id), None)
    database.set_setting("disabled_custom_scraper_capabilities", all_disabled)


def _scraper_serves(scraper, capability: str) -> bool:
    s_id = str(getattr(scraper, "id", ""))
    return (
        is_scraper_enabled(s_id)
        and capability in get_scraper_capabilities(scraper)
        and is_capability_enabled(s_id, capability)
    )
