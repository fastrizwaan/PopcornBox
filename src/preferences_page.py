# preferences_page.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Preferences as a page of the main window, like History or Favorites.

The sections are listed on the left (icon and title); the chosen one fills
the rest of the window. As a dialog they sat in a small window with the
section switcher squeezed along the bottom.

The settings logic stays in ``preferences.Preferences``. Each time the page
opens, one is built (never presented) and its section pages are moved in
here. Leaving the page emits its "closed" signal, exactly as closing the
dialog did, so changes are applied and its handlers disconnected.
"""

from gettext import gettext as _

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gtk, Pango

PAGE_NAME = "preferences"

# Template children of Preferences, in sidebar order.
SECTION_ATTRS = (
    "general_page",
    "appearance_page",
    "playback_page",
    "streams_page",
    "subtitles_page",
    "downloads_page",
    "content_page",
    "addons_page",
    "storage_page",
    "account_page",
)


class PreferencesView(Gtk.Box):
    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        # The window's random backdrop shows behind it (window_backdrop.py).
        self.add_css_class("preferences-view")
        from .preferences import Preferences

        self.win = window
        self._closed = False
        self.prefs = Preferences(window)

        header = Adw.HeaderBar()
        back = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text=_("Back"))
        back.add_css_class("flat")
        back.add_css_class("circular")
        back.set_action_name("win.go-back")
        header.pack_start(back)
        header.set_title_widget(Adw.WindowTitle(title=_("Preferences")))
        self.append(header)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        body.set_vexpand(True)
        self.append(body)

        self.sidebar = Gtk.ListBox()
        self.sidebar.add_css_class("navigation-sidebar")
        self.sidebar.set_selection_mode(Gtk.SelectionMode.SINGLE)
        side_scroll = Gtk.ScrolledWindow()
        side_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        side_scroll.set_size_request(220, -1)
        side_scroll.set_child(self.sidebar)
        side_scroll.add_css_class("preferences-sidebar")
        body.append(side_scroll)
        body.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        self.sections = Gtk.Stack()
        self.sections.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.sections.set_hexpand(True)
        self.nav = Adw.NavigationView()
        self.nav.set_hexpand(True)
        self._root_page = Adw.NavigationPage(title=_("Preferences"), child=self.sections)
        self.nav.add(self._root_page)
        body.append(self.nav)
        self._host_prefs()

        for attr in SECTION_ATTRS:
            page = getattr(self.prefs, attr, None)
            if page is None:
                continue
            self.prefs.remove(page)
            self.sections.add_named(page, attr)
            self.sidebar.append(self._sidebar_row(attr, page))

        self.sidebar.connect("row-selected", self._on_row_selected)
        # Clicking the current section again leaves its open sub-page.
        self.sidebar.connect("row-activated", self._on_row_selected)
        first = self.sidebar.get_row_at_index(0)
        if first is not None:
            self.sidebar.select_row(first)

    # --- sidebar --------------------------------------------------------------

    @staticmethod
    def _sidebar_row(name, page):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)
        box.append(Gtk.Image.new_from_icon_name(page.get_icon_name() or "emblem-system-symbolic"))
        label = Gtk.Label(label=page.get_title() or name, xalign=0)
        label.set_hexpand(True)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        box.append(label)
        row = Gtk.ListBoxRow(child=box)
        row.set_tooltip_text(page.get_title() or name)
        row._section = name
        return row

    def _on_row_selected(self, _box, row):
        if row is None:
            return
        # A sub-page (e.g. Provider Priority) belongs to its section.
        self.nav.pop_to_page(self._root_page)
        self.sections.set_visible_child_name(row._section)
        self._root_page.set_title(self.sections.get_visible_child().get_title())

    def current_section(self):
        return self.sections.get_visible_child_name()

    def show_section(self, name):
        for i in range(len(SECTION_ATTRS)):
            row = self.sidebar.get_row_at_index(i)
            if row is None:
                break
            if row._section == name:
                if self.sidebar.get_selected_row() is row:
                    self._on_row_selected(self.sidebar, row)
                else:
                    self.sidebar.select_row(row)
                return

    # --- hosting the dialog's logic --------------------------------------------

    def _host_prefs(self):
        """Route what Preferences does as a dialog to this page."""
        prefs = self.prefs
        prefs._hosted_view = self
        prefs.push_subpage = self.nav.push
        prefs.pop_subpage = self.nav.pop
        # "Close Preferences" (e.g. before opening Plugins) leaves the page.
        prefs.close = self.leave

    def leave(self):
        main = getattr(self.win, "main_stack", None)
        if main is not None and main.get_visible_child_name() == PAGE_NAME:
            self.win._go_back()
        return True

    def finish(self):
        """The page was left: apply and disconnect, as closing the dialog did."""
        if self._closed:
            return
        self._closed = True
        try:
            self.prefs.emit("closed")
        except Exception:
            pass
