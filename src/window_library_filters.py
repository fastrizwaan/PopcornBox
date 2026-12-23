# window_library_filters.py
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

"""The library views' sort and genre dropdowns: filling them, keeping their selection, and re-sorting or re-filtering the open catalog."""

from gettext import gettext as _
from . import i18n
from .utils import logger, debug_log
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk


class LibraryFiltersMixin:
    """The library views' sort and genre dropdowns: filling them, keeping their selection, and re-sorting or re-filtering the open catalog."""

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
            items = database.get_available_languages()
            context_mode = "language:" + ",".join(items[:5])  # the user's own first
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
                self.discover_grid_title.set_text(i18n.display(disp_title))
            return

        # If current_catalog is already a dedicated addon catalog supporting the active genre, don't overwrite its catalog_id with 'top'
        if getattr(self, "current_genre", None) and self.current_catalog and self.current_catalog.get("manifest_url") and "cinemeta" not in str(self.current_catalog.get("manifest_url", "")).lower() and "kitsu" not in str(self.current_catalog.get("manifest_url", "")).lower():
            disp_title = self.current_catalog.get("display_name") or self.current_catalog.get("name") or "Catalog"
            if self.current_genre and self.current_genre not in disp_title:
                disp_title += f" — {self.current_genre}"
            if hasattr(self, "discover_grid_title") and hasattr(self.discover_grid_title, "set_text"):
                self.discover_grid_title.set_text(i18n.display(disp_title))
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
                        self.discover_grid_title.set_text(i18n.display(base_title))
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
                        self.discover_grid_title.set_text(i18n.display(base_title))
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
            self.discover_grid_title.set_text(i18n.display(disp_title))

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
                self.discover_grid_title.set_text(i18n.display(disp_t))
            self._refresh_content()
        else:
            self._apply_sort_to_current_catalog()
            self._refresh_content()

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
