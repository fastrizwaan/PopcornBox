# plugin_page_parts.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""What the four plugin pages (Stremio Addons, Nuvio Plugins, CloudStream,
Custom) are built from, so they look and work the same.

Each page reads top to bottom: what it is and its on/off switch, one field to
add something, what is installed, then repositories, options and the security
note. A row shows a name, a plain summary and one switch; everything else is
in its menu.
"""

import zlib
from gettext import gettext as _

import gi

gi.require_version("Adw", "1")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, GLib, Gtk, Pango

TILE_COLORS = 8
DESCRIPTION_LENGTH = 110


def media_types_text(types):
    """"movie", "tv" -> "Movies · Series", each kind once."""
    names = {
        "movie": _("Movies"), "movies": _("Movies"),
        "tv": _("Series"), "series": _("Series"), "show": _("Series"), "tvseries": _("Series"),
        "anime": _("Anime"), "other": _("Other"), "others": _("Other"),
        "documentary": _("Documentary"), "subtitles": _("Subtitles"), "music": _("Music"),
        # CloudStream's own names
        "animemovie": _("Anime Movies"), "ova": "OVA", "cartoon": _("Cartoons"),
        "asiandrama": _("Asian Drama"), "live": _("Live"), "torrent": _("Torrents"), "nsfw": "18+",
    }
    out = []
    for kind in types or []:
        kind = str(kind or "").strip()
        text = names.get(kind.lower()) or kind[:1].upper() + kind[1:]
        if text and text not in out:
            out.append(text)
    return " · ".join(out)


def summary(description, *facts):
    """Row subtitle markup: the description on one line, then its facts."""
    text = " ".join(str(description or "").split())
    if len(text) > DESCRIPTION_LENGTH:
        text = text[:DESCRIPTION_LENGTH].rstrip() + "…"
    lines = [text, " · ".join(str(f) for f in facts if f)]
    return GLib.markup_escape_text("\n".join(line for line in lines if line))


def tile(name, icon_name=None, logo=None, size=40):
    """A rounded square: the logo when there is one, over a colour and the
    initial (or icon) that stay when it can't be loaded."""
    overlay = Gtk.Overlay(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, overflow=Gtk.Overflow.HIDDEN)
    overlay.set_size_request(size, size)
    overlay.add_css_class("plugin-tile")
    if icon_name:
        overlay.add_css_class("plugin-tile-icon")
        overlay.set_child(Gtk.Image(icon_name=icon_name, pixel_size=size // 2))
    else:
        name = str(name or "").strip()
        overlay.add_css_class(f"plugin-tile-{zlib.crc32(name.encode()) % TILE_COLORS}")
        overlay.set_child(Gtk.Label(label=next((c for c in name if c.isalnum()), "?").upper()))
    if logo:
        from .movie_widget import load_image_into_picture
        picture = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.COVER)
        overlay.add_overlay(picture)
        load_image_into_picture(logo, picture, width=size, height=size, crop=True)
    return overlay


class MenuButton(Gtk.MenuButton):
    """A ⋮ button. ``items()`` is asked each time it opens, for a list of
    (label, callback), (label, callback, "destructive"),
    (label, callback, True/False) for a checkbox, or None for a separator.
    Callbacks are given the clicked widget."""

    def __init__(self, items, tooltip=None):
        super().__init__(icon_name="view-more-symbolic", valign=Gtk.Align.CENTER,
                         tooltip_text=tooltip or _("More"))
        self.add_css_class("flat")
        self.add_css_class("circular")
        self._items = items
        self.set_create_popup_func(self._build)

    def _build(self, *_args):
        popover = Gtk.Popover()
        popover.add_css_class("plugin-menu")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for item in self._items():
            if item is None:
                if box.get_last_child() is not None:
                    box.append(Gtk.Separator())
                continue
            label, callback, *kind = item
            kind = kind[0] if kind else None
            if isinstance(kind, bool):
                widget = Gtk.CheckButton(label=label, active=kind)
                widget.connect("toggled", lambda w, cb=callback: (popover.popdown(), cb(w)))
            else:
                widget = Gtk.Button(child=Gtk.Label(label=label, xalign=0))
                widget.add_css_class("flat")
                if kind == "destructive":
                    widget.add_css_class("plugin-menu-destructive")
                widget.connect("clicked", lambda w, cb=callback: (popover.popdown(), cb(w)))
            box.append(widget)
        popover.set_child(box)
        self.set_popover(popover)


def row(name, subtitle, *suffixes, icon_name=None, logo=None):
    """A list row: tile, name, ``summary()`` text and its controls."""
    out = Adw.ActionRow(title=GLib.markup_escape_text(str(name or "")), subtitle=subtitle)
    out.set_title_lines(1)
    out.set_subtitle_lines(3)
    out.add_css_class("plugin-row")
    out.add_prefix(tile(name, icon_name, logo))
    for widget in suffixes:
        if widget is not None:
            out.add_suffix(widget)
    return out


def chip(text, kind=""):
    label = Gtk.Label(label=text, valign=Gtk.Align.CENTER)
    label.add_css_class("plugin-chip")
    if kind:
        label.add_css_class(f"plugin-chip-{kind}")
    return label


def icon_button(icon_name, tooltip, callback):
    button = Gtk.Button(icon_name=icon_name, tooltip_text=tooltip, valign=Gtk.Align.CENTER)
    button.add_css_class("flat")
    button.add_css_class("circular")
    button.connect("clicked", callback)
    return button


def list_box(empty_title=None, empty_text=None, icon_name="application-x-addon-symbolic"):
    """A list of rows. ``finish()`` it once filled: with nothing in it, it
    then says so and what to do."""
    box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
    box.add_css_class("boxed-list")
    box.add_css_class("plugin-list")
    box._empty = (empty_title, empty_text, icon_name)
    return box


def finish(box):
    """Show the list's empty state when no row was added."""
    empty_title, empty_text, icon_name = getattr(box, "_empty", (None, None, None))
    if not empty_title or box.get_row_at_index(0) is not None:
        return
    # A row, not a placeholder: a hidden placeholder keeps the last row's
    # separator, drawn under the list.
    page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, halign=Gtk.Align.CENTER,
                   margin_top=28, margin_bottom=28, margin_start=18, margin_end=18)
    icon = Gtk.Image(icon_name=icon_name, pixel_size=40, margin_bottom=6)
    icon.add_css_class("dim-label")
    title = Gtk.Label(label=empty_title, wrap=True, justify=Gtk.Justification.CENTER)
    title.add_css_class("title-4")
    page.append(icon)
    page.append(title)
    if empty_text:
        text = Gtk.Label(label=empty_text, wrap=True, justify=Gtk.Justification.CENTER)
        text.add_css_class("dim-label")
        page.append(text)
    row = Gtk.ListBoxRow(child=page, activatable=False, selectable=False)
    row.add_css_class("plugin-empty")
    box.append(row)


