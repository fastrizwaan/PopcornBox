# details_streams.py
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

"""Stream list of a details page: provider dropdown, fetching and ranking streams, quality filter, Watch/Download and starting playback."""

import gi
from gettext import gettext as _, ngettext
import time
from .utils import (
    debug_log,
    playback_trace,
    playback_trace_step,
    open_uri,
)
import threading
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango
from .stream_types import is_youtube_full_video
from .window_common import (
    _streams_match,
    _stream_identity,
    _is_event_set,
    _find_stream_index_exact,
    _stream_matches_provider,
    _merge_stream_lists,
    is_torrent_stream,
    is_direct_stream,
    is_youtube_stream,
    _normalize_stream_quality,
    stream_sort_key_all,
    is_first_choice_quality,
    is_user_picked_stream,
    play_rank_allows,
    play_rank_key,
    play_should_wait_for_type,
    play_should_wait_for_id_stream,
    ID_STREAM_GRACE_SECONDS,
)


class DetailsStreamsMixin:
    """Stream list of a details page: provider dropdown, fetching and ranking streams, quality filter, Watch/Download and starting playback."""

    def _title_audio_language(self):
        """The title's original language code ("en"), or "" when unknown: a
        stream that names no language is ranked as carrying that audio."""
        from . import database
        for src in (getattr(self, "movie_details", None), getattr(self, "movie_stub", None)):
            if not isinstance(src, dict):
                continue
            for key in ("original_language", "language"):
                value = src.get(key)
                if isinstance(value, (list, tuple)):
                    value = value[0] if value else ""
                code = database.get_language_code(value) if isinstance(value, str) else None
                if code:
                    return code
        return ""

    def _title_language_for_search(self):
        """The title's original language for deciding a stream with no
        audio label is in a preferred language, which ends the search
        (stream_tiers.is_satisfying). Only for an IMDb/TMDB title: a catalog
        entry's ("cnc:...") language is a guess (a title-only TMDB match, a
        catalog tag), and a Tamil film taken for English stopped the search
        at its "Original Audio" 1080p, with no English or Hindi stream."""
        ids = [str(src.get(k) or "") for src in (getattr(self, "movie_details", None) or {}, self.movie_stub or {})
               if isinstance(src, dict) for k in ("imdb_id", "id")]
        if not any(i.startswith(("tt", "tmdb:")) for i in ids):
            return ""
        return self._title_audio_language()

    def _movie_verdict(self, stream, m_title):
        """Whether ``stream`` is this movie: the one shared verdict
        (stream_matching.movie_stream_verdict, cached on the stream), judged
        with the movie's year like the stream search did."""
        from . import api
        details = getattr(self, "movie_details", {}) or {}
        stub = getattr(self, "movie_stub", {}) or {}
        year = str(details.get("year") or stub.get("year") or "")[:4] or None
        return api.movie_stream_verdict(stream, m_title, year)

    def _update_asking_label(self):
        """Show which providers the running search is waiting for."""
        label = getattr(self, "stream_asking_label", None)
        tiering = getattr(self, "_asking_tiering", None) or {}
        gate = tiering.get("gate")
        running = (not getattr(self, "_destroyed", False)
                   and getattr(self, "_fetching_streams", False) and label is not None)
        names = gate.asking() if (running and gate is not None) else []
        if label is not None:
            if names:
                shown = ", ".join(names[:8])
                if len(names) > 8:
                    shown += " " + _("+%d more") % (len(names) - 8)
                label.set_text(_("Asking %s…") % shown)
                label.set_tooltip_text("\n".join(names))
            label.set_visible(bool(names))
        if running:
            return True
        self._asking_timer = 0
        self._asking_tiering = None
        return False

    def _set_provider_spinner_active(self, active: bool):
        def _apply():
            spinner = getattr(self, "provider_spinner", None)
            if spinner is not None and hasattr(spinner, "set_visible"):
                is_act = bool(active)
                spinner.set_visible(is_act)
                if is_act:
                    spinner.start()
                else:
                    spinner.stop()
            # Every list render and fetch start/stop passes through here.
            self._update_stream_summary()
            return False
        if threading.current_thread() is threading.main_thread():
            _apply()
        else:
            GLib.idle_add(_apply)

    def _streams_for_current_item(self, streams):
        """``streams`` that may belong to the shown movie / picked episode
        (the same match update_quality_dropdown applies)."""
        from . import api
        is_series = self.media_type in ["series", "anime", "tv"] and not getattr(self, "is_channel", False)
        sel_s = getattr(self, "selected_season", None) if is_series else None
        sel_e = getattr(self, "selected_episode", None) if is_series else None
        if sel_s is not None and sel_e is not None:
            sel_v = getattr(self, "selected_video", None)
            ep_t = (sel_v.get("title") or sel_v.get("name")) if isinstance(sel_v, dict) else None
            return [t for t in streams if api.match_stream_to_episode(t, sel_s, sel_e, ep_t) != api.MATCH_MISMATCH]
        m_title = (
            (getattr(self, "movie_details", {}) or {}).get("title")
            or self.movie_stub.get("title")
            or self.movie_stub.get("name")
        )
        if not m_title:
            return list(streams)
        return [t for t in streams if self._movie_verdict(t, m_title) != api.MATCH_MISMATCH]

    def _update_stream_summary(self):
        """Refresh the compact card: Direct/Torrents counts (independent of
        the hidden filters) and their blocked state. Continue/Play is kept up
        to date by update_continue_btn."""
        if not hasattr(self, "stream_direct_chip") or getattr(self, "_destroyed", False):
            return
        from . import database, api
        blocked = getattr(self, "_is_content_filtered", False) or (
            database.is_adult_content_hidden() and (
                api.is_adult_item(self.movie_stub)
                or api.is_adult_item(getattr(self, "movie_details", {}))
                or api.is_content_filtered(self.movie_stub)
                or api.is_content_filtered(getattr(self, "movie_details", {}))
            )
        )
        matched = [] if blocked else self._streams_for_current_item(getattr(self, "torrents", []) or [])
        fetching = bool(getattr(self, "_fetching_streams", False))
        counts = {
            1: sum(1 for t in matched if is_direct_stream(t)),
            2: sum(1 for t in matched if is_torrent_stream(t)),
        }
        counts[0] = counts[1] + counts[2]
        source_idx = getattr(self, "source_idx", 0)
        tips = {0: _("Show all stream types"), 1: _("Show direct streams"), 2: _("Show torrent streams")}
        # Search finished with nothing: one "No Streams" pill instead of
        # three empty chips.
        none_found = not blocked and not fetching and counts[0] == 0
        pill = getattr(self, "stream_none_pill", None)
        if pill is not None:
            pill.set_visible(none_found)
        from . import api as _api
        torrents_off = _api.torrents_disabled()
        for idx, chip in ((0, self.stream_all_chip), (1, self.stream_direct_chip), (2, self.stream_torrent_chip)):
            # No Torrents chip while Preferences > Disable Torrents is on.
            chip.set_visible(not none_found and not (idx == 2 and torrents_off))
            n = counts[idx]
            chip._count_label.set_text("…" if (fetching and not n) else str(n))
            chip.set_sensitive(not blocked and (n > 0 or source_idx == idx))
            chip.set_tooltip_text(tips[idx])
            if source_idx == idx:
                chip.add_css_class("active")
            else:
                chip.remove_css_class("active")

    def update_provider_dropdown_model(self):
        if not hasattr(self, 'provider_dropdown'): return
        from . import api
        result_providers = set()

        # Offer only providers that returned a stream for this item. Installed
        # addons and enabled plugin scrapers are not necessarily available for
        # every title, and listing them here leads to empty provider filters.
        streams = getattr(self, 'torrents', []) or []
        season = getattr(self, 'selected_season', None)
        episode = getattr(self, 'selected_episode', None)
        if season is not None and episode is not None and not getattr(self, 'is_channel', False):
            try:
                streams = [
                    stream for stream in streams
                    if api.match_stream_to_episode(stream, season, episode)
                    != api.MATCH_MISMATCH
                ]
            except Exception:
                pass
        else:
            m_title = getattr(self, "movie_details", {}).get("title") or getattr(self, "movie_stub", {}).get("title") or getattr(self, "movie_stub", {}).get("name")
            if m_title:
                try:
                    streams = [
                        stream for stream in streams
                        if self._movie_verdict(stream, m_title)
                        != api.MATCH_MISMATCH
                    ]
                except Exception:
                    pass

        for stream in streams:
            names = stream.get("addon_names") or []
            if isinstance(names, str):
                names = [names]
            if not names and stream.get("addon_name"):
                names = [stream["addon_name"]]
            result_providers.update(name for name in names if name)

        provider_strings = ["All Providers"] + sorted(result_providers)
        
        curr_model = self.provider_dropdown.get_model()
        curr_strings = []
        if curr_model:
            for i in range(curr_model.get_n_items()):
                curr_strings.append(curr_model.get_string(i))
                
        if curr_strings != provider_strings:
            curr_sel = self.provider_dropdown.get_selected()
            curr_name = curr_strings[curr_sel] if (curr_strings and curr_sel != Gtk.INVALID_LIST_POSITION and 0 <= curr_sel < len(curr_strings)) else "All Providers"
            
            self._ignore_provider_signals = True
            try:
                self.provider_dropdown.set_model(Gtk.StringList.new(provider_strings))
                if curr_name in provider_strings:
                    self.provider_dropdown.set_selected(provider_strings.index(curr_name))
                else:
                    self.provider_dropdown.set_selected(0)
            finally:
                self._ignore_provider_signals = False

    def render_streams_list(self):
        from . import database, api
        if getattr(self, "_is_content_filtered", False) or (database.is_adult_content_hidden() and (api.is_adult_item(self.movie_stub) or api.is_adult_item(getattr(self, "movie_details", {})) or api.is_content_filtered(self.movie_stub) or api.is_content_filtered(getattr(self, "movie_details", {})))):
            self._set_provider_spinner_active(False)
            while child := self.streams_list_box.get_first_child():
                self.streams_list_box.remove(child)
            blocked_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            blocked_box.set_margin_top(48)
            blocked_box.set_margin_bottom(48)
            blocked_box.set_margin_start(24)
            blocked_box.set_margin_end(24)
            blocked_box.set_halign(Gtk.Align.CENTER)
            blocked_box.set_valign(Gtk.Align.CENTER)

            icon = Gtk.Image.new_from_icon_name("system-lock-screen-symbolic")
            icon.set_pixel_size(48)
            icon.add_css_class("dim-label")
            blocked_box.append(icon)

            b_title = Gtk.Label(label=_("Streams Blocked"))
            b_title.add_css_class("title-3")
            blocked_box.append(b_title)

            b_desc = Gtk.Label(label=_("Playback and streams are unavailable because this title is filtered by your content preferences."))
            b_desc.set_wrap(True)
            b_desc.set_justify(Gtk.Justification.CENTER)
            b_desc.add_css_class("dim-label")
            blocked_box.append(b_desc)

            self.streams_list_box.append(blocked_box)
            return

        self._streams_render_gen = getattr(self, "_streams_render_gen", 0) + 1
        render_gen = self._streams_render_gen
        self._set_provider_spinner_active(
            getattr(self, '_fetching_streams', False)
            and not getattr(self, '_background_fetch', False)
        )
        while child := self.streams_list_box.get_first_child():
            self.streams_list_box.remove(child)

        t_list = getattr(self, 'current_t_list', []) or []

        sel_prov_name = "All Providers"
        if hasattr(self, 'provider_dropdown'):
            model = self.provider_dropdown.get_model()
            sel_idx = self.provider_dropdown.get_selected()
            if model and sel_idx != Gtk.INVALID_LIST_POSITION and sel_idx < model.get_n_items():
                sel_prov_name = model.get_string(sel_idx)

        filtered_streams = t_list
        source_idx = getattr(self, 'source_idx', 0)
        if source_idx == 1:
            filtered_streams = [t for t in filtered_streams if is_direct_stream(t)]
        elif source_idx == 2:
            filtered_streams = [t for t in filtered_streams if is_torrent_stream(t)]

        if sel_prov_name != "All Providers":
            filtered_streams = [
                t for t in filtered_streams
                if _stream_matches_provider(t, sel_prov_name)
            ]

        print(
            f"[STREAM DEBUG] render page_id={id(self)} source_filter={source_idx} "
            f"provider_filter={sel_prov_name!r} input_cards={len(t_list)} visible_cards={len(filtered_streams)} "
            f"fetching={getattr(self, '_fetching_streams', False)}"
        )

        if not t_list:
            if getattr(self, '_fetching_streams', False):
                # The panel's loading line shows the search; no text.
                return
            if sel_prov_name == "All Providers":
                # The "No Streams" pill in the chip row says it.
                return
            empty_message = f"No streams from {sel_prov_name}"
            no_s_lbl = Gtk.Label(label=empty_message)
            no_s_lbl.add_css_class("dim-label")
            no_s_lbl.set_margin_top(16)
            self.streams_list_box.append(no_s_lbl)
            return

        catalog_only = self._showing_catalog_only_streams() and not getattr(self, "_fetching_streams", False)
        if not filtered_streams:
            no_s_lbl = Gtk.Label(label="No streams match active provider/source filters")
            no_s_lbl.add_css_class("dim-label")
            no_s_lbl.set_margin_top(16)
            self.streams_list_box.append(no_s_lbl)
            if catalog_only:
                self.streams_list_box.append(self._more_streams_button())
            elif (tier_box := self._more_tiers_buttons()) is not None:
                self.streams_list_box.append(tier_box)
            return

        def _build_stream_row(idx, t):
            row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row_box.add_css_class("stream-card-row")

            # Only a stream the user picked is highlighted. Without a pick,
            # Play uses the best-ranked stream (direct over torrent, preferred
            # quality, size limit: stream_sort_key_all), never simply the row
            # that happened to arrive first.
            is_selected = False
            if getattr(self, 'selected_torrent', None) and getattr(self, '_user_explicitly_selected_stream', False):
                target_ident = _stream_identity(self.selected_torrent)
                t_ident = _stream_identity(t)
                if target_ident and t_ident and target_ident[0] != "object":
                    is_selected = (t_ident == target_ident)
                else:
                    is_selected = _streams_match(t, self.selected_torrent)

            if is_selected:
                row_box.add_css_class("selected")

            badge_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            badge_vbox.set_valign(Gtk.Align.CENTER)
            # Fixed width keeps the stream titles in one column.
            badge_vbox.set_size_request(88, -1)

            if t.get("size"):
                sz_lbl = Gtk.Label(label=t.get("size"))
                sz_lbl.add_css_class("size-badge")
                badge_vbox.append(sz_lbl)
            elif t.get("bitrate"):
                br_lbl = Gtk.Label(label=t.get("bitrate"))
                br_lbl.add_css_class("size-badge")
                badge_vbox.append(br_lbl)

            q_str = t.get("quality", "1080p")
            q_lbl = Gtk.Label(label=q_str)
            q_lbl.add_css_class("quality-pill")
            if "4K" in q_str or "2160" in q_str: q_lbl.add_css_class("q-4k")
            elif "1080" in q_str: q_lbl.add_css_class("q-1080p")
            else: q_lbl.add_css_class("q-720p")
            badge_vbox.append(q_lbl)

            addons_list = t.get("addon_names", [])
            if not addons_list and t.get("addon_name"):
                addons_list = [t["addon_name"]]
            if addons_list:
                badge_text = f"{addons_list[0]} (+{len(addons_list) - 1})" if len(addons_list) > 1 else addons_list[0]
                a_lbl = Gtk.Label(label=badge_text)
                if len(addons_list) > 1:
                    a_lbl.set_tooltip_text(", ".join(addons_list))
                a_lbl.add_css_class("addon-badge")
                # Long provider names would widen the column and misalign titles.
                a_lbl.set_max_width_chars(9)
                a_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                if not a_lbl.get_tooltip_text():
                    a_lbl.set_tooltip_text(badge_text)
                badge_vbox.append(a_lbl)

            if is_torrent_stream(t) and t.get("seeders", 0) > 0:
                seed_lbl = Gtk.Label(label=f"👤 {t.get('seeders')}")
                seed_lbl.add_css_class("seeders-badge")
                badge_vbox.append(seed_lbl)

            row_box.append(badge_vbox)

            mid_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            mid_vbox.set_hexpand(True)
            mid_vbox.set_valign(Gtk.Align.CENTER)

            raw_title = t.get("stream_title", "").strip() or t.get("filename", "") or t.get("title", "")
            ping_status = t.get("ping_status")
            status_prefix = "✅ " if ping_status is True else ("⛔ " if ping_status is False else "")

            title_lbl = Gtk.Label(label=f"{status_prefix}{raw_title.splitlines()[0] if raw_title else 'Stream'}")
            title_lbl.add_css_class("ep-card-title")
            title_lbl.set_halign(Gtk.Align.START)
            title_lbl.set_wrap(True)
            title_lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            mid_vbox.append(title_lbl)

            meta_parts = []
            if t.get("is_external"):
                meta_parts.append("🌐 Web Stream")
            elif is_direct_stream(t):
                meta_parts.append("⚡ Direct Stream")
            else:
                meta_parts.append("🧲 Torrent")

            if t.get("bitrate") and t.get("size"):
                meta_parts.append(f"📶 {t.get('bitrate')}")

            if meta_parts:
                meta_lbl = Gtk.Label(label=" • ".join(meta_parts))
                meta_lbl.add_css_class("ep-card-date")
                meta_lbl.set_halign(Gtk.Align.START)
                mid_vbox.append(meta_lbl)

            row_box.append(mid_vbox)

            actions_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            actions_vbox.set_valign(Gtk.Align.CENTER)
            actions_vbox.set_visible(is_selected)

            play_btn = Gtk.Button()
            play_btn.set_icon_name("media-playback-start-symbolic")
            play_btn.add_css_class("suggested-action")
            play_btn.add_css_class("circular")
            play_btn.set_tooltip_text("Play Stream")

            def make_play_cb(st):
                def on_play_clicked(b):
                    self._user_explicitly_selected_stream = True
                    self.selected_torrent = st
                    self.remembered_working_stream = st
                    self.on_watch_clicked(None)
                return on_play_clicked

            play_btn.connect("clicked", make_play_cb(t))
            actions_vbox.append(play_btn)

            dl_btn = Gtk.Button()
            dl_btn.set_icon_name("folder-download-symbolic")
            dl_btn.add_css_class("flat")
            dl_btn.add_css_class("circular")
            dl_btn_tooltip = "Download Direct Stream" if is_direct_stream(t) else "Download Torrent"
            dl_btn.set_tooltip_text(dl_btn_tooltip)

            def make_dl_cb(st):
                def on_dl_clicked(b):
                    self._user_explicitly_selected_stream = True
                    self.selected_torrent = st
                    self.remembered_working_stream = st
                    self._download_stream_item(st)
                return on_dl_clicked

            dl_btn.connect("clicked", make_dl_cb(t))
            actions_vbox.append(dl_btn)

            row_box.append(actions_vbox)
            row_box._actions_vbox = actions_vbox

            row_gesture = Gtk.GestureClick()
            row_gesture.set_button(1)
            row_gesture.set_propagation_phase(Gtk.PropagationPhase.BUBBLE)

            def make_row_click_cb(stream_item, curr_row_box):
                def on_pressed(gesture, n_press, x, y):
                    # The row's own Play / Download buttons act on their own.
                    picked = curr_row_box.pick(x, y, Gtk.PickFlags.DEFAULT)
                    if picked is not None and (isinstance(picked, Gtk.Button)
                                               or picked.get_ancestor(Gtk.Button) is not None):
                        return
                    if n_press == 1 and curr_row_box.has_css_class("selected"):
                        # Clicking the picked stream again unpicks it: Play
                        # goes back to the remembered link or the best-ranked one.
                        self._unselect_stream_rows()
                        return
                    self._user_explicitly_selected_stream = True
                    self.selected_torrent = stream_item
                    self.remembered_working_stream = stream_item
                    if not curr_row_box.has_css_class("selected"):
                        self._clear_stream_row_highlight()
                        curr_row_box.add_css_class("selected")
                        if hasattr(curr_row_box, '_actions_vbox'):
                            curr_row_box._actions_vbox.set_visible(True)

                    if n_press >= 2:
                        self.on_watch_clicked(None)
                return on_pressed

            row_gesture.connect("pressed", make_row_click_cb(t, row_box))
            row_box.add_controller(row_gesture)
            return row_box

        # Render the visible slice immediately, then stream remaining rows in
        # bounded idle slices so large result sets never stall the GTK main loop.
        stream_batch_size = 12

        def _append_stream_slice(start_idx):
            if render_gen != getattr(self, "_streams_render_gen", 0) or getattr(self, "_destroyed", False):
                return False
            end_idx = min(start_idx + stream_batch_size, len(filtered_streams))
            for idx in range(start_idx, end_idx):
                self.streams_list_box.append(_build_stream_row(idx, filtered_streams[idx]))
            if end_idx < len(filtered_streams):
                GLib.idle_add(_append_stream_slice, end_idx)
            elif catalog_only:
                self.streams_list_box.append(self._more_streams_button())
            elif (tier_box := self._more_tiers_buttons()) is not None:
                self.streams_list_box.append(tier_box)
            return False

        _append_stream_slice(0)

    def _remembered_stream_to_continue(self, t_list, raw_t_list):
        """The remembered (last working) link for Continue: its fresh copy from
        the stream list when it is there, else the saved one unless its URL
        has expired. None when there is nothing usable to continue with."""
        rem = getattr(self, "remembered_working_stream", None)
        if not isinstance(rem, dict):
            return None
        # The whole stream list too: the remembered stream may sit outside
        # the quality group shown (a 720p pick while 1080p is selected).
        for streams in (t_list or [], raw_t_list or [], getattr(self, "torrents", None) or []):
            match = next((t for t in streams if _streams_match(t, rem)), None)
            if match:
                return match
        url = rem.get("url") or rem.get("magnet")
        if not url:
            return None
        from . import api
        saved = rem.get("saved_at") or rem.get("created_at") or rem.get("timestamp")
        if api.is_provider_in_cooldown(url) or api.is_stream_url_expired(url, buffer_seconds=30, saved_at=saved):
            return None
        return rem

    def _clear_stream_row_highlight(self):
        child = self.streams_list_box.get_first_child()
        while child:
            child.remove_css_class("selected")
            if hasattr(child, '_actions_vbox'):
                child._actions_vbox.set_visible(False)
            child = child.get_next_sibling()

    def _unselect_stream_rows(self):
        """Drop the user's stream pick; the remembered link counts again."""
        self._clear_stream_row_highlight()
        self._user_explicitly_selected_stream = False
        self.selected_torrent = None
        from . import database
        ids = self._playback_ids() if hasattr(self, "_playback_ids") else []
        is_series = self.media_type in ["series", "anime", "tv"] and not self.is_channel
        season = getattr(self, "selected_season", None) if is_series else None
        episode = getattr(self, "selected_episode", None) if is_series else None
        self.remembered_working_stream = database.get_working_stream(ids, season, episode) if ids else None

    def _fallback_to_all_providers(self):
        """Replace a provider filter that yields no streams with All Providers."""
        if not hasattr(self, "provider_dropdown"):
            return
        model = self.provider_dropdown.get_model()
        if not model or model.get_n_items() == 0 or model.get_string(0) != "All Providers":
            return
        if self.provider_dropdown.get_selected() == 0:
            return
        self._ignore_provider_signals = True
        try:
            self.provider_dropdown.set_selected(0)
        finally:
            self._ignore_provider_signals = False
        self.update_quality_dropdown()
        GLib.idle_add(self._refetch_after_provider_fallback)

    def _refetch_after_provider_fallback(self):
        if self._is_current_details_page() and not getattr(self, "_fetching_streams", False):
            self.fetch_torrents_async(force=True)
        return False

    def _refetch_for_selected_episode(self):
        if not self._is_current_details_page() or getattr(self, "_fetching_streams", False):
            return False
        sel_v = getattr(self, "selected_video", None)
        sel_s = getattr(self, "selected_season", None)
        sel_e = getattr(self, "selected_episode", None)
        if isinstance(sel_v, dict) and sel_v.get("id") and sel_s is not None and sel_e is not None:
            if getattr(self, "_stream_item_key", None) == f"{sel_v.get('id')}_{sel_s}_{sel_e}":
                return False
        self.fetch_torrents_async(force=False)
        return False

    def _refresh_other_source_in_background(self, stream_item_key):
        """Warm the source filter the user is not currently looking at."""
        if getattr(self, "is_channel", False):
            return
        if self._showing_catalog_only_streams():
            # Only the opened catalog was asked; the rest waits for "More".
            return
        scope = {1: "direct", 2: "torrent"}.get(getattr(self, "source_idx", 0))
        if not scope:
            return
        other_scope = "torrent" if scope == "direct" else "direct"
        if any(
            (is_direct_stream(t) if other_scope == "direct" else is_torrent_stream(t))
            for t in (getattr(self, "torrents", []) or [])
        ):
            return

        def _run():
            if not self._is_current_details_page():
                return False
            if getattr(self, "_stream_item_key", None) != stream_item_key:
                return False
            if getattr(self, "_fetching_streams", False):
                return False
            self.fetch_torrents_async(
                force=False, source_scope_override=other_scope, background=True
            )
            return False

        GLib.timeout_add(400, _run)

    def _showing_catalog_only_streams(self):
        """The list holds only the opened catalog's streams (see "More")."""
        return any(
            isinstance(t, dict) and t.get("catalog_scoped")
            for t in (getattr(self, "torrents", None) or [])
        )

    def _catalog_stream_addon(self):
        """Name of the Stremio addon that issued this card's ID and also has
        its streams (CNCVerse "cnc:..."), or None for a TMDB/Cinemeta card."""
        from . import api, database
        ids = []
        for src in (getattr(self, "movie_stub", None), getattr(self, "movie_details", None)):
            if isinstance(src, dict) and src.get("id"):
                ids.append(str(src["id"]))
        ids = [i for i in ids if not i.startswith(("tt", "tmdb:"))]
        if not ids:
            return None
        try:
            for addon in database.get_addons():
                if not api.addon_declares_resource(addon, "stream"):
                    continue
                if any(api.addon_owns_item_id(addon, i) for i in ids):
                    return str(addon.get("name") or "").strip() or None
        except Exception as e:
            print(f"[STREAM DEBUG] catalog addon lookup failed: {e}")
        return None

    def _wants_catalog_only_streams(self, provider_scope, source_scope, catalog_scraper, catalog_addon=None):
        """Ask only the opened catalog's stream plugin (or the Stremio addon
        whose catalog card this is), unless the user asked for more."""
        if catalog_scraper is None and not catalog_addon:
            return False  # not from a catalog whose provider also has streams
        if catalog_scraper is None:
            if getattr(self, "_catalog_streams_expanded", False) or provider_scope or source_scope == "torrent":
                return False
            rem_ws = getattr(self, "remembered_working_stream", None)
            if isinstance(rem_ws, dict) and rem_ws:
                names = [rem_ws.get("addon_name"), *(rem_ws.get("addon_names") or [])]
                # Another provider's link: search them all so Continue finds it.
                return any(str(n or "").strip().casefold() == catalog_addon.casefold() for n in names)
            return True
        if getattr(self, "_catalog_streams_expanded", False) or provider_scope or source_scope == "torrent":
            return False
        rem_ws = getattr(self, "remembered_working_stream", None)
        if not (isinstance(rem_ws, dict) and rem_ws):
            return True
        if not rem_ws.get("is_custom_plugin"):
            # The remembered link is an addon's or a torrent: Continue needs it.
            return False

        def _norm(value):
            return str(value or "").strip().casefold().replace("custom.", "").replace(" ", "")

        rem_ids = {_norm(rem_ws.get("custom_plugin_id")), _norm(rem_ws.get("addon_name"))}
        rem_ids.update(_norm(n) for n in (rem_ws.get("addon_names") or []))
        rem_ids.discard("")
        # Another plugin's link: search them all so Continue finds it.
        return bool(rem_ids & {_norm(getattr(catalog_scraper, "id", "")), _norm(getattr(catalog_scraper, "name", ""))})

    def _play_waits_for_id_stream(self, streams):
        """True while Play should keep holding catalog-found and title-searched
        streams for an ID-based one: at most ID_STREAM_GRACE_SECONDS from the
        first hold of this search. A timer plays the best found when it runs out."""
        if not play_should_wait_for_id_stream(streams):
            return False
        gen = getattr(self, '_fetch_gen', 0)
        started = getattr(self, '_id_stream_wait', None)
        now = time.monotonic()
        if not started or started[0] != gen:
            self._id_stream_wait = (gen, now)

            def _grace_over():
                if (self._is_current_details_page() and getattr(self, '_fetch_gen', 0) == gen
                        and getattr(self, '_auto_play_on_streams_loaded', False)
                        and getattr(self, 'torrents', None)):
                    self._auto_play_on_streams_loaded = False
                    playback_trace("auto-play: no ID-based stream in time, playing the best found")
                    self.on_watch_clicked(None)
                return GLib.SOURCE_REMOVE
            GLib.timeout_add_seconds(ID_STREAM_GRACE_SECONDS, _grace_over)
            return True
        return now - started[1] < ID_STREAM_GRACE_SECONDS

    def has_unsearched_provider_sets(self):
        """True while the tiered search has provider sets it did not ask."""
        state = getattr(self, "_tier_state", None)
        if not isinstance(state, dict) or not state.get("plan") or state.get("all_searched"):
            return False
        return int(state.get("searched_to") or 0) < len(state["plan"])

    def search_more_for_player(self):
        """Failover ran out of streams: ask the next provider sets, as
        "Search More Providers" does. Their streams join the player's queue
        and this list. False when every set was asked or a search runs."""
        if getattr(self, "_fetching_streams", False) or not self.has_unsearched_provider_sets():
            return False
        self.fetch_torrents_async(tier_request="more")
        return True

    def _search_all_stream_sources(self, *_args):
        """"More": search every source, not just the opened catalog's plugin."""
        self._catalog_streams_expanded = True
        self.fetch_torrents_async(force=False)

    def _more_streams_button(self):
        btn = Gtk.Button(label=_("More streams from all providers"))
        btn.add_css_class("pill")
        btn.set_halign(Gtk.Align.CENTER)
        btn.set_margin_top(12)
        btn.set_margin_bottom(12)
        btn.set_tooltip_text(_("Only this catalog's provider was searched. Search every provider."))
        btn.connect("clicked", self._search_all_stream_sources)
        return btn

    def _stream_tiering(self, stream_item_key, tier_request, background, tiered, catalog_names=()):
        """The ``tiering`` request for api.get_torrents_streamed (see
        stream_tiers), or None to ask every provider at once."""
        from . import stream_tiers
        size = stream_tiers.tier_size()
        if not tiered or size <= 0:
            return None
        state = getattr(self, "_tier_state", None)
        if not state or state.get("key") != stream_item_key:
            state = {"key": stream_item_key, "plan": None, "searched_to": 0, "all_searched": False}
            self._tier_state = state
        plan = state.get("plan")
        searched_to = int(state.get("searched_to") or 0)
        include_unplanned = bool(state.get("all_searched"))
        if tier_request == "all" and plan is not None:
            search, auto, include_unplanned = (searched_to, len(plan)), False, True
        elif tier_request == "more" and plan:
            # Groups one after another until one brings new streams.
            search, auto = (searched_to, None), True
        elif searched_to > 0:
            # A refresh (or the other source's warm-up) asks the tiers already asked.
            search, auto = (0, searched_to), False
        else:
            # Every tier may be asked; they start one after another until a
            # preferred stream is found (stream_tiers.TierGate).
            search, auto = ((0, 1), False) if background else ((0, None), True)
        pinned = [n for n in catalog_names if n]
        rem_ws = getattr(self, "remembered_working_stream", None)
        if isinstance(rem_ws, dict):
            # Continue needs the remembered stream's provider in the first round.
            pinned += [rem_ws.get("addon_name"), *(rem_ws.get("addon_names") or [])]
        return {
            "plan": plan,
            "search": search,
            "auto": auto,
            # "Search More Providers" stops at the first new streams; the
            # automatic search at the first preferred one.
            "goal": "new" if tier_request == "more" else "preferred",
            "include_unplanned": include_unplanned,
            "searched_to": searched_to,
            "pinned": [str(n) for n in pinned if n],
            "size": size,
            "title_language": self._title_language_for_search(),
            # The title, not the episode: a series keeps its providers.
            "title_key": str(
                (getattr(self, "movie_details", None) or {}).get("imdb_id")
                or self.movie_stub.get("imdb_id") or self.movie_stub.get("id") or stream_item_key
            ),
        }

    def _report_more_tiers_result(self, tiering, before, after):
        """Toast what "Search More Providers" / "Search All Streams" found:
        without it a search that found nothing new looked like no search."""
        plan = tiering.get("plan") or []
        start = (tiering.get("search") or (0, None))[0]
        end = int(tiering.get("searched_to") or start)
        asked = sum(len(tier) for tier in plan[start:end])
        known = {_stream_identity(s) for s in before or [] if isinstance(s, dict)}
        new = sum(1 for s in after if isinstance(s, dict) and _stream_identity(s) not in known)
        if new:
            msg = ngettext("Asked %(n)d more provider: %(k)d new stream",
                           "Asked %(n)d more providers: %(k)d new streams", asked) % {"n": asked, "k": new}
        else:
            msg = ngettext("Asked %(n)d more provider: no new streams",
                           "Asked %(n)d more providers: no new streams", asked) % {"n": asked}
        window = getattr(self, "window", None)
        if window is not None and hasattr(window, "_show_toast"):
            window._show_toast(msg)

    def _more_tiers_left(self):
        """Providers of tiers not asked yet for the shown item (0 when none)."""
        state = getattr(self, "_tier_state", None)
        if not state or state.get("key") != getattr(self, "_stream_item_key", None):
            return 0
        if state.get("all_searched"):
            return 0
        plan = state.get("plan") or []
        return sum(len(tier) for tier in plan[int(state.get("searched_to") or 0):])

    def _more_tiers_buttons(self):
        """"Search more providers" / "Search all streams" while tiers are left."""
        if getattr(self, "_fetching_streams", False):
            return None
        left = self._more_tiers_left()
        if left <= 0:
            return None
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.set_halign(Gtk.Align.CENTER)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        more = Gtk.Button(label=_("Search More Providers"))
        more.add_css_class("pill")
        more.set_tooltip_text(
            ngettext("%d provider was not asked yet. Ask the next few.",
                     "%d providers were not asked yet. Ask the next few.", left) % left)
        more.connect("clicked", lambda *_a: self.fetch_torrents_async(tier_request="more"))
        box.append(more)
        every = Gtk.Button(label=_("Search All Streams"))
        every.add_css_class("pill")
        every.set_tooltip_text(_("Ask every provider not asked yet"))
        every.connect("clicked", lambda *_a: self.fetch_torrents_async(tier_request="all"))
        box.append(every)
        return box

    def _stream_title_ids(self, movie_details=None):
        """Every ID this page's title is known by (tt…, tmdb:…, provider IDs)."""
        ids = set()
        for src in (getattr(self, "movie_stub", None), movie_details or getattr(self, "movie_details", None)):
            if not isinstance(src, dict):
                continue
            for key in ("id", "imdb_id"):
                if src.get(key):
                    ids.add(str(src[key]))
            if src.get("tmdb_id"):
                tmdb = str(src["tmdb_id"])
                ids.add(tmdb if tmdb.startswith("tmdb:") else f"tmdb:{tmdb}")
            for alias in src.get("alias_ids") or []:
                if alias:
                    ids.add(str(alias))
        return ids

    def fetch_torrents_async(self, force=False, source_scope_override=None, background=False, tier_request=None):
        if (
            not force and not background and not source_scope_override and not tier_request
            and not getattr(self, "_stream_gate_open", True)
        ):
            # The page's own details and artwork load first; the search they
            # would compete with starts once they are in (details_page
            # _open_stream_gate), so it is only remembered here.
            self._stream_gate_pending = True
            print("[STREAM DEBUG] stream search waits for the page's details and artwork")
            return
        selected_video = getattr(self, 'selected_video', None)
        if not selected_video and hasattr(self, 'current_episodes') and self.current_episodes:
            selected_video = self.current_episodes[0]
            self.selected_video = selected_video
        video_id = selected_video.get("id") if (selected_video and isinstance(selected_video, dict)) else None
        if video_id and self._is_placeholder_channel_video([selected_video], getattr(self, "movie_details", None)):
            # A live channel's stand-in S1E1 (``<channel id>:1:1``) is not an
            # ID its addon knows: asking for it returns nothing and the empty
            # result replaced the channel's own streams. Ask for the channel.
            video_id = str(video_id)[:-len(":1:1")]
        
        movie_details = getattr(self, "movie_details", {}) or {}
        from . import database, api
        stub_id = self.movie_stub.get("id") or self.movie_stub.get("imdb_id")
        det_id = movie_details.get("id") or movie_details.get("imdb_id")
        check_id = det_id or stub_id or video_id
        if getattr(self, "_is_content_filtered", False) or (database.is_adult_content_hidden() and (api.is_adult_item(self.movie_stub) or api.is_adult_item(movie_details) or api.is_content_filtered(self.movie_stub) or api.is_content_filtered(movie_details) or (check_id and api.is_content_filtered({"id": check_id})))):
            print("[SAFE SEARCH] Stream extraction blocked for mature/adult content")
            self._lockdown_filtered_content()
            return

        known_tmdb_id = movie_details.get("tmdb_id")
        expected_year = movie_details.get("year")
        custom_plugin_route_id = movie_details.get("custom_plugin_route_id")
        catalog_plugin_id = self.movie_stub.get("catalog_plugin_id") or movie_details.get("catalog_plugin_id")
        if not custom_plugin_route_id:
            stub_route_id = self.movie_stub.get("id")
            if api.is_custom_plugin_route_id(stub_route_id):
                custom_plugin_route_id = stub_route_id
            elif selected_video and isinstance(selected_video, dict):
                vid_cand = str(selected_video.get("id", ""))
                if api.is_custom_plugin_route_id(vid_cand):
                    custom_plugin_route_id = vid_cand
        details_id = movie_details.get("id")
        if str(movie_details.get("metadata_source", "")).lower() == "tmdb" and movie_details.get("tmdb_id"):
            resolved_imdb_id = movie_details.get("imdb_id")
            details_id = resolved_imdb_id if str(resolved_imdb_id or "").startswith("tt") else f"tmdb:{movie_details['tmdb_id']}"
        canonical_details_id = (
            details_id if details_id and str(details_id).startswith(("tt", "tmdb:")) else None
        )
        # A movie's selected_video can be a trailer or provider route inherited
        # from its search card. Once details resolve a canonical ID, use that
        # ID for stream discovery so generic add-ons and title searches run.
        # For series, preserve the selected episode ID (which may include S/E).
        if self.media_type == "movie" and canonical_details_id:
            item_id = canonical_details_id
        else:
            item_id = video_id or canonical_details_id or self.movie_stub.get("alias_ids") or self.movie_stub.get("id")
        # Alias IDs are useful for metadata resolution, but the stream endpoint
        # expects one provider ID. `get_torrents_streamed` normalizes too, while
        # doing this here keeps request keys and UI diagnostics unambiguous.
        if isinstance(item_id, (list, tuple)):
            item_id = next((candidate for candidate in item_id if candidate), None)
        
        req_media_type = self.media_type
        if video_id and str(video_id).startswith("tt") and self.media_type not in ["series", "anime"]:
            req_media_type = "movie"

        sel_season = getattr(self, 'selected_season', None) if req_media_type in ["series", "anime", "tv"] and not self.is_channel else None
        sel_episode = getattr(self, 'selected_episode', None) if req_media_type in ["series", "anime", "tv"] and not self.is_channel else None

        provider_scope = None
        if hasattr(self, 'provider_dropdown'):
            model = self.provider_dropdown.get_model()
            selected = self.provider_dropdown.get_selected()
            if model and selected != Gtk.INVALID_LIST_POSITION and selected < model.get_n_items():
                selected_name = model.get_string(selected)
                if selected_name != "All Providers":
                    provider_scope = selected_name
        selected_source_scope = {1: "direct", 2: "torrent"}.get(getattr(self, "source_idx", 0))
        # Ordinary discovery still fills the complete candidate list. A user
        # initiated refresh is scoped to the active source filter so Direct,
        # Torrent, and All can be refreshed independently. An explicit source
        # override fetches that source even when it is not a forced refresh.
        source_scope = source_scope_override or (selected_source_scope if force else None)
        if source_scope not in ("direct", "torrent"):
            source_scope = None

        print(
            f"[STREAM DEBUG] UI fetch requested page_id={id(self)} id={item_id!r} media={req_media_type!r} "
            f"season={sel_season!r} episode={sel_episode!r} force={force} background={background} "
            f"provider_scope={provider_scope!r} selected_source={selected_source_scope!r} "
            f"refresh_source_scope={source_scope!r}"
        )

        # Guard: For episodic content, do not query streams until season and episode are resolved
        if req_media_type in ["series", "anime", "tv"] and not self.is_channel and (sel_season is None or sel_episode is None):
            print("[STREAM DEBUG] UI fetch skipped: series season/episode is not resolved")
            # Invalidate the previous episode's worker before returning. Otherwise
            # its callback can still populate streams for an episode that is no
            # longer selected (or leave the loading state stuck on screen).
            self._fetch_gen = getattr(self, '_fetch_gen', 0) + 1
            if getattr(self, 'stream_abort_event', None):
                self.stream_abort_event.set()
            self._fetching_streams = False
            self._active_stream_force = False
            self._background_fetch = False
            self._pending_forced_stream_refresh = False
            self._set_provider_spinner_active(False)
            self.torrents = []
            self._last_torrents_hash = None
            self.current_t_list = []
            self.render_streams_list()
            return

        key_item_id = item_id[0] if isinstance(item_id, (list, tuple)) and item_id else item_id
        # Opening a TMDb card starts a lookup under tmdb:<id>; the details load
        # then resolves the IMDb ID and asks again under tt<id>. Same title, so
        # keep the first key: a new key would abort the running lookup, whose
        # provider request keeps holding its host slot, so the replacement
        # request for that host is skipped and the page ends with no streams.
        prev_key_item_id = getattr(self, "_stream_key_item_id", None)
        if (
            req_media_type == "movie"
            and prev_key_item_id
            and str(prev_key_item_id) != str(key_item_id)
            and {str(prev_key_item_id), str(key_item_id)} <= self._stream_title_ids(movie_details)
        ):
            key_item_id = prev_key_item_id
        stream_item_key = f"{key_item_id}_{sel_season}_{sel_episode}"
        same_stream_item = getattr(self, "_stream_item_key", None) == stream_item_key
        if force:
            self._last_forced_stream_item_key = stream_item_key
            self._last_forced_stream_refresh_at = time.monotonic()
        elif (
            not source_scope_override
            and not tier_request
            and getattr(self, "_last_forced_stream_item_key", None) == stream_item_key
            and getattr(self, "_stream_item_key", None) == stream_item_key
            and time.monotonic() - getattr(self, "_last_forced_stream_refresh_at", 0) < 12
            and (getattr(self, "_fetching_streams", False) or bool(getattr(self, "torrents", None)))
        ):
            # A details refresh can finish after the user's forced source
            # refresh and otherwise start a second, all-source request. Only
            # suppress it while that refresh is active or actually produced
            # the streams currently on screen; an empty result must stay
            # retryable so the listing can populate without another reload.
            print(f"[STREAM DEBUG] automatic fetch coalesced after manual refresh key={stream_item_key!r}")
            return

        catalog_scraper = None
        if catalog_plugin_id or custom_plugin_route_id:
            try:
                catalog_scraper, _name = api.catalog_stream_plugin(
                    req_media_type, custom_plugin_route_id, catalog_plugin_id)
            except Exception as e:
                print(f"[STREAM DEBUG] catalog stream plugin lookup failed: {e}")
        catalog_addon = None if catalog_scraper is not None else self._catalog_stream_addon()
        catalog_only = self._wants_catalog_only_streams(provider_scope, source_scope, catalog_scraper,
                                                        catalog_addon)
        fetch_key = stream_item_key
        if catalog_only:
            fetch_key += "_catalog"
        if provider_scope:
            fetch_key += f"_provider_{provider_scope.casefold()}"
        if source_scope:
            fetch_key += f"_source_{source_scope}"
        if tier_request:
            tier_state = getattr(self, "_tier_state", None) or {}
            fetch_key += f"_tiers_{tier_request}_{tier_state.get('searched_to', 0)}"
        if getattr(self, '_last_fetch_key', None) == fetch_key:
            # Never cancel an active lookup for the same item just because a
            # later UI trigger requests a forced refresh. The provider HTTP
            # request may continue holding its host slot after its abort event
            # is set, leaving the replacement request unable to run and making
            # the original results stale. Share the in-flight lookup; a forced
            # refresh can still run after it completes.
            already_fetching = getattr(self, '_fetching_streams', False)
            has_results = bool(getattr(self, 'torrents', None))
            if already_fetching:
                if force and not getattr(self, "_active_stream_force", False):
                    self._pending_forced_stream_refresh = True
                    self._pending_forced_stream_item_key = stream_item_key
                    print(f"[STREAM DEBUG] forced refresh queued behind active lookup key={fetch_key!r}")
                    return
                print(
                    f"[STREAM DEBUG] UI fetch coalesced key={fetch_key!r} "
                    f"already_fetching={already_fetching} cards={len(getattr(self, 'torrents', []) or [])} force={force}"
                )
                return
            if not force and has_results and not source_scope_override:
                print(f"[STREAM DEBUG] UI fetch coalesced key={fetch_key!r} cards={len(getattr(self, 'torrents', []) or [])}")
                return
        if same_stream_item and getattr(self, "_fetching_streams", False) and not force and getattr(self, "_active_stream_force", False):
            print(f"[STREAM DEBUG] automatic fetch coalesced with active manual refresh key={fetch_key!r}")
            return
        self._last_fetch_key = fetch_key
        self._stream_key_item_id = key_item_id

        self._fetching_streams = True
        self._active_stream_force = bool(force)
        self._background_fetch = bool(background)
        if not background:
            self._set_provider_spinner_active(True)
            search_parts = [part for part in (provider_scope, source_scope.title() if source_scope else None) if part]
            self._stream_loading_status = (
                f"Searching {' '.join(search_parts)} streams..."
                if search_parts else _("Searching streams...")
            )
            if hasattr(self, 'progress_label') and self.progress_label:
                # The loading line shows the search; no text.
                self.progress_label.set_text("")
        
        previous_streams = list(getattr(self, "torrents", []) or [])
        self._stream_item_key = stream_item_key
        if not same_stream_item:
            self.current_t_list = []
            self.torrents = []
            self._last_torrents_hash = None
            self._user_explicitly_selected_stream = False
            from . import database
            lookup_ids = []
            for k in ("id", "imdb_id"):
                v = self.movie_stub.get(k)
                if v and str(v) not in lookup_ids:
                    lookup_ids.append(str(v))
            for a in self.movie_stub.get("alias_ids") or []:
                if a and str(a) not in lookup_ids:
                    lookup_ids.append(str(a))
            cw_stream = database.get_working_stream(lookup_ids, sel_season, sel_episode) if lookup_ids else None
            self.remembered_working_stream = cw_stream or getattr(self, "remembered_working_stream", None)
            self.selected_torrent = self.remembered_working_stream
            if hasattr(self, 'provider_dropdown'):
                self._ignore_provider_signals = True
                try:
                    self.provider_dropdown.set_selected(0)
                finally:
                    self._ignore_provider_signals = False
            while child := self.quality_button_box.get_first_child():
                self.quality_button_box.remove(child)
            self.update_quality_dropdown()
        else:
            # Keep the last good list visible while a same-item refresh runs.
            self.render_streams_list()

        self._fetch_gen = getattr(self, '_fetch_gen', 0) + 1
        current_gen = self._fetch_gen
        print(f"[STREAM DEBUG] UI fetch started generation={current_gen} key={fetch_key!r}")
        series_title = movie_details.get("title") or self.movie_stub.get("title") or self.movie_stub.get("name")
        ep_title = (selected_video.get("title") if selected_video else None) or (selected_video.get("name") if selected_video else None)
        target_title = series_title or ep_title
        catalog_title = (
            movie_details.get("catalog_title")
            or self.movie_stub.get("catalog_title")
            or getattr(self, "catalog_title", None)
        )
        
        if hasattr(self, 'stream_abort_event') and self.stream_abort_event:
            self.stream_abort_event.set()
        self.stream_abort_event = threading.Event()
        current_abort_event = self.stream_abort_event
        
        batch_timer = [None]
        latest_batch = [None]

        def process_batch():
            batch_timer[0] = None
            if not latest_batch[0]:
                return False
            torrents, is_cached, is_complete = latest_batch[0]
            if not self._is_current_details_page() or getattr(self, '_fetch_gen', 0) != current_gen:
                print(f"[STREAM DEBUG] UI batch ignored generation={current_gen}: page changed or request became stale")
                return False

            if is_complete:
                tier_state = getattr(self, "_tier_state", None)
                if tier_request and tiering is not None and not background:
                    self._report_more_tiers_result(tiering, previous_streams, torrents or [])
                if tiering is not None and tier_state and tier_state.get("key") == stream_item_key:
                    tier_state["plan"] = tiering.get("plan")
                    tier_state["searched_to"] = max(
                        int(tier_state.get("searched_to") or 0), int(tiering.get("searched_to") or 0))
                    tier_state["all_searched"] = bool(
                        tier_state.get("all_searched") or tiering.get("all_searched"))
                self._fetching_streams = False
                self._active_stream_force = False
                self._background_fetch = False
                self._set_provider_spinner_active(False)
                if not background and hasattr(self, 'progress_label') and self.progress_label:
                    # Nothing found shows as the "No Streams" pill.
                    self.progress_label.set_text("")
                if not background and not torrents and provider_scope:
                    # The selected provider returned nothing (disabled, cooling
                    # down or simply empty). Fall back to all providers instead
                    # of leaving an empty list that needs a manual reload.
                    print(f"[STREAM DEBUG] provider produced no streams; falling back to All Providers provider={provider_scope!r}")
                    self._pending_forced_stream_refresh = False
                    GLib.idle_add(self._fallback_to_all_providers)
                if (
                    getattr(self, "_pending_forced_stream_refresh", False)
                    and getattr(self, "_pending_forced_stream_item_key", None) == stream_item_key
                ):
                    self._pending_forced_stream_refresh = False
                    def _run_queued_stream_refresh():
                        if self._is_current_details_page() and getattr(self, "_stream_item_key", None) == stream_item_key:
                            self.fetch_torrents_async(force=True)
                        return False
                    GLib.idle_add(_run_queued_stream_refresh)
                elif getattr(self, "_pending_forced_stream_refresh", False):
                    self._pending_forced_stream_refresh = False
            elif is_cached:
                if not background and hasattr(self, 'progress_label') and self.progress_label:
                    self.progress_label.set_text("")

            had_torrents = bool(getattr(self, "torrents", None))
            new_streams = torrents or []
            if background:
                # A silent source refresh must never drop the cards already on
                # screen when its own response only covers one category.
                new_streams = _merge_stream_lists(previous_streams, new_streams)
            self.torrents = new_streams
            print(
                f"[STREAM DEBUG] UI batch applied generation={current_gen} cards={len(self.torrents)} "
                f"cached={is_cached} complete={is_complete} background={background}"
            )
            playback_trace(
                "streams batch applied",
                f"cards={len(self.torrents)} cached={is_cached} complete={is_complete}",
            )
            sel_prov_sig = None
            if hasattr(self, "provider_dropdown"):
                p_model = self.provider_dropdown.get_model()
                p_idx = self.provider_dropdown.get_selected()
                if p_model and p_idx != Gtk.INVALID_LIST_POSITION and p_idx < p_model.get_n_items():
                    sel_prov_sig = p_model.get_string(p_idx)
            streams_sig = (
                tuple(_stream_identity(s) for s in new_streams),
                tuple(tuple(s.get("addon_names") or ()) for s in new_streams if isinstance(s, dict)),
                getattr(self, "source_idx", 0),
                sel_prov_sig,
                sel_season,
                sel_episode,
            )
            if streams_sig != getattr(self, "_last_torrents_hash", None):
                self._last_torrents_hash = streams_sig
                self.update_quality_dropdown()
            elif is_complete and (not new_streams or tiering is not None):
                # Spinner was active while fetching; replace it with the empty
                # state (or bring back the "Search More Providers" buttons).
                self.render_streams_list()

            if is_complete or had_torrents != bool(self.torrents):
                self.update_continue_btn()
                self.update_sidebar_visibility()

            if self.window and getattr(self.window, "stream_queue", None) is not None:
                q_page = getattr(self.window, "stream_queue_details_page", None)
                q_key = getattr(self.window, "stream_queue_item_key", None)
                if (q_page is self or q_page is None) and (not q_key or q_key == stream_item_key):
                    filtered_new = list(new_streams)
                    if sel_season is not None and sel_episode is not None:
                        from . import api
                        filtered_new = [t for t in filtered_new if api.match_stream_to_episode(t, sel_season, sel_episode, ep_title) != api.MATCH_MISMATCH]
                    else:
                        m_title = getattr(self, "movie_details", {}).get("title") or getattr(self, "movie_stub", {}).get("title") or getattr(self, "movie_stub", {}).get("name")
                        if m_title:
                            from . import api
                            filtered_new = [t for t in filtered_new if self._movie_verdict(t, m_title) != api.MATCH_MISMATCH]
                    # Direct takes direct links only; Torrents prefers
                    # torrents but may fall back to direct links (the queue
                    # orders them, see play_rank_key).
                    source_idx = getattr(self, 'source_idx', 0)
                    filtered_new = [t for t in filtered_new if play_rank_allows(t, source_idx)]
                    self.window._extend_stream_queue(filtered_new)
                    if is_complete and getattr(self.window, "_waiting_for_more_streams", False):
                        if self.window.stream_queue_index >= len(self.window.stream_queue):
                            self.window._cancel_stream_waiting_watchdog()
                            self.window._waiting_for_more_streams = False
                            # The next provider set, or the end.
                            self.window._handle_streams_exhausted_or_discover(
                                getattr(self.window, "stream_request_id", 0))

            rem_ws = getattr(self, "remembered_working_stream", None)
            if (
                is_complete and not background
                and isinstance(rem_ws, dict) and rem_ws
                and self._showing_catalog_only_streams()
                and not any(_streams_match(t, rem_ws) for t in (self.torrents or []))
            ):
                # The remembered link came from another plugin: search them all.
                print("[STREAM DEBUG] remembered stream not in the catalog's streams; searching every source")
                GLib.idle_add(self._search_all_stream_sources)
                return False  # auto-play waits for that search
            elif is_complete and not background:
                self._refresh_other_source_in_background(stream_item_key)

            pref_prov = getattr(self, 'preferred_direct_provider', None)
            pref_q = getattr(self, 'user_selected_quality', None)
            if _normalize_stream_quality(pref_q) == "All":
                # "All" is no quality filter. No stream normalizes to "All",
                # so treating it as a preference held auto-play until the
                # whole search had finished.
                pref_q = None

            has_pref_stream = False
            if pref_prov and pref_q:
                has_pref_stream = any(
                    t.get('is_http') and _stream_matches_provider(t, pref_prov) and _normalize_stream_quality(t) == pref_q
                    for t in (self.torrents or [])
                )
            elif pref_prov:
                has_pref_stream = any(
                    t.get('is_http') and _stream_matches_provider(t, pref_prov)
                    for t in (self.torrents or [])
                )
            elif pref_q:
                has_pref_stream = any(
                    _normalize_stream_quality(t) == pref_q
                    for t in (self.torrents or [])
                )

            from . import api
            active_bg = getattr(self, "active_binge_group", None) or (getattr(self.window, "active_binge_group", None) if self.window else None)
            has_bg_stream = bool(active_bg and any(api.stream_matches_binge_group(t, active_bg) for t in (self.torrents or [])))
            rem_ws = getattr(self, "remembered_working_stream", None)
            has_rem_stream = bool(rem_ws and any(_streams_match(t, rem_ws) for t in (self.torrents or [])))

            ready_for_auto_play = False
            if self.torrents:
                if has_rem_stream or has_bg_stream or has_pref_stream or is_complete or (not pref_prov and not pref_q and not active_bg and not rem_ws):
                    ready_for_auto_play = True
                if (getattr(self, "_play_mode", None) == "remembered" and isinstance(rem_ws, dict)
                        and not has_rem_stream and not is_complete):
                    # Continue waits for the remembered stream (or the end
                    # of the search) rather than the first preferred one.
                    ready_for_auto_play = False

            if ready_for_auto_play and getattr(self, '_auto_play_on_streams_loaded', False):
                self._auto_play_on_streams_loaded = False
                playback_trace("auto-play triggered (streams ready)", f"cards={len(self.torrents)}")
                GLib.idle_add(self.on_watch_clicked, None)
            elif is_complete and not self.torrents and getattr(self, '_auto_play_on_streams_loaded', False):
                self._auto_play_on_streams_loaded = False
                if self.window:
                    self.window._return_from_empty_player()
                if hasattr(self, 'progress_label') and self.progress_label:
                    self.progress_label.set_text("No streams available.")
            elif ready_for_auto_play and getattr(self, '_auto_play_next', False):
                self._auto_play_next = False
                GLib.idle_add(self.on_watch_clicked, None)
            elif is_complete and not self.torrents and getattr(self, '_auto_play_next', False):
                self._auto_play_next = False
                if self.window:
                    self.window._return_from_empty_player()
                if hasattr(self, 'progress_label') and self.progress_label:
                    self.progress_label.set_text("No streams available.")
            return False

        def on_stream_batch(torrents, is_cached=False, is_complete=False):
            if not self._is_current_details_page() or getattr(self, '_fetch_gen', 0) != current_gen:
                print(
                    f"[STREAM DEBUG] UI callback dropped generation={current_gen} "
                    f"current_generation={getattr(self, '_fetch_gen', 0)} page_current={self._is_current_details_page()}"
                )
                return
            print(
                f"[STREAM DEBUG] UI callback received generation={current_gen} cards={len(torrents or [])} "
                f"cached={is_cached} complete={is_complete}"
            )
            latest_batch[0] = (torrents, is_cached, is_complete)
            if is_complete or is_cached or (torrents and not getattr(self, "torrents", None)):
                if batch_timer[0]:
                    GLib.source_remove(batch_timer[0])
                    batch_timer[0] = None
                process_batch()
            elif not batch_timer[0]:
                batch_timer[0] = GLib.timeout_add(300, process_batch)

        if getattr(self, '_auto_play_next', False) or getattr(self, '_auto_play_on_streams_loaded', False):
            def _fallback_autoplay_check():
                if not self._is_current_details_page() or getattr(self, '_fetch_gen', 0) != current_gen:
                    return False
                if (getattr(self, '_auto_play_next', False) or getattr(self, '_auto_play_on_streams_loaded', False)) and getattr(self, 'torrents', None):
                    self._auto_play_next = False
                    self._auto_play_on_streams_loaded = False
                    playback_trace("fallback auto-play after 2.5s wait", f"cards={len(self.torrents)}")
                    GLib.idle_add(self.on_watch_clicked, None)
                return False
            GLib.timeout_add(2500, _fallback_autoplay_check)

        live_channel = bool(getattr(self, "is_channel", False))
        tiering = self._stream_tiering(
            stream_item_key, tier_request, background,
            tiered=not (provider_scope or catalog_only or live_channel),
            catalog_names=[getattr(catalog_scraper, "name", None), catalog_addon],
        )
        if tiering is not None and not background:
            self._asking_tiering = tiering
            if not getattr(self, "_asking_timer", 0):
                self._asking_timer = GLib.timeout_add(500, self._update_asking_label)

        def fetch():
            playback_trace("stream fetch worker start", f"force={force} background={background}")
            try:
                if current_abort_event and current_abort_event.is_set():
                    print(f"[STREAM DEBUG] worker not started generation={current_gen}: already cancelled")
                    return
                from . import api
                print(f"[STREAM DEBUG] worker calling API generation={current_gen} id={item_id!r}")
                api.get_torrents_streamed(
                    item_id,
                    req_media_type,
                    sel_season,
                    sel_episode,
                    callback=lambda t, is_cached=False, is_complete=False: GLib.idle_add(on_stream_batch, t, is_cached, is_complete),
                    title=target_title,
                    abort_event=current_abort_event,
                    ep_title=ep_title,
                    force_refresh=force,
                    provider_scope=provider_scope,
                    source_scope=source_scope,
                    known_tmdb_id=known_tmdb_id,
                    expected_year=expected_year,
                    catalog_title=catalog_title,
                    custom_plugin_route_id=custom_plugin_route_id,
                    catalog_plugin_id=catalog_plugin_id,
                    catalog_only=catalog_only,
                    live_channel=live_channel,
                    catalog_addon=catalog_addon if catalog_only else None,
                    tiering=tiering,
                )
                print(f"[STREAM DEBUG] worker API returned generation={current_gen}")
            except RuntimeError as e:
                if "shutdown" in str(e).lower() or "interpreter" in str(e).lower():
                    return
                raise
            except Exception as e:
                import traceback
                print(f"[STREAM DEBUG] worker failed generation={current_gen}: {type(e).__name__}: {e}")
                traceback.print_exc()
                debug_log(f"Stream fetch error: {e}")
                if not current_abort_event.is_set():
                    fallback_streams = previous_streams if same_stream_item else []
                    GLib.idle_add(on_stream_batch, fallback_streams, bool(fallback_streams), True)
        threading.Thread(target=fetch, daemon=True).start()

    def streams_menu_view(self):
        """What the stream list shows, for the player's Streams menu to show
        the same: the stream-type chip, audio language, resolution and
        provider, the title's language and the list's order (a sort key,
        higher first)."""
        is_series = self.media_type in ["series", "anime", "tv"] and not getattr(self, "is_channel", False)
        sel_s = getattr(self, "selected_season", None) if is_series else None
        sel_e = getattr(self, "selected_episode", None) if is_series else None
        sel_v = getattr(self, "selected_video", None)
        ep_t = (sel_v.get("title") or sel_v.get("name")) if isinstance(sel_v, dict) else None
        pref_prov = getattr(self, "preferred_direct_provider", None)
        rem_st = self._pinned_stream() if hasattr(self, "_pinned_stream") else None
        title_lang = self._title_audio_language()

        def sort_key(t):
            return stream_sort_key_all(t, sel_s=sel_s, sel_e=sel_e, ep_t=ep_t, pref_prov=pref_prov,
                                       rem_st=rem_st, title_lang=title_lang)

        quality = next((b.get_label() for b in (getattr(self, "quality_buttons", None) or [])
                        if b.get_active()), None)
        provider = None
        dd = getattr(self, "provider_dropdown", None)
        if dd is not None:
            model, idx = dd.get_model(), dd.get_selected()
            if model and idx != Gtk.INVALID_LIST_POSITION and idx < model.get_n_items():
                name = model.get_string(idx)
                provider = None if name == "All Providers" else name
        return {
            "source": getattr(self, "source_idx", 0),
            "audio": getattr(self, "selected_audio_filter", None),
            "quality": None if quality in (None, "All") else quality,
            "provider": provider,
            "title_language": title_lang,
            "sort_key": sort_key,
        }

    def _apply_audio_filter(self, streams):
        """Fill the audio dropdown from ``streams`` and keep the streams in
        the chosen language. A choice no stream has any more falls back to
        All Languages once the search is over."""
        from .media_languages import audio_filter_options, audio_filter_label, stream_audio_filter_keys
        title_lang = self._title_audio_language()
        keys = audio_filter_options(streams, title_lang)
        if not getattr(self, "_audio_filter_user_set", False):
            # Opens on the first chosen audio language the streams have
            # (the options list those first); All Languages without one.
            from .media_languages import preferred_audio_rank_sets, ORIGINAL_AUDIO
            rank_sets = preferred_audio_rank_sets()
            self.selected_audio_filter = next(
                (k for k in keys if k != ORIGINAL_AUDIO and any(k in r for r in rank_sets)), None)
        sel = getattr(self, "selected_audio_filter", None)
        if sel is not None and sel not in keys:
            if getattr(self, "_fetching_streams", False):
                keys.append(sel)  # its streams may still come
            else:
                sel = self.selected_audio_filter = None
        if hasattr(self, "set_audio_filter_options"):
            self.set_audio_filter_options(keys, [audio_filter_label(k, title_lang) for k in keys])
        if sel is None:
            return streams
        return [t for t in streams if sel in stream_audio_filter_keys(t, title_lang)]

    def update_quality_dropdown(self):
        while child := self.quality_button_box.get_first_child():
            self.quality_button_box.remove(child)
            
        self.update_provider_dropdown_model()
            
        all_torrents = getattr(self, 'torrents', []) or []

        # Check if trailer button needs activating from discovered stream addons (e.g. Streailer).
        # Guard with _fetch_gen so stale stream batches can't corrupt a newly loaded page.
        if not self.is_channel and not getattr(self, 'trailer_url', None) and all_torrents:
            current_fetch_gen = getattr(self, '_fetch_gen', 0)
            found_yt = None
            for t in all_torrents:
                if t.get("is_trailer") or any("trailer" in str(a).lower() or "streailer" in str(a).lower() for a in t.get("addon_names", [])):
                    t_yt = t.get("ytId")
                    t_url = t.get("url") or ""
                    if t_yt:
                        found_yt = t_yt
                        break
                    elif "youtube.com" in t_url.lower() or "youtu.be" in t_url.lower():
                        found_yt = t_url
                        break
            if found_yt and getattr(self, '_fetch_gen', 0) == current_fetch_gen:
                # Use _apply_trailer_url for race-safe connection management
                self._apply_trailer_url(found_yt, self._details_fetch_id)

        if not all_torrents:
            self.current_t_list = []
            self.selected_torrent = None
            self.quality_row_box.set_visible(False)
            if hasattr(self, 'row3_box'): self.row3_box.set_visible(False)
            if hasattr(self, 'search_online_btn'):
                self.search_online_btn.set_visible(True)
                self.search_online_btn.add_css_class("suggested-action")
            self.render_streams_list()
            return

        source_idx = getattr(self, 'source_idx', 0)
        if source_idx == 1:
            filtered_torrents = [t for t in all_torrents if is_direct_stream(t)]
        elif source_idx == 2:
            filtered_torrents = [t for t in all_torrents if is_torrent_stream(t)]
        else:
            filtered_torrents = list(all_torrents)

        sel_prov_name = "All Providers"
        if hasattr(self, 'provider_dropdown'):
            model = self.provider_dropdown.get_model()
            sel_idx = self.provider_dropdown.get_selected()
            if model and sel_idx != Gtk.INVALID_LIST_POSITION and sel_idx < model.get_n_items():
                sel_prov_name = model.get_string(sel_idx)

        if sel_prov_name != "All Providers":
            filtered_torrents = [t for t in filtered_torrents if _stream_matches_provider(t, sel_prov_name)]
            provider_present = any(_stream_matches_provider(t, sel_prov_name) for t in all_torrents)
            if not filtered_torrents and all_torrents and not provider_present and not getattr(self, '_fetching_streams', False):
                # The selected provider produced nothing for this item at all
                # (disabled, cooling down or not a source here). Drop the filter
                # so available streams stay shown instead of blanking the list.
                # An empty result caused only by the source filter keeps the
                # provider selection, since switching it would add no streams.
                print(f"[STREAM DEBUG] provider filter {sel_prov_name!r} matched no streams; resetting to All Providers")
                self._ignore_provider_signals = True
                try:
                    self.provider_dropdown.set_selected(0)
                finally:
                    self._ignore_provider_signals = False
                sel_prov_name = "All Providers"
                if source_idx == 1:
                    filtered_torrents = [t for t in all_torrents if is_direct_stream(t)]
                elif source_idx == 2:
                    filtered_torrents = [t for t in all_torrents if is_torrent_stream(t)]
                else:
                    filtered_torrents = list(all_torrents)

        sel_s = getattr(self, 'selected_season', None) if self.media_type in ["series", "anime", "tv"] and not self.is_channel else None
        sel_e = getattr(self, 'selected_episode', None) if self.media_type in ["series", "anime", "tv"] and not self.is_channel else None
        sel_v = getattr(self, 'selected_video', None)
        ep_t = (sel_v.get("title") or sel_v.get("name")) if isinstance(sel_v, dict) else None

        if sel_s is not None and sel_e is not None:
            from . import api
            episode_torrents = [
                t for t in filtered_torrents
                if api.match_stream_to_episode(t, sel_s, sel_e, ep_t) != api.MATCH_MISMATCH
            ]
            if filtered_torrents and not episode_torrents:
                # Loaded streams belong to a different episode; ask for the
                # active one instead of leaving the sidebar empty.
                sel_vid = sel_v.get("id") if isinstance(sel_v, dict) else None
                expected_key = f"{sel_vid}_{sel_s}_{sel_e}" if sel_vid else None
                if (
                    expected_key
                    and getattr(self, "_stream_item_key", None) != expected_key
                    and not getattr(self, '_fetching_streams', False)
                ):
                    print(f"[STREAM DEBUG] streams loaded for another episode; refetching key={expected_key!r}")
                    GLib.idle_add(self._refetch_for_selected_episode)
            filtered_torrents = episode_torrents
        else:
            m_title = getattr(self, "movie_details", {}).get("title") or getattr(self, "movie_stub", {}).get("title") or getattr(self, "movie_stub", {}).get("name")
            if m_title:
                from . import api
                filtered_torrents = [
                    t for t in filtered_torrents
                    if self._movie_verdict(t, m_title) != api.MATCH_MISMATCH
                ]

        filtered_torrents = self._apply_audio_filter(filtered_torrents)

        if not filtered_torrents:
            self.current_t_list = []
            self.selected_torrent = None
            self.quality_row_box.set_visible(True)
            self.quality_button_box.set_visible(False)
            if hasattr(self, 'row3_box'): self.row3_box.set_visible(True)
            if sel_s is not None and sel_e is not None and getattr(self, '_fetching_streams', False):
                empty_msg = f"Searching streams for S{sel_s}E{sel_e}..."
            elif sel_s is not None and sel_e is not None:
                empty_msg = _("No streams available for selected episode")
            else:
                empty_msg = "No streams available for selected source filter"
            self.file_dropdown.set_model(Gtk.StringList.new([empty_msg]))
            self.file_dropdown.set_selected(0)
            self.render_streams_list()
            return

        self.quality_row_box.set_visible(True)
        self.quality_button_box.set_visible(True)
        if hasattr(self, 'row3_box'): self.row3_box.set_visible(True)
        if hasattr(self, 'search_online_btn'):
            self.search_online_btn.set_visible(True)
            self.search_online_btn.remove_css_class("suggested-action")
        
        quality_groups = {"All": list(filtered_torrents), "4K": [], "1080p": [], "720p": [], "More": []}
        for t in filtered_torrents:
            q_norm = _normalize_stream_quality(t)
            if q_norm in quality_groups and q_norm != "All":
                quality_groups[q_norm].append(t)
            else:
                quality_groups["More"].append(t)
            
        self.quality_buttons = []
        while child := self.quality_button_box.get_first_child():
            self.quality_button_box.remove(child)

        pref_prov = getattr(self, 'preferred_direct_provider', None)
        rem_st = self._pinned_stream()

        title_lang = self._title_audio_language()

        # Each batch of a search re-sorts every stream, and a stream sits in
        # two groups ("All" and its quality); a key costs ~0.1 ms (it checks
        # the stream against every provider in the priority list), so the
        # keys are kept per stream while what they depend on is unchanged.
        from . import app_prefs
        sort_ctx = (sel_s, sel_e, ep_t, pref_prov, repr(rem_st), title_lang,
                    repr(app_prefs.effective_provider_priority()), repr(app_prefs.quality_order()),
                    repr(app_prefs.addon_rank_map()),
                    repr([(k, app_prefs.get(k)) for k in (
                        "stream_prefer_direct", "stream_preferred_max_size_gb",
                        "stream_sort_by_addon_priority", "stream_healthy_seed_threshold")]))
        cache = getattr(self, "_stream_sort_cache", None)
        if not cache or cache.get("ctx") != sort_ctx:
            cache = self._stream_sort_cache = {"ctx": sort_ctx, "keys": {}}
        sort_keys = cache["keys"]

        def _stream_sort_key_all(t):
            hit = sort_keys.get(id(t))
            if hit is not None and hit[0] is t:
                return hit[1]
            key = stream_sort_key_all(t, sel_s=sel_s, sel_e=sel_e, ep_t=ep_t, pref_prov=pref_prov, rem_st=rem_st, title_lang=title_lang)
            # The stream is kept with its key so its id cannot be reused.
            sort_keys[id(t)] = (t, key)
            return key

        for q_label in ["All", "4K", "1080p", "720p", "More"]:
            if quality_groups[q_label]:
                quality_groups[q_label].sort(key=_stream_sort_key_all, reverse=True)

        def update_file_dropdown_ui(t_list):
            if not t_list:
                self.file_dropdown.set_model(Gtk.StringList.new(["No working streams"]))
                self.selected_torrent = None
                self.render_streams_list()
                return
            strings = []
            for t in t_list:
                addons_str = ", ".join(t.get("addon_names", []))
                addons_suffix = f" [{addons_str}]" if addons_str else ""
                
                raw_title = t.get('stream_title', '').strip() or t.get('size', 'Unknown Size')
                
                ping_status = t.get('ping_status')
                status_prefix = ""
                if ping_status is True:
                    status_prefix = "✅ "
                elif ping_status is False:
                    status_prefix = "⛔ "
                    
                lines = [line.strip() for line in raw_title.splitlines() if line.strip()]
                seed_str = f" ({t.get('seeders', 0)} seeds)" if not t.get('is_http') and t.get('seeders', 0) > 0 else ""
                suffix = f"{seed_str}{addons_suffix}"
                
                if lines:
                    lines[0] = f"{status_prefix}{lines[0]}{suffix}"
                    full_item_str = "\n".join(lines)
                else:
                    full_item_str = f"{status_prefix}{raw_title}{suffix}"
                strings.append(full_item_str)
            selected_idx = 0
            curr_sel = getattr(self, 'selected_torrent', None) or getattr(self, 'remembered_working_stream', None)
            if curr_sel:
                from . import api
                if sel_s is not None and sel_e is not None:
                    if api.match_stream_to_episode(curr_sel, sel_s, sel_e, ep_t) == api.MATCH_MISMATCH:
                        curr_sel = None
                else:
                    m_title = getattr(self, "movie_details", {}).get("title") or getattr(self, "movie_stub", {}).get("title") or getattr(self, "movie_stub", {}).get("name")
                    if m_title and self._movie_verdict(curr_sel, m_title) == api.MATCH_MISMATCH:
                        curr_sel = None
            user_explicit = getattr(self, '_user_explicitly_selected_stream', False)
            if curr_sel and t_list:
                matched_idx = _find_stream_index_exact(curr_sel, t_list)
                if matched_idx >= 0:
                    selected_idx = matched_idx
                else:
                    selected_idx = 0
            else:
                selected_idx = 0
                
            self._programmatic_dropdown_switch = True
            try:
                self.file_dropdown.set_model(Gtk.StringList.new(strings))
                self.file_dropdown.set_selected(selected_idx)
                if t_list and selected_idx < len(t_list):
                    self.selected_torrent = t_list[selected_idx]
            finally:
                self._programmatic_dropdown_switch = False
            self.render_streams_list()
            
        def on_quality_btn_clicked(btn, t_list):
            self.current_t_list = t_list
            self._user_interacted_dropdown = False
            update_file_dropdown_ui(t_list)
            
        target_btn = None
        target_t_list = None
        
        # Preferences > Quality Priority order, after All.
        from . import app_prefs
        base_order = ["All"] + [q for q in app_prefs.quality_order() if q in quality_groups]
        btn_by_label = {}
        
        self._programmatic_quality_switch = True
        try:
            first_quality_btn = None
            for q_label in base_order:
                t_list = quality_groups[q_label]
                if t_list:
                    btn = Gtk.ToggleButton(label=q_label)
                    btn.set_size_request(-1, 32)
                    if first_quality_btn is None:
                        first_quality_btn = btn
                    else:
                        btn.set_group(first_quality_btn)
                    
                    def make_click_cb(b, label, tl):
                        def cb(*args):
                            if b.get_active():
                                is_prog = getattr(self, "_programmatic_quality_switch", False)
                                if not is_prog:
                                    # Only the user's pick: the page's own
                                    # (preferred) choice is a view.
                                    self.user_selected_quality = label
                                    self._quality_user_picked = True
                                    if hasattr(self, 'window') and self.window:
                                        self.window.user_selected_quality = label
                                if not is_prog:
                                    from . import database
                                    item_id = self.movie_stub.get("alias_ids") or self.movie_stub.get("id") or self.movie_stub.get("imdb_id")
                                    primary_id = item_id[0] if isinstance(item_id, list) else item_id
                                    # Only a resolution the user clicks is
                                    # remembered, and only for this title.
                                    if primary_id:
                                        database.set_settings_batch({f"quality_filter_{primary_id}": label})
                                on_quality_btn_clicked(b, tl)
                        return cb
                        
                    btn.connect("toggled", make_click_cb(btn, q_label, t_list))
                    self.quality_buttons.append(btn)
                    self.quality_button_box.append(btn)
                    btn_by_label[q_label] = (btn, t_list)

            # Determine which quality button should be active:
            user_choice = getattr(self, 'user_selected_quality', None)
            if user_choice:
                user_choice = _normalize_stream_quality(user_choice)

            picked = getattr(self, '_quality_user_picked', False)
            preferred = next((q for q in base_order[1:] if q in btn_by_label), None)
            if picked and user_choice and user_choice in btn_by_label:
                target_btn, target_t_list = btn_by_label[user_choice]
            elif preferred:
                # Not picked on this page (or for this title): the first
                # resolution of Preferences > Quality Priority found.
                target_btn, target_t_list = btn_by_label[preferred]
            elif "All" in btn_by_label:
                target_btn, target_t_list = btn_by_label["All"]

            # Fallback if still not chosen:
            if not target_btn:
                for q in base_order:
                    if q in btn_by_label:
                        target_btn, target_t_list = btn_by_label[q]
                        break

            # If remembered working stream exists, match it inside target_t_list for selection
            if getattr(self, "remembered_working_stream", None) and target_t_list:
                idx = _find_stream_index_exact(self.remembered_working_stream, target_t_list)
                if idx >= 0:
                    self.selected_torrent = target_t_list[idx]

            if target_btn and target_t_list:
                if not target_btn.get_active():
                    target_btn.set_active(True)
                else:
                    on_quality_btn_clicked(target_btn, target_t_list)
        finally:
            self._programmatic_quality_switch = False

    EPISODE_WAIT_SECONDS = 30

    def _wait_for_episode_then_play(self):
        """Hold a Play click until the series' episode list picks an episode."""
        if getattr(self, "_play_when_episode_ready", False):
            return
        self._play_when_episode_ready = True
        playback_trace("waiting for episode list before playing")
        btn = getattr(self, "continue_btn", None)
        if btn is not None:
            btn.set_sensitive(False)
        label = getattr(self, "continue_label", None)
        if label is not None:
            label.set_text(_("Loading episodes…"))

        def _give_up():
            if not getattr(self, "_play_when_episode_ready", False):
                return False
            self._play_when_episode_ready = False
            if btn is not None:
                btn.set_sensitive(True)
            if hasattr(self, "update_continue_btn"):
                self.update_continue_btn()
            if hasattr(self, "progress_label") and self.progress_label:
                self.progress_label.set_text(_("Episodes could not be loaded."))
            return False

        GLib.timeout_add_seconds(self.EPISODE_WAIT_SECONDS, _give_up)

    def _play_pending_episode(self):
        """Run a held Play click once an episode is selected (series build)."""
        if not getattr(self, "_play_when_episode_ready", False):
            return
        if getattr(self, "selected_season", None) is None or getattr(self, "selected_episode", None) is None:
            return
        self._play_when_episode_ready = False
        btn = getattr(self, "continue_btn", None)
        if btn is not None:
            btn.set_sensitive(True)
        if not self._is_current_details_page():
            return
        playback_trace("episode resolved, playing held click",
                       f"S{self.selected_season}E{self.selected_episode}")
        GLib.idle_add(self.on_watch_clicked, None)

    def on_watch_clicked(self, btn=None):
        if hasattr(self, "_open_stream_gate"):
            self._open_stream_gate("watch")  # playing needs its streams now
        playback_trace_step("watch clicked", begin_source="watch clicked")
        from . import database, api
        if getattr(self, "_is_content_filtered", False) or (database.is_adult_content_hidden() and (api.is_adult_item(self.movie_stub) or api.is_adult_item(getattr(self, "movie_details", {})) or api.is_content_filtered(self.movie_stub) or api.is_content_filtered(getattr(self, "movie_details", {})))):
            print("[SAFE SEARCH] Playback blocked for filtered content")
            self._lockdown_filtered_content()
            return
        # A series clicked before its episode list loaded has no episode to
        # play yet, and aborting the page work below would also stop that list
        # from ever loading: the player opened on an empty loading screen and
        # stayed there. Wait on the details page; the series build plays the
        # selected episode once it is resolved (_play_pending_episode).
        if (
            self.media_type in ["series", "anime", "tv"]
            and not self.is_channel
            and (getattr(self, "selected_season", None) is None or getattr(self, "selected_episode", None) is None)
        ):
            self._wait_for_episode_then_play()
            return
        # Abort trailer and live check background work, but keep stream discovery running for failover
        if hasattr(self, 'page_abort_event') and self.page_abort_event:
            self.page_abort_event.set()
        if hasattr(self, '_live_check_abort_event') and self._live_check_abort_event:
            self._live_check_abort_event.set()
        if hasattr(self, '_trailer_fast_abort') and self._trailer_fast_abort:
            self._trailer_fast_abort.set()
        if self.window and hasattr(self.window, "_cancel_all_background_fetching"):
            self.window._cancel_all_background_fetching(cancel_streams=False)

        ready_st = getattr(self, 'selected_torrent', None) or getattr(self, 'remembered_working_stream', None)
        if ready_st and isinstance(ready_st, dict):
            st_url = ready_st.get("url") or ready_st.get("magnet")
            if st_url:
                from . import api
                st_saved = ready_st.get("saved_at") or ready_st.get("created_at") or ready_st.get("timestamp")
                if api.is_provider_in_cooldown(st_url) or api.is_stream_url_expired(st_url, buffer_seconds=30, saved_at=st_saved):
                    ready_st = None
            # A remembered stream in a lower resolution than the user's first
            # choice is not played before the stream list is in: a 1080p one
            # may be there. A stream the user picked by hand is always ready.
            # Continue plays the remembered link whatever its quality, and so
            # does a stream the user picked by hand last time.
            if (ready_st is not None and not getattr(self, '_user_explicitly_selected_stream', False)
                    and getattr(self, "_play_mode", None) != "remembered"
                    and not is_user_picked_stream(ready_st)
                    and not is_first_choice_quality(ready_st)):
                ready_st = None
        # If streams have not populated yet and no stream is ready, wait for streams to populate and auto-play
        if not getattr(self, 'torrents', None) and not ready_st:
            media_title = self.movie_stub.get("name") or self.movie_stub.get("title", "Unknown Title")
            self._auto_play_on_streams_loaded = True
            if hasattr(self, 'progress_label') and self.progress_label:
                self.progress_label.set_text(_("Loading streams to play..."))
            if self.window:
                self.window.show_player_loading(_("Loading streams to play..."), media_title)
            playback_trace("waiting for streams (auto-play armed)")
            if not getattr(self, '_fetching_streams', False):
                self.fetch_torrents_async(force=False)

            current_gen = getattr(self, '_fetch_gen', 0)
            def _fallback_wait_check():
                if not self._is_current_details_page() or getattr(self, '_fetch_gen', 0) != current_gen:
                    return False
                if getattr(self, '_auto_play_on_streams_loaded', False):
                    if getattr(self, 'torrents', None):
                        self._auto_play_on_streams_loaded = False
                        playback_trace("fallback auto-play from wait check", f"cards={len(self.torrents)}")
                        GLib.idle_add(self.on_watch_clicked, None)
                    elif not getattr(self, '_fetching_streams', False):
                        self._auto_play_on_streams_loaded = False
                        if self.window:
                            self.window._return_from_empty_player()
                        if hasattr(self, 'progress_label') and self.progress_label:
                            self.progress_label.set_text(_("No streams available."))
                return False
            GLib.timeout_add(3000, _fallback_wait_check)
            return

        sel_prov_name = "All Providers"
        if hasattr(self, 'provider_dropdown'):
            model = self.provider_dropdown.get_model()
            sel_idx = self.provider_dropdown.get_selected()
            if model and sel_idx != Gtk.INVALID_LIST_POSITION and sel_idx < model.get_n_items():
                sel_prov_name = model.get_string(sel_idx)
        source_idx = getattr(self, 'source_idx', 0)

        sel_s = getattr(self, 'selected_season', None) if self.media_type in ["series", "anime", "tv"] and not self.is_channel else None
        sel_e = getattr(self, 'selected_episode', None) if self.media_type in ["series", "anime", "tv"] and not self.is_channel else None
        sel_v = getattr(self, 'selected_video', None)
        ep_t = (sel_v.get("title") or sel_v.get("name")) if isinstance(sel_v, dict) else None
        m_title = getattr(self, "movie_details", {}).get("title") or getattr(self, "movie_stub", {}).get("title") or getattr(self, "movie_stub", {}).get("name")

        from . import api

        def _is_this_item(t):
            if sel_s is not None and sel_e is not None:
                return api.match_stream_to_episode(t, sel_s, sel_e, ep_t) != api.MATCH_MISMATCH
            return not m_title or self._movie_verdict(t, m_title) != api.MATCH_MISMATCH

        # Play picks from every stream found for this movie/episode, not the
        # rows the list shows: the quality chip is a view. The provider
        # dropdown and the stream-type chip still apply. Direct plays direct
        # links only; All and Torrents may fall back to the other type.
        found = [t for t in (getattr(self, 'torrents', None) or []) if isinstance(t, dict)]
        found_ids = {id(t) for t in found}
        found += [t for t in (getattr(self, 'current_t_list', None) or [])
                  if isinstance(t, dict) and id(t) not in found_ids]
        item_streams = [t for t in found if _is_this_item(t)]
        if sel_prov_name != "All Providers":
            item_streams = [t for t in item_streams if _stream_matches_provider(t, sel_prov_name)]
        audio = getattr(self, 'selected_audio_filter', None)
        if audio is not None and getattr(self, '_audio_filter_user_set', False):
            # A language the page chose itself is a view: Play already ranks
            # by Preferences > Audio Languages and may fail over to the next.
            # The audio dropdown's language, while any stream has it.
            from .media_languages import stream_audio_filter_keys
            title_lang = self._title_audio_language()
            in_audio = [t for t in item_streams if audio in stream_audio_filter_keys(t, title_lang)]
            item_streams = in_audio or item_streams
        t_list = [t for t in item_streams if play_rank_allows(t, source_idx)]
        raw_t_list = t_list

        user_explicit = getattr(self, '_user_explicitly_selected_stream', False)
        selected = getattr(self, 'selected_torrent', None)
        if selected and not user_explicit and not _is_this_item(selected):
            selected = None
            self.selected_torrent = None

        play_mode = getattr(self, "_play_mode", None)
        rem_before = getattr(self, "remembered_working_stream", None)
        remembered_pick = (
            self._remembered_stream_to_continue(t_list, raw_t_list)
            if not user_explicit and play_mode == "remembered" else None
        )
        if (play_mode == "remembered" and not user_explicit and not remembered_pick
                and isinstance(rem_before, dict) and getattr(self, '_fetching_streams', False)):
            # Continue after a restart: the saved link has expired and its
            # fresh copy has not arrived yet. Wait for it instead of playing
            # whatever ranks best among the streams in so far.
            media_title = self.movie_stub.get("name") or self.movie_stub.get("title", "Unknown Title")
            self._auto_play_on_streams_loaded = True
            if hasattr(self, 'progress_label') and self.progress_label:
                self.progress_label.set_text(_("Loading streams to play..."))
            if self.window:
                self.window.show_player_loading(_("Loading streams to play..."), media_title)
            playback_trace("waiting for the remembered stream")
            return
        # Play Best Stream follows the ranking rules alone.
        rank_rem = None if play_mode == "rules" else getattr(self, 'remembered_working_stream', None)
        pref_prov = getattr(self, 'preferred_direct_provider', None)

        title_lang = self._title_audio_language()

        def _play_key(t):
            return play_rank_key(t, source_idx, sel_s=sel_s, sel_e=sel_e, ep_t=ep_t, pref_prov=pref_prov, rem_st=rank_rem, title_lang=title_lang)

        if user_explicit and selected:
            self.remembered_working_stream = self.selected_torrent
        elif remembered_pick:
            # Continue: the link that last played, not a re-ranked pick.
            self.selected_torrent = remembered_pick
        else:
            ready_ok = isinstance(ready_st, dict) and play_rank_allows(ready_st, source_idx)
            if (getattr(self, '_fetching_streams', False) and not ready_ok
                    and play_should_wait_for_type(item_streams, source_idx)):
                # Nothing of the type the chip prefers yet (e.g. only torrents
                # under Direct, or under All with Prefer Direct Links). Keep
                # waiting while the search runs; a torrent is only the
                # fallback once it ends without a direct link.
                media_title = self.movie_stub.get("name") or self.movie_stub.get("title", "Unknown Title")
                self._auto_play_on_streams_loaded = True
                if hasattr(self, 'progress_label') and self.progress_label:
                    self.progress_label.set_text(_("Loading streams to play..."))
                if self.window:
                    self.window.show_player_loading(_("Loading streams to play..."), media_title)
                playback_trace("waiting for streams (auto-play armed)",
                               f"cards={len(item_streams)} none of the preferred type yet")
                return
            if (getattr(self, '_fetching_streams', False) and not ready_ok
                    and self._play_waits_for_id_stream(item_streams)):
                # Search order: streams found by IMDb/TMDB ID first, then in
                # a provider's own catalog, then by title. Only catalog or
                # title results are in so far: hold them a moment for an
                # ID-based provider (the opened card's own provider counts
                # as one), then play the best found.
                media_title = self.movie_stub.get("name") or self.movie_stub.get("title", "Unknown Title")
                self._auto_play_on_streams_loaded = True
                if hasattr(self, 'progress_label') and self.progress_label:
                    self.progress_label.set_text(_("Loading streams to play..."))
                if self.window:
                    self.window.show_player_loading(_("Loading streams to play..."), media_title)
                playback_trace("waiting for streams (auto-play armed)",
                               f"cards={len(item_streams)} no ID-based stream yet")
                return
            if t_list:
                self.selected_torrent = max(t_list, key=_play_key)
            elif ready_ok:
                self.selected_torrent = ready_st
            elif item_streams and not getattr(self, '_fetching_streams', False):
                # The search is over and nothing passes the Direct chip.
                playback_trace("no stream matches the active filter")
                if self.window:
                    self.window._return_from_empty_player()
                    if hasattr(self.window, '_show_toast'):
                        self.window._show_toast(_("No streams match active filter."))
                return
            else:
                self.selected_torrent = None

        if not getattr(self, 'selected_torrent', None):
            if getattr(self, '_fetching_streams', False):
                media_title = self.movie_stub.get("name") or self.movie_stub.get("title", "Unknown Title")
                self._auto_play_on_streams_loaded = True
                if hasattr(self, 'progress_label') and self.progress_label:
                    self.progress_label.set_text(_("Loading streams to play..."))
                if self.window:
                    self.window.show_player_loading(_("Loading streams to play..."), media_title)
                return
            if self.window:
                self.window._return_from_empty_player()
                if hasattr(self.window, '_show_toast'):
                    self.window._show_toast(_("No playable stream available."))
            return

        playback_trace("stream chosen", str(self.selected_torrent.get("title") or self.selected_torrent.get("name") or "")[:80])
        # A stream counts as the user's pick when chosen in the list now, or
        # when any play (Continue, hover Play, ...) lands on the stream that
        # was chosen by hand before: that keeps the flag across plays.
        self._stream_user_picked = bool(
            user_explicit
            or (is_user_picked_stream(rem_before) and _streams_match(self.selected_torrent, rem_before))
        )
        self._play_mode = None

        # Remember the stream and playback preferences without making the Play
        # click wait for several fsync-backed JSON database writes.
        from . import database
        primary_id = (
            getattr(self, "movie_details", {}).get("imdb_id")
            or getattr(self, "movie_details", {}).get("id")
            or self.movie_stub.get("imdb_id")
            or self.movie_stub.get("id")
        )
        self.remembered_working_stream = self.selected_torrent
        stream_snapshot = dict(self.selected_torrent)
        if getattr(self, "_stream_user_picked", False):
            stream_snapshot["user_picked"] = True
        else:
            stream_snapshot.pop("user_picked", None)
        stream_season = getattr(self, "selected_season", None)
        stream_episode = getattr(self, "selected_episode", None)
        prefs_to_save = []

        # Remember stream provider for subsequent episodes
        selected_bg = self.selected_torrent.get("binge_group") or (self.selected_torrent.get("behaviorHints") or {}).get("bingeGroup")
        if selected_bg and selected_bg != "trailer":
            self.active_binge_group = selected_bg
            if self.window:
                self.window.active_binge_group = selected_bg
            if primary_id:
                prefs_to_save.append((f"active_binge_group_{primary_id}", selected_bg))

        addon_names = self.selected_torrent.get("addon_names", [])
        prov = addon_names[0] if addon_names else self.selected_torrent.get("addon_name")
        if prov:
            if self.selected_torrent.get("is_http"):
                self.preferred_direct_provider = prov
                if self.window:
                    self.window.preferred_direct_provider = prov
                if primary_id:
                    prefs_to_save.append((f"preferred_direct_provider_{primary_id}", prov))
                prefs_to_save.append(("last_direct_provider", prov))
            if self.window:
                self.window.preferred_provider = prov
            self.preferred_provider = prov
            if primary_id:
                prefs_to_save.append((f"preferred_provider_{primary_id}", prov))
            prefs_to_save.append(("last_provider", prov))

        # The played stream's quality is not saved as a preference: one 720p
        # pick or failover would otherwise filter later plays to 720p.

        def _persist_playback_preferences():
            database.save_playback_preferences(
                primary_id,
                stream_season,
                stream_episode,
                stream_snapshot,
                dict(prefs_to_save),
            )

        threading.Thread(
            target=_persist_playback_preferences,
            daemon=True,
            name="PlaybackPreferenceSave",
        ).start()

        media_title = self.movie_stub.get("name") or self.movie_stub.get("title", "Unknown Title")
        if self.media_type in ["series", "anime", "tv"] and not self.is_channel and getattr(self, "selected_season", None) is not None:
            try:
                s_int = int(self.selected_season)
                e_int = int(self.selected_episode)
                media_title = f"{media_title} (S{s_int:02d}E{e_int:02d})"
            except (ValueError, TypeError):
                media_title = f"{media_title} (S{self.selected_season}E{self.selected_episode})"
            
        if self.selected_torrent.get("is_external") or (self.selected_torrent.get("url") and any(d in str(self.selected_torrent.get("url")).lower() for d in ["vidfast.pro", "vidfast.vc", "vidsrc.", "embed"])):
            if self.window:
                self.window._show_toast(_("Web page streams cannot be played."))
            return

        # Fail over in the same order Play picks in: under the selected chip
        # (Direct: direct links only; All: direct links, then torrents;
        # Torrents: torrents, then direct links), then the Preferences order
        # of audio language and resolution. t_list already holds only this
        # item's streams that the chip and provider dropdown allow.
        cand_pool = list(t_list)

        sel_ident = _stream_identity(self.selected_torrent)
        candidates = []
        seen_identities = {sel_ident} if sel_ident and sel_ident[0] != "object" else set()
        from . import api
        for t in cand_pool:
            t_ident = _stream_identity(t)
            if t_ident and t_ident[0] != "object":
                if t_ident in seen_identities:
                    continue
                seen_identities.add(t_ident)
            elif _streams_match(t, self.selected_torrent) or any(_streams_match(t, c) for c in candidates):
                continue
            if sel_s is not None and sel_e is not None:
                if api.match_stream_to_episode(t, sel_s, sel_e, ep_t) == api.MATCH_MISMATCH:
                    continue
            else:
                m_title = getattr(self, "movie_details", {}).get("title") or getattr(self, "movie_stub", {}).get("title") or getattr(self, "movie_stub", {}).get("name") or media_title
                if m_title and self._movie_verdict(t, m_title) == api.MATCH_MISMATCH:
                    continue
            candidates.append(t)

        candidates.sort(key=_play_key, reverse=True)

        queue = [self.selected_torrent] + candidates
        init_idx = 0

        # Subtitle fetching is handled by play_stream_with_failover — do NOT call it here too
        if self.window and hasattr(self.window, 'play_stream_with_failover'):
            imdb_id = (
                getattr(self, "movie_details", {}).get("imdb_id")
                or getattr(self, "movie_details", {}).get("id")
                or self.movie_stub.get("imdb_id")
                or self.movie_stub.get("id")
            )
            req_media_type = self.media_type
            if self.is_collection or str(imdb_id).startswith("ctmdb.") or self.is_channel:
                sel_v = getattr(self, 'selected_video', None)
                if sel_v and isinstance(sel_v, dict) and sel_v.get("id"):
                    imdb_id = sel_v.get("id")
                    if not self.is_channel:
                        req_media_type = "movie"
                    v_title = sel_v.get("title") or sel_v.get("name")
                    if v_title:
                        media_title = v_title
            stream_subs = self.selected_torrent.get("subtitles") if hasattr(self, "selected_torrent") and isinstance(self.selected_torrent, dict) else None
            playback_trace("failover queue ready", f"{len(queue)} streams")
            self.window.play_stream_with_failover(
                queue,
                initial_index=init_idx,
                title=media_title,
                previous_page="details",
                season=getattr(self, "selected_season", None),
                episode=getattr(self, "selected_episode", None),
                imdb_id=imdb_id,
                media_type=req_media_type,
                stream_subtitles=stream_subs,
                source_idx=source_idx,
                title_lang=self._title_audio_language(),
            )
        else:
            torrent = self.selected_torrent
            magnet = torrent.get("url") or torrent.get("magnet")
            sources = torrent.get("sources") if isinstance(torrent, dict) else None
            if not magnet and torrent.get("hash"):
                from . import api
                t_name = torrent.get("stream_title") or torrent.get("filename") or torrent.get("name") or torrent.get("title") or self.movie_stub.get("title", "")
                magnet = api.build_magnet(torrent.get("hash"), t_name, sources=sources)
            elif magnet and sources:
                from . import api
                magnet = api.add_trackers_to_magnet(magnet, sources=sources)
            file_index = torrent.get("file_index")
            self._start_streaming(magnet, file_index)

    def _download_stream_item(self, torrent):
        if not torrent: return
        if hasattr(self, 'stream_abort_event') and self.stream_abort_event:
            self.stream_abort_event.set()
        self._fetching_streams = False
        if hasattr(self, '_set_provider_spinner_active'):
            try: self._set_provider_spinner_active(False)
            except Exception: pass
        if self.window and hasattr(self.window, "_cancel_all_background_fetching"):
            self.window._cancel_all_background_fetching()

        url = torrent.get("url") or torrent.get("magnet")
        sources = torrent.get("sources") if isinstance(torrent, dict) else None
        if not url and torrent.get("hash"):
            from . import api
            t_name = torrent.get("stream_title") or torrent.get("filename") or torrent.get("name") or torrent.get("title") or self.movie_stub.get("title", "")
            url = api.build_magnet(torrent.get("hash"), t_name, sources=sources)
        elif url and sources:
            from . import api
            url = api.add_trackers_to_magnet(url, sources=sources)
            
        if not url:
            return

        media_title = (
            getattr(self, "movie_details", {}).get("title")
            or self.movie_stub.get("title")
            or self.movie_stub.get("name")
            or "video"
        )
        season = getattr(self, "selected_season", None)
        if season is None:
            season = self.movie_stub.get("season")
        episode = getattr(self, "selected_episode", None)
        if episode is None:
            episode = self.movie_stub.get("episode")

        if season is not None and episode is not None:
            try:
                clean_title = f"{media_title} S{int(season):02d}E{int(episode):02d}"
            except (ValueError, TypeError):
                clean_title = f"{media_title} S{season}E{episode}"
        else:
            clean_title = media_title

        from . import api
        headers = api.extract_stream_headers(torrent, url=url)
        bh = torrent.get("behaviorHints", {}) if isinstance(torrent, dict) else {}
        is_direct_http = torrent.get("is_http") or (isinstance(url, str) and url.startswith(("http://", "https://")))
        is_external = bool(
            torrent.get("is_external")
            or torrent.get("externalUrl")
            or (isinstance(url, str) and any(d in url.lower() for d in ["vidfast.pro", "vidfast.vc", "vidsrc.", "embed"]))
        )

        if is_direct_http and not is_external:
            from . import http_downloader
            item_id = self.movie_stub.get("id") or self.movie_stub.get("imdb_id") if hasattr(self, "movie_stub") and isinstance(self.movie_stub, dict) else None
            http_downloader.start_http_download(
                url,
                torrent=torrent,
                headers=headers,
                clean_title=clean_title,
                item_id=item_id,
                media_type=self.media_type,
                season=season,
                episode=episode,
                window=self.window if hasattr(self, "window") else self,
            )
            return

        if is_external:
            if self.window and hasattr(self.window, "_show_toast"):
                self.window._show_toast(_("Web page streams cannot be downloaded."))
            return

        # Handle torrent streams via PopcornBox's background torrent downloader
        from .libtorrent_stream import info_hash_from_magnet
        from . import player, database

        info_hash = info_hash_from_magnet(url) if url else None
        if info_hash:
            file_index = torrent.get("file_index")
            item_id = self.movie_stub.get("id") or self.movie_stub.get("imdb_id")
            media_type = self.media_type
            t_name = clean_title or torrent.get("stream_title") or torrent.get("name") or "Torrent Download"

            database.add_download(info_hash, t_name, url, file_index, item_id, media_type, season, episode, is_download_only=True)
            player.download_magnet_background(url, file_index, item_id, media_type, season, episode)
            if self.window and hasattr(self.window, "_show_toast"):
                self.window._show_toast(_(f"Downloading {t_name} in background..."), timeout=6)
            elif hasattr(self, 'progress_label') and self.progress_label:
                self.progress_label.set_text(f"Downloading {t_name} in background...")
            return

        try:
            open_uri(url, self.window)
        except Exception as e:
            print("Open URL error:", e)
        if hasattr(self, 'progress_label') and self.progress_label:
            self.progress_label.set_text("Opening stream URL...")

    def _download_http_stream(self, url, torrent, headers, clean_title=None):
        """Download a direct HTTP stream to the sandboxed downloads area."""
        from . import http_downloader
        item_id = self.movie_stub.get("id") or self.movie_stub.get("imdb_id") if hasattr(self, "movie_stub") and isinstance(self.movie_stub, dict) else None
        media_type = getattr(self, "media_type", None)
        season = getattr(self, "selected_season", None)
        episode = getattr(self, "selected_episode", None)
        return http_downloader.start_http_download(
            url,
            torrent=torrent,
            headers=headers,
            clean_title=clean_title,
            item_id=item_id,
            media_type=media_type,
            season=season,
            episode=episode,
            window=self.window if hasattr(self, "window") else self,
        )

    def _copy_stream_url(self, torrent):
        if not torrent: return
        url = torrent.get("url") or torrent.get("magnet")
        sources = torrent.get("sources") if isinstance(torrent, dict) else None
        if not url and torrent.get("hash"):
            from . import api
            t_name = torrent.get("stream_title") or torrent.get("filename") or torrent.get("name") or torrent.get("title") or self.movie_stub.get("title", "")
            url = api.build_magnet(torrent.get("hash"), t_name, sources=sources)
        elif url and sources:
            from . import api
            url = api.add_trackers_to_magnet(url, sources=sources)
            
        if url:
            try:
                display = Gdk.Display.get_default()
                clipboard = display.get_clipboard()
                clipboard.set(url)
                
                toast = Adw.Toast.new("Stream URL copied to clipboard")
                toast.set_timeout(2)
                if hasattr(self.window, 'toast_overlay'):
                    self.window.toast_overlay.add_toast(toast)
                elif hasattr(self, 'toast_overlay'):
                    self.toast_overlay.add_toast(toast)
            except Exception as e:
                print("Copy stream URL error:", e)

    def on_download_clicked(self, btn=None):
        t_list = getattr(self, 'current_t_list', []) or []
        if not getattr(self, 'selected_torrent', None):
            if t_list:
                self.selected_torrent = t_list[0]
            else:
                if hasattr(self, 'progress_label') and self.progress_label:
                    self.progress_label.set_text("Please select a stream first.")
                return

        self._download_stream_item(self.selected_torrent)

    def _start_streaming(self, magnet, file_index):
        if not magnet: return
        playback_trace_step("streaming selected stream", begin_source="stream row click")
        if hasattr(self, 'stream_abort_event') and self.stream_abort_event:
            self.stream_abort_event.set()
        self._fetching_streams = False
        if hasattr(self, '_set_provider_spinner_active'):
            try: self._set_provider_spinner_active(False)
            except Exception: pass
        if self.window and hasattr(self.window, "_cancel_all_background_fetching"):
            self.window._cancel_all_background_fetching()
        
        media_title = self.movie_stub.get("name") or self.movie_stub.get("title", "Unknown Title")
        if self.media_type in ["series", "anime", "tv"] and not self.is_channel and getattr(self, "selected_season", None) is not None:
            try:
                s_int = int(self.selected_season)
                e_int = int(self.selected_episode)
                media_title = f"{media_title} (S{s_int:02d}E{e_int:02d})"
            except (ValueError, TypeError):
                media_title = f"{media_title} (S{self.selected_season}E{self.selected_episode})"
            
        from . import database
        primary_id = (
            getattr(self, "movie_details", {}).get("imdb_id")
            or getattr(self, "movie_details", {}).get("id")
            or self.movie_stub.get("imdb_id")
            or self.movie_stub.get("id")
        )
        season = getattr(self, "selected_season", None)
        episode = getattr(self, "selected_episode", None)
        st_obj = dict(self.selected_torrent) if getattr(self, "selected_torrent", None) else {
            "magnet": magnet,
            "url": magnet,
            "file_index": file_index,
            "title": media_title,
            "stream_title": media_title,
        }
        # Continue replays a stream the user picked by hand whatever its
        # resolution; an automatic pick only by the ranking rules.
        if getattr(self, "_stream_user_picked", False):
            st_obj["user_picked"] = True
        else:
            st_obj.pop("user_picked", None)
        # Check if the stream is a trailer (from Streailer, YouTube, or labeled as trailer)
        is_trailer = False
        if st_obj:
            if st_obj.get("ytId") or st_obj.get("behaviorHints", {}).get("bingeGroup") == "trailer":
                is_trailer = True
            if any("trailer" in str(a).lower() or "streailer" in str(a).lower() for a in st_obj.get("addon_names", [])):
                is_trailer = True
            if any(k in str(st_obj.get("title", "")).lower() or k in str(st_obj.get("name", "")).lower() or k in str(st_obj.get("stream_title", "")).lower() for k in ["🎬 trailer", "trailer"]):
                is_trailer = True
            if "youtube.com" in str(magnet).lower() or "youtu.be" in str(magnet).lower():
                is_trailer = True
            if is_youtube_full_video(st_obj):
                # A full movie or episode on YouTube (the YouTube plugin).
                is_trailer = False

        if not is_trailer:
            database.save_working_stream(primary_id, season, episode, st_obj)
            playback_trace("saved working stream (sync)")
            self.remembered_working_stream = st_obj

            if self.window:
                import time
                details = getattr(self, "movie_details", {}) or {}
                cover = details.get("medium_cover_image") or self.movie_stub.get("medium_cover_image") or details.get("poster") or self.movie_stub.get("poster")
                self.window._current_playing_item = {
                    "id": primary_id,
                    "imdb_id": primary_id,
                    "title": media_title,
                    "type": self.media_type,
                    "medium_cover_image": cover,
                    "season": season,
                    "episode": episode,
                    "magnet": magnet,
                    "file_index": file_index,
                    "stream_title": media_title,
                    "last_watched": int(time.time()),
                    "progress": 0.01,
                    "position": 0.0,
                    "selected_torrent": st_obj,
                    "is_trailer": False,
                }
                # Which plugin's catalog the card came from: reopened from
                # Continue Watching, the page asks that plugin first again.
                catalog_plugin_id = self.movie_stub.get("catalog_plugin_id") or details.get("catalog_plugin_id")
                if catalog_plugin_id:
                    self.window._current_playing_item["catalog_plugin_id"] = catalog_plugin_id
                # Clicking a stream row starts that title from the beginning;
                # do not carry a resume point from an earlier request.
                self.window._pending_seek_position = None
                self.window._request_seek_position = None
                self.window._stream_media_started = False
                database.save_continue_watching(self.window._current_playing_item)
                playback_trace("saved continue watching (sync)")
                self.update_continue_btn()
        elif self.window:
            self.window._current_playing_item = {
                "is_trailer": True,
                "title": media_title,
            }

        if magnet and any(d in magnet.lower() for d in ["vidfast.pro", "vidfast.vc", "vidsrc.", "embed"]):
            if self.window:
                self.window._return_from_empty_player()
                self.window._show_toast(_("Web page streams cannot be played."))
            return

        if not (magnet.startswith("http://") or magnet.startswith("https://")):
            from . import api
            from .libtorrent_stream import info_hash_from_magnet
            hash_val = (self.selected_torrent.get("hash") or self.selected_torrent.get("infoHash")) if isinstance(getattr(self, "selected_torrent", None), dict) else None
            if not hash_val:
                hash_val = info_hash_from_magnet(magnet)
            sources = self.selected_torrent.get("sources") if isinstance(getattr(self, "selected_torrent", None), dict) else None
            if not magnet and hash_val:
                t_name = self.selected_torrent.get("filename") or self.selected_torrent.get("stream_title") or self.selected_torrent.get("name") or self.selected_torrent.get("title") or media_title or ""
                magnet = api.build_magnet(hash_val, t_name, sources=sources)
            elif magnet and sources:
                magnet = api.add_trackers_to_magnet(magnet, sources=sources)

        if magnet.startswith("http://") or magnet.startswith("https://"):
            if self.window:
                self.window.show_player_loading("Opening direct stream...", media_title)
                imdb_id = (
                    getattr(self, "movie_details", {}).get("imdb_id")
                    or getattr(self, "movie_details", {}).get("id")
                    or self.movie_stub.get("imdb_id")
                    or self.movie_stub.get("id")
                )
                season = getattr(self, "selected_season", None)
                episode = getattr(self, "selected_episode", None)
                stream_subs = self.selected_torrent.get("subtitles") if hasattr(self, "selected_torrent") and isinstance(self.selected_torrent, dict) else None

                if not is_trailer and hasattr(self.window, "play_stream_with_failover"):
                    queue = [self.selected_torrent]
                    cand_pool = getattr(self, "torrent_list", []) or []
                    candidates = []
                    from . import api
                    m_title = getattr(self, "movie_details", {}).get("title") or getattr(self, "movie_stub", {}).get("title") or media_title
                    for t in cand_pool:
                        if t == self.selected_torrent or not t.get("is_http"):
                            continue
                        if season is not None and episode is not None:
                            if api.match_stream_to_episode(t, season, episode) == api.MATCH_MISMATCH:
                                continue
                        else:
                            if m_title and self._movie_verdict(t, m_title) == api.MATCH_MISMATCH:
                                continue
                        candidates.append(t)
                    queue.extend(candidates)
                    self.window.play_stream_with_failover(
                        queue,
                        initial_index=0,
                        title=media_title,
                        previous_page="details",
                        season=season,
                        episode=episode,
                        imdb_id=imdb_id,
                        media_type=self.media_type,
                        stream_subtitles=stream_subs,
                        title_lang=self._title_audio_language(),
                    )
                else:
                    if hasattr(self.window, "_pending_subtitle_request") or hasattr(self.window, "fetch_and_add_subtitles"):
                        self.window._pending_subtitle_request = {
                            "imdb_id": imdb_id,
                            "media_type": self.media_type,
                            "season": season,
                            "episode": episode,
                            "stream_subtitles": stream_subs,
                            "stream_title": media_title,
                        }
                        self.window._subtitles_configured_for_file = False
                    from . import api
                    headers = api.extract_stream_headers(self.selected_torrent, url=magnet)
                    self.window._play_stream(magnet, media_title, headers=headers)
        else:
            from . import player
            if self.window:
                self.window.show_player_loading("Fetching metadata...", media_title)
                stream_subs = self.selected_torrent.get("subtitles") if hasattr(self, "selected_torrent") and isinstance(self.selected_torrent, dict) else None
                self.window._pending_subtitle_request = {
                    "imdb_id": self.movie_stub.get("id"),
                    "media_type": self.media_type,
                    "season": getattr(self, "selected_season", None),
                    "episode": getattr(self, "selected_episode", None),
                    "stream_subtitles": stream_subs,
                    "stream_title": media_title,
                }
                self.window._subtitles_configured_for_file = False
                
            def progress_callback(stats):
                url = stats.get("url") if isinstance(stats, dict) else None
                if url and self.window:
                    display_title = media_title
                    if isinstance(stats, dict) and stats.get("filePath"):
                        import os
                        display_title = os.path.basename(stats.get("filePath"))
                    if getattr(self.window, "_current_playing_item", None):
                        self.window._current_playing_item["stream_url"] = url
                    self.window._play_stream(url, display_title)
                    GLib.idle_add(self.update_continue_btn)
                elif isinstance(stats, dict):
                    status_msg = stats.get("status", "Buffering...")
                    if hasattr(self, 'progress_label') and self.progress_label:
                        self.progress_label.set_text(status_msg)
                        
                    if self.window:
                        full_text = self.window.format_stream_stats(stats)
                        self.window.update_player_loading(full_text)
                        
            player.play_magnet(
                magnet,
                progress_callback=progress_callback,
                file_index=file_index,
                item_id=self.movie_stub.get("id"),
                media_type=self.media_type,
                season=getattr(self, "selected_season", None),
                episode=getattr(self, "selected_episode", None)
            )
