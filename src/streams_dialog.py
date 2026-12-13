# streams_dialog.py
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

"""The player's Streams sheet: the streams found for what is playing, to switch to another."""

import gi
from gettext import gettext as _

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gtk

from .window_common import _stream_identity, _streams_match, is_direct_stream


def stream_row_text(stream):
    """(title, subtitle) a stream is listed under."""
    raw = (stream.get("stream_title") or "").strip() or stream.get("filename") or stream.get("title") or stream.get("name") or ""
    title = raw.splitlines()[0].strip() if raw else _("Stream")

    parts = []
    addons = stream.get("addon_names") or ([stream["addon_name"]] if stream.get("addon_name") else [])
    if addons:
        parts.append(addons[0])
    if stream.get("quality"):
        parts.append(str(stream["quality"]))
    if stream.get("size"):
        parts.append(str(stream["size"]))
    if stream.get("is_external"):
        parts.append(_("Web Stream"))
    elif is_direct_stream(stream):
        parts.append(_("Direct"))
    else:
        parts.append(_("Torrent"))
        if stream.get("seeders"):
            parts.append(_("{} seeders").format(stream["seeders"]))
    return title, " • ".join(parts)


def same_stream(a, b):
    ident_a, ident_b = _stream_identity(a), _stream_identity(b)
    if ident_a and ident_b and ident_a[0] != "object":
        return ident_a == ident_b
    return _streams_match(a, b)


def merge_streams(primary, extra):
    """primary, then each stream of extra not already listed."""
    merged = [s for s in (primary or []) if isinstance(s, dict)]
    for s in extra or []:
        if isinstance(s, dict) and not any(same_stream(s, m) for m in merged):
            merged.append(s)
    return merged


class StreamsDialog(Adw.Dialog):
    """Lists streams; activating one calls on_pick(index)."""

    def __init__(self, streams, current_index, on_pick):
        super().__init__(
            title=_("Streams"),
            content_width=610,
            content_height=520,
            presentation_mode=Adw.DialogPresentationMode.BOTTOM_SHEET,
        )
        self._on_pick = on_pick

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())

        list_box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        list_box.add_css_class("boxed-list")
        list_box.set_margin_top(6)
        list_box.set_margin_bottom(18)
        list_box.set_margin_start(12)
        list_box.set_margin_end(12)
        list_box.connect("row-activated", self._on_row_activated)

        current_row = None
        for idx, stream in enumerate(streams):
            title, subtitle = stream_row_text(stream)
            row = Adw.ActionRow(title=title, subtitle=subtitle, activatable=True)
            row.set_title_lines(2)
            row.set_subtitle_lines(1)
            row.set_use_markup(False)
            row.set_tooltip_text(title)
            row.stream_index = idx
            if idx == current_index:
                icon = Gtk.Image.new_from_icon_name("object-select-symbolic")
                icon.set_tooltip_text(_("Playing"))
                row.add_suffix(icon)
                current_row = row
            list_box.append(row)

        clamp = Adw.Clamp(maximum_size=650, child=list_box)
        scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            propagate_natural_height=True,
            child=clamp,
            vexpand=True,
        )
        toolbar.set_content(scrolled)
        self.set_child(toolbar)

        if current_row is not None:
            self.set_focus(current_row)

    def _on_row_activated(self, _list_box, row):
        index = getattr(row, "stream_index", None)
        self.close()
        if index is not None:
            self._on_pick(index)
