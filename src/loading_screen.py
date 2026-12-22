# loading_screen.py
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

"""The player's loading screen: the title's artwork, the spinner and two lines
of text, each in a place of its own so that no change of text moves another."""

import re
import textwrap

import gi
gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, GLib, Gtk, Pango

LOGO_W, LOGO_H = 420, 130
SPINNER_SIZE = 56
# Room for a torrent's three lines above the detail line.
TEXT_H = 120
FADE_MS = 250
# The title stands in for artwork that takes longer than this to arrive.
TITLE_AFTER_MS = 700


class LoadingScreen:
    """Arranges the window's loading box (``box`` with its ``spinner`` and
    ``label``) and shows the texts in it."""

    def __init__(self, box, spinner, label):
        self.status = label
        self._title_key = None
        self._fades = {}
        for child in (spinner, label):
            if child is not None and child.get_parent() is box:
                box.remove(child)
        box.set_spacing(18)

        # The artwork stands on its slot's floor, right above the spinner.
        self._title_slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.CENTER)
        self._title_slot.set_size_request(-1, LOGO_H)
        self._title = Gtk.Label(justify=Gtk.Justification.CENTER, wrap=True, max_width_chars=30,
                                natural_wrap_mode=Gtk.NaturalWrapMode.NONE,
                                valign=Gtk.Align.END, vexpand=True)
        self._title.add_css_class("title-1")
        self._title_slot.append(self._title)
        self._logo = None
        box.append(self._title_slot)

        # The slot keeps its height while the spinner is hidden.
        spinner_slot = Gtk.Box(halign=Gtk.Align.CENTER)
        spinner_slot.set_size_request(SPINNER_SIZE, SPINNER_SIZE)
        if spinner is not None:
            spinner.set_size_request(SPINNER_SIZE, SPINNER_SIZE)
            spinner_slot.append(spinner)
        box.append(spinner_slot)

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, halign=Gtk.Align.CENTER)
        texts.set_size_request(-1, TEXT_H)
        label.set_valign(Gtk.Align.START)
        label.remove_css_class("osd")
        label.add_css_class("player-loading-status")
        texts.append(label)
        self.detail = Gtk.Label(justify=Gtk.Justification.CENTER, halign=Gtk.Align.CENTER,
                                ellipsize=Pango.EllipsizeMode.END, max_width_chars=60)
        self.detail.add_css_class("player-loading-detail")
        texts.append(self.detail)
        box.append(texts)

    def set_title(self, title, item=None):
        """Show ``item``'s title artwork, or ``title`` as text without any."""
        from . import title_logos
        key = (title, title_logos.item_key(item) if item else "")
        if key == self._title_key:
            return
        self._title_key = key
        self._title.set_text(textwrap.shorten(title or "", 75, placeholder="…"))
        self._title.set_visible(True)
        if self._logo is not None:
            self._title_slot.remove(self._logo)
            self._logo = None
        if not item:
            return
        logo = title_logos.make_logo_picture(LOGO_W, LOGO_H, halign=Gtk.Align.CENTER)
        logo.set_valign(Gtk.Align.END)
        logo.set_vexpand(True)
        # Saved artwork is there at once; the text would only flash before it.
        self._title.set_visible(False)

        def show_text():
            if logo is self._logo and not logo.get_visible() and not self._title.get_visible():
                self._title.set_visible(True)
                self._fade(self._title)
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(TITLE_AFTER_MS, show_text)

        def on_visible(picture, _pspec):
            if picture.get_visible() and picture is self._logo:
                self._title.set_visible(False)
                self._fade(picture)
        logo.connect("notify::visible", on_visible)
        self._logo = logo
        self._title_slot.append(logo)
        title_logos.load_title_logo(item, logo, LOGO_W, LOGO_H,
                                    on_missing=show_text)

    def set_texts(self, status, detail):
        self._set(self.status, status)
        self._set(self.detail, detail)

    def _set(self, label, text):
        old = label.get_text()
        if text == old:
            return
        label.set_text(text or "")
        # A counting number is the same message; another one fades in.
        if text and re.sub(r"[\d.,]+", "#", text) != re.sub(r"[\d.,]+", "#", old):
            self._fade(label)

    def _fade(self, widget):
        running = self._fades.pop(widget, None)
        if running is not None:
            running.pause()
        fade = Adw.TimedAnimation.new(widget, 0, 1, FADE_MS, Adw.PropertyAnimationTarget.new(widget, "opacity"))
        fade.connect("done", lambda *_a: self._fades.pop(widget, None))
        self._fades[widget] = fade
        fade.play()
