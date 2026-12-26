# details_streams_panel.py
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

"""The details page's streams panel: showing and hiding it, its audio and quality filters, and the gate that holds the first stream search back until the page has settled."""

from gettext import gettext as _
import time
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk
from . import i18n
from .details_stream_list import DetailsStreamListMixin


# Longest the first stream search waits for the page's details, artwork and
# cast, on top of the delay it then lets the finished page settle for
# (Preferences → Streams → Stream Search Delay). It was 8 s when a search
# asked every provider at once; a tiered search (stream_tiers) starts with a
# few, and on a profile with nothing cached the artwork alone held the
# search back the whole 9 s.
STREAM_GATE_TIMEOUT_MS = 2000
# A CloudStream card's type is the site list's guess: searched as a film, a
# series finds nothing and shows "No Streams". Until its page is read (its own
# plugin has no links before that either) the search waits up to this long.
PAGE_KIND_TIMEOUT_SECONDS = 15.0
PAGE_KIND_POLL_MS = 200


def _stream_gate_settle_ms():
    from . import app_prefs
    try:
        return max(0, int(app_prefs.get("stream_search_delay_seconds"))) * 1000
    except Exception:
        return 0


class DetailsStreamsPanelMixin:
    """The details page's streams panel: showing and hiding it, its audio and quality filters, and the gate that holds the first stream search back until the page has settled."""

    def update_sidebar_visibility(self):
        """Update visibility of the right sidebar / stream providers widget.

        When no stream addon or plugin is installed or switched on (and the item
        is not playable by itself), do not show the stream providers widget on
        the right of movie details. See _can_play_streams.
        """
        if not hasattr(self, "sidebar_box"):
            return

        # Multi-item content (series, anime, channel, collections) lists its
        # episodes/videos in the panel, so it is always shown for them.
        is_multi_item = (
            self.media_type in ["series", "anime", "channel"]
            or self.is_channel
            or self.is_collection
            or str(self.movie_stub.get("id", "")).startswith("ctmdb.")
            or self.movie_stub.get("type") == "collections"
            or (getattr(self, "videos", None) and len(self.videos) > 1)
        )
        if is_multi_item:
            self.sidebar_box.set_visible(True)
            return

        from . import api, database
        lookup_ids = []
        for k in ("id", "imdb_id"):
            v = self.movie_stub.get(k)
            if v and str(v) not in lookup_ids:
                lookup_ids.append(str(v))
        for a in self.movie_stub.get("alias_ids") or []:
            if a and str(a) not in lookup_ids:
                lookup_ids.append(str(a))
        primary_id = lookup_ids[0] if lookup_ids else None

        working_stream = database.get_working_stream(lookup_ids, self.selected_season, self.selected_episode) if lookup_ids else None
        cw_item = database.get_continue_watching_item(lookup_ids) if lookup_ids else None
        details = getattr(self, "movie_details", None) or {}
        should_show = self._can_play_streams(primary_id, details, working_stream, cw_item)
        self.sidebar_box.set_visible(should_show)

    @staticmethod
    def _is_local_media(value):
        """A downloaded file on this computer (plays without any stream source)."""
        if isinstance(value, dict):
            value = value.get("url") or value.get("stream_url") or value.get("file_path")
        text = str(value or "")
        return text.startswith(("/", "file://")) and not text.startswith("//")

    def _can_play_streams(self, primary_id, details=None, working_stream=None, cw_item=None):
        """Whether the stream panel and the Play button have anything to offer.

        An enabled stream source (Stremio addon with streams on, Nuvio scraper,
        custom plugin with its stream role on) is needed: with every source
        switched off the page looks as it does with none installed. Cached
        streams, a remembered working stream or a Continue Watching queue from
        those sources do not count. The exceptions play without a source: the
        item's own stream (a channel, a direct link) and a downloaded file.
        """
        from . import api
        details = details or {}
        if (self.movie_stub.get("stream_url") or self.movie_stub.get("magnet")
                or details.get("stream_url") or details.get("magnet")):
            return True
        if self._is_local_media(working_stream) or self._is_local_media((cw_item or {}).get("stream_url")):
            return True
        return bool(api.has_stream_addons(self.media_type, primary_id, only_working=False)
                    or api.has_stream_addons(self.media_type, None, only_working=False))

    def _open_streams_panel(self):
        """Switch the panel from the episode list to the picked episode's streams."""
        self._user_navigated_to_streams = True
        self.sidebar_stack.set_visible_child_name("streams")
        self.update_sidebar_visibility()

    def _on_stream_expand_toggled(self, btn):
        from . import database
        database.set_setting("streams_panel_expanded", bool(btn.get_active()))
        self._apply_streams_expanded()

    def _on_stream_chip_clicked(self, source_idx):
        """All / Direct / Torrents chip: pick that stream type (the same as
        the type dropdown) and show the full list."""
        btn = (self.source_all_btn, self.source_direct_btn, self.source_torrent_btn)[source_idx]
        btn.set_active(True)
        if not self.stream_expand_btn.get_active():
            self.stream_expand_btn.set_active(True)

    def _apply_streams_expanded(self):
        """Show or hide the full stream view. Collapsed on the streams page,
        the panel shrinks to the compact card instead of a tall empty pane."""
        if not hasattr(self, "stream_expand_btn"):
            return
        expanded = self.stream_expand_btn.get_active()
        if expanded:
            self.stream_full_revealer.set_visible(True)
        self.stream_full_revealer.set_reveal_child(expanded)
        if not expanded and not self.stream_full_revealer.get_child_revealed():
            # Already collapsed (first load): no transition will end to hide it.
            self.stream_full_revealer.set_visible(False)
        self.stream_full_revealer.set_vexpand(expanded)
        self.stream_expand_btn.set_tooltip_text(
            _("Hide stream list") if expanded else _("Show all streams and filters")
        )
        self.stream_expand_btn.set_icon_name("pan-up-symbolic" if expanded else "pan-down-symbolic")
        on_streams = self.sidebar_stack.get_visible_child_name() == "streams"
        self.sidebar_box.set_valign(Gtk.Align.START if (on_streams and not expanded) else Gtk.Align.FILL)

    def close_streams_panel_if_open(self):
        """Back from an episode's / collection item's streams to the list.

        Returns True when the streams panel of a multi-item title was open
        and has been closed, so a Back press goes no further.
        """
        if getattr(self, "_destroyed", False) or not hasattr(self, "sidebar_stack"):
            return False
        if self.sidebar_stack.get_visible_child_name() != "streams":
            return False
        if not self.stream_back_btn.get_visible():
            return False
        self._close_streams_panel()
        return True

    def _close_streams_panel(self):
        """Back to the episode list; the hero shows the series again."""
        self._user_navigated_to_streams = False
        if hasattr(self, 'stream_ep_title_label'):
            self.stream_ep_title_label.set_visible(False)
        self.sidebar_stack.set_visible_child_name("episodes")
        self._show_series_details()
        self.update_sidebar_visibility()

    def _on_audio_dropdown_changed(self, dropdown, _pspec):
        if getattr(self, "_syncing_filter_dropdowns", False):
            return
        idx = dropdown.get_selected()
        keys = getattr(self, "_audio_filter_keys", [None])
        key = keys[idx] if 0 <= idx < len(keys) else None
        if key == getattr(self, "selected_audio_filter", None):
            return
        # Only this page: not saved. Until the user picks one, the page
        # shows the first of Preferences > Audio Languages streams have.
        self.selected_audio_filter = key
        self._audio_filter_user_set = True
        self.update_quality_dropdown()

    def set_audio_filter_options(self, keys, labels):
        """Show these audio entries (after All Languages) in the dropdown."""
        if not hasattr(self, "audio_dropdown"):
            return
        keys = [None] + list(keys)
        labels = [_("All Languages")] + list(labels)
        self._syncing_filter_dropdowns = True
        try:
            model = self.audio_dropdown.get_model()
            current = [model.get_string(i) for i in range(model.get_n_items())] if model else []
            if current != labels:
                self.audio_dropdown.set_model(Gtk.StringList.new(labels))
            self._audio_filter_keys = keys
            sel = getattr(self, "selected_audio_filter", None)
            idx = keys.index(sel) if sel in keys else 0
            if self.audio_dropdown.get_selected() != idx:
                self.audio_dropdown.set_selected(idx)
            self.audio_dropdown.set_sensitive(len(keys) > 1)
        finally:
            self._syncing_filter_dropdowns = False

    def _on_quality_dropdown_changed(self, dropdown, _pspec):
        if getattr(self, "_syncing_filter_dropdowns", False):
            return
        idx = dropdown.get_selected()
        buttons = list(getattr(self, "quality_buttons", []) or [])
        if 0 <= idx < len(buttons) and not buttons[idx].get_active():
            buttons[idx].set_active(True)

    def _sync_filter_dropdowns(self):
        """Mirror the backing quality toggles into the Resolution dropdown."""
        if not hasattr(self, "quality_dropdown"):
            return
        self._syncing_filter_dropdowns = True
        try:
            buttons = list(getattr(self, "quality_buttons", []) or [])
            labels = [(_("All Resolutions") if b.get_label() == "All" else i18n.display(b.get_label())) for b in buttons]
            model = self.quality_dropdown.get_model()
            current = [model.get_string(i) for i in range(model.get_n_items())] if model else []
            if labels and current != labels:
                self.quality_dropdown.set_model(Gtk.StringList.new(labels))
            active = next((i for i, b in enumerate(buttons) if b.get_active()), 0)
            if labels and self.quality_dropdown.get_selected() != active:
                self.quality_dropdown.set_selected(active)
            self.quality_dropdown.set_sensitive(bool(labels) and self.quality_button_box.get_visible())
        finally:
            self._syncing_filter_dropdowns = False

    def update_quality_dropdown(self):
        DetailsStreamListMixin.update_quality_dropdown(self)
        self._sync_filter_dropdowns()

    def _on_stream_gate_credits_done(self, fetch_id):
        if fetch_id == getattr(self, "_details_fetch_id", fetch_id):
            self._stream_gate_credits_ready = True
            self._maybe_open_stream_gate()
        return False

    def _maybe_open_stream_gate(self):
        """Open the Stream Search Delay after the full details are applied, the
        backdrop they asked for is showing and the cast is in."""
        if getattr(self, "_stream_gate_open", True) or not self._stream_gate_details_ready:
            return
        if not getattr(self, "_stream_gate_credits_ready", True):
            return
        if getattr(self, "_wanted_backdrop_url", None) and self.backdrop_pic.get_paintable() is None:
            return
        if getattr(self, "_stream_gate_settle_timer", 0):
            return
        delay = _stream_gate_settle_ms()
        if delay <= 0:
            self._open_stream_gate("page loaded")
            return
        self._stream_gate_settle_timer = GLib.timeout_add(delay, self._on_stream_gate_settled)

    def _on_stream_gate_settled(self):
        self._stream_gate_settle_timer = 0
        self._open_stream_gate("page loaded")
        return False

    def _cancel_stream_gate_timers(self):
        for name in ("_stream_gate_timer", "_stream_gate_settle_timer"):
            if getattr(self, name, 0):
                GLib.source_remove(getattr(self, name))
                setattr(self, name, 0)

    def _on_stream_gate_timeout(self):
        self._stream_gate_timer = 0
        if self._page_kind_unsure():
            self._stream_gate_timer = GLib.timeout_add(PAGE_KIND_POLL_MS, self._on_stream_gate_timeout)
            return False
        waiting = [name for name, pending in (
            ("details", not getattr(self, "_stream_gate_details_ready", True)),
            ("cast", not getattr(self, "_stream_gate_credits_ready", True)),
            ("backdrop", bool(getattr(self, "_wanted_backdrop_url", None))
             and self.backdrop_pic.get_paintable() is None),
        ) if pending]
        self._open_stream_gate("timeout, still loading: " + (", ".join(waiting) or "nothing"))
        return False

    def _page_kind_unsure(self):
        """Whether this film card may still turn out to be a series."""
        if self.media_type != "movie" or getattr(self, "_stream_gate_details_ready", True):
            return False
        started = getattr(self, "_stream_gate_opened_wait_started", None)
        if started is None or time.monotonic() - started > PAGE_KIND_TIMEOUT_SECONDS:
            return False
        from . import cloudstream
        return cloudstream.page_kind((self.movie_stub or {}).get("id")) in (None, "series")

    def _open_stream_gate(self, reason=""):
        """Let stream searches run, and start the one that waited."""
        if getattr(self, "_stream_gate_open", True):
            return
        self._stream_gate_open = True
        self._cancel_stream_gate_timers()
        print(f"[STREAM DEBUG] stream search released ({reason})")
        started = getattr(self, "_stream_gate_opened_wait_started", None)
        if started is not None:
            from .utils import stream_search_log
            title = (self.movie_stub or {}).get("title") or (self.movie_stub or {}).get("name") or ""
            stream_search_log(f"page {title!r}: search started {time.monotonic() - started:.1f}s after "
                              f"the page opened ({reason})")
        if self._stream_gate_pending and not self._destroyed and self._is_current_details_page():
            self._stream_gate_pending = False
            self.fetch_torrents_async(force=False)
