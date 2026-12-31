# details_stream_list.py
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

"""The details page's stream list: the summary chips, stream rows, the remembered stream, the streams menu, and the resolution and audio filters."""

from gettext import gettext as _
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk, Pango
from . import live_items
from .window_common import (
    _streams_match,
    _stream_identity,
    _find_stream_index_exact,
    _stream_matches_provider,
    is_torrent_stream,
    is_direct_stream,
    _normalize_stream_quality,
    stream_sort_key_all,
)


class DetailsStreamListMixin:
    """The details page's stream list: the summary chips, stream rows, the remembered stream, the streams menu, and the resolution and audio filters."""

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

    def render_streams_list(self):
        from . import database, api
        if getattr(self, "_is_content_filtered", False) or (database.is_adult_content_hidden() and (api.is_adult_item(self.movie_stub) or api.is_adult_item(getattr(self, "movie_details", {})) or api.is_content_filtered(self.movie_stub) or api.is_content_filtered(getattr(self, "movie_details", {})))):
            self._set_provider_spinner_active(False)
            while child := self.streams_list_box.get_first_child():
                self.streams_list_box.remove(child)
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
                # The "No Streams" pill in the chip row says it; here, why
                # providers that failed had none.
                from . import provider_failures
                empty_message = provider_failures.summary(getattr(self, "_stream_failures", None))
                if not empty_message:
                    return
            else:
                empty_message = _("No streams from {provider}").format(provider=sel_prov_name)
            no_s_lbl = Gtk.Label(label=empty_message)
            no_s_lbl.add_css_class("dim-label")
            no_s_lbl.set_wrap(True)
            no_s_lbl.set_justify(Gtk.Justification.CENTER)
            no_s_lbl.set_margin_top(16)
            self.streams_list_box.append(no_s_lbl)
            return

        catalog_only = self._showing_catalog_only_streams() and not getattr(self, "_fetching_streams", False)
        if not filtered_streams:
            no_s_lbl = Gtk.Label(label=_("No streams match active provider/source filters"))
            no_s_lbl.add_css_class("dim-label")
            no_s_lbl.set_wrap(True)
            no_s_lbl.set_justify(Gtk.Justification.CENTER)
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

            title_lbl = Gtk.Label(label=f"{status_prefix}{raw_title.splitlines()[0] if raw_title else _("Stream")}")
            title_lbl.add_css_class("ep-card-title")
            title_lbl.set_halign(Gtk.Align.START)
            title_lbl.set_wrap(True)
            title_lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            mid_vbox.append(title_lbl)

            meta_parts = []
            if t.get("is_external"):
                meta_parts.append(_("🌐 Web Stream"))
            elif is_direct_stream(t):
                meta_parts.append(_("⚡ Direct Stream"))
            else:
                meta_parts.append(_("🧲 Torrent"))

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
            play_btn.set_tooltip_text(_("Play Stream"))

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
            dl_btn_tooltip = _("Download Direct Stream") if is_direct_stream(t) else _("Download Torrent")
            if is_direct_stream(t) and getattr(self, "is_live", False) is True:
                dl_btn_tooltip = _("Record for 1 hour (change the time in Downloads)")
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

        is_live = getattr(self, "is_live", False) is True

        def sort_key(t):
            key = stream_sort_key_all(t, sel_s=sel_s, sel_e=sel_e, ep_t=ep_t, pref_prov=pref_prov,
                                      rem_st=rem_st, title_lang=title_lang)
            return (*live_items.stream_rank(t), *key) if is_live else key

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
        from .media_languages import (audio_filter_options, audio_filter_label, default_audio_filter,
                                      stream_matches_audio_filter)
        title_lang = self._title_audio_language()
        keys = audio_filter_options(streams, title_lang)
        if not getattr(self, "_audio_filter_user_set", False):
            # Opens on the user's languages the streams have ("Hindi,
            # English"), or the one they have; All Languages without one.
            # A live channel has few streams: all of them are listed.
            self.selected_audio_filter = (
                None if getattr(self, "is_live", False) is True else default_audio_filter(keys))
        sel = getattr(self, "selected_audio_filter", None)
        if sel is not None and sel not in keys:
            if getattr(self, "_fetching_streams", False):
                keys.append(sel)  # its streams may still come
            else:
                sel = self.selected_audio_filter = None
        if hasattr(self, "set_audio_filter_options"):
            self.set_audio_filter_options(keys, [audio_filter_label(k, title_lang, keys) for k in keys])
        if sel is None:
            return streams
        return [t for t in streams if stream_matches_audio_filter(t, sel, title_lang)]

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
                empty_msg = _("Searching streams for S{season}E{episode}...").format(season=sel_s, episode=sel_e)
            elif sel_s is not None and sel_e is not None:
                empty_msg = _("No streams available for selected episode")
            else:
                empty_msg = _("No streams available for selected source filter")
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
        is_live = getattr(self, "is_live", False) is True

        # Each batch of a search re-sorts every stream, and a stream sits in
        # two groups ("All" and its quality); a key costs ~0.1 ms (it checks
        # the stream against every provider in the priority list), so the
        # keys are kept per stream while what they depend on is unchanged.
        from . import app_prefs
        sort_ctx = (is_live, sel_s, sel_e, ep_t, pref_prov, repr(rem_st), title_lang,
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
            if is_live:
                key = (*live_items.stream_rank(t), *key)
            # The stream is kept with its key so its id cannot be reused.
            sort_keys[id(t)] = (t, key)
            return key

        for q_label in ["All", "4K", "1080p", "720p", "More"]:
            if quality_groups[q_label]:
                quality_groups[q_label].sort(key=_stream_sort_key_all, reverse=True)

        def update_file_dropdown_ui(t_list):
            if not t_list:
                self.file_dropdown.set_model(Gtk.StringList.new([_("No working streams")]))
                self.selected_torrent = None
                self.render_streams_list()
                return
            strings = []
            for t in t_list:
                addons_str = ", ".join(t.get("addon_names", []))
                addons_suffix = f" [{addons_str}]" if addons_str else ""
                
                raw_title = t.get('stream_title', '').strip() or t.get('size', _("Unknown Size"))
                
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
                                    self._quality_picked_here = True
                                    if hasattr(self, 'window') and self.window:
                                        self.window.user_selected_quality = label
                                if not is_prog:
                                    from . import database
                                    item_id = self.movie_stub.get("alias_ids") or self.movie_stub.get("id") or self.movie_stub.get("imdb_id")
                                    primary_id = item_id[0] if isinstance(item_id, list) else item_id
                                    # Only a resolution the user clicks is
                                    # remembered, and only for this title.
                                    if primary_id and not is_live:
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
            if is_live:
                # Every resolution of a channel, unless one is picked now.
                picked, preferred = getattr(self, "_quality_picked_here", False), None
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