def clear(box):
    while (child := box.get_row_at_index(0)) is not None:
        box.remove(child)


class AddBar(Gtk.Box):
    """One field and its button. ``on_add(entry)`` runs on Enter or a click;
    turning the entry insensitive shows that it is working."""

    def __init__(self, placeholder, on_add, label=None):
        super().__init__(spacing=8, valign=Gtk.Align.CENTER)
        self.add_css_class("plugin-add-bar")
        self.entry = Gtk.Entry(placeholder_text=placeholder, hexpand=True,
                               primary_icon_name="list-add-symbolic", primary_icon_activatable=False)
        # Same height as the field beside it.
        self.button = Gtk.Button(child=Gtk.Stack(hhomogeneous=True), sensitive=False)
        self.button.add_css_class("suggested-action")
        stack = self.button.get_child()
        stack.add_named(Gtk.Label(label=label or _("Add")), "label")
        stack.add_named(Adw.Spinner(halign=Gtk.Align.CENTER), "busy")
        self.append(self.entry)
        self.append(self.button)

        def update(*_args):
            idle = self.entry.is_sensitive()
            stack.set_visible_child_name("label" if idle else "busy")
            self.button.set_sensitive(idle and bool(self.entry.get_text().strip()))

        self.entry.connect("changed", update)
        self.entry.connect("notify::sensitive", update)
        self.entry.connect("activate", lambda e: on_add(e))
        self.button.connect("clicked", lambda _b: on_add(self.entry))


