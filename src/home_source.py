# home_source.py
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

"""What Home is filled from: the header title is a menu on Home that picks
one catalog source (a Stremio addon, a Nuvio or custom plugin, a built-in
catalog). Its hero banner and rows then come from that source alone;
"PopcornBox", the default, is the usual Home mixed from every catalog."""

import gi
from gettext import gettext as _

gi.require_version("Gtk", "4.0")
gi.require_version("GLib", "2.0")
from gi.repository import GLib, Gtk, Pango

from .utils import debug_log

SETTING_KEY = "home_source"


def saved_source():
    """The chosen source as {"url", "name"}, or None for the usual Home."""
    from . import database
    value = database.get_setting(SETTING_KEY, None)
    if isinstance(value, dict) and value.get("url"):
        return {"url": str(value["url"]), "name": str(value.get("name") or "")}
    return None


def save_source(item):
    from . import database
    if item and item.get("manifest_url"):
        database.set_setting(SETTING_KEY, {"url": item["manifest_url"], "name": item.get("display_name") or ""})
    else:
        database.set_setting(SETTING_KEY, None)


def home_source_items(catalog_items):
    """The sources Home can be filled from, out of Discover's catalog
    sources: each one that names a single source. "All Catalogs" / "All
    Providers" are what the usual Home already is, and the PopcornBox
    catalog alone is in it too, so neither is offered again."""
    from . import tmdb_helper
    from .window_discover_dropdowns import ALL_ADDON_CATALOGS, ALL_STREAM_PROVIDERS
    items, seen = [], set()
    for it in catalog_items or ():
        url = it.get("manifest_url")
        if not url or url in seen:
            continue
        if it.get("_source") in (ALL_ADDON_CATALOGS, ALL_STREAM_PROVIDERS):
            continue
        if url == tmdb_helper.TMDB_BUILTIN_MANIFEST_URL:
            continue
        seen.add(url)
        items.append(it)
    return items


