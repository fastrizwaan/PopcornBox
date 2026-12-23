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

"""The Discover filter toolbar: building it, its popover and spinner, resetting the filters, reacting to a changed filter and reloading the grid."""

import gi
from gettext import gettext as _
import threading
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk
from . import i18n
from . import window_unique
# Re-exported: other modules and tests use window_discover_filters.<name>.
from .window_discover_search import restore_flowbox_grid_layout  # noqa: F401
from . import window_discover_dropdowns
from .window_discover_dropdowns import (  # noqa: F401
    declared_genre_options,
    stream_provider_urls,
    ALL_ADDON_CATALOGS,
    ALL_STREAM_PROVIDERS,
)


class DiscoverFiltersMixin:
    """The Discover filter toolbar: building it, its popover and spinner, resetting the filters, reacting to a changed filter and reloading the grid."""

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

    def _init_discover_toolbar(self):
        """Initialize the Discover secondary filter toolbar underneath the headerbar."""
        self._syncing_discover_toolbar = True
        try:
            expr = i18n.display_expression()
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

            if getattr(self, "network_dropdown", None) is not None:
                # Thousands of names: "sport" finds Fox Sports too.
                self.network_dropdown.set_search_match_mode(Gtk.StringFilterMatchMode.SUBSTRING)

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
        # Unique is off by default in Discover.
        self._set_unique_checks_silently(False)
        self._clear_discover_quick_filter()
        self._on_discover_filter_changed()

    def _selected_discover_section_key(self):
        """(catalog URL, section id) of the picked section, or None."""
        dropdown = getattr(self, "section_dropdown", None)
        sections = getattr(self, "_discover_section_items", None)
        catalog = window_discover_dropdowns.DiscoverDropdownsMixin._get_selected_discover_catalog_item(self)
        index = dropdown.get_selected() if dropdown else 0
        if not isinstance(sections, list) or not isinstance(catalog, dict) or not 0 < index < len(sections):
            return None
        return catalog.get("manifest_url"), sections[index].get("catalog_id")

    def _restore_discover_section(self, key):
        """Pick the section ``key`` again if the built-in catalog is still
        selected; return the active section's catalog declaration.

        Its sections exist for every type. An addon's section is one list of
        one type: kept, "TV Channels" showed that list instead of them all."""
        sections = getattr(self, "_discover_section_items", None) or []
        catalog = window_discover_dropdowns.DiscoverDropdownsMixin._get_selected_discover_catalog_item(self)
        index = 0
        # Two entries are "Sort by" and one section: that dropdown is hidden.
        if key and len(sections) > 2 and isinstance(catalog, dict) and catalog.get("manifest_url") == key[0]:
            index = next((i for i, s in enumerate(sections) if i and s.get("catalog_id") == key[1]), 0)
        if index and sections[index].get("_source") != "tmdb_catalog":
            index = 0
        if index:
            self.section_dropdown.set_selected(index)
        return sections[index].get("cat") if sections else None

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
        # Changing the type keeps the catalog; one without that type gives way
        # to All Catalogs, not to whichever catalog is listed first.
        prior_section = self._selected_discover_section_key()
        self._syncing_discover_toolbar = True
        try:
            window_discover_dropdowns.rebuild_catalog_dropdown(
                self, chosen_type, fallback_source=window_discover_dropdowns.ALL_ADDON_CATALOGS)
            c_sel = self.catalog_dropdown.get_selected() if hasattr(self, "catalog_dropdown") else 0
            cat_info = self._discover_catalog_items[c_sel] if hasattr(self, "_discover_catalog_items") and c_sel < len(self._discover_catalog_items) else None
            addon = cat_info.get("addon") if isinstance(cat_info, dict) else None
            self._populate_discover_section_dropdown(addon, chosen_type, cat_info)
            active_cat = self._restore_discover_section(prior_section)
            if prior_section and not self.section_dropdown.get_selected():
                # The genre belonged to the section that was left.
                prior["genre"] = None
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

        # A picked section limits the Unique grid, which a search uses too.
        if catalog_id and addon_url:
            self._unique_section_scope = {
                "catalog_id": catalog_id,
                "manifest_url": addon_url,
            }
        else:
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
                self.discover_grid_title.set_text(i18n.display(disp_title))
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

