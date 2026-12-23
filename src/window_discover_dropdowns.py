# window_discover_dropdowns.py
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

"""Filling the Discover toolbar's dropdowns (type, catalog, section, genre, year, language, country, network) from what the selected catalog supports."""

from . import i18n
from .utils import logger
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Gtk, Pango
from . import preferred_order, tmdb_networks, window_addons


def declared_genre_options(catalogs):
    """The genre options live TV and radio catalogs declare themselves, in order.

    Channel addons put their own categories in the genre extra (one channel list has
    countries, sports addons list sports); those are the only filters such a
    catalog understands, so they are offered as they are. Adult options stay out
    while adult content is hidden or Kids Safe Mode is on.
    """
    from . import database
    from .content_filters import ADULT_GENRES_TAGS, ADULT_KEYWORD_REGEX
    hide_adult = database.is_adult_content_hidden() or database.is_kids_safe_mode()
    options = []
    for cat in catalogs or []:
        if not isinstance(cat, dict):
            continue
        for extra in cat.get("extra") or []:
            if not isinstance(extra, dict) or str(extra.get("name") or "").strip().lower() != "genre":
                continue
            for option in extra.get("options") or []:
                option = str(option or "").strip()
                if not option or option in options:
                    continue
                folded = option.casefold()
                if hide_adult and (folded in ADULT_GENRES_TAGS or ADULT_KEYWORD_REGEX.search(folded)):
                    continue
                options.append(option)
    return options


def genre_options_placeholder(options):
    """"Country" when most of a catalog's genre options are countries, else "Genre"."""
    from . import database
    countries = sum(1 for option in options if database.get_country_iso_code(option) and len(option) > 2)
    return "Country" if options and countries * 2 >= len(options) else "Genre"


# Discover catalog-dropdown entry that browses every enabled addon at once.
ALL_ADDON_CATALOGS = "all_addon_catalogs"


# Same, limited to addons and custom plugins that also provide streams.
ALL_STREAM_PROVIDERS = "all_stream_providers"


_ALL_SOURCES = (ALL_ADDON_CATALOGS, ALL_STREAM_PROVIDERS)


_LIVE_AUDIO_TYPES = ("tv", "channel", "channels", "tvchannel", "live", "music", "radio", "podcast")


# Longest name an open filter list shows in full.
_LIST_MAX_CHARS = 36


def rebuild_catalog_dropdown(win, chosen_type, fallback_source=None):
    """Rebuild Discover's catalog list, keeping the selected catalog while it is
    still listed (the rebuild alone selects the first one). One no longer listed
    falls back to the entry of ``fallback_source``, else to the first. The page
    is not reloaded."""
    def key(item):
        # "All Catalogs" and "All Providers" have no URL, only a source.
        return (item.get("manifest_url"), item.get("_source"))

    dropdown = getattr(win, "catalog_dropdown", None)
    items = getattr(win, "_discover_catalog_items", None) or []
    selected = dropdown.get_selected() if dropdown is not None else 0
    previous = key(items[selected]) if items and 0 <= selected < len(items) else None
    win._populate_discover_catalog_dropdown(chosen_type)
    if previous is None:
        return
    index = next((i for i, it in enumerate(win._discover_catalog_items) if key(it) == previous), None)
    if index is None:
        index = next((i for i, it in enumerate(win._discover_catalog_items)
                      if fallback_source and it.get("_source") == fallback_source), 0)
    if index:
        prior_sync = getattr(win, "_syncing_discover_toolbar", False)
        win._syncing_discover_toolbar = True
        try:
            dropdown.set_selected(index)
        finally:
            win._syncing_discover_toolbar = prior_sync


def select_catalog_source(win, source):
    """Select Discover's catalog entry with this ``_source``; the page is not reloaded."""
    dropdown = getattr(win, "catalog_dropdown", None)
    items = getattr(win, "_discover_catalog_items", None)
    if dropdown is None or not isinstance(items, list):
        return
    index = next((i for i, it in enumerate(items) if it.get("_source") == source), None)
    if index is None:
        return
    prior_sync = getattr(win, "_syncing_discover_toolbar", False)
    win._syncing_discover_toolbar = True
    try:
        dropdown.set_selected(index)
    finally:
        win._syncing_discover_toolbar = prior_sync


def stream_provider_urls():
    """Manifest/catalog URLs of enabled addons and custom plugins that list
    catalogs and also provide streams: what "All Providers" browses."""
    from . import api, database, custom_plugins
    urls = set()
    for addon in database.get_addons() or []:
        if not addon.get("enabled", True) or not addon.get("catalogs_enabled", True):
            continue
        m_url = addon.get("manifest_url") or ""
        if m_url and api.is_stream_provider(addon):
            urls.add(m_url)
    try:
        urls |= custom_plugins.stream_provider_catalog_urls()
    except Exception as e:
        logger.debug(f"Unable to list custom stream providers: {e}")
    return urls


