# window_discover_filters.py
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

"""Library sort/genre dropdowns and the Discover filter toolbar (type, catalog, section, genre, year, language, country, network, quick filter)."""

import gi
from gettext import gettext as _
from .utils import (
    logger,
    debug_log,
)
import threading
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk, Pango
from .window_common import (
    _extract_active_discover_query,
)
from . import window_addons
from . import window_unique


def restore_flowbox_grid_layout(flowbox):
    """Put back the card grid layout an empty-state message replaced."""
    layout = getattr(flowbox, "_empty_layout", None)
    if isinstance(layout, tuple) and len(layout) == 3:
        flowbox._empty_layout = None
        halign, per_line, homogeneous = layout
        flowbox.set_halign(halign)
        flowbox.set_max_children_per_line(per_line)
        flowbox.set_homogeneous(homogeneous)


def declared_genre_options(catalogs):
    """The genre options live TV and radio catalogs declare themselves, in order.

    Channel addons put their own categories in the genre extra (Clown IPTV lists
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


class DiscoverFiltersMixin:
    """Library sort/genre dropdowns and the Discover filter toolbar (type, catalog, section, genre, year, language, country, network, quick filter)."""

    def _sync_library_genre_dropdown_selection(self, genre):
        if not hasattr(self, "library_genre_dropdown") or self.library_genre_dropdown is None:
            return
        model = self.library_genre_dropdown.get_model()
        if not model:
            return
        target = genre or _("All Genres")
        target_idx = 0
        for i in range(model.get_n_items()):
            item_str = model.get_string(i)
            if item_str == target or (not genre and item_str in ("All Genres", _("All Genres"), "All", _("All"))):
                target_idx = i
                break
        self._syncing_genre_dropdown = True
        try:
            self.library_genre_dropdown.set_selected(target_idx)
        finally:
            self._syncing_genre_dropdown = False

    def _update_genre_dropdown(self, media_type=None):
        if not hasattr(self, "library_genre_dropdown") or self.library_genre_dropdown is None or not hasattr(self.library_genre_dropdown, "set_model"):
            return
        from . import database
        m_type = media_type or getattr(self, "_current_discover_type", "all")
        if m_type == "all":
            m_type = getattr(self, "current_media_type", "movie")

        cur_sort = getattr(self, "current_sort", "Popular")

        if cur_sort == "Year" or (len(str(cur_sort)) == 4 and str(cur_sort).isdigit()):
            # Context: Years (All Years first, then current year to 1960)
            context_mode = "year"
            import datetime
            curr_y = datetime.datetime.now().year
            years = [str(y) for y in range(curr_y, 1959, -1)]
            items = [_("All Years")] + years
            target_val = getattr(self, "current_year", None) or _("All Years")
        elif cur_sort == "Language":
            # Context: Languages
            context_mode = "language"
            items = database.get_available_languages()
            target_val = getattr(self, "current_language", "English") or "English"
        elif cur_sort in getattr(self, "_dropdown_catalogs_map", {}):
            # Context: Addon catalog genres
            context_mode = f"catalog:{cur_sort}"
            cat_info = self._dropdown_catalogs_map.get(cur_sort)
            cat_genres = cat_info.get("genres") if cat_info else None
            if cat_genres:
                items = [_("All Genres")] + [g for g in cat_genres if g not in ("All", "All Genres")]
            else:
                items = [_("All Genres")]
            target_val = getattr(self, "current_genre", None) or _("All Genres")
        else:
            # Context: Narrative genres (Popular, Recent, Featured, Trending, Genre)
            context_mode = f"genres:{m_type}"
            sorted_genres = database.get_available_genres(m_type)
            items = [_("All Genres")] + sorted_genres
            target_val = getattr(self, "current_genre", None) or _("All Genres")

        # Fast path: if the dropdown model already matches this context, don't recreate Gtk.StringList
        if getattr(self, "_current_genre_context", None) == context_mode and hasattr(self.library_genre_dropdown, "get_model"):
            model = self.library_genre_dropdown.get_model()
            if model and model.get_n_items() == len(items):
                target_idx = 0
                if target_val:
                    for i in range(model.get_n_items()):
                        if model.get_string(i) == target_val:
                            target_idx = i
                            break
                self._syncing_genre_dropdown = True
                try:
                    self.library_genre_dropdown.set_selected(target_idx)
                finally:
                    self._syncing_genre_dropdown = False
                return

        self._current_genre_context = context_mode
        self._syncing_genre_dropdown = True
        try:
            self.library_genre_dropdown.set_model(Gtk.StringList.new(items))

            target_idx = 0
            if target_val and target_val in items:
                target_idx = items.index(target_val)
            elif cur_sort == "Year" and items:
                target_idx = 0
                self.current_year = None
            elif cur_sort == "Language" and items:
                target_idx = 0
                self.current_language = items[0]
                self.current_genre = items[0]
            else:
                self.current_genre = None

            self.library_genre_dropdown.set_selected(target_idx)
        except Exception as e:
            logger.error(f"Error updating library_genre_dropdown: {e}")
        finally:
            self._syncing_genre_dropdown = False

    def _sync_library_sort_dropdown_selection(self, sort_or_year):
        if not hasattr(self, "library_sort_dropdown") or self.library_sort_dropdown is None:
            return
        model = self.library_sort_dropdown.get_model()
        if not model:
            return
        target = sort_or_year or "Popular"
        target_idx = 0
        found = False
        for i in range(model.get_n_items()):
            item_str = model.get_string(i)
            if item_str == target:
                target_idx = i
                found = True
                break
        if not found and target.isdigit() and len(target) == 4:
            for i in range(model.get_n_items()):
                if model.get_string(i) == "Year":
                    target_idx = i
                    break
        self._syncing_sort_dropdown = True
        try:
            self.library_sort_dropdown.set_selected(target_idx)
        finally:
            self._syncing_sort_dropdown = False

    def _update_sort_dropdown(self, media_type=None):
        if not hasattr(self, "library_sort_dropdown") or self.library_sort_dropdown is None or not hasattr(self.library_sort_dropdown, "set_model"):
            return
        from . import api
        m_type = media_type or getattr(self, "_current_discover_type", "all")
        if m_type == "all":
            m_type = getattr(self, "current_media_type", "movie")

        base_items = ["Popular", "Recent", "Featured", "Trending", "Year", "Language", "Genre"]

        self._dropdown_catalogs_map = {}

        target_type = m_type if m_type != "all" else "movie"
        try:
            catalogs = api.get_available_catalogs(target_type)
        except Exception:
            catalogs = []

        cat_names = []
        for c in catalogs:
            raw_name = c.get("display_name") or c.get("name") or c.get("catalog_name") or c.get("catalog_id")
            if not raw_name:
                continue
            addon_name = c.get("addon_name") or ""
            if addon_name and addon_name.lower() not in raw_name.lower():
                disp = f"{addon_name} - {raw_name}"
            else:
                disp = raw_name
            if disp not in base_items and disp not in cat_names:
                cat_names.append(disp)
                self._dropdown_catalogs_map[disp] = c

        items = base_items + cat_names

        current_selected = getattr(self, "current_sort", "Popular")
        context_mode = f"sort:{target_type}:{len(items)}"
        if getattr(self, "_current_sort_context", None) == context_mode and hasattr(self.library_sort_dropdown, "get_model"):
            model = self.library_sort_dropdown.get_model()
            if model and model.get_n_items() == len(items):
                target_idx = 0
                if current_selected and current_selected in items:
                    target_idx = items.index(current_selected)
                elif getattr(self, "current_year", None) and "Year" in items:
                    target_idx = items.index("Year")
                elif current_selected and len(current_selected) == 4 and current_selected.isdigit() and "Year" in items:
                    target_idx = items.index("Year")
                self._syncing_sort_dropdown = True
                try:
                    self.library_sort_dropdown.set_selected(target_idx)
                finally:
                    self._syncing_sort_dropdown = False
                return

        self._current_sort_context = context_mode
        self._syncing_sort_dropdown = True
        try:
            self.library_sort_dropdown.set_model(Gtk.StringList.new(items))

            target_idx = 0
            if current_selected and current_selected in items:
                target_idx = items.index(current_selected)
            elif getattr(self, "current_year", None) and "Year" in items:
                target_idx = items.index("Year")
            elif current_selected and len(current_selected) == 4 and current_selected.isdigit() and "Year" in items:
                target_idx = items.index("Year")
            else:
                self.current_sort = "Popular" if "Popular" in items else (items[0] if items else "Popular")

            self.library_sort_dropdown.set_selected(target_idx)
        except Exception as e:
            logger.error(f"Error updating library_sort_dropdown: {e}")
        finally:
            self._syncing_sort_dropdown = False

    def _on_library_sort_changed(self, dropdown, pspec):
        if getattr(self, "_syncing_sort_dropdown", False):
            return
        selected_item = dropdown.get_selected_item()
        if not selected_item:
            return
        self._cancel_all_background_fetching()
        self._clear_discover_search_on_filter_change()
        self._set_discover_spinner_active(True)
        sort_str = selected_item.get_string()
        self.current_sort = sort_str

        if len(sort_str) == 4 and sort_str.isdigit():
            self.current_year = sort_str
        elif sort_str == "Year":
            pass
        else:
            self.current_year = None

        if sort_str == "Language":
            if not getattr(self, "current_language", None):
                self.current_language = "English"
            self.current_genre = self.current_language
        elif sort_str == "Genre":
            self.current_language = None
            if not getattr(self, "current_genre", None):
                self.current_genre = None
        else:
            self.current_language = None
            self.current_genre = None

        cat_map = getattr(self, "_dropdown_catalogs_map", {})
        if sort_str in cat_map:
            cat_info = cat_map[sort_str]
            self.current_catalog = dict(cat_info)
            self._current_discover_addon = cat_info.get("manifest_url")
            self.library_stack.set_visible_child_name("content")
            self._apply_sort_to_current_catalog()
            self._refresh_content()
            return
        else:
            self._current_discover_addon = None

        debug_log(f"library_sort_dropdown changed: selected='{sort_str}', current_sort='{self.current_sort}', current_year='{self.current_year}'")

        m_type = getattr(self, "_current_discover_type", "all")
        if m_type == "all":
            m_type = getattr(self, "current_media_type", "movie")
        self._update_genre_dropdown(m_type)

        cur_lib_page = self.library_stack.get_visible_child_name() if hasattr(self, "library_stack") else "discover"
        if cur_lib_page == "discover":
            if self._is_unique_mode_active() is True:
                self.library_stack.set_visible_child_name("unique")
                self._refresh_unique_combined_view()
            else:
                filter_type = getattr(self, "_current_discover_type", "all")
                self._refresh_discover_page(filter_media_type=filter_type, filter_addon_url=None, force_refresh=True)
        elif self._is_unique_mode_active() is True:
            self.library_stack.set_visible_child_name("unique")
            self._refresh_unique_combined_view()
        elif cur_lib_page == "content":
            self._apply_sort_to_current_catalog()
            self._refresh_content()
        else:
            self._apply_sort_to_current_catalog()
            self._refresh_content()

    def _apply_sort_to_current_catalog(self):
        """Map self.current_sort / self.current_year / self.current_language / addon catalog to current_catalog."""
        import datetime
        m_type = getattr(self, "current_media_type", "movie")
        if not hasattr(self, "current_catalog") or not self.current_catalog:
            if m_type == "anime":
                from . import api
                avail_anime = api.get_available_catalogs("anime")
                if avail_anime:
                    self.current_catalog = dict(avail_anime[0])
                else:
                    self.current_catalog = None
            else:
                self.current_catalog = {
                    "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
                    "catalog_id": "top",
                    "media_type": m_type,
                    "display_name": "Popular Content"
                }

        cur_sort = getattr(self, "current_sort", "Popular")

        cat_map = getattr(self, "_dropdown_catalogs_map", {})
        if cur_sort in cat_map:
            cat_info = cat_map[cur_sort]
            self.current_catalog = dict(cat_info)
            disp_title = self.current_catalog.get("display_name") or self.current_catalog.get("name") or cur_sort
            if getattr(self, "current_genre", None):
                disp_title += f" · {self.current_genre}"
            if hasattr(self, "discover_grid_title") and hasattr(self.discover_grid_title, "set_text"):
                self.discover_grid_title.set_text(disp_title)
            return

        # If current_catalog is already a dedicated addon catalog supporting the active genre, don't overwrite its catalog_id with 'top'
        if getattr(self, "current_genre", None) and self.current_catalog and self.current_catalog.get("manifest_url") and "cinemeta" not in str(self.current_catalog.get("manifest_url", "")).lower() and "kitsu" not in str(self.current_catalog.get("manifest_url", "")).lower():
            disp_title = self.current_catalog.get("display_name") or self.current_catalog.get("name") or "Catalog"
            if self.current_genre and self.current_genre not in disp_title:
                disp_title += f" — {self.current_genre}"
            if hasattr(self, "discover_grid_title") and hasattr(self.discover_grid_title, "set_text"):
                self.discover_grid_title.set_text(disp_title)
            return

        is_anime = (m_type == "anime") or ("kitsu" in str(self.current_catalog.get("manifest_url", "")).lower())

        if is_anime:
            from . import api
            cur_year = getattr(self, "current_year", None)
            if cur_sort == "Year" or (cur_year and len(str(cur_year)) == 4 and str(cur_year).isdigit()):
                yr_val = str(cur_year) if cur_year and len(str(cur_year)) == 4 and str(cur_year).isdigit() else "2024"
                avail_cats = api.get_available_catalogs("anime")
                yr_cat = next((c for c in avail_cats if api.catalog_supports_genre(c, yr_val)), None)
                if yr_cat:
                    self.current_catalog = dict(yr_cat)
                    base_title = f"Anime — {cur_year}" if (cur_year and len(str(cur_year)) == 4 and str(cur_year).isdigit()) else "Anime — All Years"
                    self.current_catalog["display_name"] = base_title
                    if hasattr(self, "discover_grid_title") and hasattr(self.discover_grid_title, "set_text"):
                        self.discover_grid_title.set_text(base_title)
                    return
            avail_cats = api.get_available_catalogs("anime")
            if avail_cats:
                matching_cat = None
                for cat in avail_cats:
                    cid = str(cat.get("catalog_id") or "").lower()
                    cname = str(cat.get("catalog_name") or "").lower()
                    if cur_sort == "Featured" and ("top" in cid or "rating" in cid or "featured" in cname or "top rated" in cname):
                        matching_cat = cat
                        break
                    elif cur_sort == "Trending" and ("trend" in cid or "trend" in cname or "popular" in cid):
                        matching_cat = cat
                        break
                    elif (cur_sort in ["Genre", "Popular"] or getattr(self, "current_genre", None)) and ("pop" in cid or "top" in cid or "pop" in cname):
                        matching_cat = cat
                        break
                if not matching_cat:
                    matching_cat = avail_cats[0]
                self.current_catalog = dict(matching_cat)
            else:
                self.current_catalog["manifest_url"] = "https://v3-cinemeta.strem.io/manifest.json"
                if cur_sort == "Featured":
                    cat_id = "imdbRating"
                    base_title = "Featured Anime"
                elif cur_sort in ["Recent", "Year"] or getattr(self, "current_year", None):
                    cat_id = "year"
                    base_title = "New Anime"
                else:
                    cat_id = "top"
                    base_title = "Popular Anime"
                self.current_catalog["catalog_id"] = cat_id
                self.current_catalog["media_type"] = "series"
                self.current_catalog["display_name"] = base_title
        else:
            if not self.current_catalog.get("manifest_url") or "kitsu" in str(self.current_catalog.get("manifest_url", "")).lower():
                self.current_catalog["manifest_url"] = "https://v3-cinemeta.strem.io/manifest.json"
            active_disc_type = getattr(self, "_current_discover_type", None)
            if active_disc_type == "all" and getattr(self, "category_btn_stack", None) and getattr(self.category_btn_stack, "get_visible_child_name", lambda: None)() == "discover":
                type_lbl = "Discover"
            elif m_type == "movie":
                type_lbl = "Movies"
            elif m_type == "series":
                type_lbl = "Series"
            elif m_type == "anime":
                type_lbl = "Anime"
            else:
                type_lbl = "Content"
            cur_year = getattr(self, "current_year", None)

            if cur_sort == "Year" or (cur_year and len(str(cur_year)) == 4 and str(cur_year).isdigit()):
                cat_id = "year"
                if cur_year and len(str(cur_year)) == 4 and str(cur_year).isdigit():
                    base_title = f"{type_lbl} — {cur_year}"
                else:
                    base_title = f"{type_lbl} — All Years"
            elif cur_sort == "Language":
                from . import api
                lang_val = getattr(self, "current_language", "English") or "English"
                avail_cats = api.get_available_catalogs(m_type)
                matching_cat = next((c for c in avail_cats if api.catalog_supports_genre(c, lang_val)), None)
                if matching_cat:
                    self.current_catalog = dict(matching_cat)
                    base_title = f"{type_lbl} — {lang_val}"
                    self.current_catalog["display_name"] = base_title
                    if hasattr(self, "discover_grid_title") and hasattr(self.discover_grid_title, "set_text"):
                        self.discover_grid_title.set_text(base_title)
                    return
                cat_id = "top"
                base_title = f"{type_lbl} — {lang_val}"
            elif cur_sort == "Featured":
                cat_id = "imdbRating"
                base_title = f"Featured {type_lbl}"
            elif cur_sort == "Recent":
                if getattr(self, "current_genre", None):
                    cat_id = "top"
                else:
                    cat_id = "year"
                base_title = f"Recent {type_lbl}"
            elif cur_sort == "Trending":
                cat_id = "top"
                base_title = f"Trending {type_lbl}"
            elif cur_sort == "Genre":
                cat_id = "top"
                genre_val = getattr(self, "current_genre", None) or "All Genres"
                base_title = f"{type_lbl} — {genre_val}"
            else:  # Popular
                cat_id = "top"
                base_title = f"Popular {type_lbl}"

            self.current_catalog["catalog_id"] = cat_id
            self.current_catalog["display_name"] = base_title
            self.current_catalog["media_type"] = m_type

        disp_title = self.current_catalog.get("display_name", "Catalog")
        if getattr(self, "current_genre", None) and cur_sort not in ("Genre", "Language", "Year"):
            disp_title += f" · {self.current_genre}"
        if hasattr(self, "discover_grid_title") and hasattr(self.discover_grid_title, "set_text"):
            self.discover_grid_title.set_text(disp_title)

    def _on_library_genre_changed(self, dropdown, pspec):
        if getattr(self, "_syncing_genre_dropdown", False):
            return
        selected_item = dropdown.get_selected_item()
        if not selected_item:
            return
        self._cancel_all_background_fetching()
        self._clear_discover_search_on_filter_change()
        self._set_discover_spinner_active(True)
        val_str = selected_item.get_string()

        cur_sort = getattr(self, "current_sort", "Popular")
        if cur_sort == "Year" or (len(str(cur_sort)) == 4 and str(cur_sort).isdigit()):
            if val_str in ("All Years", _("All Years"), "Year", _("Year"), "All", _("All")):
                self.current_year = None
            else:
                self.current_year = val_str
            self.current_genre = None
        elif cur_sort == "Language":
            if val_str in ("All Languages", _("All Languages"), "Language", _("Language"), "All", _("All")):
                self.current_language = None
                self.current_genre = None
            else:
                self.current_language = val_str
                self.current_genre = val_str
        elif cur_sort == "Genre":
            if val_str in ("All Genres", _("All Genres"), "Genre", _("Genre"), "All", _("All")):
                self.current_genre = None
            else:
                self.current_genre = val_str
        else:
            if val_str in ("All Genres", _("All Genres"), "Genre", _("Genre"), "All", _("All")):
                self.current_genre = None
            else:
                self.current_genre = val_str

        debug_log(f"library_genre_dropdown changed: selected='{val_str}', current_genre='{self.current_genre}', current_year='{getattr(self, 'current_year', None)}'")

        # Sync hidden genre_dropdown if visible
        if hasattr(self, "genre_dropdown") and hasattr(self.genre_dropdown, "get_visible") and self.genre_dropdown.get_visible():
            model = self.genre_dropdown.get_model()
            if model:
                target_g = self.current_genre or "All"
                for i in range(model.get_n_items()):
                    if model.get_string(i) == target_g:
                        self._syncing_dropdowns = True
                        try:
                            self.genre_dropdown.set_selected(i)
                        finally:
                            self._syncing_dropdowns = False
                        break

        # Refresh active library view
        cur_lib_page = self.library_stack.get_visible_child_name() if hasattr(self, "library_stack") else "discover"
        if cur_lib_page == "discover":
            if self._is_unique_mode_active() is True:
                self.library_stack.set_visible_child_name("unique")
                self._refresh_unique_combined_view()
            else:
                filter_type = getattr(self, "_current_discover_type", "all")
                filter_addon = getattr(self, "_current_discover_addon", None)
                if filter_addon and self.current_genre:
                    from . import api, database
                    addon_entry = next((a for a in database.get_addons() if a.get("manifest_url") == filter_addon), None)
                    if addon_entry:
                        addon_cats = api.get_addon_catalogs(addon_entry, cache_only=True) or addon_entry.get("catalogs", [])
                        if not any(api.catalog_supports_genre(c, self.current_genre) for c in addon_cats):
                            self._current_discover_addon = None
                            filter_addon = None
                self._refresh_discover_page(filter_media_type=filter_type, filter_addon_url=filter_addon, force_refresh=True)
        elif self._is_unique_mode_active() is True:
            self._refresh_unique_combined_view()
        elif cur_lib_page == "content":
            from . import api
            active_m_type = getattr(self, "_current_discover_type", "all")
            if active_m_type == "all" and hasattr(self, "category_btn_stack"):
                cat_btn = self.category_btn_stack.get_visible_child_name()
                if cat_btn == "movies":
                    active_m_type = "movie"
                elif cat_btn == "series":
                    active_m_type = "series"
                elif cat_btn == "anime":
                    active_m_type = "anime"
            target_type = active_m_type if active_m_type != "all" else getattr(self, "current_media_type", "movie")
            self.current_media_type = target_type

            if self.current_genre:
                # Check if current catalog matches target type and supports this genre
                cur_cat_type = self.current_catalog.get("media_type") or self.current_catalog.get("type") or target_type if self.current_catalog else target_type
                needs_new_cat = not self.current_catalog or not api.is_type_match(cur_cat_type, target_type) or not api.catalog_supports_genre(self.current_catalog, self.current_genre)
                if needs_new_cat:
                    avail_cats = api.get_available_catalogs(target_type)
                    matching_cat = next((c for c in avail_cats if api.catalog_supports_genre(c, self.current_genre)), None)
                    if matching_cat:
                        self.current_catalog = dict(matching_cat)
                    elif target_type == "anime":
                        if avail_cats:
                            self.current_catalog = dict(avail_cats[0])
                        else:
                            self.current_catalog = {
                                "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
                                "catalog_id": "top",
                                "media_type": "series",
                                "display_name": "Popular Anime"
                            }
                    else:
                        self.current_catalog = {
                            "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
                            "catalog_id": "top",
                            "media_type": target_type,
                            "display_name": f"Popular {target_type.title()}"
                        }
            self._apply_sort_to_current_catalog()

            if hasattr(self, "discover_grid_title") and hasattr(self.discover_grid_title, "set_text") and self.current_catalog:
                c_name = self.current_catalog.get("display_name") or self.current_catalog.get("catalog_name") or self.current_catalog.get("name") or "Catalog"
                disp_t = c_name
                cur_y = getattr(self, "current_year", None)
                if self.current_genre and isinstance(self.current_genre, str) and self.current_genre not in disp_t:
                    disp_t += f" — {self.current_genre}"
                elif isinstance(cur_y, str) and cur_y.isdigit() and len(cur_y) == 4 and cur_y not in disp_t:
                    disp_t += f" — {cur_y}"
                self.discover_grid_title.set_text(disp_t)
            self._refresh_content()
        else:
            self._apply_sort_to_current_catalog()
            self._refresh_content()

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
            txt = item.get_string() if item and hasattr(item, "get_string") else str(item or "")
            label.set_text(txt)
            label.set_tooltip_text(txt)
        factory.connect("setup", _on_setup)
        factory.connect("bind", _on_bind)
        return factory

    def _create_discover_dropdown_list_factory(self):
        factory = Gtk.SignalListItemFactory()
        def _on_setup(_f, list_item):
            label = Gtk.Label(xalign=0.0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_max_width_chars(36)
            list_item.set_child(label)
        def _on_bind(_f, list_item):
            label = list_item.get_child()
            item = list_item.get_item()
            txt = item.get_string() if item and hasattr(item, "get_string") else str(item or "")
            label.set_text(txt)
        factory.connect("setup", _on_setup)
        factory.connect("bind", _on_bind)
        return factory

    def _update_unique_btn_icon(self, btn=None):
        target = btn or getattr(self, "unique_check", None)
        if target is not None and hasattr(target, "set_icon_name"):
            is_active = target.get_active() if hasattr(target, "get_active") else False
            disp = target.get_display() if hasattr(target, "get_display") else None
            theme = Gtk.IconTheme.get_for_display(disp) if disp else None
            if is_active:
                icon_name = "list-symbolic" if (theme and theme.has_icon("list-symbolic")) else "view-list-symbolic"
            else:
                icon_name = "view-grid-symbolic"
            target.set_icon_name(icon_name)
            if hasattr(target, "set_tooltip_text"):
                target.set_tooltip_text(
                    _("Unique View: On (Showing deduplicated media)")
                    if is_active
                    else _("Unique View: Off (Deduplicate media across multiple provider streams/catalogs)")
                )

    def _add_search_people_toggle(self):
        """A toggle beside the search entry: whether a search also lists the
        people its words name (actors, directors) as cards before the titles.
        Saved as the search_people preference."""
        from . import app_prefs
        entry = getattr(self, "discover_search_entry", None)
        holder = entry.get_parent() if entry is not None else None
        box = holder.get_parent() if holder is not None else None
        if box is None or getattr(self, "search_people_btn", None) is not None:
            return
        btn = Gtk.ToggleButton(icon_name="avatar-default-symbolic")
        btn.set_valign(Gtk.Align.CENTER)
        btn.set_can_focus(False)
        btn.add_css_class("flat")
        btn.add_css_class("circular")
        btn.set_active(bool(app_prefs.get("search_people")))
        self._sync_search_people_tooltip(btn)
        btn.connect("toggled", self._on_search_people_toggled)
        box.insert_child_after(btn, holder)
        self.search_people_btn = btn

    def _sync_search_people_tooltip(self, btn):
        btn.set_tooltip_text(_("People in results: on") if btn.get_active()
                             else _("People in results: off"))

    def _on_search_people_toggled(self, btn):
        from . import app_prefs
        app_prefs.set("search_people", bool(btn.get_active()))
        self._sync_search_people_tooltip(btn)
        flowbox = getattr(self, "unique_flowbox", None)
        if not btn.get_active():
            # Take the people already shown away now.
            child = flowbox.get_first_child() if flowbox is not None else None
            while child is not None:
                nxt = child.get_next_sibling()
                card = child.get_child() if hasattr(child, "get_child") else child
                if getattr(card, "_is_person_search_card", False):
                    flowbox.remove(child)
                child = nxt
            if flowbox is not None:
                GLib.idle_add(self._update_flowbox_empty_state, flowbox)
        else:
            query = _extract_active_discover_query(self)
            if query and flowbox is not None and hasattr(self, "_start_person_card_search"):
                from . import tmdb_helper
                if not tmdb_helper.parse_direct_id_query(query):
                    self._start_person_card_search(query)

    def _init_discover_toolbar(self):
        """Initialize the Discover secondary filter toolbar underneath the headerbar."""
        self._syncing_discover_toolbar = True
        try:
            expr = Gtk.PropertyExpression.new(Gtk.StringObject, None, "string")
            for dd in [
                getattr(self, "type_dropdown", None),
                getattr(self, "catalog_dropdown", None),
                getattr(self, "section_dropdown", None),
                getattr(self, "genre_dropdown", None),
                getattr(self, "year_dropdown", None),
                getattr(self, "language_dropdown", None),
                getattr(self, "country_dropdown", None),
                getattr(self, "network_dropdown", None),
            ]:
                if dd is not None:
                    if hasattr(dd, "set_expression"):
                        dd.set_expression(expr)
                    f = self._create_discover_dropdown_factory() if hasattr(self, "_create_discover_dropdown_factory") else None
                    if isinstance(f, Gtk.ListItemFactory) and hasattr(dd, "set_factory"):
                        dd.set_factory(f)
                    lf = self._create_discover_dropdown_list_factory() if hasattr(self, "_create_discover_dropdown_list_factory") else None
                    if isinstance(lf, Gtk.ListItemFactory) and hasattr(dd, "set_list_factory"):
                        dd.set_list_factory(lf)
                self._watch_discover_filter_popover(dd)

            # Backward compatibility alias
            self.media_type_dropdown = getattr(self, "type_dropdown", None)

            self._populate_discover_type_dropdown()
            self._populate_discover_catalog_dropdown("all")
            self._populate_discover_section_dropdown(None, "all")
            self._populate_discover_genre_dropdown(None, "all", None)
            self._populate_discover_year_dropdown(None, "all", None)
            self._populate_discover_language_dropdown(None, "all", None)
            self._populate_discover_country_dropdown(None, "all", None)
            self._populate_discover_network_dropdown(None, "all", None)

            if hasattr(self, "type_dropdown") and self.type_dropdown:
                self.type_dropdown.connect("notify::selected", self._on_discover_type_changed)
            if hasattr(self, "catalog_dropdown") and self.catalog_dropdown:
                self.catalog_dropdown.connect("notify::selected", self._on_discover_catalog_changed)
            if hasattr(self, "section_dropdown") and self.section_dropdown:
                self.section_dropdown.connect("notify::selected", self._on_discover_section_changed)
            if hasattr(self, "genre_dropdown") and self.genre_dropdown:
                self.genre_dropdown.connect("notify::selected", self._on_discover_genre_changed)
            if hasattr(self, "year_dropdown") and self.year_dropdown:
                self.year_dropdown.connect("notify::selected", self._on_discover_year_changed)
            if hasattr(self, "language_dropdown") and self.language_dropdown:
                self.language_dropdown.connect("notify::selected", self._on_discover_language_changed)
            if hasattr(self, "country_dropdown") and self.country_dropdown:
                self.country_dropdown.connect("notify::selected", self._on_discover_country_changed)
            if hasattr(self, "network_dropdown") and self.network_dropdown:
                self.network_dropdown.connect("notify::selected", self._on_discover_network_changed)
            if getattr(self, "discover_reset_btn", None):
                self.discover_reset_btn.connect("clicked", self._reset_discover_filters)
            if hasattr(self, "unique_check") and self.unique_check:
                self.unique_check.connect("toggled", self._on_discover_unique_toggled)
                self.unique_check.connect("notify::active", lambda b, p: self._update_unique_btn_icon(b))
                self._update_unique_btn_icon(self.unique_check)
            if hasattr(self, "discover_search_entry") and self.discover_search_entry:
                self.discover_search_entry.connect("search-changed", self._on_discover_search_changed)
                self.discover_search_entry.connect("activate", self._on_discover_search_activated)
                self.discover_search_entry.connect("stop-search", self._on_discover_search_stop)
                self._add_search_people_toggle()
            if getattr(self, "discover_quick_filter_entry", None):
                self.discover_quick_filter_entry.connect("changed", self._on_discover_quick_filter_changed)
                self.discover_quick_filter_entry.connect("icon-release", self._on_discover_quick_filter_icon_release)
            for flowbox_name in ("content_flowbox", "unique_flowbox"):
                flowbox = getattr(self, flowbox_name, None)
                if flowbox:
                    flowbox.set_filter_func(self._discover_result_filter)
                    if hasattr(flowbox, "set_sort_func"):
                        flowbox.set_sort_func(self._discover_flowbox_sort_func)
        finally:
            self._syncing_discover_toolbar = False

    def _watch_discover_filter_popover(self, dropdown):
        if dropdown is None or not hasattr(dropdown, "get_first_child"):
            return
        child = dropdown.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.Popover):
                if not getattr(child, "_discover_refocus_hooked", False):
                    child._discover_refocus_hooked = True
                    child.connect("closed", self._on_discover_filter_popover_closed)
                return
            child = child.get_next_sibling()

    def _on_discover_filter_popover_closed(self, popover):
        entry = getattr(self, "discover_search_entry", None)
        if entry is None or not self._discover_search_row_open():
            return
        # The click that dismisses a popover is consumed by its grab, so it
        # never reaches the entry underneath; give the entry the focus the
        # click was meant to set.
        window_surface = self.get_surface()
        pointer = self.get_display().get_default_seat().get_pointer()
        surface, x, y = pointer.get_surface_at_position()
        if surface is None or window_surface is None or surface != window_surface:
            return
        result = entry.compute_bounds(self)
        if not result:
            return
        ok, bounds = result
        if not ok:
            return
        if not (bounds.get_x() <= x <= bounds.get_x() + bounds.get_width()
                and bounds.get_y() <= y <= bounds.get_y() + bounds.get_height()):
            return

        def _refocus():
            entry.grab_focus()
            return False

        GLib.idle_add(_refocus)

    def _set_discover_spinner_active(self, active: bool):
        is_act = bool(active)
        # Batches toggle the indicator constantly; repeated start()/stop() calls
        # make the animation stutter, so only a real state change is applied.
        if getattr(self, "_discover_spinner_active", None) == is_act:
            return
        self._discover_spinner_active = is_act

        def _apply():
            # The widgets stay visible so their slots never grow or shrink;
            # only the animation turns on and off.
            for name in ("discover_spinner", "search_spinner"):
                spinner = getattr(self, name, None)
                if spinner is not None and hasattr(spinner, "start"):
                    if is_act:
                        spinner.start()
                    else:
                        spinner.stop()
            return False
        if threading.current_thread() is threading.main_thread():
            _apply()
        else:
            GLib.idle_add(_apply)

    def _clear_discover_search_on_filter_change(self):
        entry = getattr(self, "discover_search_entry", None)
        if entry and hasattr(entry, "get_text"):
            if entry.get_text():
                self._clearing_search_for_filter = True
                try:
                    entry.set_text("")
                finally:
                    self._clearing_search_for_filter = False
        self.current_discover_search_query = ""

    def _set_discover_results_search_visible(self, visible):
        self._set_discover_search_row_shown(visible)
        if not visible:
            # Navigation closed the search row: drop search mode without
            # restoring anything, and turn both toggles off quietly.
            self._discover_search_restore = None
            self._set_header_search_active(False)
            self._syncing_discover_filter_btn = True
            try:
                button = getattr(self, "discover_search_btn", None)
                if button and hasattr(button, "get_active") and button.get_active():
                    button.set_active(False)
                if button and hasattr(button, "set_visible"):
                    button.set_visible(True)
            finally:
                self._syncing_discover_filter_btn = False
            quick = getattr(self, "discover_quick_filter_entry", None)
            if quick is not None and hasattr(quick, "set_visible"):
                quick.set_visible(False)
            if getattr(self, "_discover_search_debounce_timer", None):
                GLib.source_remove(self._discover_search_debounce_timer)
                self._discover_search_debounce_timer = None
            self._clear_discover_search_on_filter_change()
            self._clear_discover_quick_filter()
            if getattr(self, "_discover_search_standalone", False):
                # The row was shown without the dropdowns: collapse it. The
                # dropdown row comes back the next time the revealer opens.
                self._discover_search_standalone = False
                revealer = getattr(self, "discover_options_revealer", None)
                if revealer is not None and hasattr(revealer, "set_reveal_child"):
                    revealer.set_reveal_child(False)

    def _create_empty_filter_box(self, message):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box._is_empty_box = True
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.CENTER)
        box.set_margin_top(60)
        box.add_css_class("dim-label")

        lbl = Gtk.Label(label=message)
        lbl.add_css_class("title-3")
        box.append(lbl)

        active_q = _extract_active_discover_query(self)
        if DiscoverFiltersMixin._discover_quick_filter_text(self):
            clear_btn = Gtk.Button(label=_("Clear Filter"))
            clear_btn.set_halign(Gtk.Align.CENTER)
            clear_btn.add_css_class("suggested-action")
            clear_btn.add_css_class("pill")
            clear_btn.connect("clicked", lambda _b: self._clear_discover_quick_filter())
            box.append(clear_btn)
        elif active_q:
            clear_btn = Gtk.Button(label=_("Clear Search Filter"))
            clear_btn.set_halign(Gtk.Align.CENTER)
            clear_btn.add_css_class("suggested-action")
            clear_btn.add_css_class("pill")
            def _on_clear_clicked(_btn):
                self._clear_discover_search_on_filter_change()
                self._set_discover_results_search_visible(False)
                self._on_discover_results_search_changed()
                self.reload_catalog_grid()
            clear_btn.connect("clicked", _on_clear_clicked)
            box.append(clear_btn)
        else:
            reset_btn = Gtk.Button(label=_("Reset Filters"))
            reset_btn.set_halign(Gtk.Align.CENTER)
            reset_btn.add_css_class("suggested-action")
            reset_btn.add_css_class("pill")
            def _on_reset_clicked(_btn):
                self._reset_discover_filters()
            reset_btn.connect("clicked", _on_reset_clicked)
            box.append(reset_btn)
        return box

    def _update_flowbox_empty_state(self, flowbox):
        if not flowbox:
            return
        has_visible_cards = False
        empty_box = None
        ch = flowbox.get_first_child()
        while ch is not None:
            widget = ch.get_child() if hasattr(ch, "get_child") else ch
            if widget is not None and getattr(widget, "_is_empty_box", False):
                empty_box = ch
            elif ch.get_child_visible():
                has_visible_cards = True
            ch = ch.get_next_sibling()

        if has_visible_cards:
            if empty_box is not None:
                flowbox.remove(empty_box)
            restore_flowbox_grid_layout(flowbox)
        else:
            is_fetching = False
            if flowbox == getattr(self, "unique_flowbox", None):
                is_fetching = getattr(self, "is_fetching_unique", False)
            elif flowbox == getattr(self, "content_flowbox", None):
                is_fetching = getattr(self, "is_fetching_content", False)

            if not is_fetching:
                active_q = _extract_active_discover_query(self)
                cur_genre = getattr(self, "current_genre", None)
                if cur_genre in ("All Genres", _("All Genres"), "Genre", _("Genre"), "All"):
                    cur_genre = None
                quick_q = DiscoverFiltersMixin._discover_quick_filter_text(self)
                if quick_q:
                    msg = _(f"No results matching filter '{quick_q}'.")
                elif active_q and cur_genre:
                    msg = _(f"No {cur_genre} items matching '{active_q}'.")
                elif active_q:
                    msg = _(f"No items matching '{active_q}'.")
                elif getattr(self, "current_language", None):
                    msg = _("No items found for this language.")
                elif getattr(self, "current_country", None):
                    msg = _("No items found for this country.")
                elif cur_genre:
                    msg = _("No items found for this genre.")
                elif getattr(self, "current_year", None):
                    msg = _("No items found for this year.")
                else:
                    msg = _("No items found for this filter.")
                if empty_box is not None:
                    flowbox.remove(empty_box)
                new_empty = DiscoverFiltersMixin._create_empty_filter_box(self, msg)
                # The centred grid keeps a width of its own, so the message
                # sat in its first column, left of centre. While it is the
                # only thing shown the grid spans the view in a single column
                # (cards put the grid back, below).
                if not getattr(flowbox, "_empty_layout", None):
                    flowbox._empty_layout = (
                        flowbox.get_halign(), flowbox.get_max_children_per_line(),
                        flowbox.get_homogeneous())
                flowbox.set_halign(Gtk.Align.FILL)
                flowbox.set_max_children_per_line(1)
                flowbox.set_homogeneous(True)
                flowbox.append(new_empty)

    def _on_discover_results_search_changed(self, *_args):
        for flowbox_name in ("content_flowbox", "unique_flowbox"):
            flowbox = getattr(self, flowbox_name, None)
            if flowbox and hasattr(flowbox, "invalidate_filter"):
                flowbox.invalidate_filter()
                GLib.idle_add(self._update_flowbox_empty_state, flowbox)

        # Home/Discover rows use Gtk.Box rather than FlowBox, so they need
        # the same query applied directly to their MovieWidget children.
        root = getattr(self, "discover_box", None)
        if root is not None:
            active_q = _extract_active_discover_query(self)
            quick_q = DiscoverFiltersMixin._discover_quick_filter_text(self)
            filtering = bool(active_q or quick_q)
            pending = [root]
            while pending:
                widget = pending.pop()
                item = getattr(widget, "movie_data", None)
                if not isinstance(item, dict) and getattr(widget, "_is_cw_card", False):
                    item = getattr(widget, "item_data", None)
                if isinstance(item, dict) and hasattr(widget, "set_visible"):
                    widget.set_visible(self._discover_result_matches_item(item))
                if hasattr(widget, "get_first_child"):
                    child = widget.get_first_child()
                    while child is not None:
                        pending.append(child)
                        child = child.get_next_sibling()

            # Update slot visibility so empty rows don't display disconnected headers
            any_slot_visible = False
            slot = root.get_first_child()
            while slot is not None:
                if getattr(slot, "_is_home_hero", False):
                    slot.set_visible(not filtering)
                    slot = slot.get_next_sibling()
                    continue
                if getattr(slot, "_is_empty_box", False):
                    slot = slot.get_next_sibling()
                    continue
                if hasattr(slot, "set_visible") and hasattr(slot, "get_first_child"):
                    if not filtering:
                        slot.set_visible(True)
                        any_slot_visible = True
                    else:
                        cards = []
                        sub_pending = [slot]
                        while sub_pending:
                            w = sub_pending.pop()
                            if isinstance(getattr(w, "movie_data", None), dict):
                                cards.append(w)
                            elif hasattr(w, "get_first_child"):
                                ch = w.get_first_child()
                                while ch is not None:
                                    sub_pending.append(ch)
                                    ch = ch.get_next_sibling()
                        if cards:
                            has_vis = any(c.get_visible() for c in cards)
                            slot.set_visible(has_vis)
                            if has_vis:
                                any_slot_visible = True
                slot = slot.get_next_sibling()

            # Continue Watching is a header + carousel pair rather than a row
            # slot; show both only while one of its cards matches.
            cw_header = cw_scroll = None
            child = root.get_first_child()
            while child is not None:
                if getattr(child, "_is_cw_header", False):
                    cw_header = child
                elif getattr(child, "_is_cw_scroll", False):
                    cw_scroll = child
                child = child.get_next_sibling()
            if cw_scroll is not None:
                cw_visible = True
                if filtering:
                    cw_visible = False
                    sub_pending = [cw_scroll]
                    while sub_pending and not cw_visible:
                        w = sub_pending.pop()
                        if getattr(w, "_is_cw_card", False):
                            cw_visible = w.get_visible()
                        elif hasattr(w, "get_first_child"):
                            ch = w.get_first_child()
                            while ch is not None:
                                sub_pending.append(ch)
                                ch = ch.get_next_sibling()
                cw_scroll.set_visible(cw_visible)
                if cw_header is not None:
                    cw_header.set_visible(cw_visible)
                if cw_visible:
                    any_slot_visible = True

            empty_banner = getattr(root, "_discover_empty_banner", None)
            if not any_slot_visible and filtering:
                if not empty_banner or empty_banner.get_parent() != root:
                    msg = _(f"No items matching '{quick_q or active_q}'.")
                    empty_banner = self._create_empty_filter_box(msg)
                    root._discover_empty_banner = empty_banner
                    root.append(empty_banner)
            else:
                if empty_banner and empty_banner.get_parent() == root:
                    root.remove(empty_banner)
                    root._discover_empty_banner = None

    def _discover_result_search_query(self):
        if self._discover_search_row_open() is False:
            return ""
        entry = getattr(self, "discover_search_entry", None)
        if entry is not None and hasattr(entry, "get_text"):
            try:
                txt = entry.get_text()
                if isinstance(txt, str):
                    return txt.strip().casefold()
            except Exception:
                pass
        return ""

    def _is_discover_search_title_only(self) -> bool:
        # "Search PopcornBox..." always searches titles; the quick filter
        # beside it is what matches descriptions, dates and genres.
        return True

    def _get_active_discover_search_query(self) -> str:
        return _extract_active_discover_query(self)

    def _discover_quick_filter_text(self) -> str:
        """Text of the local quick filter shown beside the Discover search."""
        if self._discover_search_row_open() is False:
            return ""
        entry = getattr(self, "discover_quick_filter_entry", None)
        if entry is not None and hasattr(entry, "get_text"):
            try:
                txt = entry.get_text()
                if isinstance(txt, str):
                    return txt.strip().casefold()
            except Exception:
                pass
        return ""

    @staticmethod
    def _discover_quick_filter_matches(item, text) -> bool:
        """Substring match of the quick filter on title, description, date and genre."""
        if not text:
            return True
        if not isinstance(item, dict):
            return False
        parts = []
        for key in (
            "title", "name", "original_title", "original_name",
            "description", "overview",
            "year", "releaseInfo", "released", "release_date", "first_air_date", "air_date", "date",
            "genres", "genre",
        ):
            val = item.get(key)
            if isinstance(val, (list, tuple, set)):
                parts.append(" ".join(str(x.get("name", "")) if isinstance(x, dict) else str(x) for x in val if x))
            elif val:
                parts.append(str(val))
        return text in " ".join(parts).casefold()

    def _on_discover_quick_filter_changed(self, entry):
        has_text = bool(entry.get_text()) if hasattr(entry, "get_text") else False
        if hasattr(entry, "set_icon_from_icon_name"):
            entry.set_icon_from_icon_name(
                Gtk.EntryIconPosition.SECONDARY, "edit-clear-symbolic" if has_text else None
            )
        # Local only: re-run the visibility filter on the cards already loaded.
        self._on_discover_results_search_changed()

    def _on_discover_quick_filter_icon_release(self, entry, icon_pos):
        if icon_pos == Gtk.EntryIconPosition.SECONDARY:
            entry.set_text("")
        elif icon_pos == Gtk.EntryIconPosition.PRIMARY:
            # The filter icon inside the entry collapses it back to the button.
            button = getattr(self, "discover_search_btn", None)
            if button is not None and button.get_active():
                button.set_active(False)

    def _clear_discover_quick_filter(self):
        entry = getattr(self, "discover_quick_filter_entry", None)
        if entry is not None and hasattr(entry, "get_text") and entry.get_text():
            entry.set_text("")

    def _discover_result_matches_item(self, item):
        quick_q = DiscoverFiltersMixin._discover_quick_filter_text(self)
        if quick_q and not DiscoverFiltersMixin._discover_quick_filter_matches(item, quick_q):
            return False
        query = _extract_active_discover_query(self)
        if not query:
            return True
        if not isinstance(item, dict):
            return False
        # Found by id, or as the work of the person searched for: the query
        # need not appear in the title.
        hit_ids = getattr(self, "_unique_search_hit_ids", None)
        if hit_ids and item.get("id") in hit_ids:
            return True

        if self._is_discover_search_title_only():
            parts = []
            for key in ("title", "name"):
                val = item.get(key)
                if val:
                    parts.append(str(val))
            searchable = " ".join(parts)
            return query.casefold() in searchable.casefold()

        parts = []
        for key in ("title", "name", "description", "overview", "genres", "catalog_name", "addon_name", "year", "releaseInfo"):
            val = item.get(key)
            if isinstance(val, (list, tuple, set)):
                parts.append(" ".join(str(x) for x in val if x))
            elif val:
                parts.append(str(val))
        searchable = " ".join(parts)
        return query.casefold() in searchable.casefold()

    def _discover_result_filter(self, flowbox_child, _user_data=None):
        widget = flowbox_child.get_child() if hasattr(flowbox_child, "get_child") else flowbox_child
        if widget is not None:
            if getattr(widget, "_is_empty_box", False) or (hasattr(widget, "has_css_class") and widget.has_css_class("dim-label")):
                return True
        item = getattr(widget, "movie_data", None)
        if item is None:
            item = getattr(widget, "item_data", None)
        if (
            isinstance(item, dict)
            and flowbox_child.get_parent() is getattr(self, "unique_flowbox", None)
            and item.get("id") in getattr(self, "_unique_hidden_ids", ())
        ):
            return False
        return self._discover_result_matches_item(item)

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
        from . import api, tmdb_helper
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
                    "display_name": "TMDb",
                    "addon": None,
                    "manifest_url": tmdb_helper.TMDB_BUILTIN_MANIFEST_URL,
                    "addon_name": "TMDb",
                    "_source": "tmdb_catalog"
                })
            if tmdb_helper.builtin_catalogs_enabled(
                    all_addons, tmdb_helper.TMDB_HINDI_ADDON_ID, tmdb_helper.TMDB_HINDI_MANIFEST_URL):
                hindi_item = {
                    "display_name": tmdb_helper.TMDB_HINDI_ADDON_NAME,
                    "addon": None,
                    "manifest_url": tmdb_helper.TMDB_HINDI_MANIFEST_URL,
                    "addon_name": tmdb_helper.TMDB_HINDI_ADDON_NAME,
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
                if api.has_catalog_resource(addon, media_type=chosen_type):
                    matches = True
                else:
                    cats = api.get_addon_catalogs(addon, cache_only=True)
                    if any(api.is_catalog_type_match(c, chosen_type, addon.get("name")) for c in (cats or [])):
                        matches = True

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

        self._discover_catalog_items = items
        if hasattr(self, "catalog_dropdown") and self.catalog_dropdown:
            prior_sync = getattr(self, "_syncing_discover_toolbar", False)
            self._syncing_discover_toolbar = True
            try:
                self.catalog_dropdown.set_model(Gtk.StringList.new([it["display_name"] for it in items]))
                self.catalog_dropdown.set_selected(0)
            finally:
                self._syncing_discover_toolbar = prior_sync

    def _populate_discover_section_dropdown(self, addon, chosen_type, catalog_item=None):
        from . import api, tmdb_helper
        if catalog_item is None:
            catalog_item = DiscoverFiltersMixin._get_selected_discover_catalog_item(self)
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
            # PopcornBox Hindi has a single section: Hindi New on streaming.
            items.append({
                "display_name": "Hindi New on Streaming",
                "cat": {
                    "id": tmdb_helper.TMDB_HINDI_CATALOG_ID,
                    "name": "Hindi New on Streaming",
                    "type": "all" if chosen_type in ("all", "movie_series") else chosen_type,
                    "extraSupported": ["genre", "year", "language", "country", "network", "skip"],
                    "_source": "tmdb_catalog",
                    "tmdb_sort": "date",
                },
                "catalog_id": tmdb_helper.TMDB_HINDI_CATALOG_ID,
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
        item = DiscoverFiltersMixin._get_selected_discover_catalog_item(self)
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
                chosen_type = DiscoverFiltersMixin._get_current_discover_type(self)
                if chosen_type not in (None, "all", "movie_series"):
                    catalogs = [
                        c for c in catalogs
                        if isinstance(c, dict) and api.is_catalog_type_match(c, chosen_type, addon.get("name"))
                    ]
            return False, [c for c in catalogs if isinstance(c, dict)]

        catalog_item = DiscoverFiltersMixin._get_selected_discover_catalog_item(self)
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
            chosen_type = DiscoverFiltersMixin._get_current_discover_type(self) if hasattr(self, "type_dropdown") else "all"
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

        chosen_type = DiscoverFiltersMixin._get_current_discover_type(self) if hasattr(self, "type_dropdown") else "all"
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

    def _discover_flowbox_sort_func(self, child1, child2, _user_data=None):
        w1 = child1.get_child() if hasattr(child1, "get_child") else child1
        w2 = child2.get_child() if hasattr(child2, "get_child") else child2
        if getattr(w1, "_is_empty_box", False):
            return 1
        if getattr(w2, "_is_empty_box", False):
            return -1
        idx1 = getattr(w1, "_load_index", getattr(child1, "_load_index", 0))
        idx2 = getattr(w2, "_load_index", getattr(child2, "_load_index", 0))
        if idx1 != idx2:
            return -1 if idx1 < idx2 else 1
        return 0

    def _catalog_supports_extra(self, addon, active_cat, extra_names):
        """Check whether the given active_cat or addon declares support for any of extra_names."""
        is_tmdb, catalogs = DiscoverFiltersMixin._get_discover_capability_catalogs(self, addon, active_cat)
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
        is_tmdb, capability_catalogs = DiscoverFiltersMixin._get_discover_capability_catalogs(self, addon, active_cat)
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

        cats = capability_catalogs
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
        is_tmdb, capability_catalogs = DiscoverFiltersMixin._get_discover_capability_catalogs(self, addon, active_cat)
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

        res = self._catalog_supports_extra(addon, active_cat, ["language", "lang", "languages"]) if hasattr(self, "_catalog_supports_extra") else DiscoverFiltersMixin._catalog_supports_extra(self, addon, active_cat, ["language", "lang", "languages"])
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
                langs = [str(x) for x in opts] if opts else database.get_available_languages()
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

        res = self._catalog_supports_extra(addon, active_cat, ["country", "origin_country", "countries"]) if hasattr(self, "_catalog_supports_extra") else DiscoverFiltersMixin._catalog_supports_extra(self, addon, active_cat, ["country", "origin_country", "countries"])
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
                countries = [str(x) for x in opts] if opts else database.get_available_countries(chosen_type)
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

        res = self._catalog_supports_extra(addon, active_cat, ["network", "networks", "provider", "providers"]) if hasattr(self, "_catalog_supports_extra") else DiscoverFiltersMixin._catalog_supports_extra(self, addon, active_cat, ["network", "networks", "provider", "providers"])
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
                    common = [
                        "Netflix", "Amazon Prime", "Amazon Prime Video", "Amazon MX Player", "MX Player",
                        "HBO", "Apple TV+", "Disney+", "JioHotstar", "ZEE5", "SonyLIV",
                        "Sun NXT", "aha", "hoichoi", "Lionsgate Play", "Eros Now",
                        "ManoramaMAX", "Chaupal", "Hungama Play", "Hulu", "Paramount+",
                        "Peacock", "BBC", "Showtime", "Starz",
                    ]
                    options = ["Network"] + sorted(common, key=str.casefold)
                self._discover_network_items = options
                self.network_dropdown.set_model(Gtk.StringList.new(options))
                self.network_dropdown.set_selected(0)
                self.network_dropdown.set_sensitive(len(options) > 1)
                self.network_dropdown.set_visible(True)

    def _reset_discover_filters(self, *_args):
        """Reset all Discover dropdowns and the Unique filter to their defaults."""
        self._syncing_discover_toolbar = True
        try:
            if getattr(self, "type_dropdown", None):
                self.type_dropdown.set_selected(0)
            self._populate_discover_catalog_dropdown("all")
            self._populate_discover_section_dropdown(None, "all")
            self._populate_discover_genre_dropdown(None, "all", None)
            self._populate_discover_year_dropdown(None, "all", None)
            self._populate_discover_language_dropdown(None, "all", None)
            self._populate_discover_country_dropdown(None, "all", None)
            self._populate_discover_network_dropdown(None, "all", None)
        finally:
            self._syncing_discover_toolbar = False
        self.current_genre = self.current_year = self.current_language = None
        self.current_country = self.current_network = None
        self.current_sort = "Popular"
        self._current_discover_type = "all"
        self._current_discover_addon = None
        # Unique is the Discover default, so Reset restores it: the checkbox,
        # the saved preference, and the menu action. Syncing the check buttons
        # directly keeps _on_unique_toggled from reloading the view a second time.
        self._persisted_unique_enabled = True
        from . import database
        database.set_setting("discover_unique_enabled", True)
        self._syncing_unique_check = True
        try:
            for btn_name in ("unique_check", "library_unique_check"):
                btn = getattr(self, btn_name, None)
                if btn is not None and hasattr(btn, "set_active"):
                    btn.set_active(True)
            unique_action = self.lookup_action("toggle-unique") if hasattr(self, "lookup_action") else None
            if unique_action:
                unique_action.set_state(GLib.Variant.new_boolean(True))
        finally:
            self._syncing_unique_check = False
        self._clear_discover_quick_filter()
        self._on_discover_filter_changed()

    def _restore_dropdown_selection(self, dropdown, items, target_str):
        if not dropdown or not target_str or not items:
            return
        if target_str in items:
            dropdown.set_selected(items.index(target_str))
        else:
            dropdown.set_selected(0)

    def _on_discover_type_changed(self, dropdown, pspec):
        if getattr(self, "_syncing_discover_toolbar", False):
            return
        sel = dropdown.get_selected()
        if not hasattr(self, "_discover_type_items") or sel < 0 or sel >= len(self._discover_type_items):
            return
        chosen_type = self._discover_type_items[sel][1]
        prior = {}
        for key, dd_name in (("genre", "genre_dropdown"), ("year", "year_dropdown"),
                             ("language", "language_dropdown"), ("country", "country_dropdown"),
                             ("network", "network_dropdown")):
            dd = getattr(self, dd_name, None)
            selected = dd.get_selected_item() if dd else None
            prior[key] = selected.get_string() if selected else None
        self._syncing_discover_toolbar = True
        try:
            self._populate_discover_catalog_dropdown(chosen_type)
            c_sel = self.catalog_dropdown.get_selected() if hasattr(self, "catalog_dropdown") else 0
            cat_info = self._discover_catalog_items[c_sel] if hasattr(self, "_discover_catalog_items") and c_sel < len(self._discover_catalog_items) else None
            addon = cat_info.get("addon") if isinstance(cat_info, dict) else None
            self._populate_discover_section_dropdown(addon, chosen_type, cat_info)
            active_cat = self._discover_section_items[0].get("cat") if getattr(self, "_discover_section_items", None) else None
            self._populate_discover_genre_dropdown(addon, chosen_type, active_cat)
            self._populate_discover_year_dropdown(addon, chosen_type, active_cat)
            self._populate_discover_language_dropdown(addon, chosen_type, active_cat)
            self._populate_discover_country_dropdown(addon, chosen_type, active_cat)
            self._populate_discover_network_dropdown(addon, chosen_type, active_cat)
            for key, dd_name, items_name in (("genre", "genre_dropdown", "_discover_genre_items"),
                                             ("year", "year_dropdown", "_discover_year_items"),
                                             ("language", "language_dropdown", "_discover_language_items"),
                                             ("country", "country_dropdown", "_discover_country_items"),
                                             ("network", "network_dropdown", "_discover_network_items")):
                self._restore_dropdown_selection(getattr(self, dd_name, None), getattr(self, items_name, []), prior.get(key))
        finally:
            self._syncing_discover_toolbar = False
        self._on_discover_filter_changed()

    def _on_discover_catalog_changed(self, dropdown, pspec):
        if getattr(self, "_syncing_discover_toolbar", False):
            return
        sel = dropdown.get_selected()
        if not hasattr(self, "_discover_catalog_items") or sel < 0 or sel >= len(self._discover_catalog_items):
            return
        cat_info = self._discover_catalog_items[sel]
        addon = cat_info.get("addon")
        chosen_type = self._get_current_discover_type()

        self._syncing_discover_toolbar = True
        try:
            cur_g = self.genre_dropdown.get_selected_item().get_string() if hasattr(self, "genre_dropdown") and self.genre_dropdown and self.genre_dropdown.get_selected_item() else None
            cur_y = self.year_dropdown.get_selected_item().get_string() if hasattr(self, "year_dropdown") and self.year_dropdown and self.year_dropdown.get_selected_item() else None
            cur_l = self.language_dropdown.get_selected_item().get_string() if hasattr(self, "language_dropdown") and self.language_dropdown and self.language_dropdown.get_selected_item() else None
            cur_c = self.country_dropdown.get_selected_item().get_string() if hasattr(self, "country_dropdown") and self.country_dropdown and self.country_dropdown.get_selected_item() else None
            cur_n = self.network_dropdown.get_selected_item().get_string() if hasattr(self, "network_dropdown") and self.network_dropdown and self.network_dropdown.get_selected_item() else None

            self._populate_discover_section_dropdown(addon, chosen_type, cat_info)
            active_cat = self._discover_section_items[0].get("cat") if getattr(self, "_discover_section_items", None) else None
            self._populate_discover_genre_dropdown(addon, chosen_type, active_cat)
            self._restore_dropdown_selection(self.genre_dropdown, getattr(self, "_discover_genre_items", []), cur_g)

            self._populate_discover_year_dropdown(addon, chosen_type, active_cat)
            self._restore_dropdown_selection(self.year_dropdown, getattr(self, "_discover_year_items", []), cur_y)

            self._populate_discover_language_dropdown(addon, chosen_type, active_cat)
            self._restore_dropdown_selection(self.language_dropdown, getattr(self, "_discover_language_items", []), cur_l)

            self._populate_discover_country_dropdown(addon, chosen_type, active_cat)
            self._restore_dropdown_selection(self.country_dropdown, getattr(self, "_discover_country_items", []), cur_c)

            self._populate_discover_network_dropdown(addon, chosen_type, active_cat)
            self._restore_dropdown_selection(self.network_dropdown, getattr(self, "_discover_network_items", []), cur_n)
        finally:
            self._syncing_discover_toolbar = False
        self._on_discover_filter_changed()

    def _on_discover_section_changed(self, dropdown, pspec):
        if getattr(self, "_syncing_discover_toolbar", False):
            return
        sel = dropdown.get_selected()
        if not hasattr(self, "_discover_section_items") or sel < 0 or sel >= len(self._discover_section_items):
            return
        sec_info = self._discover_section_items[sel]
        active_cat = sec_info.get("cat")

        c_sel = self.catalog_dropdown.get_selected() if hasattr(self, "catalog_dropdown") else 0
        addon = self._discover_catalog_items[c_sel].get("addon") if hasattr(self, "_discover_catalog_items") and c_sel < len(self._discover_catalog_items) else None
        chosen_type = self._get_current_discover_type()

        self._syncing_discover_toolbar = True
        try:
            cur_g = self.genre_dropdown.get_selected_item().get_string() if hasattr(self, "genre_dropdown") and self.genre_dropdown and self.genre_dropdown.get_selected_item() else None
            cur_y = self.year_dropdown.get_selected_item().get_string() if hasattr(self, "year_dropdown") and self.year_dropdown and self.year_dropdown.get_selected_item() else None
            cur_l = self.language_dropdown.get_selected_item().get_string() if hasattr(self, "language_dropdown") and self.language_dropdown and self.language_dropdown.get_selected_item() else None
            cur_c = self.country_dropdown.get_selected_item().get_string() if hasattr(self, "country_dropdown") and self.country_dropdown and self.country_dropdown.get_selected_item() else None
            cur_n = self.network_dropdown.get_selected_item().get_string() if hasattr(self, "network_dropdown") and self.network_dropdown and self.network_dropdown.get_selected_item() else None

            self._populate_discover_genre_dropdown(addon, chosen_type, active_cat)
            self._restore_dropdown_selection(self.genre_dropdown, getattr(self, "_discover_genre_items", []), cur_g)

            self._populate_discover_year_dropdown(addon, chosen_type, active_cat)
            self._restore_dropdown_selection(self.year_dropdown, getattr(self, "_discover_year_items", []), cur_y)

            self._populate_discover_language_dropdown(addon, chosen_type, active_cat)
            self._restore_dropdown_selection(self.language_dropdown, getattr(self, "_discover_language_items", []), cur_l)

            self._populate_discover_country_dropdown(addon, chosen_type, active_cat)
            self._restore_dropdown_selection(self.country_dropdown, getattr(self, "_discover_country_items", []), cur_c)

            self._populate_discover_network_dropdown(addon, chosen_type, active_cat)
            self._restore_dropdown_selection(self.network_dropdown, getattr(self, "_discover_network_items", []), cur_n)
        finally:
            self._syncing_discover_toolbar = False
        self._on_discover_filter_changed()

    def _on_discover_genre_changed(self, dropdown, pspec):
        if getattr(self, "_syncing_discover_toolbar", False):
            return
        self._on_discover_filter_changed()

    def _on_discover_year_changed(self, dropdown, pspec):
        if getattr(self, "_syncing_discover_toolbar", False):
            return
        self._on_discover_filter_changed()

    def _on_discover_language_changed(self, dropdown, pspec):
        if getattr(self, "_syncing_discover_toolbar", False):
            return
        self._on_discover_filter_changed()

    def _on_discover_country_changed(self, dropdown, pspec):
        if getattr(self, "_syncing_discover_toolbar", False):
            return
        self._on_discover_filter_changed()

    def _on_discover_network_changed(self, dropdown, pspec):
        if getattr(self, "_syncing_discover_toolbar", False):
            return
        self._on_discover_filter_changed()

    def _open_network_see_all(self):
        """Open the paginated TMDb network results in the full Discover grid."""
        if not self._is_unique_mode_active():
            self.unique_check.set_active(True)
        else:
            self._refresh_unique_combined_view()

    def _on_discover_unique_toggled(self, button):
        if getattr(self, "_syncing_unique_check", False) is True or getattr(self, "_syncing_discover_toolbar", False) is True:
            return
        filters = self._get_current_discover_filter_dict()
        if button.get_active() and filters.get("catalog_id") and filters.get("addon_url"):
            self._unique_section_scope = {
                "catalog_id": filters["catalog_id"],
                "manifest_url": filters["addon_url"],
            }
        else:
            self._unique_section_scope = None
        if hasattr(self, "_on_unique_toggled"):
            self._on_unique_toggled(button)
        else:
            window_unique.UniqueViewMixin._on_unique_toggled(self, button)

    def _get_current_discover_filter_dict(self):
        t_sel = self.type_dropdown.get_selected() if hasattr(self, "type_dropdown") and self.type_dropdown else 0
        m_type = self._discover_type_items[t_sel][1] if hasattr(self, "_discover_type_items") and t_sel < len(self._discover_type_items) else "all"

        c_sel = self.catalog_dropdown.get_selected() if hasattr(self, "catalog_dropdown") and self.catalog_dropdown else 0
        cat_info = self._discover_catalog_items[c_sel] if hasattr(self, "_discover_catalog_items") and c_sel < len(self._discover_catalog_items) else {}
        addon_url = cat_info.get("manifest_url")

        s_sel = self.section_dropdown.get_selected() if hasattr(self, "section_dropdown") and self.section_dropdown else 0
        sec_info = self._discover_section_items[s_sel] if hasattr(self, "_discover_section_items") and s_sel < len(self._discover_section_items) else {}
        catalog_id = sec_info.get("catalog_id")
        section = sec_info.get("display_name")
        if section in ("All Sections", _("All Sections"), "Section", _("Section"), "Sort by", _("Sort by"), "Sort By", _("Sort By"), "All", None):
            section = None

        g_item = self.genre_dropdown.get_selected_item() if hasattr(self, "genre_dropdown") and self.genre_dropdown else None
        g_str = g_item.get_string() if g_item else None
        genre = g_str if g_str and g_str not in ("All Genres", _("All Genres"), "Genre", _("Genre"), "Country", "All") else None

        y_item = self.year_dropdown.get_selected_item() if hasattr(self, "year_dropdown") and self.year_dropdown else None
        y_str = y_item.get_string() if y_item else None
        year = y_str if y_str and y_str not in ("All Years", _("All Years"), "Year", _("Year"), "All") else None

        l_item = self.language_dropdown.get_selected_item() if hasattr(self, "language_dropdown") and self.language_dropdown else None
        l_str = l_item.get_string() if l_item else None
        language = l_str if l_str and l_str not in ("All Languages", _("All Languages"), "Language", _("Language"), "All") else None

        c_country_item = self.country_dropdown.get_selected_item() if hasattr(self, "country_dropdown") and self.country_dropdown else None
        c_country_str = c_country_item.get_string() if c_country_item else None
        country = c_country_str if c_country_str and c_country_str not in ("All Countries", _("All Countries"), "Country", _("Country"), "All") else None

        network_item = self.network_dropdown.get_selected_item() if getattr(self, "network_dropdown", None) else None
        network_str = network_item.get_string() if network_item else None
        network = network_str if network_str and network_str not in ("All Networks", _("All Networks"), "Network", _("Network"), "All") else None

        unique_only = self._is_unique_mode_active()
        query = self._discover_result_search_query()

        return {
            "type": m_type,
            "catalog_id": catalog_id,
            "section": section,
            "sort_by": None,
            "genre": genre,
            "year": year,
            "language": language,
            "country": country,
            "network": network,
            "unique_only": unique_only,
            "addon_url": addon_url,
            "query": query,
        }

    def _on_discover_filter_changed(self):
        if getattr(self, "_syncing_discover_toolbar", False):
            return
        self._clear_discover_search_on_filter_change()
        self._set_discover_spinner_active(True)
        filters = self._get_current_discover_filter_dict()
        cb = getattr(self, "_on_filters_changed_callback", None)
        if callable(cb):
            cb(filters)
        self.reload_catalog_grid(filters)

    def reload_catalog_grid(self, filters=None):
        if filters is None:
            filters = self._get_current_discover_filter_dict()

        self._cancel_all_background_fetching()

        m_type = filters.get("type") or "all"
        catalog_id = filters.get("catalog_id")
        section = filters.get("section")
        genre = filters.get("genre")
        year = filters.get("year")
        language = filters.get("language")
        country = filters.get("country")
        network = filters.get("network")
        raw_query = filters.get("query") if "query" in filters else self._discover_result_search_query()
        query = raw_query.strip() if isinstance(raw_query, str) else ""
        self.current_discover_search_query = query
        self.current_search_query = query
        if "unique_only" in filters:
            unique_only = bool(filters["unique_only"])
        else:
            unique_only = self._is_unique_mode_active()
        addon_url = filters.get("addon_url")

        if unique_only and catalog_id and addon_url:
            self._unique_section_scope = {
                "catalog_id": catalog_id,
                "manifest_url": addon_url,
            }
        elif unique_only:
            self._unique_section_scope = None

        # With "All Types" selected, a specific section still has its own
        # concrete media type. Preserve it for fetching (notably Plavio's TV
        # channel catalogs) instead of defaulting every section to movies.
        selected_catalog_type = None
        selected_section_info = None
        if catalog_id:
            for section_info in getattr(self, "_discover_section_items", []):
                if str(section_info.get("catalog_id") or "") == str(catalog_id):
                    selected_section_info = section_info
                    selected_cat = section_info.get("cat")
                    if isinstance(selected_cat, dict):
                        selected_catalog_type = selected_cat.get("type")
                    break
        if m_type in ("all", "movie_series") and selected_catalog_type:
            if (
                isinstance(selected_section_info, dict)
                and selected_section_info.get("_source") == "tmdb_catalog"
            ):
                effective_media_type = "all"
            else:
                effective_media_type = selected_catalog_type
        else:
            effective_media_type = m_type if m_type not in ("all", "movie_series") else "movie"

        sec_name = str(section or "").lower()
        sec_id = str(catalog_id or "").lower()
        if any(k in sec_name or k in sec_id for k in ("new", "latest", "recent", "last added", "date")):
            self.current_sort = "Recent"
        elif any(k in sec_name or k in sec_id for k in ("featured", "top rated", "imdb")):
            self.current_sort = "Featured"
        elif any(k in sec_name or k in sec_id for k in ("popular", "trending", "top")):
            self.current_sort = "Popular"
        else:
            self.current_sort = "Popular"

        self._current_discover_type = m_type
        self.current_media_type = effective_media_type
        self._current_discover_addon = addon_url
        self.current_genre = genre
        self.current_year = year
        self.current_language = language
        self.current_country = country
        self.current_network = network
        self.current_discover_search_query = query
        self.current_search_query = query

        self._syncing_unique_check = True
        try:
            for btn_name in ("unique_check", "library_unique_check"):
                btn = getattr(self, btn_name, None)
                if btn is not None and hasattr(btn, "get_active") and btn.get_active() != unique_only:
                    btn.set_active(unique_only)
        finally:
            self._syncing_unique_check = False

        if unique_only or query:
            self.library_stack.set_visible_child_name("unique")
            self._refresh_unique_combined_view()
            return

        if catalog_id and addon_url:
            selected_cat = selected_section_info.get("cat") if isinstance(selected_section_info, dict) else None
            self.current_catalog = dict(selected_cat) if isinstance(selected_cat, dict) else {}
            self.current_catalog.update({
                "manifest_url": addon_url,
                "catalog_id": catalog_id,
                "media_type": effective_media_type,
                "display_name": section or catalog_id.title()
            })
            if isinstance(selected_section_info, dict) and selected_section_info.get("_source"):
                self.current_catalog.setdefault("_source", selected_section_info["_source"])
            disp_title = section or catalog_id.title()
            if query:
                disp_title += f" · 🔍 {query}"
            if genre:
                disp_title += f" — {genre}"
            if year:
                disp_title += f" ({year})"
            if language:
                disp_title += f" · {language}"
            if country:
                disp_title += f" · {country}"
            if hasattr(self, "discover_grid_title") and self.discover_grid_title:
                self.discover_grid_title.set_text(disp_title)
            if hasattr(self, "discover_back_box") and self.discover_back_box:
                self.discover_back_box.set_visible(False)
            self.library_stack.set_visible_child_name("content")
            self._refresh_content()
            return

        self.library_stack.set_visible_child_name("discover")
        if hasattr(self, "discover_back_box") and self.discover_back_box:
            self.discover_back_box.set_visible(False)
        self._refresh_discover_page(
            filter_media_type=m_type,
            filter_addon_url=addon_url,
            force_refresh=True
        )

    def _on_database_genres_updated(self):
        """Called when new metadata/genres are saved to SQLite database."""
        # Debounce to avoid rebuilding dropdowns on every single card hydration
        if getattr(self, "_genre_update_timer", None) is not None:
            return

        def do_update():
            self._genre_update_timer = None
            self._update_genre_dropdown()
            if hasattr(self, "language_dropdown") and self.language_dropdown:
                selected_item = self.language_dropdown.get_selected_item()
                selected_language = selected_item.get_string() if selected_item else None
                type_sel = self.type_dropdown.get_selected() if getattr(self, "type_dropdown", None) else 0
                chosen_type = (
                    self._discover_type_items[type_sel][1]
                    if getattr(self, "_discover_type_items", None) and type_sel < len(self._discover_type_items)
                    else "all"
                )
                catalog_sel = self.catalog_dropdown.get_selected() if getattr(self, "catalog_dropdown", None) else 0
                addon = (
                    self._discover_catalog_items[catalog_sel].get("addon")
                    if getattr(self, "_discover_catalog_items", None) and catalog_sel < len(self._discover_catalog_items)
                    else None
                )
                section_sel = self.section_dropdown.get_selected() if getattr(self, "section_dropdown", None) else 0
                active_cat = (
                    self._discover_section_items[section_sel].get("cat")
                    if getattr(self, "_discover_section_items", None) and section_sel < len(self._discover_section_items)
                    else None
                )
                self._syncing_discover_toolbar = True
                try:
                    self._populate_discover_language_dropdown(addon, chosen_type, active_cat)
                    self._restore_dropdown_selection(
                        self.language_dropdown,
                        getattr(self, "_discover_language_items", []),
                        selected_language,
                    )
                finally:
                    self._syncing_discover_toolbar = False

            if hasattr(self, "country_dropdown") and self.country_dropdown:
                selected_c_item = self.country_dropdown.get_selected_item()
                selected_country = selected_c_item.get_string() if selected_c_item else None
                type_sel = self.type_dropdown.get_selected() if getattr(self, "type_dropdown", None) else 0
                chosen_type = (
                    self._discover_type_items[type_sel][1]
                    if getattr(self, "_discover_type_items", None) and type_sel < len(self._discover_type_items)
                    else "all"
                )
                catalog_sel = self.catalog_dropdown.get_selected() if getattr(self, "catalog_dropdown", None) else 0
                addon = (
                    self._discover_catalog_items[catalog_sel].get("addon")
                    if getattr(self, "_discover_catalog_items", None) and catalog_sel < len(self._discover_catalog_items)
                    else None
                )
                section_sel = self.section_dropdown.get_selected() if getattr(self, "section_dropdown", None) else 0
                active_cat = (
                    self._discover_section_items[section_sel].get("cat")
                    if getattr(self, "_discover_section_items", None) and section_sel < len(self._discover_section_items)
                    else None
                )
                self._syncing_discover_toolbar = True
                try:
                    self._populate_discover_country_dropdown(addon, chosen_type, active_cat)
                    self._restore_dropdown_selection(
                        self.country_dropdown,
                        getattr(self, "_discover_country_items", []),
                        selected_country,
                    )
                finally:
                    self._syncing_discover_toolbar = False
            return False

        self._genre_update_timer = GLib.timeout_add(3000, do_update)