class HomeSourceMixin:
    """The Home header title menu and the source Home is filled from."""

    def _home_source_items(self):
        try:
            from .window_discover_dropdowns import DiscoverDropdownsMixin
            return home_source_items(DiscoverDropdownsMixin._discover_catalog_items_for(self, "all"))
        except Exception as e:
            debug_log(f"Home source list failed: {e}")
            return []

    def _home_source_url(self):
        """URL of the saved source while it can still be browsed, else None."""
        chosen = saved_source()
        if not chosen:
            return None
        if any(it.get("manifest_url") == chosen["url"] for it in self._home_source_items()):
            return chosen["url"]
        return None

    def _build_library_app_title(self, icon, label):
        """The app icon and name for the library header: plain off Home, a
        menu of sources on Home. Returns the widget that holds both."""
        stack = Gtk.Stack(hhomogeneous=False, vhomogeneous=False, interpolate_size=True)
        stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        plain = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, valign=Gtk.Align.CENTER)
        plain.append(icon)
        plain.append(label)
        stack.add_named(plain, "plain")

        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        content.append(self._new_app_icon_image())
        name = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, max_width_chars=24)
        content.append(name)
        content.append(Gtk.Image.new_from_icon_name("pan-down-symbolic"))
        button = Gtk.MenuButton(child=content, valign=Gtk.Align.CENTER,
                                tooltip_text=_("Choose What Home Shows"))
        button.add_css_class("flat")
        button.add_css_class("home-source-button")
        popover = Gtk.Popover()
        popover.add_css_class("home-source-popover")
        popover.connect("show", lambda _p: self._fill_home_source_popover(popover))
        button.set_popover(popover)
        # Back to PopcornBox in one click while another source fills Home.
        reset = Gtk.Button(icon_name="edit-undo-symbolic", valign=Gtk.Align.CENTER,
                           tooltip_text=_("Back to PopcornBox"), visible=False)
        reset.add_css_class("flat")
        reset.add_css_class("circular")
        reset.add_css_class("home-source-reset")
        reset.update_property([Gtk.AccessibleProperty.LABEL], [_("Back to PopcornBox")])
        reset.connect("clicked", lambda _b: self._choose_home_source(None))
        menu = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, valign=Gtk.Align.CENTER)
        menu.append(button)
        menu.append(reset)
        stack.add_named(menu, "menu")
        self._home_source_reset = reset

        self._home_source_title = stack
        self._home_source_label = name
        self._home_source_button = button
        self._sync_home_source_label()
        stack_parent = getattr(self, "category_btn_stack", None)
        if stack_parent is not None and hasattr(stack_parent, "connect"):
            stack_parent.connect("notify::visible-child-name", lambda *_a: self._sync_home_source_title())
        self._sync_home_source_title()
        return stack

    def _sync_home_source_title(self):
        stack = getattr(self, "_home_source_title", None)
        if stack is None:
            return
        on_home = self._is_home_category()
        want = "menu" if on_home else "plain"
        if stack.get_visible_child_name() != want:
            stack.set_visible_child_name(want)

    def _sync_home_source_label(self):
        label = getattr(self, "_home_source_label", None)
        if label is None:
            return
        chosen = saved_source()
        text = chosen["name"] if chosen and chosen["name"] else _("PopcornBox")
        label.set_markup(f"<b>{GLib.markup_escape_text(text)}</b>")
        reset = getattr(self, "_home_source_reset", None)
        if reset is not None:
            reset.set_visible(chosen is not None)

    def _fill_home_source_popover(self, popover):
        current = self._home_source_url()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_size_request(280, -1)  # keeps its width while the list narrows
        # Type to narrow the list, as in Discover's dropdowns.
        search = Gtk.SearchEntry(placeholder_text=_("Search"), hexpand=True)
        search.add_css_class("home-source-search")
        box.append(search)

        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listbox.add_css_class("home-source-list")
        entries = [None] + self._home_source_items()
        for item in entries:
            url = item.get("manifest_url") if item else None
            title = item.get("display_name") if item else _("PopcornBox")
            row = Gtk.ListBoxRow()
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            inner.set_margin_start(10)
            inner.set_margin_end(10)
            inner.set_margin_top(6)
            inner.set_margin_bottom(6)
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
            name = Gtk.Label(label=title, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                             width_chars=18, max_width_chars=40)
            text.append(name)
            if item is None:
                sub = Gtk.Label(label=_("Every catalog together"), xalign=0)
                sub.add_css_class("dim-label")
                sub.add_css_class("caption")
                text.append(sub)
            inner.append(text)
            check = Gtk.Image.new_from_icon_name("object-select-symbolic")
            check.set_opacity(1.0 if url == current else 0.0)
            inner.append(check)
            row.set_child(inner)
            row._home_source_item = item
            row._home_source_text = title.casefold()
            listbox.append(row)
            if item is None and len(entries) > 1:
                listbox.append(_separator_row())

        no_results = Gtk.Label(label=_("No Results Found"))
        no_results.add_css_class("dim-label")
        no_results.set_margin_top(12)
        no_results.set_margin_bottom(12)
        listbox.set_placeholder(no_results)

        def query():
            return search.get_text().strip().casefold()

        def matches(row):
            q = query()
            if not hasattr(row, "_home_source_item"):
                return not q  # the separator, only with the whole list
            return not q or q in row._home_source_text

        listbox.set_filter_func(matches)

        def choose(row):
            popover.popdown()
            self._choose_home_source(row._home_source_item)

        def on_activated(_lb, row):
            if hasattr(row, "_home_source_item"):
                choose(row)

        def on_enter(_entry):
            row = listbox.get_first_child()
            while row is not None:
                if hasattr(row, "_home_source_item") and matches(row):
                    choose(row)
                    return
                row = row.get_next_sibling()

        listbox.connect("row-activated", on_activated)
        search.connect("search-changed", lambda _e: listbox.invalidate_filter())
        search.connect("activate", on_enter)
        search.connect("stop-search", lambda _e: popover.popdown())
        popover._home_source_search = search
        popover._home_source_list = listbox
        GLib.idle_add(lambda: search.grab_focus() and False)
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                      propagate_natural_height=True, max_content_height=460)
        scroller.set_child(listbox)
        box.append(scroller)
        popover.set_child(box)

    def _leave_home_source(self):
        """Back to the usual Home ("Show All Catalogs" on a Home filled from
        a source that shows nothing), so the reload does not ask it again."""
        if getattr(self, "_home_source_active", False):
            save_source(None)
            self._home_source_active = False
            self._sync_home_source_label()

    def _choose_home_source(self, item):
        url = item.get("manifest_url") if item else None
        if url == self._home_source_url() and (url or saved_source() is None):
            return
        save_source(item)
        self._sync_home_source_label()
        debug_log(f"Home source chosen: {url or 'PopcornBox'}")
        if self._is_home_category():
            self._cancel_all_background_fetching()
            self._refresh_discover_page(filter_media_type="all")
            self._scroll_home_to_top()

    def _scroll_home_to_top(self):
        """Another source fills Home: start at its top (the hero banner and,
        on PopcornBox, Continue Watching), not where the last one was left.
        Again once the new rows are laid out, which can move the position."""
        scrolled = getattr(self, "discover_scrolled", None)
        if scrolled is None or not hasattr(scrolled, "get_vadjustment"):
            return

        def to_top():
            adj = scrolled.get_vadjustment()
            if adj is not None and adj.get_value() != adj.get_lower():
                adj.set_value(adj.get_lower())
            return GLib.SOURCE_REMOVE

        to_top()
        GLib.idle_add(to_top)


def _separator_row():
    row = Gtk.ListBoxRow(activatable=False, selectable=False)
    row.set_child(Gtk.Separator())
    return row
