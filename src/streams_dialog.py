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

"""The player's Streams popover: the streams found for what is playing, listed
and filtered like the details page (All/Direct/Torrents, audio language,
resolution, provider), to switch to another."""

import gi
from gettext import gettext as _

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango

from .window_common import (
    _normalize_stream_quality,
    _stream_identity,
    _streams_match,
    is_direct_stream,
)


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
    """primary, then each stream of extra not already listed (same_stream).

    Each stream's identity is worked out once: comparing every pair of a
    400-stream list took seconds, and the open menu merges every second."""
    merged = [s for s in (primary or []) if isinstance(s, dict)]
    known = set()
    unnamed = []  # no link, hash or id: only _streams_match can tell

    def note(stream, ident):
        if ident[0] == "object":
            unnamed.append(stream)
        else:
            known.add(ident)

    for s in merged:
        note(s, _stream_identity(s))
    for s in extra or []:
        if not isinstance(s, dict):
            continue
        ident = _stream_identity(s)
        if ident[0] == "object":
            listed = any(_streams_match(s, m) for m in merged)
        else:
            listed = ident in known or any(_streams_match(s, m) for m in unnamed)
        if not listed:
            merged.append(s)
            note(s, ident)
    return merged


def quality_order():
    """Resolution buckets in Preferences > Quality Priority order, as the
    details page lists them."""
    try:
        from . import app_prefs
        return list(app_prefs.quality_order())
    except Exception:
        return ["1080p", "720p", "More", "4K"]


SOURCE_LABELS = [_("All"), _("Direct"), _("Torrents")]


def stream_providers(stream):
    names = stream.get("addon_names") or []
    if isinstance(names, str):
        names = [names]
    if not names and stream.get("addon_name"):
        names = [stream["addon_name"]]
    return [n for n in names if n]


def stream_quality(stream):
    return _normalize_stream_quality(stream) or "More"


def filter_streams(streams, source=0, quality=None, provider=None, audio=None, title_language=""):
    """Indexes into streams that pass the filters.

    source: 0 all, 1 direct links, 2 torrents. quality: a quality_order()
    bucket or None. provider: an addon name or None. audio: an audio filter
    entry (media_languages.audio_filter_options) or None."""
    from .media_languages import stream_matches_audio_filter
    keep = []
    for i, s in enumerate(streams):
        direct = is_direct_stream(s)
        if source == 1 and not direct:
            continue
        if source == 2 and direct:
            continue
        if quality and stream_quality(s) != quality:
            continue
        if provider and provider not in stream_providers(s):
            continue
        if audio and not stream_matches_audio_filter(s, audio, title_language):
            continue
        keep.append(i)
    return keep


def preferred_view(streams, title_language=""):
    """The filters a details page opens on, for streams with no page: the
    first chosen audio language they have, then the first Quality
    Priority resolution among those."""
    from .media_languages import audio_filter_options, default_audio_filter
    audio = default_audio_filter(audio_filter_options(streams, title_language))
    in_audio = [streams[i] for i in filter_streams(streams, audio=audio, title_language=title_language)]
    quality = next((q for q in quality_order() if any(stream_quality(s) == q for s in in_audio)), None)
    return {"audio": audio, "quality": quality, "title_language": title_language}


