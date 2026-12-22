# window_header.py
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

"""Header bar setup: the app icon before window titles, section buttons, Discover filters and spinners."""

import os
from gettext import gettext as _

import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango
from .app_paths import prefix_path

class HeaderMixin:
    """Header bar setup: the app icon before window titles, section buttons, Discover filters and spinners."""

    @staticmethod
    def _app_icon_data_dirs():
        dirs = []
        data_home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        dirs.append(data_home)
        xdg_dirs = os.environ.get("XDG_DATA_DIRS", "")
        dirs.extend(d for d in xdg_dirs.split(":") if d)
        for d in (prefix_path("share"), "/usr/local/share", "/usr/share"):
            if d not in dirs:
                dirs.append(d)
        return dirs

    def _new_app_icon_image(self):
        """Build the header bar app icon: icon theme first, then a file fallback (like WineCharm)."""
        icon_name = self.APP_ICON_NAME
        display = Gdk.Display.get_default()
        icon_theme = Gtk.IconTheme.get_for_display(display) if display else None
        data_dirs = self._app_icon_data_dirs()

        if icon_theme is not None and not icon_theme.has_icon(icon_name):
            for data_dir in data_dirs:
                icons_root = os.path.join(data_dir, "icons")
                if os.path.isdir(icons_root) and icons_root not in icon_theme.get_search_path():
                    icon_theme.add_search_path(icons_root)

        if icon_theme is not None and icon_theme.has_icon(icon_name):
            image = Gtk.Image.new_from_icon_name(icon_name)
        else:
            candidates = [
                f"icons/hicolor/scalable/apps/{icon_name}.svg",
                f"icons/hicolor/128x128/apps/{icon_name}.png",
                f"icons/hicolor/64x64/apps/{icon_name}.png",
                f"icons/hicolor/48x48/apps/{icon_name}.png",
                f"icons/hicolor/32x32/apps/{icon_name}.png",
            ]
            icon_path = next(
                (os.path.join(d, rel) for d in data_dirs for rel in candidates
                 if os.path.exists(os.path.join(d, rel))),
                None,
            )
            image = Gtk.Image.new_from_file(icon_path) if icon_path else Gtk.Image()

        image.set_pixel_size(16)
        image.set_valign(Gtk.Align.CENTER)
        return image

    def _disable_section_dropdowns(self):
        """The current section's header button is a plain button, not a menu.

        It used to open a dropdown (Home: Home / Unique View; Movies/Series/
        Anime: catalogs per addon). The catalogs are in the filter toolbar's
        Catalog dropdown (Unique View has its header toggle), so clicking
        the current section now just returns to that section's main view,
        like the other section buttons. The buttons stay (their visibility
        follows the "show … button" settings); only the arrow and the popup go.
        """
        sections = (
            ("home_active_btn", "win.switch-to-home"),
            ("movies_active_btn", "win.switch-to-movies"),
            ("series_active_btn", "win.switch-to-series"),
            ("anime_active_btn", "win.switch-to-anime"),
            ("discover_active_btn", "win.switch-to-discover"),
        )
        for attr, action in sections:
            btn = getattr(self, attr, None)
            if btn is None:
                continue
            # Highlighted as the current section (style.css); Discover's is a
            # plain Button, the others MenuButtons, so tag them all.
            btn.add_css_class("section-current")
            if not isinstance(btn, Gtk.MenuButton):
                continue
            btn.set_always_show_arrow(False)
            # Claim the click before the MenuButton's own toggle sees it, so
            # the popup never opens; run the section's action instead.
            click = Gtk.GestureClick()
            click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

            def on_pressed(gesture, _n, _x, _y, action=action):
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)
                self.activate_action(action, None)

            click.connect("pressed", on_pressed)
            btn.add_controller(click)

        # The main menu starts with Home.
        model = self.primary_menu_btn.get_menu_model() if getattr(self, "primary_menu_btn", None) else None
        if isinstance(model, Gio.Menu) and not getattr(model, "_has_home_item", False):
            section = Gio.Menu()
            section.append(_("Home"), "win.switch-to-home")
            model.insert_section(0, None, section)
            model._has_home_item = True

    @staticmethod
    def _spinner_slot(gtk_spinner, parent=None, size=16):
        """An Adw.Spinner shown only while gtk_spinner spins (and is visible).

        The Gtk.Spinner keeps the state the rest of the code drives (start,
        stop, visible) but is taken out of the layout: inside the app window
        it renders nothing. The Adw.Spinner is hidden while idle, so it frees
        its space. With ``parent`` it takes the Gtk.Spinner's place in that box.
        """
        slot = Adw.Spinner(halign=gtk_spinner.get_halign(), valign=Gtk.Align.CENTER,
                           margin_top=gtk_spinner.get_margin_top(),
                           margin_bottom=gtk_spinner.get_margin_bottom())
        slot.set_size_request(size, size)
        slot.set_tooltip_text(gtk_spinner.get_tooltip_text())
        if parent is not None:
            parent.insert_child_after(slot, gtk_spinner)
            parent.remove(gtk_spinner)

        def sync(*_args):
            slot.set_visible(gtk_spinner.get_visible() and gtk_spinner.get_spinning())
        gtk_spinner.connect("notify::spinning", sync)
        gtk_spinner.connect("notify::visible", sync)
        sync()
        gtk_spinner._slot = slot
        return slot

    def _install_header_filters(self):
        """Move the Discover filter widgets into a row that sends the ones
        that do not fit the header bar into a "More Filters" menu."""
        toolbar = getattr(self, "discover_toolbar", None)
        if toolbar is None or getattr(self, "discover_filter_row", None) is not None:
            return
        from .filter_overflow import FilterOverflowBox
        row = FilterOverflowBox(spacing=6)
        row.set_hexpand(True)

        def take(name):
            widget = getattr(self, name, None)
            if widget is not None and widget.get_parent() is toolbar:
                toolbar.remove(widget)
                return widget
            return None

        reset = take("discover_reset_btn")
        spinner = take("discover_spinner")
        if spinner is not None:
            # Loading shows before Reset, never in its place: the button
            # stays usable while a search or catalog is loading.
            row.add_leading(self._spinner_slot(spinner))
        if reset is not None:
            row.add_leading(reset)
        for name in ("type_dropdown", "catalog_dropdown", "section_dropdown", "genre_dropdown",
                     "year_dropdown", "language_dropdown", "country_dropdown", "network_dropdown"):
            widget = take(name)
            if widget is not None:
                row.add_item(widget)
        for name in ("unique_check",):
            widget = take(name)
            if widget is not None:
                row.add_trailing(widget)
        toolbar.append(row)
        self.discover_filter_row = row

        # Discover gives Continue Watching / Favorites / History's room to the filters.
        stack = getattr(self, "category_btn_stack", None)
        nav = getattr(self, "header_local_nav_box", None)
        if stack is not None and nav is not None:
            def sync_nav(*_args):
                nav.set_visible(stack.get_visible_child_name() != "discover")
            stack.connect("notify::visible-child-name", sync_nav)
            sync_nav()

    def _add_headerbar_app_icons(self):
        """Prefix every "PopcornBox" header bar title with the app icon."""
        app_title = _("PopcornBox")
        player_title = getattr(self, "title_widget", None)

        def walk(widget):
            child = widget.get_first_child()
            while child is not None:
                yield child
                yield from walk(child)
                child = child.get_next_sibling()

        titles = [
            w for w in walk(self)
            if isinstance(w, Adw.WindowTitle)
            and w is not player_title
            and w.get_title() == app_title
        ]
        for title in titles:
            # Use a plain bold label (like WineCharm): AdwWindowTitle carries its own
            # side margins, which leaves a wide gap after the icon.
            label = Gtk.Label()
            label.set_markup(f"<b>{GLib.markup_escape_text(app_title)}</b>")
            label.set_ellipsize(Pango.EllipsizeMode.END)

            parent = title.get_parent()
            header = title.get_ancestor(Adw.HeaderBar)
            if header is None:
                continue
            if isinstance(parent, Gtk.Box) and header.get_title_widget() is parent:
                # Title already sits in a custom box (library header): put icon + label first.
                title.set_visible(False)
                icon = self._new_app_icon_image()
                if title is getattr(self, "library_window_title", None):
                    # On Home the name is a menu of what Home is filled
                    # from (home_source.py). Swapped for the Discover
                    # filters while they show.
                    app_title_widget = self._build_library_app_title(icon, label)
                    parent.insert_child_after(app_title_widget, None)
                    self._library_app_title = (app_title_widget,)
                    sync = getattr(self, "_sync_header_filters", None)
                    if callable(sync):
                        sync()
                else:
                    parent.insert_child_after(icon, None)
                    parent.insert_child_after(label, icon)
                continue
            if header.get_title_widget() is not title:
                continue
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            box.set_halign(Gtk.Align.CENTER)
            box.append(self._new_app_icon_image())
            box.append(label)
            header.set_title_widget(box)