class PluginPage(Gtk.ScrolledWindow):
    """The scaffold of one page; add to it with ``append`` and ``section``."""

    def __init__(self, icon_name, title, description, *controls):
        super().__init__(vexpand=True, hexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        self.set_child(Adw.Clamp(child=self.box, maximum_size=860, tightening_threshold=600,
                                 margin_top=18, margin_bottom=32, margin_start=16, margin_end=16))
        header = Gtk.Box(spacing=16)
        header.append(tile(title, icon_name, size=56))
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True, valign=Gtk.Align.CENTER)
        name = Gtk.Label(label=title, xalign=0, ellipsize=Pango.EllipsizeMode.END)
        name.add_css_class("title-2")
        about = Gtk.Label(label=description, xalign=0, wrap=True)
        about.add_css_class("dim-label")
        text.append(name)
        text.append(about)
        header.append(text)
        for widget in controls:
            header.append(widget)
        self.box.append(header)

    def append(self, widget):
        self.box.append(widget)

    def add_bar(self, bar, note=None):
        """The add field, with a small note under it."""
        group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        group.append(bar)
        if note:
            group.append(caption(note))
        self.box.append(group)
        return group

    def section(self, title, content, *controls):
        """A titled block; returns (block, label for a count next to the title)."""
        block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        head = Gtk.Box(spacing=8)
        label = Gtk.Label(label=title, xalign=0)
        label.add_css_class("title-4")
        head.append(label)
        count = Gtk.Label(xalign=0, hexpand=True)
        count.add_css_class("dim-label")
        count.add_css_class("numeric")
        head.append(count)
        for widget in controls:
            head.append(widget)
        block.append(head)
        block.append(content)
        self.box.append(block)
        return block, count

    def security_note(self, text):
        box = Gtk.Box(spacing=12)
        box.add_css_class("plugin-note")
        box.append(Gtk.Image(icon_name="info-outline-symbolic", valign=Gtk.Align.START))
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
        title = Gtk.Label(label=_("Security Notice"), xalign=0)
        title.add_css_class("heading")
        body.append(title)
        body.append(caption(text))
        box.append(body)
        self.box.append(box)


def caption(text):
    label = Gtk.Label(label=text, xalign=0, wrap=True)
    label.add_css_class("dim-label")
    label.add_css_class("caption")
    return label


def filter_list(listbox, filter_func, is_filtering):
    """Filter ``listbox`` with ``filter_func`` while ``is_filtering()``: the
    empty-state row hides, and "No Results Found" shows when nothing
    matches. Returns the function to call when the filter changes."""
    def wrapped(row):
        if row.has_css_class("plugin-empty"):
            return not is_filtering()
        return filter_func(row)

    no_results = Gtk.Label(label=_("No Results Found"), margin_top=24, margin_bottom=24)
    no_results.add_css_class("dim-label")
    listbox.no_results = no_results

    def refresh(*_args):
        # Only while filtering: an idle placeholder draws a stray line under
        # the list.
        listbox.set_placeholder(no_results if is_filtering() else None)
        listbox.invalidate_filter()

    listbox.set_filter_func(wrapped)
    return refresh


def search_entry(listbox, filter_func, placeholder=None):
    entry = Gtk.SearchEntry(placeholder_text=placeholder or _("Filter providers..."), width_request=220,
                            valign=Gtk.Align.CENTER)
    entry.connect("search-changed", filter_list(listbox, filter_func, lambda: bool(entry.get_text().strip())))
    return entry


def set_used(widget, used):
    """Fade a list whose page is switched off; it can still be changed."""
    (widget.remove_css_class if used else widget.add_css_class)("plugin-unused")