class StreamsPopover(Gtk.Popover):
    """Lists streams under filters; activating one calls on_pick(streams, index)."""

    def __init__(self, streams, current_index, on_pick, view=None):
        """``view``: the details page's filters (DetailsStreamListMixin.
        streams_menu_view) or preferred_view's; the menu opens on them."""
        super().__init__(position=Gtk.PositionType.TOP)
        self.set_name("streams-popover")
        from .media_languages import audio_filter_label
        view = dict(view or {})
        self._streams = streams
        self._current_index = current_index
        self._on_pick = on_pick
        self._title_language = view.get("title_language") or ""

        playing = streams[current_index] if 0 <= current_index < len(streams) else None
        self._audios, self._qualities, self._providers = self._filter_options(streams)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        # All / Direct / Torrents, as on the details page.
        source_box = Gtk.Box(css_classes=["linked"], homogeneous=True)
        self._source_btns = []
        for i, label in enumerate(SOURCE_LABELS):
            btn = Gtk.ToggleButton(label=label, hexpand=True)
            if self._source_btns:
                btn.set_group(self._source_btns[0])
            btn.connect("toggled", self._on_source_toggled, i)
            source_box.append(btn)
            self._source_btns.append(btn)
        box.append(source_box)

        filters = Gtk.Box(spacing=8, homogeneous=True)
        self._audio_dd = Gtk.DropDown.new_from_strings(
            [_("All Languages")] + [audio_filter_label(k, self._title_language, self._audios) for k in self._audios])
        self._audio_dd.set_tooltip_text(_("Audio language"))
        self._quality_dd = Gtk.DropDown.new_from_strings([_("All Resolutions")] + self._qualities)
        self._quality_dd.set_tooltip_text(_("Resolution"))
        self._provider_dd = Gtk.DropDown.new_from_strings([_("All Providers")] + self._providers)
        self._provider_dd.set_tooltip_text(_("Provider"))
        # The details page's filters: the menu opens where the list is.
        for dd, options, value in ((self._audio_dd, self._audios, view.get("audio")),
                                   (self._quality_dd, self._qualities, view.get("quality")),
                                   (self._provider_dd, self._providers, view.get("provider"))):
            if value in options:
                dd.set_selected(options.index(value) + 1)
            dd.set_hexpand(True)
            dd.connect("notify::selected", self._on_filter_changed)
            filters.append(dd)
        box.append(filters)

        self._list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self._list.add_css_class("streams-list")
        self._list.connect("row-activated", self._on_row_activated)
        self._empty = Gtk.Label(label=_("No streams match"), margin_top=24, margin_bottom=24)
        self._empty.add_css_class("dim-label")
        self._list.set_placeholder(self._empty)

        scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            propagate_natural_height=True,
            max_content_height=380,
            min_content_width=420,
            child=self._list,
        )
        self._scrolled = scrolled
        box.append(scrolled)
        self.set_child(box)

        source = view.get("source") if view.get("source") in (0, 1, 2) else 0
        self._source = source
        self._source_btns[source].set_active(True)
        self._rebuild()
        if playing is not None:
            GLib.idle_add(self._scroll_to_current)

    def _filter_options(self, streams):
        from .media_languages import audio_filter_options
        return (
            audio_filter_options(streams, self._title_language),
            [q for q in quality_order() if any(stream_quality(s) == q for s in streams)],
            sorted({p for s in streams for p in stream_providers(s)}, key=str.casefold),
        )

    def update_streams(self, streams, current_index):
        """List these streams instead, keeping the chosen filters and the
        scroll position. Does nothing when they are already listed."""
        if (current_index == self._current_index and len(streams) == len(self._streams)
                and all(a is b or a == b for a, b in zip(streams, self._streams))):
            return
        from .media_languages import audio_filter_label
        chosen = self._selected_filters()
        options = self._filter_options(streams)
        self._streams = streams
        self._current_index = current_index
        self._updating = True
        try:
            for dd, old, new, value, label in (
                (self._audio_dd, self._audios, options[0], chosen[0],
                 lambda k: audio_filter_label(k, self._title_language, options[0])),
                (self._quality_dd, self._qualities, options[1], chosen[1], str),
                (self._provider_dd, self._providers, options[2], chosen[2], str),
            ):
                if new != old:
                    # The first entry ("All ...") stays.
                    dd.get_model().splice(1, len(old), [label(k) for k in new])
                    dd.set_selected(new.index(value) + 1 if value in new else 0)
            self._audios, self._qualities, self._providers = options
        finally:
            self._updating = False
        adj = self._scrolled.get_vadjustment()
        position = adj.get_value()
        self._rebuild()
        GLib.idle_add(lambda: (adj.set_value(position), False)[1])

    def _selected_filters(self):
        a_idx = self._audio_dd.get_selected()
        q_idx = self._quality_dd.get_selected()
        p_idx = self._provider_dd.get_selected()
        audio = self._audios[a_idx - 1] if 0 < a_idx <= len(self._audios) else None
        quality = self._qualities[q_idx - 1] if 0 < q_idx <= len(self._qualities) else None
        provider = self._providers[p_idx - 1] if 0 < p_idx <= len(self._providers) else None
        return audio, quality, provider

    def _on_source_toggled(self, btn, index):
        if btn.get_active():
            self._source = index
            self._rebuild()

    def _on_filter_changed(self, *_args):
        if not getattr(self, "_updating", False):
            self._rebuild()

    def _rebuild(self):
        self._list.remove_all()
        audio, quality, provider = self._selected_filters()
        self._current_row = None
        for idx in filter_streams(self._streams, getattr(self, "_source", 0), quality, provider,
                                  audio, self._title_language):
            row = self._build_row(idx)
            self._list.append(row)
            if idx == self._current_index:
                self._current_row = row

    def _build_row(self, idx):
        title, subtitle = stream_row_text(self._streams[idx])
        row = Gtk.ListBoxRow(activatable=True)
        row.stream_index = idx
        row.set_tooltip_text(title)

        hbox = Gtk.Box(spacing=10, margin_top=6, margin_bottom=6, margin_start=8, margin_end=8)
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        t_lbl = Gtk.Label(label=title, xalign=0, wrap=True, lines=2,
                          ellipsize=Pango.EllipsizeMode.END, max_width_chars=48)
        t_lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        t_lbl.add_css_class("heading")
        s_lbl = Gtk.Label(label=subtitle, xalign=0, ellipsize=Pango.EllipsizeMode.END)
        s_lbl.add_css_class("caption")
        s_lbl.add_css_class("dim-label")
        vbox.append(t_lbl)
        vbox.append(s_lbl)
        hbox.append(vbox)
        if idx == self._current_index:
            icon = Gtk.Image.new_from_icon_name("object-select-symbolic")
            icon.set_tooltip_text(_("Playing"))
            icon.set_valign(Gtk.Align.CENTER)
            hbox.append(icon)
            row.add_css_class("playing")
        row.set_child(hbox)
        return row

    def _scroll_to_current(self):
        row = getattr(self, "_current_row", None)
        if row is not None:
            row.grab_focus()
        return False

    def _on_row_activated(self, _list_box, row):
        index = getattr(row, "stream_index", None)
        self.popdown()
        if index is not None and index != self._current_index:
            self._on_pick(self._streams, index)