class DiscoverDropdownsMixin:
    """Filling the Discover toolbar's dropdowns (type, catalog, section, genre, year, language, country, network) from what the selected catalog supports."""

    def _create_discover_dropdown_factory(self):
        factory = Gtk.SignalListItemFactory()
        def _on_setup(_f, list_item):
            label = Gtk.Label(xalign=0.0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            # Generous: in the header bar the filters that do not fit go to
            # the "More Filters" menu rather than squeezing their labels.
            label.set_max_width_chars(30)
            list_item.set_child(label)
        def _on_bind(_f, list_item):
            label = list_item.get_child()
            item = list_item.get_item()
            txt = i18n.display(item.get_string() if item and hasattr(item, "get_string") else str(item or ""))
            label.set_text(txt)
            label.set_tooltip_text(txt)
        factory.connect("setup", _on_setup)
        factory.connect("bind", _on_bind)
        return factory

    def _create_discover_dropdown_list_factory(self):
        factory = Gtk.SignalListItemFactory()
        def _on_setup(_f, list_item):
            label = Gtk.Label(xalign=0.0)
            label.set_max_width_chars(_LIST_MAX_CHARS)
            list_item.set_child(label)
        def _on_bind(_f, list_item):
            label = list_item.get_child()
            item = list_item.get_item()
            txt = i18n.display(item.get_string() if item and hasattr(item, "get_string") else str(item or ""))
            # The list is only as wide as its rows insist on: a label that may
            # shrink was cut ("United Stat…") under a short button.
            is_long = len(txt) > _LIST_MAX_CHARS
            label.set_ellipsize(Pango.EllipsizeMode.END if is_long else Pango.EllipsizeMode.NONE)
            label.set_width_chars(_LIST_MAX_CHARS if is_long else -1)
            label.set_text(txt)
        factory.connect("setup", _on_setup)
        factory.connect("bind", _on_bind)
        return factory

    def _get_current_discover_type(self):
        if not hasattr(self, "type_dropdown") or not self.type_dropdown:
            return "all"
        sel = self.type_dropdown.get_selected()
        if hasattr(self, "_discover_type_items") and 0 <= sel < len(self._discover_type_items):
            return self._discover_type_items[sel][1]
        return "all"

    def _populate_discover_type_dropdown(self):
        window_addons.AddonsMixin._update_supported_media_types(self)

    def _populate_discover_catalog_dropdown(self, chosen_type):
        items = DiscoverDropdownsMixin._discover_catalog_items_for(self, chosen_type)
        self._discover_catalog_items = items
        if hasattr(self, "catalog_dropdown") and self.catalog_dropdown:
            prior_sync = getattr(self, "_syncing_discover_toolbar", False)
            self._syncing_discover_toolbar = True
            try:
                self.catalog_dropdown.set_model(Gtk.StringList.new([it["display_name"] for it in items]))
                self.catalog_dropdown.set_selected(0)
            finally:
                self._syncing_discover_toolbar = prior_sync

    def _discover_catalog_items_for(self, chosen_type):
        """Discover's catalog sources for chosen_type, in menu order: the
        built-in catalogs, "All Catalogs" / "All Providers", then each addon,
        Nuvio plugin and custom plugin that has browsable catalogs."""
        from . import api, tmdb_helper, tmdb_languages
        all_addons = api.database.get_addons()
        items = []
        # PopcornBox Catalog (TMDb) leads the list and is the default selection,
        # unless the user turned it off: then "All Catalogs" leads instead, the
        # catalogs of every enabled addon (Cinemeta or whatever is installed),
        # rather than Discover still browsing TMDb behind the user's back.
        popcorn_disabled = tmdb_helper.builtin_catalog_turned_off(all_addons)
        hindi_item = None
        # "All Catalogs" browses everything enabled; "All Providers" only the
        # addons and custom plugins that also provide streams.
        all_items = [
            {"display_name": "All Catalogs", "addon": None, "manifest_url": None,
             "addon_name": "All Catalogs", "_source": ALL_ADDON_CATALOGS},
            {"display_name": "All Providers", "addon": None, "manifest_url": None,
             "addon_name": "All Providers", "_source": ALL_STREAM_PROVIDERS},
        ]
        if popcorn_disabled:
            items.extend(all_items)
        if chosen_type in ("all", "movie_series", "movie", "series"):
            if not popcorn_disabled:
                items.append({
                    "display_name": "PopcornBox",
                    "addon": None,
                    "manifest_url": tmdb_helper.TMDB_BUILTIN_MANIFEST_URL,
                    "addon_name": "PopcornBox",
                    "_source": "tmdb_catalog"
                })
            if tmdb_helper.builtin_catalogs_enabled(
                    all_addons, tmdb_helper.TMDB_HINDI_ADDON_ID, tmdb_helper.TMDB_HINDI_MANIFEST_URL):
                hindi_item = {
                    "display_name": tmdb_languages.secondary_addon_name(),
                    "addon": None,
                    "manifest_url": tmdb_helper.TMDB_HINDI_MANIFEST_URL,
                    "addon_name": tmdb_languages.secondary_addon_name(),
                    "_source": "tmdb_catalog"
                }
                # Next to Catalog normally; behind the addons when Catalog is
                # off, so a general addon catalog is the default rather than
                # the Hindi-only one.
                if not popcorn_disabled:
                    items.append(hindi_item)
                    hindi_item = None
        if not popcorn_disabled:
            items.extend(all_items)

        seen_urls = set()
        for addon in all_addons:
            if not addon.get("enabled", True):
                continue
            if not addon.get("catalogs_enabled", True):
                continue
            m_url = addon.get("manifest_url") or ""
            if not m_url or m_url.startswith("builtin:"):
                continue
            if m_url in seen_urls:
                continue

            matches = False
            if chosen_type == "all":
                cats = api.get_addon_catalogs(addon, cache_only=True) or addon.get("catalogs", [])
                if any(api.is_catalog_browsable(c) for c in (cats or [])):
                    matches = True
            else:
                # The catalogs decide once known: an addon may declare a type
                # (for its streams) that none of its catalogs has.
                cats = api.get_addon_catalogs(addon, cache_only=True) or addon.get("catalogs", [])
                if cats:
                    matches = any(api.is_catalog_browsable(c)
                                  and api.is_catalog_type_match(c, chosen_type, addon.get("name")) for c in cats)
                else:
                    matches = api.has_catalog_resource(addon, media_type=chosen_type)

            if matches:
                seen_urls.add(m_url)
                name = addon.get("name") or "Unknown Addon"
                items.append({
                    "display_name": name,
                    "addon": addon,
                    "manifest_url": m_url,
                    "addon_name": name
                })

        if hindi_item:
            items.append(hindi_item)

        # Nuvio plugins that genuinely implement catalogs.
        from . import plugins
        for cat in plugins.get_catalogs(chosen_type):
            m_url = cat.get("manifest_url") or ""
            if not m_url or m_url in seen_urls:
                continue
            seen_urls.add(m_url)
            name = cat.get("addon_name") or "Nuvio"
            display_name = f"{name} (Nuvio)"
            items.append({
                "display_name": display_name,
                "addon": None,
                "manifest_url": m_url,
                "addon_name": display_name,
                "_source": "nuvio_plugin",
            })

        # Custom plugins can also declare catalog sections.
        from . import custom_plugins
        for cat in custom_plugins.get_catalogs(chosen_type):
            m_url = cat.get("manifest_url") or ""
            if not m_url or m_url in seen_urls:
                continue
            seen_urls.add(m_url)
            name = cat.get("addon_name") or "Custom Plugin"
            display_name = f"{name} (Plugin)"
            items.append({
                "display_name": display_name,
                "addon": None,
                "manifest_url": m_url,
                "addon_name": display_name,
                "_source": "custom_plugin",
            })
        return items

    def _populate_discover_section_dropdown(self, addon, chosen_type, catalog_item=None):
        from . import api, tmdb_helper
        if catalog_item is None:
            catalog_item = DiscoverDropdownsMixin._get_selected_discover_catalog_item(self)
        if addon is None and isinstance(catalog_item, dict) and isinstance(catalog_item.get("addon"), dict):
            addon = catalog_item["addon"]
        items = [{
            "display_name": "Sort by",
            "cat": None,
            "catalog_id": None
        }]

        if addon is not None:
            addon_cats = api.get_addon_catalogs(addon, cache_only=True) or addon.get("catalogs", [])
            if chosen_type != "all":
                matching_cats = [c for c in addon_cats if api.is_catalog_type_match(c, chosen_type, addon.get("name")) and api.is_catalog_browsable(c)]
            else:
                matching_cats = [c for c in addon_cats if api.is_catalog_browsable(c)]

            seen_ids = set()
            for c in matching_cats:
                cid = c.get("id") or ""
                if cid in seen_ids:
                    continue
                seen_ids.add(cid)
                name = c.get("name") or cid.title()
                items.append({
                    "display_name": name,
                    "cat": c,
                    "catalog_id": cid
                })
        elif catalog_item and (catalog_item.get("_source") == "nuvio_plugin" or str(catalog_item.get("manifest_url") or "").startswith("nuvio://")):
            from . import plugins
            m_url = catalog_item.get("manifest_url")
            matching_cats = [
                c for c in plugins.get_catalogs(chosen_type)
                if str(c.get("manifest_url") or "") == str(m_url)
            ]
            seen_ids = set()
            for c in matching_cats:
                cid = c.get("catalog_id") or ""
                if cid in seen_ids:
                    continue
                seen_ids.add(cid)
                name = c.get("catalog_name") or cid.title()
                items.append({
                    "display_name": name,
                    "cat": c,
                    "catalog_id": cid
                })
        elif catalog_item and (catalog_item.get("_source") == "custom_plugin" or str(catalog_item.get("manifest_url") or "").startswith("custom://")):
            from . import custom_plugins
            m_url = catalog_item.get("manifest_url")
            matching_cats = [
                c for c in custom_plugins.get_catalogs(chosen_type)
                if str(c.get("manifest_url") or "") == str(m_url)
            ]
            seen_ids = set()
            for c in matching_cats:
                cid = c.get("catalog_id") or ""
                if cid in seen_ids:
                    continue
                seen_ids.add(cid)
                name = c.get("catalog_name") or cid.title()
                items.append({
                    "display_name": name,
                    "cat": c,
                    "catalog_id": cid
                })
        elif (
            isinstance(catalog_item, dict)
            and catalog_item.get("manifest_url") == tmdb_helper.TMDB_HINDI_MANIFEST_URL
        ):
            # The secondary language: the same sections, in that language.
            kind = "all" if chosen_type in ("all", "movie_series") else chosen_type
            for cat in tmdb_helper.get_hindi_tmdb_catalogs("movie"):
                items.append({
                    "display_name": cat["catalog_name"],
                    "cat": {
                        "id": cat["catalog_id"],
                        "name": cat["catalog_name"],
                        "type": kind,
                        "extraSupported": cat["extraSupported"],
                        "_source": "tmdb_catalog",
                        "tmdb_sort": cat["tmdb_sort"],
                    },
                    "catalog_id": cat["catalog_id"],
                    "_source": "tmdb_catalog",
                })
        elif isinstance(catalog_item, dict) and catalog_item.get("_source") in _ALL_SOURCES:
            pass  # Rows come from many addons; there is no single section list.
        elif not (catalog_item is None and isinstance(getattr(self, "_discover_catalog_items", None), list)):
            # Default TMDb provider sections: Popular, Trending, Top Rated, New on Streaming
            tmdb_sections = [
                ("Popular", "popular"),
                ("Trending", "trending"),
                ("Top Rated", "top-rated"),
                ("New on Streaming", "new-on-streaming"),
            ]
            for s_name, s_id in tmdb_sections:
                items.append({
                    "display_name": s_name,
                    "cat": {
                        "id": s_id,
                        "name": s_name,
                        "type": "all" if chosen_type in ("all", "movie_series") else chosen_type,
                        "extraSupported": ["genre", "year", "language", "country", "network", "skip"],
                        "_source": "tmdb_catalog",
                        "tmdb_sort": {
                            "popular": "popular",
                            "trending": "trending",
                            "top-rated": "rating",
                            "new-on-streaming": "date",
                        }.get(s_id, "popular"),
                    },
                    "catalog_id": s_id,
                    "_source": "tmdb_catalog",
                })

        real_sections = [it for it in items if it.get("catalog_id") is not None]
        has_multiple_sections = len(real_sections) > 1
        self._discover_section_items = items
        if hasattr(self, "section_dropdown") and self.section_dropdown:
            prior_sync = getattr(self, "_syncing_discover_toolbar", False)
            self._syncing_discover_toolbar = True
            try:
                self.section_dropdown.set_model(Gtk.StringList.new([it["display_name"] for it in items]))
                self.section_dropdown.set_selected(0)
                self.section_dropdown.set_sensitive(has_multiple_sections)
                self.section_dropdown.set_visible(has_multiple_sections)
            finally:
                self._syncing_discover_toolbar = prior_sync

    def _discover_providers_only(self):
        """Whether Discover's "All Providers" entry is the active selection."""
        stack = getattr(self, "category_btn_stack", None)
        if stack is None or not hasattr(stack, "get_visible_child_name") or stack.get_visible_child_name() != "discover":
            return False
        item = DiscoverDropdownsMixin._get_selected_discover_catalog_item(self)
        return isinstance(item, dict) and item.get("_source") == ALL_STREAM_PROVIDERS

    def _get_selected_discover_catalog_item(self):
        items = getattr(self, "_discover_catalog_items", []) or []
        dropdown = getattr(self, "catalog_dropdown", None)
        selected = dropdown.get_selected() if dropdown and hasattr(dropdown, "get_selected") else 0
        if 0 <= selected < len(items):
            return items[selected]
        return None

    def _get_discover_capability_catalogs(self, addon, active_cat=None):
        """Return whether the selection is TMDb and its catalog declarations."""
        if isinstance(active_cat, dict):
            if active_cat.get("_source") == "tmdb_catalog":
                return True, []
            return False, [active_cat]

        if isinstance(addon, dict):
            if addon.get("_source") == "tmdb_catalog":
                return True, []
            from . import api
            catalogs = api.get_addon_catalogs(addon, cache_only=True) or addon.get("catalogs", [])
            if isinstance(active_cat, str) and active_cat:
                catalogs = [c for c in catalogs if isinstance(c, dict) and str(c.get("id") or c.get("catalog_id") or "") == active_cat]
            else:
                chosen_type = DiscoverDropdownsMixin._get_current_discover_type(self)
                if chosen_type not in (None, "all", "movie_series"):
                    catalogs = [
                        c for c in catalogs
                        if isinstance(c, dict) and api.is_catalog_type_match(c, chosen_type, addon.get("name"))
                    ]
            return False, [c for c in catalogs if isinstance(c, dict)]

        catalog_item = DiscoverDropdownsMixin._get_selected_discover_catalog_item(self)
        if not catalog_item:
            if isinstance(getattr(self, "_discover_catalog_items", None), list):
                return False, []
            # Keep direct helper calls and the initial empty toolbar on TMDb.
            return True, []

        source = catalog_item.get("_source")
        manifest_url = str(catalog_item.get("manifest_url") or "")
        from . import tmdb_helper
        if source in _ALL_SOURCES:
            # A filter is offered when any enabled addon's catalog can apply it.
            from . import api
            chosen_type = DiscoverDropdownsMixin._get_current_discover_type(self) if hasattr(self, "type_dropdown") else "all"
            providers = stream_provider_urls() if source == ALL_STREAM_PROVIDERS else None
            catalogs = []
            for item in getattr(self, "_discover_catalog_items", None) or []:
                item_addon = item.get("addon")
                if not isinstance(item_addon, dict):
                    continue
                if providers is not None and item.get("manifest_url") not in providers:
                    continue
                for c in api.get_addon_catalogs(item_addon, cache_only=True) or item_addon.get("catalogs", []) or []:
                    if not isinstance(c, dict) or not api.is_catalog_browsable(c):
                        continue
                    if chosen_type in (None, "all", "movie_series") or api.is_catalog_type_match(c, chosen_type, item_addon.get("name")):
                        catalogs.append(c)
            return False, catalogs
        if source == "tmdb_catalog" or manifest_url in (tmdb_helper.TMDB_BUILTIN_MANIFEST_URL, tmdb_helper.TMDB_HINDI_MANIFEST_URL):
            return True, []

        chosen_type = DiscoverDropdownsMixin._get_current_discover_type(self) if hasattr(self, "type_dropdown") else "all"
        catalogs = []
        if source == "nuvio_plugin" or manifest_url.startswith("nuvio://"):
            from . import plugins
            catalogs = [
                c for c in plugins.get_catalogs(chosen_type)
                if isinstance(c, dict) and str(c.get("manifest_url") or "") == manifest_url
            ]
        elif source == "custom_plugin" or manifest_url.startswith("custom://"):
            from . import custom_plugins
            catalogs = [
                c for c in custom_plugins.get_catalogs(chosen_type)
                if isinstance(c, dict) and str(c.get("manifest_url") or "") == manifest_url
            ]
        if isinstance(active_cat, str) and active_cat:
            catalogs = [c for c in catalogs if str(c.get("id") or c.get("catalog_id") or "") == active_cat]
        return False, catalogs

    def _catalog_supports_extra(self, addon, active_cat, extra_names):
        """Check whether the given active_cat or addon declares support for any of extra_names."""
        is_tmdb, catalogs = DiscoverDropdownsMixin._get_discover_capability_catalogs(self, addon, active_cat)
        if is_tmdb:
            # The built-in TMDb provider supports all primary filters.
            return True, None
        for c in catalogs:
            if not isinstance(c, dict):
                continue
            extra_sup = [str(x).strip().lower() for x in (c.get("extraSupported") or [])]
            for target in extra_names:
                if target.lower() in extra_sup:
                    return True, None
            for ex in (c.get("extra") or []):
                ex_name = str(ex.get("name") if isinstance(ex, dict) else ex).lower()
                for target in extra_names:
                    if ex_name == target.lower():
                        opts = ex.get("options") if isinstance(ex, dict) else None
                        return True, opts
        return False, None

    def _is_audio_or_live_tv_discover_context(self, addon, chosen_type, active_cat=None):
        normalized_type = str(chosen_type or "all").strip().lower()
        if normalized_type in ("tv", "channel", "channels", "tvchannel", "live", "music", "radio"):
            return True
        if isinstance(active_cat, dict):
            active_type = str(active_cat.get("type") or "").strip().lower()
            if active_type in ("tv", "channel", "channels", "tvchannel", "live", "music", "radio", "podcast"):
                return True
        if normalized_type != "all" or not isinstance(addon, dict):
            return False

        from . import api
        catalogs = api.get_addon_catalogs(addon, cache_only=True) or addon.get("catalogs", [])
        catalogs = [c for c in catalogs if isinstance(c, dict) and api.is_catalog_browsable(c)]
        if not catalogs:
            return False

        addon_name = addon.get("name") or ""
        audio_types = {"music", "radio", "podcast"}
        live_tv_types = {"tv", "channel", "channels", "tvchannel", "live"}
        for catalog in catalogs:
            catalog_type = str(catalog.get("type") or "").strip().lower()
            if catalog_type in audio_types or catalog_type in live_tv_types:
                continue
            if api.is_catalog_type_match(catalog, "tv", addon_name):
                continue
            return False
        return True

    def _set_discover_filter_dropdowns_visible(self, visible):
        for attr in ("genre_dropdown", "year_dropdown", "language_dropdown", "country_dropdown", "network_dropdown"):
            dropdown = getattr(self, attr, None)
            if dropdown is not None:
                if not visible:
                    dropdown.set_sensitive(False)
                dropdown.set_visible(visible and dropdown.get_sensitive())

    def _populate_discover_genre_dropdown(self, addon, chosen_type, active_cat=None):
        from . import database
        is_tmdb, capability_catalogs = DiscoverDropdownsMixin._get_discover_capability_catalogs(self, addon, active_cat)
        if not is_tmdb and addon is None and active_cat is None:
            # All Catalogs includes the built-in catalog, which filters by every
            # film genre; the addons' own sections ("Top 10 Movies") are not genres.
            selected = DiscoverDropdownsMixin._get_selected_discover_catalog_item(self) or {}
            is_tmdb = selected.get("_source") == ALL_ADDON_CATALOGS and any(
                item.get("_source") == "tmdb_catalog" for item in self._discover_catalog_items)
        if is_tmdb:
            genres = database.get_available_genres(chosen_type)
            self._discover_genre_items = ["Genre"] + genres
            if hasattr(self, "genre_dropdown") and self.genre_dropdown:
                self.genre_dropdown.set_model(Gtk.StringList.new(self._discover_genre_items))
                self.genre_dropdown.set_selected(0)
                self.genre_dropdown.set_sensitive(True)
                self.genre_dropdown.set_visible(True)
            return
        if self._is_audio_or_live_tv_discover_context(addon, chosen_type, active_cat):
            # Channel catalogs get no TMDb genres, years or languages, only the
            # categories they declare (countries, sports, news…).
            self._set_discover_filter_dropdowns_visible(False)
            options = declared_genre_options(capability_catalogs)
            self._discover_genre_items = [genre_options_placeholder(options)] + options
            if getattr(self, "genre_dropdown", None):
                self.genre_dropdown.set_model(Gtk.StringList.new(self._discover_genre_items))
                self.genre_dropdown.set_selected(0)
                self.genre_dropdown.set_sensitive(bool(options))
                self.genre_dropdown.set_visible(bool(options))
            return

        # Beside films, a channel catalog's countries and sports are not genres.
        cats = [c for c in capability_catalogs
                if not (isinstance(c, dict) and str(c.get("type") or "").strip().lower() in _LIVE_AUDIO_TYPES)]
        supports_genre = False
        declared_genres = []

        for c in cats:
            if not isinstance(c, dict):
                if isinstance(addon, dict) and isinstance(addon.get("catalogs"), list):
                    matching = [cat for cat in addon["catalogs"] if isinstance(cat, dict) and cat.get("id") == c]
                    c = matching[0] if matching else {"id": str(c or "")}
                else:
                    c = {"id": str(c or "")}
            cid = str(c.get("id") or "").lower()
            if cid in ("year", "years"):
                continue
            extra_sup = {str(x).strip().lower() for x in (c.get("extraSupported") or [])}
            if "genre" in extra_sup:
                supports_genre = True
            c_genres = c.get("genres") or []
            if c_genres:
                for g in c_genres:
                    if not (str(g).isdigit() and len(str(g)) == 4):
                        supports_genre = True
                        if g not in declared_genres:
                            declared_genres.append(g)
            for ex in (c.get("extra") or []):
                ex_name = ex.get("name") if isinstance(ex, dict) else ex
                if str(ex_name or "").strip().lower() == "genre":
                    if isinstance(ex, dict) and ex.get("options"):
                        for opt in ex["options"]:
                            if not (str(opt).isdigit() and len(str(opt)) == 4):
                                supports_genre = True
                                if opt not in declared_genres:
                                    declared_genres.append(opt)
                    else:
                        supports_genre = True

        if hasattr(self, "genre_dropdown") and self.genre_dropdown:
            if not supports_genre:
                self._discover_genre_items = ["Genre"]
                self.genre_dropdown.set_model(Gtk.StringList.new(self._discover_genre_items))
                self.genre_dropdown.set_selected(0)
                self.genre_dropdown.set_sensitive(False)
                self.genre_dropdown.set_visible(False)
            else:
                genres_to_use = declared_genres if declared_genres else database.get_available_genres(chosen_type)
                self._discover_genre_items = ["Genre"] + genres_to_use
                self.genre_dropdown.set_model(Gtk.StringList.new(self._discover_genre_items))
                self.genre_dropdown.set_selected(0)
                self.genre_dropdown.set_sensitive(True)
                self.genre_dropdown.set_visible(True)

    def _populate_discover_year_dropdown(self, addon, chosen_type, active_cat=None):
        from . import database
        is_tmdb, capability_catalogs = DiscoverDropdownsMixin._get_discover_capability_catalogs(self, addon, active_cat)
        if is_tmdb:
            years = database.get_available_years(chosen_type)
            self._discover_year_items = ["Year"] + years
            if hasattr(self, "year_dropdown") and self.year_dropdown:
                self.year_dropdown.set_model(Gtk.StringList.new(self._discover_year_items))
                self.year_dropdown.set_selected(0)
                self.year_dropdown.set_sensitive(True)
                self.year_dropdown.set_visible(True)
            return
        if self._is_audio_or_live_tv_discover_context(addon, chosen_type, active_cat):
            self._discover_year_items = ["Year"]
            if getattr(self, "year_dropdown", None):
                self.year_dropdown.set_model(Gtk.StringList.new(self._discover_year_items))
                self.year_dropdown.set_selected(0)
                self.year_dropdown.set_sensitive(False)
                self.year_dropdown.set_visible(False)
            return

        cats = capability_catalogs
        supports_year = False
        declared_years = []
        for c in cats:
            if isinstance(c, dict):
                for ex in (c.get("extra") or []):
                    if isinstance(ex, dict) and str(ex.get("name") or "").strip().lower() == "year":
                        for opt in ex.get("options") or []:
                            if str(opt) not in declared_years:
                                declared_years.append(str(opt))
        for c in cats:
            if not isinstance(c, dict):
                if isinstance(addon, dict) and isinstance(addon.get("catalogs"), list):
                    matching = [cat for cat in addon["catalogs"] if isinstance(cat, dict) and cat.get("id") == c]
                    c = matching[0] if matching else {"id": str(c or "")}
                else:
                    c = {"id": str(c or "")}
            extra_sup = {str(x).strip().lower() for x in (c.get("extraSupported") or [])}
            if "year" in extra_sup:
                supports_year = True
                break
            for ex in (c.get("extra") or []):
                ex_name = ex.get("name") if isinstance(ex, dict) else ex
                if str(ex_name or "").strip().lower() == "year":
                    supports_year = True
                    break
            cid = str(c.get("id") or "").lower()
            if cid in ("year", "years", "acc85513", "tmdb.year"):
                supports_year = True
                break

        if hasattr(self, "year_dropdown") and self.year_dropdown:
            if supports_year:
                years = declared_years or database.get_available_years(chosen_type)
                self._discover_year_items = ["Year"] + years
                self.year_dropdown.set_model(Gtk.StringList.new(self._discover_year_items))
                self.year_dropdown.set_selected(0)
                self.year_dropdown.set_sensitive(True)
                self.year_dropdown.set_visible(True)
            else:
                self._discover_year_items = ["Year"]
                self.year_dropdown.set_model(Gtk.StringList.new(self._discover_year_items))
                self.year_dropdown.set_selected(0)
                self.year_dropdown.set_sensitive(False)
                self.year_dropdown.set_visible(False)

    def _populate_discover_language_dropdown(self, addon, chosen_type, active_cat=None):
        from . import database
        if self._is_audio_or_live_tv_discover_context(addon, chosen_type, active_cat):
            self._discover_language_items = ["Language"]
            if getattr(self, "language_dropdown", None):
                self.language_dropdown.set_model(Gtk.StringList.new(self._discover_language_items))
                self.language_dropdown.set_selected(0)
                self.language_dropdown.set_sensitive(False)
                self.language_dropdown.set_visible(False)
            return

        res = self._catalog_supports_extra(addon, active_cat, ["language", "lang", "languages"]) if hasattr(self, "_catalog_supports_extra") else DiscoverDropdownsMixin._catalog_supports_extra(self, addon, active_cat, ["language", "lang", "languages"])
        if isinstance(res, tuple) and len(res) == 2:
            supports_lang, opts = res
        else:
            supports_lang, opts = True, None
        if hasattr(self, "language_dropdown") and self.language_dropdown:
            if not supports_lang:
                self._discover_language_items = ["Language"]
                self.language_dropdown.set_model(Gtk.StringList.new(self._discover_language_items))
                self.language_dropdown.set_selected(0)
                self.language_dropdown.set_sensitive(False)
                self.language_dropdown.set_visible(False)
            else:
                langs = preferred_order.languages_first([str(x) for x in opts]) if opts else database.get_available_languages()
                self._discover_language_items = ["Language"] + langs
                self.language_dropdown.set_model(Gtk.StringList.new(self._discover_language_items))
                self.language_dropdown.set_selected(0)
                self.language_dropdown.set_sensitive(bool(langs))
                self.language_dropdown.set_visible(bool(langs))

    def _populate_discover_country_dropdown(self, addon, chosen_type, active_cat=None):
        from . import database
        if self._is_audio_or_live_tv_discover_context(addon, chosen_type, active_cat):
            self._discover_country_items = ["Country"]
            if getattr(self, "country_dropdown", None):
                self.country_dropdown.set_model(Gtk.StringList.new(self._discover_country_items))
                self.country_dropdown.set_selected(0)
                self.country_dropdown.set_sensitive(False)
                self.country_dropdown.set_visible(False)
            return

        res = self._catalog_supports_extra(addon, active_cat, ["country", "origin_country", "countries"]) if hasattr(self, "_catalog_supports_extra") else DiscoverDropdownsMixin._catalog_supports_extra(self, addon, active_cat, ["country", "origin_country", "countries"])
        if isinstance(res, tuple) and len(res) == 2:
            supports_country, opts = res
        else:
            supports_country, opts = True, None
        if hasattr(self, "country_dropdown") and self.country_dropdown:
            if not supports_country:
                self._discover_country_items = ["Country"]
                self.country_dropdown.set_model(Gtk.StringList.new(self._discover_country_items))
                self.country_dropdown.set_selected(0)
                self.country_dropdown.set_sensitive(False)
                self.country_dropdown.set_visible(False)
            else:
                countries = preferred_order.countries_first([str(x) for x in opts]) if opts else database.get_available_countries(chosen_type)
                self._discover_country_items = ["Country"] + countries
                self.country_dropdown.set_model(Gtk.StringList.new(self._discover_country_items))
                self.country_dropdown.set_selected(0)
                self.country_dropdown.set_sensitive(bool(countries))
                self.country_dropdown.set_visible(bool(countries))

    def _populate_discover_network_dropdown(self, addon=None, chosen_type="all", active_cat=None):
        if self._is_audio_or_live_tv_discover_context(addon, chosen_type, active_cat) or chosen_type in ("channel", "live", "music", "radio", "podcast"):
            self._discover_network_items = ["Network"]
            if getattr(self, "network_dropdown", None):
                self.network_dropdown.set_model(Gtk.StringList.new(self._discover_network_items))
                self.network_dropdown.set_selected(0)
                self.network_dropdown.set_sensitive(False)
                self.network_dropdown.set_visible(False)
            return

        res = self._catalog_supports_extra(addon, active_cat, ["network", "networks", "provider", "providers"]) if hasattr(self, "_catalog_supports_extra") else DiscoverDropdownsMixin._catalog_supports_extra(self, addon, active_cat, ["network", "networks", "provider", "providers"])
        if isinstance(res, tuple) and len(res) == 2:
            supports_network, opts = res
        else:
            supports_network, opts = True, None
        if getattr(self, "network_dropdown", None):
            if not supports_network:
                self._discover_network_items = ["Network"]
                self.network_dropdown.set_model(Gtk.StringList.new(self._discover_network_items))
                self.network_dropdown.set_selected(0)
                self.network_dropdown.set_sensitive(False)
                self.network_dropdown.set_visible(False)
            else:
                if opts:
                    options = ["Network"] + [str(x) for x in opts]
                else:
                    options = tmdb_networks.dropdown_options(chosen_type)
                # Every change of type or catalog comes here: the long list
                # is put in the dropdown only when it is another one.
                if getattr(self, "_discover_network_items", None) is not options:
                    self._discover_network_items = options
                    self.network_dropdown.set_model(Gtk.StringList.new(options))
                self.network_dropdown.set_selected(0)
                self.network_dropdown.set_sensitive(len(options) > 1)
                self.network_dropdown.set_visible(True)

    def _refresh_preferred_order(self):
        """The preferred languages changed: put them first in the Language,
        Country and Network lists, keeping what is selected."""
        from . import database
        own_lists = {"language": database.get_available_languages,
                     "country": lambda: database.get_available_countries(self._get_current_discover_type())}
        for name, first in (("language", preferred_order.languages_first), ("country", preferred_order.countries_first)):
            items = getattr(self, f"_discover_{name}_items", None)
            dropdown = getattr(self, f"{name}_dropdown", None)
            if not dropdown or not items:
                continue
            # The app's own list anew: the former languages leave the top.
            own = own_lists[name]()
            ordered = items[:1] + (own if set(own) == set(items[1:]) else first(items[1:]))
            if ordered == items:
                continue
            selected = dropdown.get_selected_item()
            prior = getattr(self, "_syncing_discover_toolbar", False)
            self._syncing_discover_toolbar = True
            try:
                setattr(self, f"_discover_{name}_items", ordered)
                dropdown.set_model(Gtk.StringList.new(ordered))
                self._restore_dropdown_selection(dropdown, ordered, selected.get_string() if selected else None)
            finally:
                self._syncing_discover_toolbar = prior
        self._refresh_network_names()

    def _refresh_network_names(self):
        """Fill the Network list again after a content filter changed: it
        leaves adult names out while those are hidden. An addon's own list stays."""
        items = getattr(self, "_discover_network_items", None)
        if not getattr(self, "network_dropdown", None) or not tmdb_networks.is_own_list(items):
            return
        options = tmdb_networks.dropdown_options(self._get_current_discover_type())
        if options is items:
            return
        selected = self.network_dropdown.get_selected_item()
        prior = getattr(self, "_syncing_discover_toolbar", False)
        self._syncing_discover_toolbar = True
        try:
            self._discover_network_items = options
            self.network_dropdown.set_model(Gtk.StringList.new(options))
            self._restore_dropdown_selection(self.network_dropdown, options, selected.get_string() if selected else None)
            if not self.network_dropdown.get_selected():
                self.current_network = None
        finally:
            self._syncing_discover_toolbar = prior

    def _restore_dropdown_selection(self, dropdown, items, target_str):
        if not dropdown or not target_str or not items:
            return
        if target_str in items:
            dropdown.set_selected(items.index(target_str))
        else:
            dropdown.set_selected(0)
