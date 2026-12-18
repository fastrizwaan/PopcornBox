# window_catalogs.py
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

"""Initial catalog loading, background addon/plugin/sync refresh triggers and cancellation of background fetching."""

import gi
from gettext import gettext as _
from .utils import (
    logger,
    debug_log,
)
from .preferences import settings
import threading
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Gio, Gdk, GLib, Gtk


class CatalogLoadingMixin:
    """Initial catalog loading, background addon/plugin/sync refresh triggers and cancellation of background fetching."""

    def _wire_filter_toggles(self):
        # The filter buttons show whether the dropdowns are shown. Search on
        # Movies / Series / Anime opens the same revealer for its row alone
        # (standalone layout): that is not "filters on".
        def filters_shown():
            revealer = getattr(self, "discover_options_revealer", None)
            return bool(revealer is not None and revealer.get_reveal_child()
                        and not getattr(self, "_discover_search_standalone", False))

        def sync_filter_buttons():
            shown = filters_shown()
            self._syncing_filter_buttons = True
            try:
                for name in ("filter_toggle_btn", "discover_filter_toggle_btn"):
                    button = getattr(self, name, None)
                    if button is not None and button.get_active() != shown:
                        button.set_active(shown)
            finally:
                self._syncing_filter_buttons = False

        def search_row_open():
            ask = getattr(self, "_discover_search_row_open", None)
            return bool(ask()) if callable(ask) else False

        def set_filters_shown(shown):
            revealer = getattr(self, "discover_options_revealer", None)
            if revealer is None:
                return
            if search_row_open():
                # Search stays open: only the dropdown row comes and goes, and
                # closing search later keeps the dropdowns as chosen here.
                self._set_discover_search_layout(standalone=not shown)
                restore = getattr(self, "_discover_search_restore", None)
                if isinstance(restore, dict):
                    restore["revealed"] = bool(shown)
                if not revealer.get_reveal_child():
                    revealer.set_reveal_child(True)
                sync_filter_buttons()
                return
            if revealer.get_reveal_child() != shown:
                revealer.set_reveal_child(shown)

        def on_filter_toggle_toggled(button):
            if getattr(self, "_syncing_filter_buttons", False):
                return
            set_filters_shown(button.get_active())
        if hasattr(self, "filter_toggle_btn") and self.filter_toggle_btn is not None:
            self.filter_toggle_btn.connect("toggled", on_filter_toggle_toggled)

        def on_discover_revealer_notify(revealer, pspec):
            is_revealed = revealer.get_reveal_child()
            if is_revealed and not getattr(self, "_discover_search_standalone", False):
                self._set_discover_search_layout(standalone=False)
            self._sync_header_filters()
            sync_filter_buttons()
        if hasattr(self, "discover_options_revealer") and self.discover_options_revealer is not None:
            self.discover_options_revealer.connect("notify::reveal-child", on_discover_revealer_notify)

        def on_discover_filter_toggled(button, pspec):
            if getattr(self, "_syncing_filter_buttons", False):
                return
            set_filters_shown(button.get_active())
        if hasattr(self, "discover_filter_toggle_btn"):
            self.discover_filter_toggle_btn.connect("notify::active", on_discover_filter_toggled)

    def _load_catalogs(self):
        # Initial stack is library
        self.main_stack.set_visible_child_name("library")
        self.library_stack.set_visible_child_name("content")

        from . import api, database

        # Discover and Library share the same Unique mode. Restore it before
        # the initial Home/Discover view is built so the first frame matches
        # the user's last selection.
        self._persisted_unique_enabled = bool(database.get_setting("discover_unique_enabled", True))
        
        self.all_catalogs = []
        self.current_media_type = "movie"
        self.current_catalog = None
        self.current_genre = None
        
        self.content_page = 1
        self.is_fetching_content = False
        self.content_seen_ids = set()

        # Populate search catalog dropdown with lightweight placeholder; build full list asynchronously
        self.search_catalogs_list = [{"display_name": "Catalog", "manifest_url": None, "catalog_id": None}]
        self.search_catalog_dropdown.set_model(Gtk.StringList.new(["Catalog"]))
        sc_f = self._create_discover_dropdown_factory() if hasattr(self, "_create_discover_dropdown_factory") else None
        if isinstance(sc_f, Gtk.ListItemFactory) and hasattr(self.search_catalog_dropdown, "set_factory"):
            self.search_catalog_dropdown.set_factory(sc_f)
        sc_lf = self._create_discover_dropdown_list_factory() if hasattr(self, "_create_discover_dropdown_list_factory") else None
        if isinstance(sc_lf, Gtk.ListItemFactory) and hasattr(self.search_catalog_dropdown, "set_list_factory"):
            self.search_catalog_dropdown.set_list_factory(sc_lf)
        GLib.timeout_add(1500, self._update_search_catalog_dropdown)

        def on_search_catalog_changed(dropdown, pspec):
            selected = dropdown.get_selected()
            if selected != Gtk.INVALID_LIST_POSITION:
                database.set_setting("search_catalog_idx", selected)
            if self.search_entry.get_text().strip():
                self._on_search_changed(self.search_entry)
        self.search_catalog_dropdown.connect("notify::selected", on_search_catalog_changed)

        # Backward compatibility alias
        self.media_type_dropdown = getattr(self, "type_dropdown", None)

        # Build dynamic media types based on Stremio addons
        self._update_supported_media_types()
        
        # Cache catalog lists per media type to avoid recomputing on every dropdown change
        self._catalog_list_cache = {}

        # Initialize secondary Discover filter toolbar
        self._init_discover_toolbar()

        if hasattr(self, "library_genre_dropdown") and self.library_genre_dropdown is not None:
            self.library_genre_dropdown.set_expression(Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
            self.library_genre_dropdown.connect("notify::selected", self._on_library_genre_changed)
        if hasattr(self, "library_sort_dropdown") and self.library_sort_dropdown is not None:
            self.library_sort_dropdown.set_expression(Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
            self.library_sort_dropdown.connect("notify::selected", self._on_library_sort_changed)
        if hasattr(self, "library_unique_check") and self.library_unique_check is not None:
            self.library_unique_check.connect("toggled", self._on_unique_toggled)

        # Action: Toggle Unique View (stateful boolean action used by header and Home menu)
        action = Gio.SimpleAction.new_stateful(
            "toggle-unique", None, GLib.Variant.new_boolean(self._persisted_unique_enabled)
        )
        def on_toggle_unique(action, parameter):
            curr = action.get_state().get_boolean()
            new_state = not curr
            action.set_state(GLib.Variant.new_boolean(new_state))
            btn = getattr(self, "library_unique_check", None) or getattr(self, "unique_check", None)
            if btn and hasattr(btn, "set_active"):
                btn.set_active(new_state)
            elif hasattr(self, "_on_unique_toggled"):
                dummy_btn = type("_DummyBtn", (), {"get_active": lambda _s: new_state})()
                self._on_unique_toggled(dummy_btn)
        action.connect("activate", on_toggle_unique)
        self.add_action(action)

        # Keep the Unique checkbox state aligned with the saved preference
        # from the first view; new installs default to Unique on.
        self._syncing_unique_check = True
        try:
            for btn_name in ("unique_check", "library_unique_check"):
                btn = getattr(self, btn_name, None)
                if btn is not None and hasattr(btn, "set_active"):
                    btn.set_active(self._persisted_unique_enabled)
        finally:
            self._syncing_unique_check = False

        from . import database
        database.register_genre_listener(self._on_database_genres_updated)

        self._wire_filter_toggles()

        def on_back_to_discover_clicked(button):
            if self._is_unique_mode_active() is True:
                if hasattr(self, "unique_check") and self.unique_check:
                    self.unique_check.set_active(False)
                if hasattr(self, "library_unique_check") and self.library_unique_check:
                    self.library_unique_check.set_active(False)
            self.discover_back_box.set_visible(False)
            self._set_discover_results_search_visible(False)
            self.library_stack.set_visible_child_name("discover")
            self.discover_options_revealer.set_reveal_child(False)
            if hasattr(self, "discover_filter_toggle_btn") and self.discover_filter_toggle_btn:
                self.discover_filter_toggle_btn.set_active(False)
            if hasattr(self, "filter_toggle_btn") and self.filter_toggle_btn:
                self.filter_toggle_btn.set_active(False)
            filter_type = getattr(self, "_current_discover_type", "all")
            filter_addon = getattr(self, "_current_discover_addon", None)
            if hasattr(self, "_populate_discover_catalog_dropdown"):
                from .window_discover_dropdowns import rebuild_catalog_dropdown
                rebuild_catalog_dropdown(self, filter_type)
            self._sync_library_genre_dropdown_selection(self.current_genre)
            self._sync_library_sort_dropdown_selection(getattr(self, "current_sort", "Popular"))
            self._refresh_discover_page(filter_media_type=filter_type, filter_addon_url=filter_addon)
        self.back_to_discover_btn.connect("clicked", on_back_to_discover_clicked)
        
        self._init_default_category_menus()

        # Action: Switch to Home (landing feed with hidden dropdowns & unique checkbox)
        action = Gio.SimpleAction.new("switch-to-home", None)
        def on_switch_home(action, parameter):
            # Works from anywhere (details, person, favorites, preferences...):
            # leave the current page like the other main-menu pages do, so
            # Back returns to it.
            main_stack = getattr(self, "main_stack", None)
            if main_stack is not None and main_stack.get_visible_child_name() not in (None, "library", "player"):
                self._push_current_nav_state()
                main_stack.set_visible_child_name("library")
            curr_cat = self.category_btn_stack.get_visible_child_name() if hasattr(self, "category_btn_stack") else None
            curr_lib = self.library_stack.get_visible_child_name() if hasattr(self, "library_stack") else None
            if curr_cat == "home" and curr_lib == "discover" and getattr(self, "_discover_is_loading_rows", False):
                debug_log("on_switch_home IGNORED: already on home and actively loading")
                return
            self._cancel_all_background_fetching()
            self._set_discover_results_search_visible(False)
            self.category_btn_stack.set_visible_child_name("home")
            # Home is a stable landing page: keep its Continue Watching row
            # visible and do not let Discover's Unique mode take over it.
            self._syncing_unique_check = True
            try:
                for btn_name in ("unique_check", "library_unique_check"):
                    btn = getattr(self, btn_name, None)
                    if btn is not None and hasattr(btn, "set_active"):
                        btn.set_active(False)
                unique_action = self.lookup_action("toggle-unique") if hasattr(self, "lookup_action") else None
                if unique_action:
                    unique_action.set_state(GLib.Variant.new_boolean(False))
            finally:
                self._syncing_unique_check = False
            if hasattr(self, "discover_options_revealer") and self.discover_options_revealer:
                self.discover_options_revealer.set_reveal_child(False)
            if hasattr(self, "filter_toggle_btn") and self.filter_toggle_btn:
                self.filter_toggle_btn.set_visible(False)
                self.filter_toggle_btn.set_active(False)
            if hasattr(self, "library_sort_dropdown") and self.library_sort_dropdown:
                self.library_sort_dropdown.set_visible(False)
            if hasattr(self, "library_genre_dropdown") and self.library_genre_dropdown:
                self.library_genre_dropdown.set_visible(False)
            if hasattr(self, "library_unique_check") and self.library_unique_check:
                self.library_unique_check.set_visible(False)
            self.discover_back_box.set_visible(False)
            self.current_genre = None
            self.current_year = None
            self.current_language = None
            self.current_country = None
            self.current_network = None
            self.current_sort = "Popular"
            self.current_discover_search_query = ""
            self.current_search_query = ""
            self._unique_section_scope = None
            self._unique_was_content_page = False
            self.current_catalog = None
            self._current_discover_type = "all"
            self._current_discover_addon = None
            self.library_stack.set_visible_child_name("discover")
            # Only reset Discover dropdown selections without re-populating all 7 full models from scratch
            self._syncing_discover_toolbar = True
            try:
                all_type_index = next(
                    (i for i, item in enumerate(getattr(self, "_discover_type_items", [])) if item[1] == "all"),
                    0,
                )
                if getattr(self, "type_dropdown", None) and hasattr(self.type_dropdown, "get_selected") and self.type_dropdown.get_selected() != all_type_index:
                    self.type_dropdown.set_selected(all_type_index)
                for dd_name in ("catalog_dropdown", "section_dropdown", "genre_dropdown", "year_dropdown", "language_dropdown", "country_dropdown", "network_dropdown"):
                    dd = getattr(self, dd_name, None)
                    if dd and hasattr(dd, "get_selected") and dd.get_selected() != 0:
                        dd.set_selected(0)
            finally:
                self._syncing_discover_toolbar = False
            self._refresh_discover_page(filter_media_type="all")
        action.connect("activate", on_switch_home)
        self.add_action(action)

        # Action: Switch to Discover (catalog & filter cards view with dropdowns)
        action = Gio.SimpleAction.new("switch-to-discover", None)
        def on_switch_discover(action, parameter):
            self._cancel_all_background_fetching()
            self._set_discover_results_search_visible(False)
            self._set_discover_spinner_active(True)
            self.category_btn_stack.set_visible_child_name("discover")
            # Continue Watching belongs to Home only; remove it immediately
            # when navigating away, even if no Discover refresh is needed.
            self._update_continue_watching_section()
            # The category buttons may leave Discover's type filter set to
            # Movies, Series, or Anime. Enter Discover with its broad default.
            self._current_discover_type = "all"
            self._current_discover_addon = None
            self.current_media_type = "movie"
            self.current_catalog = None
            self.current_genre = None
            self.current_year = None
            self.current_language = None
            self.current_country = None
            self._syncing_discover_toolbar = True
            try:
                all_type_index = next(
                    (i for i, item in enumerate(getattr(self, "_discover_type_items", [])) if item[1] == "all"),
                    0,
                )
                if getattr(self, "type_dropdown", None):
                    self.type_dropdown.set_selected(all_type_index)
                self._populate_discover_catalog_dropdown("all")
                self._populate_discover_section_dropdown(None, "all")
                self._populate_discover_genre_dropdown(None, "all", None)
                self._populate_discover_year_dropdown(None, "all", None)
                self._populate_discover_language_dropdown(None, "all", None)
                self._populate_discover_country_dropdown(None, "all", None)
            finally:
                self._syncing_discover_toolbar = False
            # Discover opens with its filters on; its own button toggles them.
            if hasattr(self, "filter_toggle_btn") and self.filter_toggle_btn:
                self.filter_toggle_btn.set_visible(False)
                self.filter_toggle_btn.set_active(False)
            if hasattr(self, "library_sort_dropdown") and self.library_sort_dropdown:
                self.library_sort_dropdown.set_visible(False)
            if hasattr(self, "library_genre_dropdown") and self.library_genre_dropdown:
                self.library_genre_dropdown.set_visible(False)
            if hasattr(self, "library_unique_check") and self.library_unique_check:
                self.library_unique_check.set_visible(False)
            self.discover_back_box.set_visible(False)
            if hasattr(self, "discover_options_revealer") and self.discover_options_revealer:
                self.discover_options_revealer.set_reveal_child(True)
            if getattr(getattr(self, "discover_box", None), "_has_empty_label", False):
                self._current_discover_addon = None
                if hasattr(self, "catalog_dropdown") and self.catalog_dropdown:
                    self._syncing_discover_toolbar = True
                    try:
                        self.catalog_dropdown.set_selected(0)
                    finally:
                        self._syncing_discover_toolbar = False
            # Discover always opens its deduplicated listing. Refresh it
            # explicitly because set_active(True) emits no signal when the
            # checkbox was already checked (the common startup case).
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
            filters = self._get_current_discover_filter_dict()
            filters["unique_only"] = True
            self.reload_catalog_grid(filters)
        action.connect("activate", on_switch_discover)
        self.add_action(action)

        # Action: Toggle Discover secondary toolbar
        action = Gio.SimpleAction.new("toggle-discover", None)
        def on_toggle_discover(action, parameter):
            if hasattr(self, "discover_options_revealer") and self.discover_options_revealer:
                is_revealed = self.discover_options_revealer.get_reveal_child()
                self.discover_options_revealer.set_reveal_child(not is_revealed)
        action.connect("activate", on_toggle_discover)
        self.add_action(action)

        # Action: Select Discover Filter Type
        action = Gio.SimpleAction.new("select-discover-type", GLib.VariantType.new("s"))
        def on_select_discover_type(action, parameter):
            self._cancel_all_background_fetching()
            m_type = parameter.get_string()
            self.category_btn_stack.set_visible_child_name("discover")
            if hasattr(self, "filter_toggle_btn") and self.filter_toggle_btn:
                self.filter_toggle_btn.set_visible(m_type in ("movie", "series", "anime", "movie_series"))
            if hasattr(self, "library_sort_dropdown") and self.library_sort_dropdown:
                self.library_sort_dropdown.set_visible(False)
            if hasattr(self, "library_genre_dropdown") and self.library_genre_dropdown:
                self.library_genre_dropdown.set_visible(False)
            if hasattr(self, "library_unique_check") and self.library_unique_check:
                self.library_unique_check.set_visible(False)
            self.discover_back_box.set_visible(False)
            self.current_country = None
            self._unique_was_content_page = False
            self.current_catalog = None
            self._current_discover_type = m_type
            self.current_media_type = m_type if m_type not in ("all", "movie_series") else "movie"
            self._current_discover_addon = None
            if hasattr(self, "media_type_keys") and m_type in self.media_type_keys:
                dd = getattr(self, "type_dropdown", None) or getattr(self, "media_type_dropdown", None)
                if dd and hasattr(dd, "set_selected"):
                    self._syncing_discover_toolbar = True
                    try:
                        dd.set_selected(self.media_type_keys.index(m_type))
                        self._populate_discover_catalog_dropdown(m_type)
                        self._populate_discover_section_dropdown(None, m_type)
                        self._populate_discover_genre_dropdown(None, m_type, None)
                        self._populate_discover_year_dropdown(None, m_type, None)
                        self._populate_discover_language_dropdown(None, m_type, None)
                        self._populate_discover_country_dropdown(None, m_type, None)
                    finally:
                        self._syncing_discover_toolbar = False
            self._update_sort_dropdown(m_type)
            self._update_genre_dropdown(m_type)
            if self._is_unique_mode_active() is True:
                self.library_stack.set_visible_child_name("unique")
                self._refresh_unique_combined_view()
            else:
                self.library_stack.set_visible_child_name("discover")
                self._refresh_discover_page(filter_media_type=m_type, force_refresh=True)
        action.connect("activate", on_select_discover_type)
        self.add_action(action)

        # Action: Select Addon Discover (multi-row view of all catalogs for an addon)
        action = Gio.SimpleAction.new("select-addon-discover", GLib.VariantType.new("s"))
        def on_select_addon_discover(action, parameter):
            val = parameter.get_string()
            parts = val.split("|", 2)
            if len(parts) == 3:
                self._cancel_all_background_fetching()
                m_type, m_url, addon_name = parts
                self._current_discover_type = m_type
                self._current_discover_addon = m_url
                self.current_genre = None
                self.current_language = None
                self.current_country = None
                self.current_year = None
                self._unique_was_content_page = False
                self.current_catalog = None
                show_movies = settings.get_boolean("show-movies-button")
                show_series = settings.get_boolean("show-series-button")
                show_anime = settings.get_boolean("show-anime-button")
                if m_type == "movie" and show_movies:
                    self.category_btn_stack.set_visible_child_name("movies")
                elif m_type == "series" and show_series:
                    self.category_btn_stack.set_visible_child_name("series")
                elif m_type == "anime" and show_anime:
                    self.category_btn_stack.set_visible_child_name("anime")
                else:
                    self.category_btn_stack.set_visible_child_name("discover")
                
                self.discover_back_box.set_visible(False)
                self._set_discover_results_search_visible(False)
                if hasattr(self, "discover_options_revealer"):
                    self.discover_options_revealer.set_reveal_child(False)
                if hasattr(self, "discover_filter_toggle_btn"):
                    self.discover_filter_toggle_btn.set_active(False)
                if self._is_unique_mode_active() is True:
                    self.library_stack.set_visible_child_name("unique")
                    self._refresh_unique_combined_view()
                else:
                    self.library_stack.set_visible_child_name("discover")
                    self._refresh_discover_page(filter_media_type=m_type, filter_addon_url=m_url, custom_title=addon_name)
        action.connect("activate", on_select_addon_discover)
        self.add_action(action)

        # Action: Select Catalog & Genre (full grid)
        action = Gio.SimpleAction.new("select-catalog-genre", GLib.VariantType.new("s"))
        def on_select_catalog_genre(action, parameter):
            val = parameter.get_string()
            parts = val.split("|", 3)
            if len(parts) == 4:
                self._cancel_all_background_fetching()
                m_type, m_url, c_id, genre = parts
                self.current_media_type = m_type
                self.current_catalog = {"manifest_url": m_url, "catalog_id": c_id, "media_type": m_type}
                self.current_genre = None if genre == "All" else genre
                self.current_language = None
                self.current_country = None
                self._unique_was_content_page = False
                self._current_discover_type = m_type
                
                show_movies = settings.get_boolean("show-movies-button")
                show_series = settings.get_boolean("show-series-button")
                show_anime = settings.get_boolean("show-anime-button")
                if m_type == "movie" and show_movies:
                    self.category_btn_stack.set_visible_child_name("movies")
                elif m_type == "series" and show_series:
                    self.category_btn_stack.set_visible_child_name("series")
                elif m_type == "anime" and show_anime:
                    self.category_btn_stack.set_visible_child_name("anime")
                else:
                    self.category_btn_stack.set_visible_child_name("discover")
                
                from . import api, tmdb_helper
                cat_info = None
                self._syncing_dropdowns = True
                try:
                    if hasattr(self, "media_type_keys") and m_type in self.media_type_keys:
                        self.media_type_dropdown.set_selected(self.media_type_keys.index(m_type))
                    self.all_catalogs = api.get_available_catalogs(m_type)
                    target_idx = 0
                    for idx, c in enumerate(self.all_catalogs):
                        if c.get("catalog_id") == c_id and c.get("manifest_url") == m_url:
                            target_idx = idx
                            cat_info = c
                            break
                    if cat_info:
                        self.current_catalog = cat_info
                    cat_names = [c["display_name"] for c in self.all_catalogs] or ["No Catalogs Found"]
                    self.catalog_dropdown.set_model(Gtk.StringList.new(cat_names))
                    if self.all_catalogs:
                        self.catalog_dropdown.set_selected(target_idx)
                    genres = self.current_catalog.get("genres", []) if self.current_catalog else []
                    if genres:
                        genre_names = ["All"] + genres
                        self.genre_dropdown.set_model(Gtk.StringList.new(genre_names))
                        g_idx = genre_names.index(genre) if genre in genre_names else 0
                        self.genre_dropdown.set_selected(g_idx)
                        self.genre_dropdown.set_visible(True)
                    else:
                        self.genre_dropdown.set_visible(False)
                except Exception as e:
                    logger.error(f"Error syncing dropdowns in select-catalog-genre: {e}")
                finally:
                    self._syncing_dropdowns = False
                
                title = (cat_info.get("display_name") if cat_info else c_id.title()) or "Catalog"
                if self.current_genre:
                    title += f" — {self.current_genre}"
                
                if self._is_unique_mode_active() is True:
                    self.discover_grid_title.set_text(title)
                    self.discover_back_box.set_visible(False)
                    self.library_stack.set_visible_child_name("unique")
                    self._refresh_unique_combined_view()
                else:
                    self.discover_grid_title.set_text(title)
                    self.discover_back_box.set_visible(True)
                    self.library_stack.set_visible_child_name("content")
                    self._sync_library_genre_dropdown_selection(self.current_genre)
                    self._refresh_content()
        action.connect("activate", on_select_catalog_genre)
        self.add_action(action)

        # Action: Switch to Movies (card listing with dropdowns)
        action = Gio.SimpleAction.new("switch-to-movies", None)
        def on_switch_movies(action, parameter):
            from . import api
            self._cancel_all_background_fetching()
            self._set_discover_results_search_visible(False)
            self._set_discover_spinner_active(True)
            self.category_btn_stack.set_visible_child_name("movies")
            if hasattr(self, "discover_options_revealer") and self.discover_options_revealer:
                self.discover_options_revealer.set_reveal_child(False)
            if hasattr(self, "filter_toggle_btn") and self.filter_toggle_btn:
                self.filter_toggle_btn.set_visible(True)
                self.filter_toggle_btn.set_active(False)
            if hasattr(self, "library_sort_dropdown") and self.library_sort_dropdown:
                self.library_sort_dropdown.set_visible(False)
            if hasattr(self, "library_genre_dropdown") and self.library_genre_dropdown:
                self.library_genre_dropdown.set_visible(False)
            if hasattr(self, "library_unique_check") and self.library_unique_check:
                self.library_unique_check.set_visible(False)
            self.discover_back_box.set_visible(False)
            self.current_genre = None
            self.current_year = None
            self.current_language = None
            self.current_country = None
            self._unique_was_content_page = False
            self.current_catalog = None
            self._current_discover_type = "movie"
            self.current_media_type = "movie"
            self._current_discover_addon = None
            if hasattr(self, "media_type_dropdown") and hasattr(self, "media_type_keys") and "movie" in self.media_type_keys:
                self._syncing_discover_toolbar = True
                try:
                    self.media_type_dropdown.set_selected(self.media_type_keys.index("movie"))
                finally:
                    self._syncing_discover_toolbar = False

                def _deferred_populate_movies():
                    if getattr(self, "current_media_type", None) != "movie":
                        return False
                    self._syncing_discover_toolbar = True
                    try:
                        self._populate_discover_catalog_dropdown("movie")
                        self._populate_discover_section_dropdown(None, "movie")
                        self._populate_discover_genre_dropdown(None, "movie", None)
                        self._populate_discover_year_dropdown(None, "movie", None)
                        self._populate_discover_language_dropdown(None, "movie", None)
                        self._populate_discover_country_dropdown(None, "movie", None)
                    finally:
                        self._syncing_discover_toolbar = False
                    return False
                GLib.idle_add(_deferred_populate_movies)

            self._update_sort_dropdown("movie")
            self._update_genre_dropdown("movie")
            # Only Home shows catalog sections (it unticks Unique for itself);
            # Movies/Series/Anime always open the deduplicated listing.
            self._set_unique_checks_silently(True)
            if self._is_unique_mode_active() is True:
                self.library_stack.set_visible_child_name("unique")
                self._refresh_unique_combined_view()
            else:
                self.library_stack.set_visible_child_name("discover")
                self._refresh_discover_page(filter_media_type="movie", force_refresh=False)
        action.connect("activate", on_switch_movies)
        self.add_action(action)
        
        # Action: Switch to Series (card listing with dropdowns)
        action = Gio.SimpleAction.new("switch-to-series", None)
        def on_switch_series(action, parameter):
            from . import api
            self._cancel_all_background_fetching()
            self._set_discover_results_search_visible(False)
            self._set_discover_spinner_active(True)
            self.category_btn_stack.set_visible_child_name("series")
            if hasattr(self, "discover_options_revealer") and self.discover_options_revealer:
                self.discover_options_revealer.set_reveal_child(False)
            if hasattr(self, "filter_toggle_btn") and self.filter_toggle_btn:
                self.filter_toggle_btn.set_visible(True)
                self.filter_toggle_btn.set_active(False)
            if hasattr(self, "library_sort_dropdown") and self.library_sort_dropdown:
                self.library_sort_dropdown.set_visible(False)
            if hasattr(self, "library_genre_dropdown") and self.library_genre_dropdown:
                self.library_genre_dropdown.set_visible(False)
            if hasattr(self, "library_unique_check") and self.library_unique_check:
                self.library_unique_check.set_visible(False)
            self.discover_back_box.set_visible(False)
            self.current_genre = None
            self.current_year = None
            self.current_language = None
            self.current_country = None
            self._unique_was_content_page = False
            self.current_catalog = None
            self._current_discover_type = "series"
            self.current_media_type = "series"
            self._current_discover_addon = None
            if hasattr(self, "media_type_dropdown") and hasattr(self, "media_type_keys") and "series" in self.media_type_keys:
                self._syncing_discover_toolbar = True
                try:
                    self.media_type_dropdown.set_selected(self.media_type_keys.index("series"))
                finally:
                    self._syncing_discover_toolbar = False

                def _deferred_populate_series():
                    if getattr(self, "current_media_type", None) != "series":
                        return False
                    self._syncing_discover_toolbar = True
                    try:
                        self._populate_discover_catalog_dropdown("series")
                        self._populate_discover_section_dropdown(None, "series")
                        self._populate_discover_genre_dropdown(None, "series", None)
                        self._populate_discover_year_dropdown(None, "series", None)
                        self._populate_discover_language_dropdown(None, "series", None)
                        self._populate_discover_country_dropdown(None, "series", None)
                    finally:
                        self._syncing_discover_toolbar = False
                    return False
                GLib.idle_add(_deferred_populate_series)

            self._update_sort_dropdown("series")
            self._update_genre_dropdown("series")
            # Only Home shows catalog sections (it unticks Unique for itself);
            # Movies/Series/Anime always open the deduplicated listing.
            self._set_unique_checks_silently(True)
            if self._is_unique_mode_active() is True:
                self.library_stack.set_visible_child_name("unique")
                self._refresh_unique_combined_view()
            else:
                self.library_stack.set_visible_child_name("discover")
                self._refresh_discover_page(filter_media_type="series", force_refresh=False)
        action.connect("activate", on_switch_series)
        self.add_action(action)

        # Action: Switch to Anime (card listing with dropdowns)
        action = Gio.SimpleAction.new("switch-to-anime", None)
        def on_switch_anime(action, parameter):
            from . import api
            self._cancel_all_background_fetching()
            if not getattr(self, "anime_supported", False):
                self.category_btn_stack.set_visible_child_name("home")
                self.library_stack.set_visible_child_name("discover")
                self._refresh_discover_page(filter_media_type="all")
                return
            self._set_discover_results_search_visible(False)
            self._set_discover_spinner_active(True)
            self.category_btn_stack.set_visible_child_name("anime")
            if hasattr(self, "discover_options_revealer") and self.discover_options_revealer:
                self.discover_options_revealer.set_reveal_child(False)
            if hasattr(self, "filter_toggle_btn") and self.filter_toggle_btn:
                self.filter_toggle_btn.set_visible(True)
                self.filter_toggle_btn.set_active(False)
            if hasattr(self, "library_sort_dropdown") and self.library_sort_dropdown:
                self.library_sort_dropdown.set_visible(False)
            if hasattr(self, "library_genre_dropdown") and self.library_genre_dropdown:
                self.library_genre_dropdown.set_visible(False)
            if hasattr(self, "library_unique_check") and self.library_unique_check:
                self.library_unique_check.set_visible(False)
            self.discover_back_box.set_visible(False)
            self.current_genre = None
            self.current_year = None
            self.current_language = None
            self.current_country = None
            self._unique_was_content_page = False
            self.current_catalog = None
            self._current_discover_type = "anime"
            self.current_media_type = "anime"
            self._current_discover_addon = None
            if hasattr(self, "media_type_dropdown") and hasattr(self, "media_type_keys") and "anime" in self.media_type_keys:
                self._syncing_discover_toolbar = True
                try:
                    self.media_type_dropdown.set_selected(self.media_type_keys.index("anime"))
                finally:
                    self._syncing_discover_toolbar = False

                def _deferred_populate_anime():
                    if getattr(self, "current_media_type", None) != "anime":
                        return False
                    self._syncing_discover_toolbar = True
                    try:
                        self._populate_discover_catalog_dropdown("anime")
                        self._populate_discover_section_dropdown(None, "anime")
                        self._populate_discover_genre_dropdown(None, "anime", None)
                        self._populate_discover_year_dropdown(None, "anime", None)
                        self._populate_discover_language_dropdown(None, "anime", None)
                        self._populate_discover_country_dropdown(None, "anime", None)
                    finally:
                        self._syncing_discover_toolbar = False
                    return False
                GLib.idle_add(_deferred_populate_anime)

            self._update_sort_dropdown("anime")
            self._update_genre_dropdown("anime")
            self._set_unique_checks_silently(True)
            if self._is_unique_mode_active() is True:
                self.library_stack.set_visible_child_name("unique")
                self._refresh_unique_combined_view()
            else:
                self.library_stack.set_visible_child_name("discover")
                self._refresh_discover_page(filter_media_type="anime", force_refresh=False)
        action.connect("activate", on_switch_anime)
        self.add_action(action)

        if hasattr(self, "content_scrolled") and self.content_scrolled is not None:
            self.content_scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            adj = self.content_scrolled.get_vadjustment()
            adj.connect("value-changed", self._on_content_scroll)
            adj.connect("changed", self._on_content_scroll)

        if hasattr(self, "discover_scrolled") and self.discover_scrolled is not None:
            discover_adj = self.discover_scrolled.get_vadjustment()
            discover_adj.connect("value-changed", self._on_discover_scroll)

        if hasattr(self, "unique_scrolled") and self.unique_scrolled is not None:
            self.unique_scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            unique_adj = self.unique_scrolled.get_vadjustment()
            unique_adj.connect("value-changed", self._on_unique_scroll)
            unique_adj.connect("changed", self._on_unique_scroll)

        if hasattr(self, "search_scrolled") and self.search_scrolled is not None:
            self.search_scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self.unique_seen_ids = set()
        self.unique_seen_keys = set()
        self.unique_catalogs = []
        self.unique_catalogs_by_key = {}
        self.unique_productive_catalogs = []
        self.unique_empty_streak = {}
        self.unique_catalog_idx = 0
        self.unique_page_per_catalog = {}
        self.unique_exhausted_catalogs = set()
        self.unique_retryable_catalogs = set()
        self.is_fetching_unique = False
        self.has_more_unique = True
        self.unique_request_id = 0
        self._unique_abort_event = threading.Event()
        self._unique_active_pool = None
        self._unique_lock = threading.Lock()
        self._unique_toggle_debounce_id = 0

        self.discover_request_id = 0
        self._discover_abort_event = threading.Event()
        self._discover_active_pool = None
        self._discover_prewarm_abort_event = threading.Event()

        self.content_request_id = 0
        self._content_abort_event = threading.Event()

        self.search_request_id = 0
        self._search_abort_event = threading.Event()
        self._search_pool = None
            
        self._discover_views = {}
        self._discover_catalog_list_cache = {}
        self._discover_catalog_list_cache_timestamps = {}
        
        # Default Launch Option: Home View (landing page with hidden dropdowns & unique checkbox)
        self._current_discover_type = "all"
        self._current_discover_addon = None
        self.current_media_type = "movie"
        self.current_catalog = {"catalog_id": "top", "manifest_url": "https://v3-cinemeta.strem.io/manifest.json", "media_type": "movie", "display_name": "Popular Movies"}
        self.current_genre = None
        self.current_sort = "Popular"
        self.current_year = None
        self.current_language = None
        self.current_country = None
        self._discover_country_items = ["Country"]
        self._syncing_sort_dropdown = False
        self.category_btn_stack.set_visible_child_name("home")
        self.library_stack.set_visible_child_name("discover")
        if hasattr(self, "library_sort_dropdown") and self.library_sort_dropdown:
            self.library_sort_dropdown.set_visible(False)
        if hasattr(self, "library_genre_dropdown") and self.library_genre_dropdown:
            self.library_genre_dropdown.set_visible(False)
        if hasattr(self, "library_unique_check") and self.library_unique_check:
            self.library_unique_check.set_visible(False)
        self._update_sort_dropdown("all")
        self._update_genre_dropdown("all")
        debug_log("PopcornBoxWindow.__init__ calling initial _refresh_discover_page(filter_media_type='all') for Home")
        self._refresh_discover_page(filter_media_type="all")
        
        self.search_entry.connect("search-changed", self._on_search_changed)
        self.discover_search_btn.connect("toggled", self._on_discover_search_mode_toggled)
        # The filter toggle overlays the search entry's end; drop the entry's
        # reserved end padding whenever the toggle is hidden.
        def _sync_search_filter_padding(*_args):
            if self.discover_search_btn.get_visible():
                self.discover_search_entry.add_css_class("search-with-filter")
            else:
                self.discover_search_entry.remove_css_class("search-with-filter")
        self.discover_search_btn.connect("notify::visible", _sync_search_filter_padding)
        _sync_search_filter_padding()
        self.search_btn.connect("toggled", self._on_header_search_toggled)
        search_key_ctrl = Gtk.EventControllerKey()
        def on_search_key_pressed(controller, keyval, keycode, state):
            if keyval in [Gdk.KEY_Return, Gdk.KEY_KP_Enter]:
                self._on_search_changed(self.search_entry)
                return True
            if keyval == Gdk.KEY_Escape:
                self._close_search()
                return True
            return False
        search_key_ctrl.connect("key-pressed", on_search_key_pressed)
        self.search_entry.add_controller(search_key_ctrl)

        debug_log("PopcornBoxWindow.__init__ updating category buttons visibility")
        self.update_category_buttons_visibility()

        # Trigger background addon health check gently after startup (deferred 30s to keep launch instantaneous)
        GLib.timeout_add_seconds(30, lambda: (self._trigger_background_addon_health_check(), False)[1])
        # Re-verify addon status hourly so a long-running session does not keep
        # stale online/offline badges (and stale session blocks) forever.
        GLib.timeout_add_seconds(3600, self._hourly_addon_health_check)

        # Trigger background Stremio sync once on startup (deferred 3s to keep startup instantaneous)
        GLib.timeout_add(3000, lambda: (self._trigger_background_stremio_sync(), False)[1])

        # Reload custom plugins from disk on the single background loader thread,
        # so edited or newly added plugin files are picked up at every start.
        self._trigger_custom_plugin_reload()

        # Refresh Nuvio plugin repositories older than 6 h, as Nuvio does.
        # Deferred well past startup, then rechecked hourly.
        GLib.timeout_add_seconds(45, lambda: (self._trigger_plugin_repository_refresh(), False)[1])
        GLib.timeout_add_seconds(3600, lambda: (self._trigger_plugin_repository_refresh(), True)[1])

        debug_log("PopcornBoxWindow.__init__ ALL DONE")
        # show-*-button changes are applied by settings_sync.connect_window.

    def _trigger_background_addon_health_check(self, live=False):
        try:
            from . import api
            def on_health_checked(results):
                debug_log(f"Addon health check finished: {len(results)} addons verified")
                if hasattr(self, "_discover_catalog_list_cache") and results:
                    any_offline = any(not r.get("online", True) for r in results.values())
                    if any_offline:
                        self._discover_catalog_list_cache.clear()
                self._apply_addon_health_results(results)
            api.check_addons_health_background(callback=on_health_checked, live=live)
        except Exception as e:
            logger.debug(f"Failed to start background addon health check: {e}")

    def _trigger_custom_plugin_reload(self, show_toast=False):
        """Reload custom plugins off the main thread, then refresh their UI."""
        from . import custom_plugins

        def apply(scrapers):
            if hasattr(self, "_populate_custom_plugins"):
                try:
                    self._populate_custom_plugins()
                except Exception as e:
                    logger.debug(f"Failed to repopulate custom plugins after reload: {e}")
            if show_toast:
                self._show_toast(_("Custom plugins reloaded ({count})").format(count=len(scrapers)))
            return False

        custom_plugins.reload_custom_scrapers_async(
            force=True,
            callback=lambda scrapers: GLib.idle_add(apply, scrapers),
        )

    def _trigger_plugin_repository_refresh(self):
        def worker():
            from . import plugins
            # Custom (Python) plugin repositories are only checked here: the
            # Custom Plugins page offers their updates, never installs them.
            try:
                from . import custom_plugin_repos
                if custom_plugin_repos.check_due_repositories():
                    GLib.idle_add(lambda: (self._refresh_custom_plugin_repos_ui(), False)[1])
            except Exception as e:
                logger.debug(f"Background custom plugin repository check failed: {e}")
            # CloudStream repositories: re-read every 6 h; newer versions of
            # installed plugins are installed (Plugins > CloudStream switch).
            try:
                from . import cloudstream
                if cloudstream.refresh_due_repositories():
                    GLib.idle_add(lambda: (self._refresh_cloudstream_page_if_built(), False)[1])
            except Exception as e:
                logger.debug(f"Background CloudStream repository refresh failed: {e}")
            try:
                refreshed = plugins.refresh_due_repositories()
            except Exception as e:
                logger.debug(f"Background plugin repository refresh failed: {e}")
                return
            if not refreshed:
                return

            def apply():
                from . import api
                api.invalidate_catalogs_cache()
                if hasattr(self, "_discover_catalog_list_cache") and isinstance(self._discover_catalog_list_cache, dict):
                    self._discover_catalog_list_cache.clear()
                if self.main_stack.get_visible_child_name() == "plugins":
                    self._populate_plugins()
                return False

            GLib.idle_add(apply)

        threading.Thread(target=worker, daemon=True, name="PluginRepoAutoRefresh").start()

    def _hourly_addon_health_check(self):
        self._trigger_background_addon_health_check(live=True)
        return True

    def _trigger_background_stremio_sync(self, force=False):
        try:
            from . import stremio_sync
            if not stremio_sync.is_sync_enabled() and not stremio_sync.is_addon_sync_enabled() and not force:
                return
            def on_sync_finished(res, err):
                if res:
                    lib_info = res.get("library") or {}
                    pulled_cw = lib_info.get("pulled_cw", 0)
                    pulled_fav = lib_info.get("pulled_fav", 0)
                    pulled_hist = lib_info.get("pulled_history", 0)

                    if pulled_cw > 0:
                        if hasattr(self, "_update_continue_watching_section"):
                            self._update_continue_watching_section()
                        if hasattr(self, "main_stack") and self.main_stack.get_visible_child_name() == "continue_watching":
                            self._populate_local_db_page("continue_watching")

                    if pulled_fav > 0:
                        if hasattr(self, "main_stack") and self.main_stack.get_visible_child_name() == "favorites":
                            self._populate_local_db_page("favorites")

                    if pulled_hist > 0:
                        if hasattr(self, "main_stack") and self.main_stack.get_visible_child_name() == "history":
                            self._populate_local_db_page("history")

                    addon_info = res.get("addons") or {}
                    if addon_info.get("pulled_addons", 0) > 0:
                        # Pulled addons mutate the installed list, so the same
                        # invalidation as a manual addon change is required --
                        # otherwise _ensure_all_menus_built() no-ops because
                        # _menus_built is still True and the new addons never
                        # show up in the category menus.
                        if hasattr(self, "_on_addons_changed"):
                            self._on_addons_changed()
                        if hasattr(self, "_populate_addons"):
                            self._populate_addons()
            stremio_sync.sync_in_background(callback=on_sync_finished, force=force)
        except Exception as e:
            logger.debug(f"Stremio sync trigger error: {e}")

    def _cancel_discover_batch_timer(self):
        timer_id = getattr(self, "_discover_batch_timer_id", None)
        if timer_id:
            self._discover_batch_timer_id = None
            try:
                if GLib.MainContext.default().find_source_by_id(timer_id):
                    GLib.source_remove(timer_id)
            except Exception:
                pass

    def _cancel_all_background_fetching(self, cancel_streams=True):
        """Instantly terminate and cancel all in-flight background catalog/search fetching threads and pools.
        
        Called on navigation, tab switches, dropdown changes, card clicks, and view changes
        to free the GTK main thread and database locks immediately.
        """
        # 1. Image downloads
        try:
            from .movie_widget import cancel_pending_image_downloads
            cancel_pending_image_downloads()
        except Exception:
            pass

        # 2. Unique combined view
        self.unique_request_id = getattr(self, "unique_request_id", 0) + 1
        self.is_fetching_unique = False
        if hasattr(self, "_unique_abort_event") and self._unique_abort_event:
            self._unique_abort_event.set()
        self._unique_abort_event = threading.Event()
        if hasattr(self, "_unique_active_pool") and self._unique_active_pool:
            try:
                self._unique_active_pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            self._unique_active_pool = None

        # 3. Discover multi-row view
        self.discover_request_id = getattr(self, "discover_request_id", 0) + 1
        self._discover_is_loading_rows = False
        self._cancel_discover_batch_timer()
        if hasattr(self, "_discover_abort_event") and self._discover_abort_event:
            self._discover_abort_event.set()
        self._discover_abort_event = threading.Event()
        if hasattr(self, "_discover_active_pool") and self._discover_active_pool:
            try:
                self._discover_active_pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            self._discover_active_pool = None
        self._active_discover_view_key = None

        # Discover prewarm thread
        if hasattr(self, "_discover_prewarm_abort_event") and self._discover_prewarm_abort_event:
            self._discover_prewarm_abort_event.set()
        self._discover_prewarm_abort_event = threading.Event()

        # 4. Content catalog view (single catalog grid)
        self.content_request_id = getattr(self, "content_request_id", 0) + 1
        self.is_fetching_content = False
        if hasattr(self, "_content_abort_event") and self._content_abort_event:
            self._content_abort_event.set()
        self._content_abort_event = threading.Event()

        # 5. Search view
        self.search_request_id = getattr(self, "search_request_id", 0) + 1
        if hasattr(self, "_search_abort_event") and self._search_abort_event:
            self._search_abort_event.set()
        self._search_abort_event = threading.Event()
        if hasattr(self, "_search_pool") and self._search_pool:
            try:
                self._search_pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            self._search_pool = None

        # 6. Details page (stream providers, metadata, trailers, live check)
        details_box = getattr(self, "details_box", None)
        if details_box is not None and hasattr(details_box, "get_first_child"):
            try:
                seen_children = set()
                child = details_box.get_first_child()
                count = 0
                while child and child not in seen_children and count < 50:
                    count += 1
                    seen_children.add(child)
                    if cancel_streams:
                        if hasattr(child, "stream_abort_event") and child.stream_abort_event and hasattr(child.stream_abort_event, "set"):
                            child.stream_abort_event.set()
                        if hasattr(child, "_fetching_streams"):
                            child._fetching_streams = False
                        if hasattr(child, "_set_provider_spinner_active") and callable(child._set_provider_spinner_active):
                            try:
                                child._set_provider_spinner_active(False)
                            except Exception:
                                pass
                    if hasattr(child, "page_abort_event") and child.page_abort_event and hasattr(child.page_abort_event, "set"):
                        child.page_abort_event.set()
                    if hasattr(child, "_live_check_abort_event") and child._live_check_abort_event and hasattr(child._live_check_abort_event, "set"):
                        child._live_check_abort_event.set()
                    if hasattr(child, "_trailer_fast_abort") and child._trailer_fast_abort and hasattr(child._trailer_fast_abort, "set"):
                        child._trailer_fast_abort.set()
                    child = child.get_next_sibling() if hasattr(child, "get_next_sibling") else None
            except Exception:
                pass

        # 7. Person page (cast filmography)
        person_box = getattr(self, "person_box", None)
        if person_box is not None and hasattr(person_box, "get_first_child"):
            try:
                seen_children = set()
                child = person_box.get_first_child()
                count = 0
                while child and child not in seen_children and count < 50:
                    count += 1
                    seen_children.add(child)
                    if hasattr(child, "_fetch_gen") and isinstance(child._fetch_gen, int):
                        child._fetch_gen += 1
                    child = child.get_next_sibling() if hasattr(child, "get_next_sibling") else None
            except Exception:
                pass

        self._set_discover_spinner_active(False)

    def update_category_buttons_visibility(self):
        show_movies = settings.get_boolean("show-movies-button")
        show_series = settings.get_boolean("show-series-button")
        show_anime = settings.get_boolean("show-anime-button") and getattr(self, "anime_supported", False)

        for btn in [
            getattr(self, "movies_active_btn", None),
            getattr(self, "movies_inactive_btn_home", None),
            getattr(self, "movies_inactive_btn", None),
            getattr(self, "movies_inactive_btn_anime", None),
        ]:
            if btn and hasattr(btn, "set_visible"):
                btn.set_visible(show_movies)

        for btn in [
            getattr(self, "series_active_btn", None),
            getattr(self, "series_inactive_btn_home", None),
            getattr(self, "series_inactive_btn", None),
            getattr(self, "series_inactive_btn_anime", None),
        ]:
            if btn and hasattr(btn, "set_visible"):
                btn.set_visible(show_series)

        for btn in [
            getattr(self, "anime_active_btn", None),
            getattr(self, "anime_inactive_btn_home", None),
            getattr(self, "anime_inactive_btn_movies", None),
            getattr(self, "anime_inactive_btn_series", None),
        ]:
            if btn and hasattr(btn, "set_visible"):
                btn.set_visible(show_anime)

        curr_cat = None
        if hasattr(self, "category_btn_stack") and hasattr(self.category_btn_stack, "get_visible_child_name"):
            try:
                curr_cat = self.category_btn_stack.get_visible_child_name()
            except Exception:
                curr_cat = "home"
        if curr_cat and ((not show_movies and curr_cat == "movies") or \
           (not show_series and curr_cat == "series") or \
           (not show_anime and curr_cat == "anime")):
            if hasattr(self, "category_btn_stack") and hasattr(self.category_btn_stack, "set_visible_child_name"):
                self.category_btn_stack.set_visible_child_name("home")
            if hasattr(self, "library_sort_dropdown") and hasattr(self.library_sort_dropdown, "set_visible"):
                self.library_sort_dropdown.set_visible(False)
            if hasattr(self, "library_genre_dropdown") and hasattr(self.library_genre_dropdown, "set_visible"):
                self.library_genre_dropdown.set_visible(False)
            if hasattr(self, "library_unique_check") and hasattr(self.library_unique_check, "set_visible"):
                self.library_unique_check.set_visible(False)
            if hasattr(self, "discover_back_box") and hasattr(self.discover_back_box, "set_visible"):
                self.discover_back_box.set_visible(False)
            if hasattr(self, "library_stack") and hasattr(self.library_stack, "set_visible_child_name"):
                self.library_stack.set_visible_child_name("discover")
            if hasattr(self, "_refresh_discover_page"):
                self._refresh_discover_page(filter_media_type="all")
