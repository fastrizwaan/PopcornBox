# backdrop_dialog.py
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


"""A dialog with a list of titles over the details page's backdrop."""

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GObject, Gtk


class BackdropDialog(Adw.Dialog):
    """``backdrop`` is the page's Gtk.Picture; the dialog shows it too, also
    when it arrives later. Without a picture it is plain frosted glass, like
    the other dialogs. Children go into ``self.box``."""

    def __init__(self, title, width, height, backdrop=None):
        super().__init__(title=title, content_width=width, content_height=height)
        self.add_css_class("backdrop-dialog")
        self.artwork = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True, can_target=False,
                                   hexpand=True, vexpand=True)
        self.artwork.add_css_class("backdrop-dialog-artwork")
        if backdrop is not None:
            backdrop.bind_property("paintable", self.artwork, "paintable", GObject.BindingFlags.SYNC_CREATE)
        scrim = Gtk.Box(can_target=False)
        scrim.add_css_class("backdrop-dialog-scrim")
        self.artwork.bind_property("paintable", scrim, "visible", GObject.BindingFlags.SYNC_CREATE,
                                   lambda _b, picture: picture is not None)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        overlay = Gtk.Overlay(child=self.artwork, overflow=Gtk.Overflow.HIDDEN)
        overlay.add_overlay(scrim)
        overlay.add_overlay(view)
        self.set_child(overlay)
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for side in ("start", "end", "top", "bottom"):
            getattr(self.box, f"set_margin_{side}")(16)
        view.set_content(self.box)

    def add_list(self):
        """The list of titles, hidden until it has some."""
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, valign=Gtk.Align.START, visible=False)
        rows.add_css_class("backdrop-dialog-list")
        self.box.append(Gtk.ScrolledWindow(child=rows, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        return rows


def row_poster(url):
    """A row's small poster."""
    from .movie_widget import load_image_into_picture
    poster = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, width_request=46, height_request=69,
                         margin_top=6, margin_bottom=6, overflow=Gtk.Overflow.HIDDEN)
    poster.add_css_class("backdrop-dialog-poster")
    if url:
        load_image_into_picture(url, poster, width=92, height=138)
    return poster
