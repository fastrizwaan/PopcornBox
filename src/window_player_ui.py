# window_player_ui.py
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

"""Player chrome: fullscreen/OSD visibility, track labels and menus, open dialogs, seek preview, progress bar and chapters."""

import os
import gi
import mpv
import shutil
from typing import cast
from gettext import gettext as _
from urllib.parse import urlparse
import time
from .save_session import (
    save_last_playlist_file,
)
from .utils import (
    logger,
    playback_trace_end,
    format_time,
    idle_add_once,
    timeout_add_once,
    timeout_add_seconds_once,
    display,
    SUB_EXTS,
    CONFIG_DIR,
    LAST_PLAYLIST_FILE,
)
from .playlist import Playlist
from .preferences import settings
import threading
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, Gio, Gdk, GLib, Gtk
from .window_common import (
    gtk_setts,
    is_torrent_stream,
)


class PlayerUiMixin:
    """Player chrome: fullscreen/OSD visibility, track labels and menus, open dialogs, seek preview, progress bar and chapters."""

    def _on_home_window_maximized_changed(self, *_args):
        """Refill Home's Continue Watching row after the viewport grows."""
        def refresh_home_row():
            if (
                hasattr(self, "category_btn_stack")
                and self.category_btn_stack.get_visible_child_name() == "home"
            ):
                self._update_continue_watching_section()
            return False

        GLib.timeout_add(150, refresh_home_row)

    def _set_fs_state(self, _window, _gparam):
        is_fullscreen = self.props.fullscreened

        try:
            if not is_fullscreen:
                self.mpv.fullscreen = is_fullscreen
        except mpv.ShutdownError:
            pass

        if not gtk_setts:
            return

        layout = gtk_setts.get_property("gtk-decoration-layout")

        if is_fullscreen:
            left_side, _colon, _right_side = layout.partition(":")
            layout = "close:" if "close" in left_side else ":close"

        self.headerbar.set_decoration_layout(layout)

    def _show_ui(self):
        self.set_cursor_from_name(None)
        self.revealer_ui.set_reveal_child(True)

    def _hide_ui_timeout(self, *args, s=2):
        if getattr(self, "hide_timeout_id", 0):
            GLib.source_remove(self.hide_timeout_id)
        self.hide_timeout_id = timeout_add_seconds_once(s, self._hide_ui)

    def _hide_ui(self, *args):
        try:
            self.hide_timeout_id = 0
            controls_motion = getattr(self, "motion_controls", None)
            controls_hover = bool(controls_motion and getattr(controls_motion, "props", None) and controls_motion.props.contains_pointer)
            header_motion = getattr(self, "motion_header", None)
            header_hover = bool(header_motion and getattr(header_motion, "props", None) and header_motion.props.contains_pointer)

            active_or_hover = (
                getattr(getattr(self, "mpv", None), "idle_active", False)
                or header_hover
                or controls_hover
                or bool(getattr(getattr(self, "primary_menu_btn", None), "props", None) and self.primary_menu_btn.props.active)
                or bool(getattr(getattr(self, "options_menu_btn", None), "props", None) and self.options_menu_btn.props.active)
                or bool(getattr(getattr(self, "volume_menu_btn", None), "props", None) and self.volume_menu_btn.props.active)
                or bool(getattr(getattr(self, "subtitles_menu_btn", None), "props", None) and self.subtitles_menu_btn.props.active)
                or bool(getattr(getattr(self, "audio_tracks_menu_btn", None), "props", None) and self.audio_tracks_menu_btn.props.active)
                or bool(getattr(getattr(self, "video_tracks_menu_btn", None), "props", None) and self.video_tracks_menu_btn.props.active)
                or bool(getattr(getattr(self, "chapters_menu_btn", None), "props", None) and self.chapters_menu_btn.props.active)
                or getattr(self, "_streams_popover", None) is not None
                or getattr(self, "is_loading_stream", False)
            )
            if not active_or_hover:
                if hasattr(self, "revealer_ui"):
                    self.revealer_ui.set_reveal_child(False)
                if hasattr(self, "time_popover"):
                    self.time_popover.popdown()

            if (
                (self.is_fs or not getattr(self, "mpv", None) or not self.mpv["cursor-autohide-fs-only"])
                and not active_or_hover
                and not getattr(self.props, "dialogs", None)
            ):
                self.set_cursor_from_name("none")
        except (mpv.ShutdownError, AttributeError, Exception):
            return

    def _on_mouse_motion(self, _controller, x, y):
        if None not in (x, y):
            if (x, y) == self.prev_motion_xy or self.click_holding:
                return

            if self.key_state & Gdk.ModifierType.CONTROL_MASK:
                mpv_x = int(x * self.props.scale_factor)
                mpv_y = int(y * self.props.scale_factor)
                self.mpv.command_async("mouse", mpv_x, mpv_y)

            self.prev_motion_xy = (x, y)
            self._show_ui()
            self._hide_ui_timeout()

    def _format_sub_label(self, track, same_lang_count=1):
        from . import api
        track_id = int(track.get("id", 0))
        lang = str(track.get("lang") or "").strip()
        title = str(track.get("title") or "").strip()
        lang_name = api.get_language_name(lang) if lang else ""
        is_forced = bool(track.get("forced"))
        is_sdh = api.is_sdh_track(track)
        is_ext = bool(track.get("external") or track.get("external-filename") or track.get("external_filename"))

        clean_title = title
        if clean_title:
            t_low = clean_title.lower().strip("[](). -_")
            if t_low in (lang.lower(), lang_name.lower(), "sdh", "forced", "cc"):
                clean_title = ""

        if lang_name:
            if clean_title:
                if lang_name.lower() in clean_title.lower():
                    base = clean_title
                else:
                    base = f"{lang_name} – {clean_title}"
            else:
                base = lang_name
        else:
            base = clean_title if clean_title else f"{_('Track')} {track_id}"

        if is_forced and "[forced]" not in base.lower():
            base += " [Forced]"
        if is_sdh and "[sdh]" not in base.lower():
            base += " [SDH]"
        if is_ext and "[ext" not in base.lower() and "external" not in base.lower():
            base += " [External]"
        if same_lang_count > 1:
            base += f" ({_('Track')} {track_id})"
        return base

    def _guess_single_audio_language(self, audio_tracks, video_tracks=None):
        """See media_languages.guess_single_audio_language."""
        from .media_languages import guess_single_audio_language
        return guess_single_audio_language(audio_tracks, self._playing_stream(), video_tracks)

    def _playing_stream(self):
        """The stream now playing: the queue's current entry (it follows a
        failover), else the one the details page started."""
        queue = getattr(self, "stream_queue", None) or []
        idx = getattr(self, "stream_queue_index", 0)
        if isinstance(idx, int) and 0 <= idx < len(queue) and isinstance(queue[idx], dict):
            return queue[idx]
        item = getattr(self, "_current_playing_item", None) or {}
        if isinstance(item.get("selected_torrent"), dict):
            return item["selected_torrent"]
        return getattr(self, "selected_torrent", None)

    def _format_audio_label(self, track, same_lang_count=1, guessed_lang=""):
        from . import api
        track_id = int(track.get("id", 0))
        # guessed_lang (see _guess_single_audio_language) replaces a
        # missing or untrustworthy tag.
        from .media_languages import ORIGINAL_AUDIO
        lang = guessed_lang or str(track.get("lang") or "").strip()
        title = str(track.get("title") or "").strip()
        if lang == ORIGINAL_AUDIO:
            lang_name = _("Original")
        else:
            lang_name = api.get_language_name(lang) if lang else ""

        clean_title = title
        if clean_title:
            t_low = clean_title.lower().strip("[](). -_")
            if t_low in (lang.lower(), lang_name.lower()):
                clean_title = ""

        channels_int = track.get("audio-channels") or track.get("demux-channel-count")
        demux_ch = track.get("demux-channels")
        if demux_ch:
            ch_str = str(demux_ch)
        elif channels_int == 6:
            ch_str = "5.1"
        elif channels_int == 8:
            ch_str = "7.1"
        elif channels_int == 2:
            ch_str = "Stereo"
        elif channels_int == 1:
            ch_str = "Mono"
        else:
            ch_str = f"{channels_int}ch" if channels_int else ""

        codec = str(track.get("codec") or "").upper()
        if codec in ["AAC", "AC3", "EAC3", "DTS", "FLAC", "OPUS", "MP3", "TRUEHD", "VORBIS"]:
            tech = f"{ch_str} {codec}".strip()
        else:
            tech = ch_str

        if lang_name:
            if clean_title:
                if lang_name.lower() in clean_title.lower():
                    base = clean_title
                else:
                    base = f"{lang_name} – {clean_title}"
            else:
                base = lang_name
        else:
            base = clean_title if clean_title else f"{_('Track')} {track_id}"

        if tech and tech.lower() not in base.lower():
            base += f" ({tech})"
        if same_lang_count > 1:
            base += f" [{_('Track')} {track_id}]"
        return base

    def _format_video_label(self, track):
        track_id = int(track.get("id", 0))
        title = str(track.get("title") or "").strip()
        w = track.get("demux-w")
        h = track.get("demux-h")
        fps = track.get("demux-fps")
        res = f"{w}x{h}" if w and h else ""
        if res and fps and float(fps) > 0:
            res = f"{res} @ {round(float(fps))}fps"
        if title:
            return f"{title} ({res})" if res else title
        return res if res else f"{_('Track')} {track_id}"

    def _update_track_menus(self, track_list):
        from collections import Counter
        from . import api

        # 1. Subtitles Menu
        new_subtitles_menu = Gio.Menu.new()
        actions_section = Gio.Menu.new()
        actions_section.append(_("Add Subtitle Track"), "win.add-sub-tracks")
        actions_section.append(_("Search Subtitle"), "win.search-subtitles")
        new_subtitles_menu.append_section(None, actions_section)

        tracks_section = Gio.Menu.new()
        item_none_sub = Gio.MenuItem.new(_("None"), None)
        item_none_sub.set_action_and_target_value(
            "win.select-subtitle", GLib.Variant("i", 0)
        )
        tracks_section.append_item(item_none_sub)

        sub_tracks = [t for t in (track_list or []) if t.get("type") == "sub"]
        sub_lang_counts = Counter()
        for t in sub_tracks:
            lang = (t.get("lang") or "").strip()
            name = api.get_language_name(lang) if lang else "Unknown"
            sub_lang_counts[name] += 1

        pref_langs = api.get_user_preferred_languages() or []
        if not pref_langs:
            pref_langs = ["en", "hi"]

        def is_sub_track_preferred(t):
            if t.get("external") or t.get("external-filename") or t.get("external_filename"):
                return True
            if t.get("selected"):
                return True
            cur_sid = getattr(self.mpv, "sid", None)
            if cur_sid and cur_sid not in ("no", False) and int(t.get("id", 0)) == int(cur_sid):
                return True
            t_lang = (t.get("lang") or "").strip()
            if not t_lang:
                return False
            for p in pref_langs:
                if api.languages_match(t_lang, p):
                    return True
            return False

        if len(sub_tracks) <= 6:
            primary_sub_tracks = sub_tracks
            other_sub_tracks = []
        else:
            primary_sub_tracks = [t for t in sub_tracks if is_sub_track_preferred(t)]
            other_sub_tracks = [t for t in sub_tracks if not is_sub_track_preferred(t)]
            if not primary_sub_tracks and other_sub_tracks:
                primary_sub_tracks = other_sub_tracks[:3]
                other_sub_tracks = other_sub_tracks[3:]

        for track in primary_sub_tracks:
            track_id = int(track.get("id", 0))
            lang = (track.get("lang") or "").strip()
            name = api.get_language_name(lang) if lang else "Unknown"
            label = self._format_sub_label(track, sub_lang_counts[name])
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value("win.select-subtitle", GLib.Variant("i", track_id))
            tracks_section.append_item(item)

        if other_sub_tracks:
            other_sub_section = Gio.Menu.new()
            for track in other_sub_tracks:
                track_id = int(track.get("id", 0))
                lang = (track.get("lang") or "").strip()
                name = api.get_language_name(lang) if lang else "Unknown"
                label = self._format_sub_label(track, sub_lang_counts[name])
                item = Gio.MenuItem.new(label, None)
                item.set_action_and_target_value("win.select-subtitle", GLib.Variant("i", track_id))
                other_sub_section.append_item(item)
            tracks_section.append_submenu(_("Other Languages"), other_sub_section)

        new_subtitles_menu.append_section(None, tracks_section)

        def _apply_sub_menu(model):
            self.subtitles_menu = model
            if hasattr(self, "subtitles_menu_btn"):
                self.subtitles_menu_btn.set_menu_model(model)

        if hasattr(self, "subtitles_menu_btn") and self.subtitles_menu_btn.get_active():
            self._pending_subtitles_menu = new_subtitles_menu
            if not getattr(self, "_sub_menu_close_connected", False):
                self._sub_menu_close_connected = True
                def on_sub_closed(b, _pspec):
                    if not b.get_active():
                        try:
                            b.disconnect_by_func(on_sub_closed)
                        except Exception:
                            pass
                        self._sub_menu_close_connected = False
                        pending = getattr(self, "_pending_subtitles_menu", None)
                        if pending:
                            _apply_sub_menu(pending)
                self.subtitles_menu_btn.connect("notify::active", on_sub_closed)
        else:
            _apply_sub_menu(new_subtitles_menu)

        # 2. Audio Tracks Menu
        new_audio_tracks_menu = Gio.Menu.new()
        audio_actions_section = Gio.Menu.new()
        audio_actions_section.append(_("Add Audio Track"), "win.add-audio-tracks")
        new_audio_tracks_menu.append_section(None, audio_actions_section)

        audio_tracks_section = Gio.Menu.new()
        item_none_audio = Gio.MenuItem.new(_("None"), None)
        item_none_audio.set_action_and_target_value(
            "win.select-audio", GLib.Variant("i", 0)
        )
        audio_tracks_section.append_item(item_none_audio)

        audio_tracks = self._collapse_hls_variant_audio(track_list or [])
        audio_lang_counts = Counter()
        for t in audio_tracks:
            lang = (t.get("lang") or "").strip()
            name = api.get_language_name(lang) if lang else "Unknown"
            audio_lang_counts[name] += 1

        pref_audio_langs = [
            l.strip() for l in (api.get_user_preferred_audio_languages() or "").replace(";", ",").split(",")
            if l.strip()
        ] or ["en", "hi"]

        guessed_lang = self._guess_single_audio_language(
            audio_tracks, [t for t in (track_list or []) if isinstance(t, dict) and t.get("type") == "video"])

        def is_audio_track_preferred(t):
            if t.get("external") or t.get("external-filename") or t.get("external_filename"):
                return True
            if t.get("selected"):
                return True
            cur_aid = self._current_audio_track_id()
            if cur_aid and int(t.get("id", 0)) == cur_aid:
                return True
            t_lang = (t.get("lang") or "").strip()
            if not t_lang:
                return False
            for p in pref_audio_langs:
                if api.languages_match(t_lang, p):
                    return True
            return False

        if len(audio_tracks) <= 6:
            primary_audio_tracks = audio_tracks
            other_audio_tracks = []
        else:
            primary_audio_tracks = [t for t in audio_tracks if is_audio_track_preferred(t)]
            other_audio_tracks = [t for t in audio_tracks if not is_audio_track_preferred(t)]
            if not primary_audio_tracks and other_audio_tracks:
                primary_audio_tracks = other_audio_tracks[:3]
                other_audio_tracks = other_audio_tracks[3:]

        for track in primary_audio_tracks:
            track_id = int(track.get("id", 0))
            lang = (track.get("lang") or "").strip()
            name = api.get_language_name(lang) if lang else "Unknown"
            label = self._format_audio_label(track, audio_lang_counts[name], guessed_lang)
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value("win.select-audio", GLib.Variant("i", track_id))
            audio_tracks_section.append_item(item)

        if other_audio_tracks:
            other_audio_section = Gio.Menu.new()
            for track in other_audio_tracks:
                track_id = int(track.get("id", 0))
                lang = (track.get("lang") or "").strip()
                name = api.get_language_name(lang) if lang else "Unknown"
                label = self._format_audio_label(track, audio_lang_counts[name], guessed_lang)
                item = Gio.MenuItem.new(label, None)
                item.set_action_and_target_value("win.select-audio", GLib.Variant("i", track_id))
                other_audio_section.append_item(item)
            audio_tracks_section.append_submenu(_("Other Languages"), other_audio_section)

        new_audio_tracks_menu.append_section(None, audio_tracks_section)

        def _apply_audio_menu(model):
            self.audio_tracks_menu = model
            if hasattr(self, "audio_tracks_menu_btn"):
                self.audio_tracks_menu_btn.set_menu_model(model)

        if hasattr(self, "audio_tracks_menu_btn") and self.audio_tracks_menu_btn.get_active():
            self._pending_audio_menu = new_audio_tracks_menu
            if not getattr(self, "_audio_menu_close_connected", False):
                self._audio_menu_close_connected = True
                def on_audio_closed(b, _pspec):
                    if not b.get_active():
                        try:
                            b.disconnect_by_func(on_audio_closed)
                        except Exception:
                            pass
                        self._audio_menu_close_connected = False
                        pending = getattr(self, "_pending_audio_menu", None)
                        if pending:
                            _apply_audio_menu(pending)
                self.audio_tracks_menu_btn.connect("notify::active", on_audio_closed)
        else:
            _apply_audio_menu(new_audio_tracks_menu)

        # 3. Video Tracks Menu
        new_video_tracks_menu = Gio.Menu.new()
        video_tracks = [t for t in (track_list or []) if t.get("type") == "video" and not t.get("albumart")]
        video_tracks_section = Gio.Menu.new()
        for track in video_tracks:
            track_id = int(track.get("id", 0))
            label = self._format_video_label(track)
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value("win.select-video", GLib.Variant("i", track_id))
            video_tracks_section.append_item(item)

        new_video_tracks_menu.append_section(None, video_tracks_section)

        is_visible = len(video_tracks) > 1

        def _apply_video_menu(model, visible):
            self.video_tracks_menu = model
            if hasattr(self, "video_tracks_menu_btn"):
                self.video_tracks_menu_btn.set_menu_model(model)
                self.video_tracks_menu_btn.set_visible(visible)

        if hasattr(self, "video_tracks_menu_btn") and self.video_tracks_menu_btn.get_active():
            self._pending_video_menu = (new_video_tracks_menu, is_visible)
            if not getattr(self, "_video_menu_close_connected", False):
                self._video_menu_close_connected = True
                def on_video_closed(b, _pspec):
                    if not b.get_active():
                        try:
                            b.disconnect_by_func(on_video_closed)
                        except Exception:
                            pass
                        self._video_menu_close_connected = False
                        pending = getattr(self, "_pending_video_menu", None)
                        if pending:
                            _apply_video_menu(pending[0], pending[1])
                self.video_tracks_menu_btn.connect("notify::active", on_video_closed)
        else:
            _apply_video_menu(new_video_tracks_menu, is_visible)

    def _on_open_playlist(self, *args):
        # Addon streams: the button lists the streams found for the title
        # instead of mpv's one-entry playlist.
        if self._playing_from_streams():
            self._open_streams_dialog()
            return
        if self.mpv.idle_active:
            return
        playlist = Playlist(self)
        playlist.present(self)

    def _playing_from_streams(self):
        """True while an addon stream (not a local file or trailer) plays."""
        if not getattr(self, "stream_queue", None):
            return False
        if not getattr(self, "_current_playing_item", None):
            return False
        return not self._is_playing_trailer()

    def _streams_for_current_item(self):
        """The failover queue, then the open details page's other streams
        for the same title and episode."""
        from .streams_dialog import merge_streams
        from . import api

        streams = list(getattr(self, "stream_queue", None) or [])
        cur = getattr(self, "_current_playing_item", None) or {}
        page = self.details_box.get_first_child() if hasattr(self, "details_box") else None
        if page is not None and self._is_page_for_current_item(page):
            same_episode = (
                str(getattr(page, "selected_season", None)) == str(cur.get("season"))
                and str(getattr(page, "selected_episode", None)) == str(cur.get("episode"))
            )
            if same_episode:
                extra = list(getattr(page, "torrents", None) or [])
                if extra and hasattr(page, "_streams_for_current_item"):
                    try:
                        extra = page._streams_for_current_item(extra)
                    except Exception:
                        pass
                streams = merge_streams(streams, extra)
        torrents_off = api.torrents_disabled()
        return [
            s for s in streams
            if isinstance(s, dict)
            and not s.get("is_external")
            and not (torrents_off and is_torrent_stream(s))
        ]

    def _open_streams_dialog(self):
        """The Streams popover above the playlist button, like Options."""
        from .streams_dialog import StreamsPopover, same_stream, preferred_view

        streams = self._streams_for_current_item()
        if not streams:
            self._show_toast(_("No other streams found."))
            return
        # Listed and filtered like the details page's stream list.
        view = None
        page = self.details_box.get_first_child() if hasattr(self, "details_box") else None
        if (page is not None and hasattr(page, "streams_menu_view")
                and self._is_page_for_current_item(page)):
            try:
                view = page.streams_menu_view()
            except Exception as e:
                logger.debug(f"[STREAMS MENU] page view unavailable: {e}")
                view = None
        if view and callable(view.get("sort_key")):
            try:
                streams = sorted(streams, key=view["sort_key"], reverse=True)
            except Exception as e:
                logger.debug(f"[STREAMS MENU] page order unavailable: {e}")
        if view is None:
            view = preferred_view(streams, getattr(self, "stream_queue_title_lang", "") or "")
            source_idx = getattr(self, "stream_queue_source_idx", None)
            view["source"] = source_idx if isinstance(source_idx, int) else 0
        queue = getattr(self, "stream_queue", None) or []
        idx = getattr(self, "stream_queue_index", 0) or 0
        playing = queue[idx] if 0 <= idx < len(queue) else None
        current_index = next(
            (i for i, s in enumerate(streams) if playing is not None and same_stream(s, playing)),
            -1,
        )

        old = getattr(self, "_streams_popover", None)
        if old is not None:
            old.popdown()

        popover = StreamsPopover(streams, current_index, lambda i: self._switch_to_stream(streams, i), view=view)
        popover.set_parent(self.playlist_btn)
        self._streams_popover = popover

        def on_closed(p):
            if getattr(self, "_streams_popover", None) is p:
                self._streams_popover = None
            self._hide_ui_timeout()
            # Unparent after the close animation's signal handlers ran.
            GLib.idle_add(lambda: (p.unparent(), False)[1])

        popover.connect("closed", on_closed)
        popover.popup()

    def _switch_to_stream(self, streams, index):
        """Play streams[index] from the current position; the rest of the
        list stays the failover queue."""
        cur = dict(getattr(self, "_current_playing_item", None) or {})
        try:
            pos = float(getattr(self.mpv, "time_pos", 0) or 0)
            pos += float(getattr(self, "_hls_time_offset", 0.0) or 0.0)
        except Exception:
            pos = 0.0
        self._pending_seek_position = pos if pos > 5 else None
        title = getattr(self, "stream_queue_title", None) or cur.get("stream_title") or cur.get("title") or ""
        self.show_player_loading(_("Switching stream..."))
        self.play_stream_with_failover(
            streams,
            initial_index=index,
            title=title,
            season=cur.get("season"),
            episode=cur.get("episode"),
            imdb_id=cur.get("imdb_id") or cur.get("id"),
            media_type=cur.get("type"),
            source_idx=getattr(self, "stream_queue_source_idx", None),
        )

    # --- Previous / Next ----------------------------------------------------

    def _collection_neighbor(self, direction):
        """The movie before/after the playing one in the collection it was
        opened from, or None."""
        queue = getattr(self, "_collection_queue", None) or []
        cur = getattr(self, "_current_playing_item", None) or {}
        if len(queue) < 2 or not cur or self._is_playing_trailer():
            return None
        cur_ids = {str(a) for a in [cur.get("id"), cur.get("imdb_id"), *(cur.get("alias_ids") or [])] if a}
        page = self.details_box.get_first_child() if hasattr(self, "details_box") else None
        if page is not None and self._is_page_for_current_item(page):
            stub = getattr(page, "movie_stub", {}) or {}
            cur_ids |= {str(a) for a in [stub.get("id"), stub.get("imdb_id"), *(stub.get("alias_ids") or [])] if a}
        for i, item in enumerate(queue):
            ids = {str(a) for a in [item.get("id"), item.get("imdb_id"), *(item.get("alias_ids") or [])] if a}
            if ids & cur_ids:
                target = i + (1 if direction > 0 else -1)
                return queue[target] if 0 <= target < len(queue) else None
        return None

    def _has_media_neighbor(self, direction):
        """A previous/next episode or collection movie to play."""
        if not getattr(self, "_current_playing_item", None):
            return False
        try:
            if self._is_playing_trailer():
                return False
            if self._collection_neighbor(direction) is not None:
                return True
            return bool(self._has_next_episode(direction))
        except Exception as e:
            logger.debug(f"Previous/next lookup failed: {e}")
            return False

    def _play_collection_neighbor(self, direction):
        target = self._collection_neighbor(direction)
        if target is None:
            return False
        title = target.get("title") or target.get("name") or _("Movie")
        word = _("Playing next") if direction > 0 else _("Playing previous")
        self._show_toast(f"{word}: {title}")
        self._next_episode_transition_in_progress = True
        self.show_player_loading(_("Loading {}...").format(title))
        try:
            self.mpv.stop()
        except Exception:
            pass
        # The details page under the player becomes the new movie's, which
        # finds its streams and plays the best one.
        self._on_movie_clicked(dict(target), push_history=False, auto_play=True)
        self.main_stack.set_visible_child_name("player")
        return True

    def _navigate_media(self, direction: int):
        """Previous/Next: mpv's playlist first, then the series' episodes or
        the collection's movies."""
        try:
            pos = int(self.mpv.playlist_pos or 0)
            count = int(self.mpv.playlist_count or 0)
            looping = self.mpv.loop_playlist == "inf"
        except Exception:
            pos, count, looping = 0, 0, False
        if count > 1 and (looping or 0 <= pos + direction < count):
            self._navigate_playlist(direction)
            return
        if self._play_collection_neighbor(direction):
            return
        if self._has_media_neighbor(direction):
            self._try_play_next_episode(force=True, direction=direction)

    def _on_open_folder_dialog(self, action, *args):
        add_mode = False if action.props.name == "open-folder" else True
        title = _("Add Folder") if add_mode else _("Open Folder")
        dialog = Gtk.FileDialog(title=title)
        curr_path = self.mpv.path

        if isinstance(curr_path, str) and os.path.exists(curr_path):
            folder_path = os.path.dirname(curr_path)
            dialog.set_initial_folder(Gio.File.new_for_path(folder_path))

        def on_open_response(dialog, result):
            try:
                folder = dialog.select_folder_finish(result)

                if not add_mode:
                    self.mpv.stop()
                    self.mpv.pause = False
                    self.shuffle_toggle_btn.set_active(False)

                path = folder.get_path()
                self._clear_stream_failover()
                self._ensure_video_output_ready()
                self.mpv.loadfile(path, "append-play")

            except GLib.Error as e:
                logger.warning(f"Dialog error: {e}")

        dialog.select_folder(self, None, on_open_response)
        return Gdk.EVENT_STOP  # so "<shift><primary>i" doesn't trigger inspector

    def _on_clear_and_add(self, _action, _param):
        self._open_add_dialog(_("Open Files"), "clear-and-add")

    def _on_add_playlist_dialog(self, _action, _param):
        self._open_add_dialog(_("Add Files"), "playlist-add")
        return Gdk.EVENT_STOP

    def _on_add_sub_dialog(self, _action, _param):
        self._open_add_dialog(_("Add Subtitle"), "sub-add")

    def _on_search_subtitles_dialog(self, _action=None, _param=None):
        playing = dict(getattr(self, "_current_playing_item", None) or {})
        page = None
        details = {}
        stub = {}
        if hasattr(self, "details_box"):
            try:
                page = self.details_box.get_first_child()
                if page:
                    details = getattr(page, "movie_details", {}) or {}
                    stub = getattr(page, "movie_stub", {}) or {}
            except Exception:
                page = None

        item_id = playing.get("imdb_id") or playing.get("id") or playing.get("tmdb_id")
        if not item_id:
            item_id = details.get("imdb_id") or details.get("id") or stub.get("imdb_id") or stub.get("id")
        if not item_id:
            item_id = getattr(self, "current_imdb_id", None)

        media_type = str(playing.get("type") or getattr(page, "media_type", None) or getattr(self, "selected_media_type", "movie") or "movie").lower()
        season = playing.get("season")
        episode = playing.get("episode")
        is_series = media_type in ("series", "tv", "anime") or season is not None or episode is not None
        if is_series:
            if season is None:
                season = getattr(self, "stream_queue_season", None)
            if episode is None:
                episode = getattr(self, "stream_queue_episode", None)
            stream_label = playing.get("stream_title") or getattr(self, "stream_queue_title", "") or ""
            if season is None or episode is None:
                import re
                match = re.search(r"[sS](\d+)[eE](\d+)", str(stream_label)) or re.search(r"(\d+)x(\d+)", str(stream_label))
                if match:
                    if season is None:
                        season = int(match.group(1))
                    if episode is None:
                        episode = int(match.group(2))
            if season is None:
                season = getattr(self, "selected_season", None)
            if episode is None:
                episode = getattr(self, "selected_episode", None)
            media_type = "anime" if media_type == "anime" else "series"
        else:
            season = None
            episode = None
            media_type = "movie"

        title = playing.get("title") or playing.get("name") or details.get("title") or details.get("name") or stub.get("title") or stub.get("name") or getattr(self, "stream_queue_title", "")
        if not title:
            try:
                title = self.mpv.media_title or self.mpv.filename or ""
            except Exception:
                title = ""

        item_context = dict(playing)
        if not item_context.get("id"):
            item_context["id"] = item_id
        if not item_context.get("imdb_id"):
            item_context["imdb_id"] = item_id
        item_context["type"] = media_type
        item_context["season"] = season
        item_context["episode"] = episode
        if not item_context.get("title"):
            item_context["title"] = title
        item_context["year"] = item_context.get("year") or details.get("year") or stub.get("year")
        extra_ids = [details.get("imdb_id"), details.get("id"), details.get("tmdb_id"), stub.get("imdb_id"), stub.get("id")]
        aliases = list(item_context.get("alias_ids") or [])
        for extra_id in extra_ids:
            if extra_id and extra_id not in (item_context.get("id"), item_context.get("imdb_id"), item_context.get("tmdb_id")) and extra_id not in aliases:
                aliases.append(extra_id)
        if aliases:
            item_context["alias_ids"] = aliases

        from .subtitle_search_dialog import SubtitleSearchDialog
        dialog = SubtitleSearchDialog(
            window=self,
            title=title,
            imdb_id=item_id,
            media_type=media_type,
            season=season,
            episode=episode,
            item_context=item_context,
        )
        dialog.present(self)

    def _on_add_audio_dialog(self, _action, _param):
        self._open_add_dialog(_("Add Audio"), "audio-add")

    def _open_add_dialog(self, title, mode):
        filter = Gtk.FileFilter()
        dialog = Gtk.FileDialog(title=title)
        filters_list = Gio.ListStore.new(Gtk.FileFilter)
        filters_list.append(filter)
        dialog.set_filters(filters_list)
        dialog.set_default_filter(filter)

        curr_path = self.mpv.path
        if isinstance(curr_path, str) and os.path.exists(curr_path):
            folder_path = os.path.dirname(curr_path)
            dialog.set_initial_folder(Gio.File.new_for_path(folder_path))

        if mode == "sub-add":
            filter.set_name(_("Subtitles"))
            for sub in SUB_EXTS:
                s = sub.lstrip(".")
                filter.add_suffix(s)
        elif mode == "audio-add":
            filter.set_name(_("Audio"))
            for m in ["video/*", "audio/*"]:
                filter.add_mime_type(m)
        else:
            filter.set_name(_("Media"))
            for m in ["video/*", "audio/*", "image/*"]:
                filter.add_mime_type(m)

        dialog.open_multiple(
            self,
            None,
            lambda d, res: self._on_open_response(d, res, mode),
        )

        if isinstance(self.visible_dialog, Playlist):
            self.visible_dialog.spinner.set_visible(True)

    def _on_search_addons(self, *args):
        dialog = Adw.Window(title="Search Addons", default_width=600, default_height=500)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        dialog.set_content(box)

        search_entry = Gtk.SearchEntry(placeholder_text="Search movies/tv...")
        search_entry.set_hexpand(True)
        search_entry.set_margin_top(10)
        search_entry.set_margin_start(10)
        search_entry.set_margin_end(10)

        list_box = Gtk.ListBox()
        list_box.set_selection_mode(Gtk.SelectionMode.SINGLE)
        
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(list_box)
        scrolled.set_vexpand(True)
        
        box.append(search_entry)
        box.append(scrolled)
        
        search_state = {"req_id": 0, "timeout_id": None}

        def _apply_results(items, req_id):
            if req_id != search_state["req_id"]:
                return False
            list_box.remove_all()
            for item in items:
                row = Gtk.ListBoxRow()
                lbl = Gtk.Label(label=f"{item.get('title', 'Unknown')} ({item.get('year', '')})")
                lbl.set_halign(Gtk.Align.START)
                lbl.set_margin_top(10)
                lbl.set_margin_bottom(10)
                lbl.set_margin_start(10)
                row.set_child(lbl)
                row.item_data = item
                list_box.append(row)
            return False

        def _run_search(query, req_id):
            search_state["timeout_id"] = None
            def worker():
                from . import api
                try:
                    items = api.fetch_items(query=query)
                except Exception as e:
                    print(f"Search error: {e}")
                    items = []
                GLib.idle_add(_apply_results, items, req_id)
            threading.Thread(target=worker, daemon=True).start()
            return False

        def on_search_changed(entry):
            query = entry.get_text().strip()
            if search_state["timeout_id"]:
                GLib.source_remove(search_state["timeout_id"])
                search_state["timeout_id"] = None
            if not query:
                search_state["req_id"] += 1
                list_box.remove_all()
                return
            search_state["req_id"] += 1
            req_id = search_state["req_id"]
            # Debounce: search-changed fires per keystroke and each search is a
            # full provider round-trip.
            search_state["timeout_id"] = GLib.timeout_add(
                350, lambda: _run_search(query, req_id)
            )

        search_entry.connect("search-changed", on_search_changed)
        
        def on_row_activated(lb, row):
            item = getattr(row, "item_data", None)
            if not item:
                return

            def worker():
                from . import api
                try:
                    item_type = item.get("type", "movie")
                    details = api.fetch_movie_details(item["id"], media_type=item_type, title=item.get("title"))
                    if not details:
                        print("No details returned for selected item.")
                        return
                    streams = api.get_torrents_streamed(
                        details["id"],
                        media_type=item_type,
                        title=item.get("title") or details.get("name"),
                        known_tmdb_id=details.get("tmdb_id"),
                        expected_year=details.get("year"),
                    )
                    direct_stream = next(
                        (s["url"] for s in streams if s.get("is_http") and s.get("url")),
                        None,
                    )
                    if not direct_stream:
                        print("No direct HTTP stream found for this item.")
                        return

                    def play():
                        dialog.close()
                        self._ensure_video_output_ready()
                        self.mpv.loadfile(direct_stream, "replace")
                        self.mpv.pause = False
                        return False
                    GLib.idle_add(play)
                except Exception as e:
                    print(f"Playback error: {e}")

            threading.Thread(target=worker, daemon=True).start()
                
        list_box.connect("row-activated", on_row_activated)
        dialog.set_transient_for(self)
        dialog.present()

    def _on_open_response(self, dialog, result, mode):
        try:
            files = dialog.open_multiple_finish(result)

            if mode == "clear-and-add":
                self.mpv.stop()
                self.shuffle_toggle_btn.set_active(False)

            for file in files:
                path = file.get_path() or file.get_uri()

                if mode == "sub-add":
                    self._apply_external_subtitle(path, lang="und", title=os.path.basename(path), remember=True, copy_to_managed=True)
                elif mode == "audio-add":
                    self.mpv.audio_add(path)
                else:
                    self._clear_stream_failover()
                    self._ensure_video_output_ready()
                    self.mpv.loadfile(path, "append-play")

            if mode == "clear-and-add":
                self.mpv.pause = False
        except GLib.Error as e:
            logger.warning(f"Dialog error: {e}")
        finally:
            if isinstance(self.visible_dialog, Playlist):
                self.visible_dialog.spinner.set_visible(False)

    def _on_open_sub_menu(self, *args):
        self._show_ui()
        self.subtitles_menu_btn.popup()

    def _on_open_audio_menu(self, *args):
        self._show_ui()
        self.audio_tracks_menu_btn.popup()

    def _on_open_chapters_menu(self, *args):
        if not self.mpv.chapters:
            return
        self._show_ui()
        self.chapters_menu_btn.popup()

    def _on_save_session(self, *args, close=False):
        settings.set_boolean("save-session", True)
        save_last_playlist_file(self.mpv)
        if close:
            self.close()
        else:
            idle_add_once(self._show_toast, _("Session Saved"))

    def _on_clear_session(self, *args):
        def _clear_worker():
            try:
                if os.path.exists(LAST_PLAYLIST_FILE):
                    os.remove(LAST_PLAYLIST_FILE)
                watch_later_dir = os.path.join(CONFIG_DIR, "watch_later")
                if os.path.exists(watch_later_dir):
                    shutil.rmtree(watch_later_dir)
                idle_add_once(self._show_toast, _("Saved session cleared"))
            except Exception as e:
                logger.error(f"Error clearing session: {e}")

        threading.Thread(target=_clear_worker, daemon=True, name="ClearSessionWorker").start()

    def _on_open_url(self, *args, add=False):
        mode = "append-play" if add else "replace"
        view = Adw.ToolbarView()
        header_bar = Adw.HeaderBar()
        h_title = _("Add URL") if add else _("Open URL")
        header_bar.set_title_widget(Adw.WindowTitle(title=h_title))
        view.add_top_bar(header_bar)

        content_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=18,
            margin_bottom=18,
            margin_start=18,
            margin_end=18,
        )

        view.set_content(content_box)
        entry_row = Adw.EntryRow(title=_("URL"), activates_default=True)
        list_box = Gtk.ListBox(
            selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"]
        )
        list_box.append(entry_row)
        content_box.append(list_box)

        btn_open = Gtk.Button(
            label=_("Add") if add else _("Open"),
            css_classes=["pill", "suggested-action"],
            halign=Gtk.Align.CENTER,
            sensitive=False,
        )

        content_box.append(btn_open)
        dialog = Adw.Dialog(content_width=450, child=view, default_widget=btn_open)
        self.url = ""

        def is_valid_input(text):
            url = text.strip()
            parsed = urlparse(url)
            if parsed.scheme in cast(list, self.mpv.protocol_list):
                self.url = url
                return True
            elif os.path.exists(url):
                self.url = url
                return True
            elif url:
                self.url = f"https://{url}"
                return True
            return False

        def on_text_changed(*args):
            is_valid = is_valid_input(entry_row.get_text())
            btn_open.set_sensitive(is_valid)

        entry_row.connect("notify::text", on_text_changed)

        def open_url(*args):
            dialog.close()
            try:
                self._clear_stream_failover()
                self._ensure_video_output_ready()
                self.mpv.loadfile(self.url, mode)
                if mode == "replace":
                    self.mpv.pause = False
                    self.shuffle_toggle_btn.set_active(False)
            except mpv.ShutdownError:
                pass

        def on_clipboard_read(clipboard, result):
            try:
                text = clipboard.read_text_finish(result)
                if text and (parsed := urlparse(text)):
                    if parsed.scheme in cast(list, self.mpv.protocol_list):
                        entry_row.insert_text(text, 0)
            except Exception:
                pass

        if display and (clipboard := display.get_clipboard()):
            clipboard.read_text_async(None, on_clipboard_read)

        btn_open.connect("clicked", open_url)
        dialog.present(self)

    def _on_add_url(self, *args):
        self._on_open_url(add=True)
        return Gdk.EVENT_STOP

    def setup_preview_player(self):
        if not self.is_local_path:
            self.thumb_preview.props.visible = False
            return

        try:
            params = cast(dict, self.mpv.video_params)
            v_width = params.get("w") or 1920
            v_height = params.get("h") or 1080
        except Exception:
            v_width, v_height = 1920, 1080

        if v_width >= v_height:
            # Horizontal or square
            width = 180
            height = int((v_height / v_width) * width)
        else:
            # Vertical
            height = 180
            width = int((v_width / v_height) * height)

        if self.preview_player is None:
            self.preview_player = mpv.MPV(
                vo="null",
                ao="null",
                hwdec=self.mpv.hwdec,
                ytdl=False,
                config=False,
                osc=False,
                terminal=False,
                load_scripts=False,
                msg_level="all=no",
                vd_lavc_threads=2,
                vd_lavc_fast=True,
                vd_lavc_skiploopfilter="all",
                vd_lavc_software_fallback=1,
                sws_scaler="fast-bilinear",
                demuxer_readahead_secs=0,
                demuxer_max_bytes="128KiB",
                hr_seek=False,
                gpu_dumb_mode=True,
                pause=True,
                ovc="rawvideo",
                of="image2",
                ofopts="update=1",
            )

            self.preview_player["load-osd-console"] = "no"
            self.preview_player["load-stats-overlay"] = "no"
            self.preview_player["load-auto-profiles"] = "no"
            self.preview_player["really-quiet"] = "yes"

            @self.preview_player.property_observer("time-pos")
            def pos_observer(_name, pos):
                if pos and pos >= 0:

                    def on_screenshot_ready(_, result):
                        if result is None:
                            self.thumb_preview.props.visible = False
                            return

                        self._apply_preview_texture(result)

                    if self.preview_player:
                        self.preview_player.command_async(
                            "screenshot-raw",
                            callback=on_screenshot_ready,
                        )

        self.preview_player.loadfile(self.mpv.path, "replace")
        self.preview_player["vf"] = (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,format=bgra"
        )

    def _update_video_preview(self):
        if (
            self.preview_player is None
            or not self.preview_player.path
            or self.last_preview_seek == int(self.hover_time)
        ):
            return

        self.last_preview_seek = int(self.hover_time)

        try:
            self.preview_player.command_async(
                "seek", self.hover_time, "absolute+keyframes"
            )
        except Exception:
            pass

    def _apply_preview_texture(self, res):
        try:
            self.thumb_preview.props.paintable = Gdk.MemoryTexture.new(
                res["w"],
                res["h"],
                Gdk.MemoryFormat.B8G8R8X8,
                GLib.Bytes.new(res["data"]),
                res["stride"],
            )
        except Exception as e:
            self.thumb_preview.props.visible = False
            logger.error(f"Preview texture error: {e}")

    def _on_progress_motion(self, _controller, x, y):
        if (x, y) == self.prev_prog_motion_xy:
            return

        self.prev_prog_motion_xy = (x, y)

        if self.late_preview_id > 0:
            GLib.source_remove(self.late_preview_id)

        self.late_preview_id = timeout_add_once(120, self._late_update_preview)

        width = self.video_progress_scale.get_width()
        duration = self.video_progress_adj.props.upper
        if width <= 0 or duration <= 0:
            return

        percentage = max(0, min(1, x / width))
        self.hover_time = percentage * duration

        self.curr_chapter_time = None
        curr_chapter = None

        for chapter in self.chapters:
            c_time = chapter.get("time", 0)
            if c_time <= self.hover_time:
                curr_chapter = chapter
                self.curr_chapter_time = c_time
            else:
                break

        time_str = format_time(self.hover_time)
        if curr_chapter:
            title = curr_chapter.get("title", _("Chapter"))
            title = GLib.markup_escape_text(title)
            markup = f"<b>{title}</b>\n{time_str}"
        else:
            markup = f"{time_str}"

        self.time_popover_label.set_markup(markup)

        clamped_x = max(2, min(x, width - 2))
        self.time_popover_rect.x = clamped_x
        self.time_popover_rect.y = 0
        self.time_popover_rect.width = 41
        self.time_popover.set_pointing_to(self.time_popover_rect)
        self.time_popover.popup()

        if not settings.get_boolean("thumbnail-preview") or not self.is_local_path:
            return

        curr_time = time.time()

        if curr_time - self.last_preview_update > 0.3:
            self.last_preview_update = curr_time
            idle_add_once(self._update_video_preview)

    def _late_update_preview(self):
        """Update preview when the cursor is stopped"""
        self.late_preview_id = 0
        idle_add_once(self._update_video_preview)

    def _go_to_chapter_start(self, *args):
        if self.curr_chapter_time is not None:
            self.mpv.command_async("seek", self.curr_chapter_time, "absolute+keyframes")

    def _on_progress_scroll(self, controller, _dx, dy):
        event: Gdk.ScrollEvent = controller.get_current_event()

        self.key_state = event.get_modifier_state()

        if self.key_state & Gdk.ModifierType.CONTROL_MASK:
            return True

        direction: Gdk.ScrollDirection = event.get_direction()
        rel_dir: Gdk.ScrollRelativeDirection = event.get_relative_direction()  # type: ignore
        is_natural: bool = rel_dir == Gdk.ScrollRelativeDirection.INVERTED  # type: ignore
        step = dy if direction == Gdk.ScrollDirection.SMOOTH else dy * 10

        if is_natural:
            step = -step

        adj = self.video_progress_scale.get_adjustment()
        progress = adj.get_value()
        new_progress = progress - step
        adj.set_value(new_progress)

        return True

    def _update_volume_icon(self):
        try:
            volume = cast(float, self.mpv.volume)
            is_muted = self.mpv.mute
        except (mpv.ShutdownError, AttributeError, Exception):
            return

        if is_muted or volume == 0:
            icon = "popcornbox-volume-mute-symbolic"
        elif volume < 33:
            icon = "popcornbox-volume-low-symbolic"
        elif volume < 66:
            icon = "popcornbox-volume-mid-symbolic"
        elif volume <= 100.5:
            icon = "popcornbox-volume-max-symbolic"
        else:
            icon = "popcornbox-volume-overamp-symbolic"

        self.volume_menu_btn.props.icon_name = icon

    def _set_time_margin(self):
        self.time_elapsed_label.props.margin_end = 3 if self.show_remaining else 0

    def _update_buffered(self, cache_end):
        """Show how far mpv has buffered as the seek bar's fill level.

        ``cache_end`` is mpv's demuxer-cache-time: the media timestamp the
        read-ahead cache reaches. Local files and live streams report none (or
        have no duration), so the buffered range is hidden for them.
        """
        scale = getattr(self, "video_progress_scale", None)
        if scale is None:
            return
        try:
            end = float(cache_end) if cache_end is not None else 0.0
        except (TypeError, ValueError):
            end = 0.0
        if getattr(self, "_is_hls_proxy_active", False):
            end += float(getattr(self, "_hls_time_offset", 0.0) or 0.0)
        upper = float(self.video_progress_adj.props.upper or 0.0)
        if end <= 0 or upper <= 0:
            if scale.get_show_fill_level():
                scale.set_show_fill_level(False)
            return
        scale.set_fill_level(min(end, upper))
        if not scale.get_show_fill_level():
            scale.set_show_fill_level(True)

    def _content_advisory_overlay(self):
        overlay = getattr(self, "_advisory_overlay", None)
        if overlay is None and getattr(self, "video_overlay", None) is not None:
            from .content_advisory import AdvisoryOverlay
            overlay = AdvisoryOverlay()
            self.video_overlay.add_overlay(overlay)
            self._advisory_overlay = overlay
        return overlay

    def _maybe_show_content_advisory(self):
        """Show the title's content advisory once per title or episode played.

        Failovers and reloads of the same item keep the key, so a stream that
        is replaced mid-way does not replay it.
        """
        from . import app_prefs, appearance
        if not app_prefs.get("player_content_advisory") or self._is_playing_trailer():
            return
        item = getattr(self, "_current_playing_item", None) or {}
        if item.get("is_trailer") or appearance.is_live_tv_or_radio_type(item.get("type")):
            return
        item_id = item.get("imdb_id") or item.get("id")
        if not item_id:
            return
        key = (str(item_id), item.get("season"), item.get("episode"))
        if key == getattr(self, "_advisory_key", None):
            return
        self._advisory_key = key
        media_type = item.get("type") or "movie"

        def worker():
            from . import content_advisory
            imdb_id = str(item_id)
            if not imdb_id.startswith("tt"):
                try:
                    from . import tmdb_helper
                    imdb_id = tmdb_helper.resolve_to_imdb_id(imdb_id, media_type, item.get("title")) or ""
                except Exception:
                    imdb_id = ""
            warnings = content_advisory.fetch_warnings(imdb_id)
            summary = ", ".join(f"{name} {level}" for name, level in warnings) or "nothing above None"
            print(f"[ADVISORY] {item_id} -> {imdb_id or 'no IMDb id'}: {summary}")

            def apply():
                if key != getattr(self, "_advisory_key", None) or not warnings:
                    return GLib.SOURCE_REMOVE
                if self.main_stack.get_visible_child_name() != "player":
                    return GLib.SOURCE_REMOVE
                overlay = self._content_advisory_overlay()
                if overlay is not None:
                    overlay.show_warnings(warnings)
                return GLib.SOURCE_REMOVE

            GLib.idle_add(apply)

        threading.Thread(target=worker, daemon=True, name="ContentAdvisory").start()

    def _cancel_content_advisory(self):
        self._advisory_key = None
        overlay = getattr(self, "_advisory_overlay", None)
        if overlay is not None:
            overlay.cancel()

    def _update_progress(self, curr_time, update_bar=True):
        try:
            if getattr(self, "_is_hls_proxy_active", False):
                curr_time = round(float(curr_time or 0.0) + getattr(self, "_hls_time_offset", 0.0), 1)
                duration = getattr(self, "_hls_total_duration", None)
                if duration is None:
                    duration = float(getattr(self.mpv, "duration", 0) or 0)
            else:
                curr_time = round(curr_time, 1)
                duration = float(getattr(self.mpv, "duration", 0) or 0)

            if (
                curr_time >= 0.1
                and getattr(self, "_stream_media_started", False)
                and not getattr(self, "_playback_trace_first_frame", False)
            ):
                self._playback_trace_first_frame = True
                playback_trace_end("first frames on screen", f"time-pos={curr_time:.2f}")
                self._maybe_show_content_advisory()

            if update_bar and curr_time == self.prev_prog_time:
                return

            if update_bar and (
                getattr(self, "_seek_debounce_id", None) is not None
                or getattr(self, "_hls_seek_debounce_id", None) is not None
                or getattr(self, "_hls_loading_target", None) is not None
            ):
                # User is seeking or sliced stream is still reloading, do not jump back
                return

            if update_bar:
                self.video_progress_adj.handler_block_by_func(self._on_progress_adjusted)
                self.video_progress_adj.props.value = curr_time
                self.video_progress_adj.handler_unblock_by_func(self._on_progress_adjusted)

            remaining = (duration - curr_time) if duration > curr_time else 0

            if self.show_remaining:
                self.time_elapsed_label.props.label = f"-{format_time(remaining)}"
            else:
                self.time_elapsed_label.props.label = format_time(curr_time)

            is_trailer = self._is_playing_trailer()
            # While a new stream is being prepared mpv may still report the
            # previous media's clock. Those ticks must not overwrite the
            # upcoming item's resume point or mark the new stream as working.
            media_loading = (
                getattr(self, "is_loading_stream", False) is True
                and getattr(self, "_stream_media_started", False) is not True
            )
            auto_play_enabled = settings.get_boolean("auto-play-next")
            # Warm the next episode's streams just before this one ends so the
            # automatic transition does not sit waiting on streaming providers.
            if (
                not is_trailer
                and auto_play_enabled
                and not getattr(self, "next_ep_dismissed", False)
                and not getattr(self, "_next_episode_transition_in_progress", False)
                and remaining > 0
                and remaining <= self._NEXT_EPISODE_PREFETCH_LEAD_SECONDS
            ):
                self._prefetch_next_episode_streams()
            self._update_next_episode_pill(curr_time, duration, is_trailer or media_loading)

            self._update_skip_segment_button(curr_time, duration, is_trailer or media_loading)

            # Track Continue Watching progress and mark verified working stream
            if curr_time >= 0.1 and not media_loading and getattr(self, "stream_queue", None) and not is_trailer:
                last_marked = getattr(self, "_last_marked_stream_idx", None)
                if last_marked != self.stream_queue_index:
                    self._last_marked_stream_idx = self.stream_queue_index
                    self._mark_current_stream_as_working()

            if getattr(self, "_current_playing_item", None) and not is_trailer and not media_loading:
                req_seek = getattr(self, "_request_seek_position", None)
                # If playback was requested to resume at e.g. 1800s, do not let an initial unseeked frame (< 5.0s) overwrite the position
                if req_seek and float(req_seek) > 10.0 and curr_time < 5.0:
                    pass
                else:
                    if req_seek and curr_time >= float(req_seek) - 5.0:
                        self._request_seek_position = None
                    existing_dur = float(self._current_playing_item.get("duration") or 0.0)
                    effective_dur = max(duration, existing_dur)
                    if effective_dur > 0 and duration < effective_dur * 0.85:
                        duration = effective_dur
                    prog = min(1.0, max(0.0, curr_time / duration)) if duration > 0 else 0.0
                    self._current_playing_item["position"] = curr_time
                    self._current_playing_item["duration"] = duration
                    self._current_playing_item["progress"] = prog
                
                last_cw_save = getattr(self, "_last_cw_save_time", 0)
                now = time.time()
                if now - last_cw_save >= 4:
                    self._last_cw_save_time = now
                    # Local saves stay frequent so a crash resumes close to the
                    # playback position, but pushing every local save to Stremio
                    # would be one remote write every few seconds. Rate-limit the
                    # remote scrobble; closing the player still syncs the final
                    # position.
                    last_remote_sync = getattr(self, "_last_cw_remote_sync", 0.0)
                    sync_remote = (now - last_remote_sync) >= 30.0
                    if sync_remote:
                        self._last_cw_remote_sync = now
                    from . import database
                    database.save_continue_watching_async(self._current_playing_item, sync_to_remote=sync_remote)
                    if hasattr(self, "_update_continue_watching_section"):
                        curr_stack = self.main_stack.get_visible_child_name() if hasattr(self, "main_stack") else None
                        if curr_stack != "player":
                            self._update_continue_watching_section()

            self.prev_prog_time = curr_time
        except (mpv.ShutdownError, AttributeError):
            return

    def _update_chapter_marks_and_menu(self, chapters):
        self.video_progress_scale.clear_marks()
        if not chapters:
            self.chapters_menu_btn.set_visible(False)
            return

        for chapter in chapters:
            time_pos = chapter.get("time")
            if time_pos is not None:
                self.video_progress_scale.add_mark(
                    float(time_pos), Gtk.PositionType.TOP, None
                )

        self.chapters_menu_btn.set_visible(True)
        self.chapters_menu.remove_all()

        for i, chapter in enumerate(chapters):
            title = chapter.get("title") or _("Chapter") + f" {i + 1}"
            item = Gio.MenuItem.new(title, None)
            item.set_action_and_target_value("win.select-chapter", GLib.Variant("i", i))
            self.chapters_menu.append_item(item)

    def _navigate_playlist(self, direction: int):
        pos = int(self.mpv.playlist_pos or 0)
        count = int(self.mpv.playlist_count or 0)

        if count > 0:
            self.mpv.playlist_pos = (pos + direction) % count
