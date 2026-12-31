# window_observers.py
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

"""mpv event callbacks, property observers and message handlers for the player window."""

import re
import os
import time
from typing import cast
from gettext import gettext as _

import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib
import mpv

from .playlist import Playlist, PlaylistItemObj
from .preferences import settings
from .utils import (
    logger,
    playback_trace,
    is_local_path,
    idle_add_once,
    timeout_add_once,
    timeout_add_seconds_once,
)
from . import queued_media, sync_debug, window_clip
from .subtitle_files import is_from_stream

_HTTP_STATUS_RE = re.compile(r"HTTP error (\d{3})", re.IGNORECASE)
_LOAD_ERROR_RE = re.compile(r"failed to (?:open|recognize|resolve)|connection|timed out|unrecognized|no such|tls", re.IGNORECASE)


class MpvObserversMixin:
    """Hooks the window up to mpv's events and property changes."""

    def _on_mpv_log(self, level, component, message):
        """mpv's warnings (its event thread). end-file only says "loading
        failed"; the HTTP status and the reason are in these lines."""
        text = str(message or "").strip()
        status = _HTTP_STATUS_RE.search(text)
        if status:
            self._stream_http_status = int(status.group(1))
        # Until the file opens, whatever mpv or FFmpeg complains about may be
        # the only reason given for a stream that does not.
        opening = getattr(self, "_mpv_file_loaded", None) is False and (
            level in ("error", "fatal") or str(component).startswith("ffmpeg"))
        if not text or not (status or opening or _LOAD_ERROR_RE.search(text)):
            return
        traced = getattr(self, "_mpv_errors_traced", 0)
        if traced < 6:  # a bad stream repeats itself for every segment
            self._mpv_errors_traced = traced + 1
            playback_trace("mpv error", re.sub(r"https?://\S+", "<link>", f"{component}: {text}")[:180])

    def _setup_observers(self):
        @self.mpv.event_callback("start-file")
        def on_start_file(_event):
            playback_trace("mpv start-file")
            sync_debug.log(f"mpv start-file path={str(self.mpv.path)[:120]}")
            idle_add_once(self.spinner.set_visible, True)
            self.loaded_path = str(self.mpv.path)
            self._mpv_file_loaded = False
            self._playback_ready = self._picture_drawn = False
            self._frame_expected = True
            self._file_loaded_at = None
            self._ended_early = False
            self._hls_clock_checked = False
            self._stream_http_status = None
            self._mpv_errors_traced = 0
            self._file_load_seq = int(getattr(self, "_file_load_seq", 0) or 0) + 1
            self._subtitles_configured_for_file = False
            self._stream_media_started = True
            # First time-pos of this file: a resume reports the start offset
            # before any frame is decoded (see on_time_change).
            self._time_pos_baseline = None
            idle_add_once(self._reset_stall_monitor)
            # Queued before this file's clock and file-loaded updates.
            started = queued_media.entry_started(self)
            if started:
                idle_add_once(queued_media.sync, self, started)

        @self.mpv.event_callback("playback-restart")
        def on_playback_restart(_event):
            playback_trace("mpv playback-restart")
            sync_debug.milestone("video frame (playback-restart)", f"time-pos={self.mpv.time_pos}")
            load_seq = int(getattr(self, "_file_load_seq", 0) or 0)
            self._playback_ready = True
            def update():
                self._on_playback_ready(load_seq)
                if hasattr(self, "gl_area"):
                    self.gl_area.queue_render()
            idle_add_once(update)

        @self.mpv.event_callback("video-reconfig")
        def on_video_reconfig(_event):
            playback_trace("mpv video-reconfig")
            sync_debug.run_async(sync_debug.describe_video, self.mpv, "video-reconfig")
            idle_add_once(self._fit_window_to_video)

        @self.mpv.event_callback("file-loaded")
        def on_files_loaded(_event):
            playback_trace("mpv file-loaded")
            sync_debug.log("mpv file-loaded")
            self._file_loaded_at = time.monotonic()
            load_seq = int(getattr(self, "_file_load_seq", 0) or 0)
            def update():
                try:
                    if int(getattr(self, "_file_load_seq", 0) or 0) != load_seq:
                        return
                    self._mpv_file_loaded = True
                    trial = getattr(self, "_player_user_agent_trial", None)
                    if trial:
                        self._player_user_agent_trial = None
                        from .stream_processing import remember_player_user_agent_host
                        remember_player_user_agent_host(trial)
                    self._hls_loading_target = None
                    self._next_episode_transition_in_progress = False
                    self._update_playlist_nav_sensitivity()
                    if getattr(self, "_unpause_when_loaded", False):
                        # mpv paused at the end of the recording before it.
                        self._unpause_when_loaded = False
                        self.mpv.pause = False
                    self._sync_record_btn()
                    self._sync_clip_btn()
                    if getattr(self, "is_loading_stream", False):
                        # The file opened, but a slow host can take a minute
                        # to deliver the first frame (more at a resume
                        # offset). Keep the loading screen and give the first
                        # frame its own timeout, so a stream that cannot keep
                        # up fails over instead of sitting on a frozen frame.
                        # playback-restart hides it once a frame is shown.
                        self.update_player_loading(_("Buffering..."))
                        if getattr(self, "stream_queue", None):
                            self._start_stream_loading_watchdog(getattr(self, "stream_request_id", 0))
                    else:
                        self.hide_player_loading()
                        self.spinner.set_visible(False)
                    self._start_skip_segment_lookup()
                    self._fit_window_to_video()
                    if hasattr(self, "gl_area"):
                        self.gl_area.queue_render()
                    if hasattr(self, 'details_box') and self.details_box.get_first_child():
                        page = self.details_box.get_first_child()
                        if hasattr(page, 'reset_trailer_btn_ui'):
                            page.reset_trailer_btn_ui()
                    self.is_local_path = is_local_path(self.mpv.path)
                    self.start_page.set_sensitive(True)
                    self._hide_ui_timeout()

                    if getattr(self, "_seek_after_loaded", None):
                        try:
                            target_seek = float(self._seek_after_loaded)
                            cur_pos = float(self.mpv.time_pos or 0.0)
                            if abs(cur_pos - target_seek) > 3.0:
                                self.mpv.seek(target_seek, reference="absolute+keyframes")
                        except Exception as e:
                            logger.debug(f"Seek on file-loaded failed: {e}")
                        self._seek_after_loaded = None
                    
                    if hasattr(self, "_apply_pending_local_subtitle"):
                        self._apply_pending_local_subtitle()

                    if hasattr(self, "_check_and_configure_subtitles"):
                        self._check_and_configure_subtitles()

                    if hasattr(self, "_restore_audio_and_subtitle_preferences"):
                        self._restore_audio_and_subtitle_preferences()


                    if hasattr(self, "_try_add_pending_subtitles"):
                        self._try_add_pending_subtitles()

                    self._restore_carried_subtitles()

                    if hasattr(self, "_sync_mpv_sub_delay"):
                        self._sync_mpv_sub_delay()
                    # For a subtitle chosen before the file was loaded.
                    self._autosync_subtitle()

                    sync_debug.run_async(sync_debug.describe_video, self.mpv, "file-loaded")
                    sync_debug.run_async(sync_debug.describe_subtitle_tracks, self.mpv,
                                         getattr(self, "_subtitle_meta", None), "file-loaded")
                    sync_debug.start_sampler(self.mpv, "after file-loaded", 40)
                    # A stream named right can still hold another film.
                    if hasattr(self, "_check_wrong_file"):
                        self._check_wrong_file()

                    if settings.get_boolean("thumbnail-preview"):
                        self.thumb_preview.props.visible = True
                        self.setup_preview_player()
                    else:
                        self.thumb_preview.props.visible = False
                        if self.preview_player:
                            self.preview_player.terminate()
                            self.preview_player = None

                    self.app_mpris._update_metadata()
                except mpv.ShutdownError:
                    pass

            idle_add_once(update)
            timeout_add_seconds_once(5, setattr, self, "error_count", 0)

        @self.mpv.event_callback("end-file")
        def on_end_file(event):
            try:
                info = event.as_dict()
                reason = info.get("reason")
                raw_error = info.get("file_error", b"")
                error = raw_error.decode("utf-8", errors="ignore") if isinstance(raw_error, bytes) else str(raw_error or "")
                reason_text = reason.decode("utf-8", errors="ignore") if isinstance(reason, bytes) else str(reason or "")
                playback_trace("mpv end-file", f"{reason_text} {error}".strip())
                if reason_text == "redirect" and getattr(self, "_seek_proxy_candidate", None):
                    self._play_video_in_zip()

                # A previous stream can emit an end-file event as the next one
                # starts loading. Ignore replacement events that occur before
                # the new media has started, but process real open/read errors
                # so dead/expired streams can trigger failover.
                if getattr(self, "is_loading_stream", False):
                    if reason != b"error":
                        return
                    if not getattr(self, "_stream_media_started", False):
                        if "no audio or video data played" in error.lower() or "aborted" in error.lower():
                            logger.debug(f"Ignoring previous stream displacement: {error}")
                            return

                curr_pos = self.mpv.playlist_pos

                if reason == b"error":
                    is_yt = bool(
                        (self.loaded_path and isinstance(self.loaded_path, str) and ("youtube.com" in self.loaded_path.lower() or "youtu.be" in self.loaded_path.lower() or "googlevideo.com" in self.loaded_path.lower()))
                        or (isinstance(getattr(self, "_current_playing_item", None), dict) and any(
                            k in str(self._current_playing_item.get("stream_url", "")).lower() for k in ["youtube.com", "youtu.be", "googlevideo.com"]
                        ))
                    )
                    # A YouTube plugin's full movie/episode is not a trailer:
                    # on failure it moves on to the next stream in the queue.
                    is_trailer = (is_yt and self._is_playing_trailer()) or bool((getattr(self, "_current_playing_item", None) or {}).get("is_trailer"))

                    # Whether the direct URL ever loaded: _stream_media_started
                    # is already True here (start-file sets it). mpv opens an
                    # HLS master served as text/plain (vaplayer /plp/ links) as
                    # a plain playlist and fails each host-less entry; those
                    # errors must wait for the proxy, not skip queue streams.
                    if (
                        not is_trailer
                        and getattr(self, "_hls_prep_url", None)
                        and not getattr(self, "_mpv_file_loaded", False)
                    ):
                        logger.warning(f"[HLS] Direct fast-start failed while proxy probe is active ({error}); awaiting HLS proxy")
                        self._last_stream_error = str(error)
                        self._hls_fast_start_error = True
                        return

                    idle_add_once(self.spinner.set_visible, False)
                    idle_add_once(self.start_page.set_sensitive, True)

                    has_stream_queue = bool(getattr(self, "stream_queue", None))

                    # Avoid stopping playback on last file/folder error. Not
                    # for a stream queue: its one-item playlist would reload
                    # the same dead URL, fail again within a millisecond, and
                    # spin forever (and the failover below moves on anyway).
                    playlist_count = cast(int, self.mpv.playlist_count)
                    if not has_stream_queue and curr_pos == playlist_count - 1:
                        self.mpv.playlist_pos = 0

                    # One failover per loaded file: repeated end-file events
                    # for the same load must not skip several streams at once.
                    load_seq = int(getattr(self, "_file_load_seq", 0) or 0)
                    if has_stream_queue and getattr(self, "_failover_load_seq", None) == load_seq:
                        return
                    if has_stream_queue:
                        self._failover_load_seq = load_seq

                    self.error_count += 1
                    self._last_stream_error = str(error)

                    if is_yt and not getattr(self, "_youtube_safe_mode_active", False):
                        logger.warning(f"[YouTube] Direct MPV playback failed ({error}), falling back to safe mode")
                        def _trigger_safe_mode():
                            if not self._try_youtube_safe_mode():
                                self._handle_youtube_failure(is_trailer)
                        idle_add_once(_trigger_safe_mode)
                        return

                    if is_trailer:
                        idle_add_once(self._handle_youtube_failure, True)
                    elif getattr(self, "stream_queue", None) and len(self.stream_queue) > 0:
                        idle_add_once(self._try_next_stream_in_queue)
                    else:
                        idle_add_once(self._show_toast, _("File Error") + f": {error}")
                        if self.error_count == 20:
                            self.mpv.stop()
                            self.shuffle_toggle_btn.set_active(False)
                            self.error_count = 0
                elif reason == b"eof":
                    idle_add_once(self.spinner.set_visible, False)
                    idle_add_once(self.start_page.set_sensitive, True)
                    if not self.mpv.keep_open and self.mpv.idle_active and not self.startup:
                        idle_add_once(self._handle_eof)
                else:
                    idle_add_once(self.spinner.set_visible, False)
                    idle_add_once(self.start_page.set_sensitive, True)
            except mpv.ShutdownError:
                pass

        @self.mpv.property_observer("path")
        def on_path_change(_name, has_file):
            if has_file:
                idle_add_once(self.play_pause_btn.set_sensitive, has_file)

        @self.mpv.property_observer("playlist-count")
        def on_playlist_count_change(_name, _count):
            self.playlist_changed = True
            if isinstance(self.visible_dialog, Playlist):
                if self.playlist_debounce_id > 0:
                    GLib.source_remove(self.playlist_debounce_id)
                    self.playlist_debounce_id = 0
                self.playlist_debounce_id = timeout_add_once(75, self._splice_playlist)
            idle_add_once(self._update_playlist_nav_sensitivity)

        @self.mpv.property_observer("playlist-pos")
        def on_playlist_pos_changed(_name, pos):
            def update_playing_item():
                try:
                    prev_p = self.playlist_prev_pos
                    # pos is -1 while idle: get_item(-1) yields None, and an
                    # exception there used to skip marking the new item as
                    # playing for the whole first track.
                    if prev_p != pos:
                        prev_obj = cast(PlaylistItemObj, self.playlist_ls.get_item(prev_p))
                        if prev_obj is not None:
                            prev_obj.playing = False
                    curr_obj = cast(PlaylistItemObj, self.playlist_ls.get_item(pos))
                    if curr_obj is not None:
                        curr_obj.playing = True
                except (AttributeError, OverflowError):
                    pass
                finally:
                    self.playlist_prev_pos = pos

            idle_add_once(update_playing_item)

        @self.mpv.property_observer("loop-playlist")
        def on_loop_playlist_change(_name, value):
            def update():
                self.loop_playlist_btn.set_active(value == "inf")
                self._update_playlist_nav_sensitivity()
                self.app_mpris._update_loop()

            idle_add_once(update)

        @self.mpv.property_observer("loop-file")
        def on_loop_file_change(_name, value):
            def update():
                self.app_mpris._update_loop()

            idle_add_once(update)

        @self.mpv.property_observer("fullscreen")
        def on_fs_change(_name, value):
            def update():
                icon = (
                    "popcornbox-view-restore-symbolic"
                    if value
                    else "popcornbox-view-fullscreen-symbolic"
                )
                text = _("Exit Fullscreen") if value else _("Fullscreen")
                self.fullscreen_btn.set_tooltip_text(text)
                self.fullscreen_btn.set_icon_name(icon)
                self._sync_fullscreen(value)

            idle_add_once(update)
            self._hide_ui_timeout()

        @self.mpv.property_observer("time-pos")
        def on_time_change(_name, value):
            if value is not None and getattr(self, "_mpv_file_loaded", False) and not getattr(self, "_hls_clock_checked", False):
                self._hls_clock_checked = True
                if getattr(self, "_is_hls_proxy_active", False):
                    offset = float(getattr(self, "_hls_time_offset", 0.0) or 0.0)
                    if offset > 10.0 and float(value) >= offset - 4.0:
                        idle_add_once(self._reconcile_non_rebased_hls_clock, float(value))
            if value and float(value) > 0.05:
                if getattr(self, "is_loading_stream", False):
                    # A resume reports its start offset before any frame is
                    # decoded; only movement away from it means playback.
                    baseline = getattr(self, "_time_pos_baseline", None)
                    if baseline is None:
                        self._time_pos_baseline = float(value)
                    elif abs(float(value) - baseline) > 0.05:
                        # Once mpv is ready the first drawn frame ends the wait.
                        if not getattr(self, "_playback_ready", False):
                            idle_add_once(self.hide_player_loading)
            idle_add_once(self._update_progress, float(value or 0))

        @self.mpv.property_observer("demuxer-cache-time")
        def on_cache_time_change(_name, value):
            idle_add_once(self._update_buffered, value)

        @self.mpv.property_observer("seeking")
        def on_seeking_change(_name, _is_seeking):
            if _is_seeking:
                # A refill right after a seek is expected; the stall monitor
                # does not count it against the stream (window_playback).
                self._last_seek_at = time.monotonic()
            idle_add_once(self.app_mpris._emit_seeked)

        @self.mpv.property_observer("duration")
        def on_duration_change(_name, value):
            idle_add_once(self._update_duration, float(value or 0))

        @self.mpv.property_observer("eof-reached")
        def on_eof_reached(_name, reached):
            if reached and not window_clip.choosing(self):
                self._note_end_reached(getattr(self.mpv, "duration", None))

        @self.mpv.property_observer("cache-speed")
        def on_cache_speed(_name, value):
            self._cache_speed = value

        @self.mpv.property_observer("paused-for-cache")
        def on_paused_for_cache(_name, paused):
            idle_add_once(self._on_cache_stall_change, bool(paused))
            self._cache_paused = bool(paused)
            def update():
                if paused:
                    if not self._cache_paused:
                        return  # Over already: no flash of the loading screen.
                    if hasattr(self, "player_loading_box"):
                        self.player_loading_box.set_visible(True)
                    if hasattr(self, "spinner"):
                        self.spinner.set_visible(True)
                    if hasattr(self, "player_buffering_label"):
                        self.player_buffering_label.set_text(_("Buffering..."))
                    self._start_loading_detail()
                else:
                    if not getattr(self, "is_loading_stream", False):
                        self.hide_player_loading()
            if paused:
                timeout_add_once(400, update)
            else:
                idle_add_once(update)

        @self.mpv.property_observer("mute")
        def on_mute_change(_name, muted):
            def update_mute():
                self.mute_toggle_btn.handler_block(self.mute_handler_id)
                self.mute_toggle_btn.set_active(muted)
                self.mute_toggle_btn.handler_unblock(self.mute_handler_id)
                self._update_volume_icon()
                show_icon = None

                try:
                    show_icon = self.mpv._get_property("user-data/show-icon")
                except AttributeError:
                    pass

                if show_icon == "yes":
                    self.icon_indicator.props.icon_name = (
                        self.volume_menu_btn.props.icon_name
                    )
                    self._show_icon_indicator()
                    self.mpv._set_property("user-data/show-icon", None)

            idle_add_once(update_mute)

        @self.mpv.property_observer("volume")
        def on_volume_change(_name, value):
            def update_icon_and_vol_adj():
                vol = int(value)
                # block the signal to not trigger value-changed
                self.volume_scale.handler_block(self.volume_handler_id)
                self.volume_scale_adj.set_value(vol)
                self.volume_scale.handler_unblock(self.volume_handler_id)

                if vol > 0 and self.mpv.mute:
                    self.mpv.mute = False

                if self.volume_menu_btn.props.active:
                    self.mpv.show_text(_("Volume") + f": {vol}%")

                self._update_volume_icon()
                settings.set_int("volume", vol)
                self.app_mpris._update_volume(vol)

            idle_add_once(update_icon_and_vol_adj)

        track_map = {
            "sid": "select-subtitle",
            "aid": "select-audio",
            "vid": "select-video",
        }

        def on_track_change(name, value):
            def set_track():
                action_name = track_map.get(name) or ""
                if isinstance(value, bool):
                    val = 0
                elif isinstance(value, int):
                    val = value
                else:
                    track_type = {"sid": "sub", "aid": "audio", "vid": "video"}.get(name)
                    tracks = getattr(self.mpv, "track_list", []) or []
                    sel = next((t for t in tracks if t.get("type") == track_type and t.get("selected")), None)
                    val = int(sel.get("id", 0)) if sel else 0
                if name == "aid" and getattr(self, "_audio_graph", None):
                    # With the audio graph active mpv reports aid=no; the
                    # graph holds the real selection.
                    val = self._current_audio_track_id()
                if action := self.lookup_action(action_name):
                    action.set_state(  # pyright: ignore[reportAttributeAccessIssue]
                        GLib.Variant("i", val)
                    )
                if name == "sid":
                    tracks_dbg = getattr(self.mpv, "track_list", []) or []
                    sel_dbg = next((t for t in tracks_dbg if t.get("type") == "sub" and int(t.get("id", 0)) == val), None)
                    kind = "off" if not sel_dbg else ("EXTERNAL" if sel_dbg.get("external") else "INBUILT")
                    sync_debug.log(f"subtitle selection -> sid={val} {kind} lang={(sel_dbg or {}).get('lang')} "
                                   f"title={(sel_dbg or {}).get('title')!r} by_user={getattr(self, '_user_selected_subtitle', False)}")
                    if val > 0 and getattr(self, "_mpv_file_loaded", False):
                        sync_debug.start_sampler(self.mpv, f"subtitle switched to sid={val}", 20)
                if name == "sid" and val > 0:
                    tracks = getattr(self.mpv, "track_list", []) or []
                    selected = next((track for track in tracks if track.get("type") == "sub" and int(track.get("id", 0)) == val), None)
                    if selected:
                        external_path = selected.get("external-filename") or selected.get("external_filename")
                        if ((selected.get("external") or external_path) and not is_from_stream(external_path)
                                and getattr(self, "_user_selected_subtitle", False) is True):
                            self._remember_external_subtitle(
                                external_path,
                                lang=selected.get("lang"),
                                title=selected.get("title"),
                                copy_to_managed=True,
                            )

            idle_add_once(set_track)

            if name == "sid" and value:
                idle_add_once(self._autosync_subtitle)

        for prop in track_map.keys():
            self.mpv.property_observer(prop)(on_track_change)

        @self.mpv.property_observer("sub-delay")
        def on_sub_delay_change(_name, value):
            sync_debug.log(f"sub-delay -> {value}")

        @self.mpv.property_observer("track-list")
        def on_track_list_change(_name, track_list):
            sub_sig = tuple((t.get("id"), t.get("external-filename")) for t in (track_list or []) if t.get("type") == "sub")
            if sub_sig != getattr(self, "_sync_debug_sub_sig", None):
                self._sync_debug_sub_sig = sub_sig
                if track_list:
                    sync_debug.run_async(sync_debug.describe_subtitle_tracks, self.mpv,
                                         getattr(self, "_subtitle_meta", None), "subtitle tracks changed")
            idle_add_once(self._update_track_menus, track_list)
            if getattr(self, "_subtitles_configured_for_file", False) is not True and getattr(self, "_user_selected_subtitle", False) is not True:
                idle_add_once(self._on_track_list_for_subtitles, track_list)
            if getattr(self, "_tracks_restored_for_file", False) is not True and getattr(self, "_user_selected_audio", False) is not True:
                idle_add_once(self._restore_audio_and_subtitle_preferences, track_list)

        @self.mpv.property_observer("playlist-pos")
        def on_pl_pos_change(_name, _value):
            idle_add_once(self._update_playlist_nav_sensitivity)

        @self.mpv.property_observer("chapter-list")
        def on_chapter_list_change(_name, chapters):
            self.chapters = sorted(chapters, key=lambda c: c.get("time", 0))
            idle_add_once(self._update_chapter_marks_and_menu, self.chapters)

        @self.mpv.property_observer("chapter")
        def on_chapter_change(_name, chapter_idx):
            if chapter_idx is not None and self.chapters_menu_btn.get_active():
                idle_add_once(self._sync_chapter_menu_selected)

        @self.mpv.property_observer("pause")
        def on_pause_change(_name, paused):
            # Parked at the end (keep-open): rewind, so that it can be replayed.
            # The rewind also takes back eof-reached, before its own observer
            # may have run.
            if self.mpv.eof_reached:
                if window_clip.choosing(self):
                    idle_add_once(self._clip_at_end)
                elif not self._note_end_reached(self.mpv.duration):
                    self.mpv.seek(0, reference="absolute")

            idle_add_once(self._sync_inhibit)
            idle_add_once(self._update_play_pause_icon, paused)
            idle_add_once(self._on_user_pause_change, bool(paused))

        @self.mpv.property_observer("idle-active")
        def on_idle_change(_name, is_idle):
            def update_state():
                self.actions["open-sub-menu"].set_enabled(not is_idle)
                self.actions["open-audio-menu"].set_enabled(not is_idle)

                self.title_widget.set_visible(not is_idle)
                self.start_page.set_visible(is_idle and not getattr(self, "is_loading_stream", False))
                self.controls_box.set_visible(not is_idle)
                self.gl_area.set_visible(not is_idle or getattr(self, "is_loading_stream", False))

                if is_idle:
                    self.error_count = 0
                    self.revealer_ui.set_reveal_child(True)
                    self.set_title(_("PopcornBox"))
                    self.hide_icon_indicator = True
                    if isinstance(self.visible_dialog, Playlist):
                        self.visible_dialog.close()

                self._sync_inhibit()

            self.startup = False

            idle_add_once(update_state)

        @self.mpv.property_observer("media-title")
        def on_title_change(_name, title):
            def set():
                try:
                    if title == self.mpv.filename:
                        title_no_ext = os.path.splitext(title)[0]
                        self.set_title(title_no_ext)
                        self.title_widget.set_title(title_no_ext)
                    else:
                        self.set_title(title)
                        self.title_widget.set_title(title)
                        pos = abs(cast(int, self.mpv.playlist_pos))
                        if obj := cast(PlaylistItemObj, self.playlist_ls.get_item(pos)):
                            obj.notify("playing")

                    self.hide_icon_indicator = False
                    self.app_mpris._update_props()
                except mpv.ShutdownError:
                    pass

            if title:
                idle_add_once(set)

        @self.mpv.property_observer("sub-scale")
        def on_sub_scale_change(_name, value):
            if self.visible_dialog is None:
                idle_add_once(settings.set_double, "subtitle-scale", value)

        @self.mpv.property_observer("sub-visibility")
        @self.mpv.property_observer("sid")
        def on_sub_vis_change(name, value):
            def set_icon():
                try:
                    sub_on_icon = "popcornbox-subtitles-symbolic"
                    sub_off_icon = "popcornbox-subtitles-off-symbolic"

                    sub_on = (value == "auto" or value) and self.mpv.sid
                    self.subtitles_menu_btn.props.icon_name = (
                        sub_on_icon if sub_on else sub_off_icon
                    )

                    if name != "sub-visibility":
                        return

                    show_icon = None

                    try:
                        show_icon = self.mpv._get_property("user-data/show-icon")
                    except AttributeError:
                        pass

                    if show_icon == "yes":
                        icon = sub_on_icon if sub_on else sub_off_icon
                        self.icon_indicator.props.icon_name = icon
                        self._show_icon_indicator()
                        self.mpv._set_property("user-data/show-icon", None)
                except mpv.ShutdownError:
                    pass

            idle_add_once(set_icon)

        @self.mpv.property_observer("aid")
        def on_aid_change(_name, value):
            def set_icon():
                graph = getattr(self, "_audio_graph", None)
                audio_on = (not graph.get("muted")) if graph else (value == "auto" or value)
                self.audio_tracks_menu_btn.props.icon_name = (
                    "popcornbox-audio-symbolic" if audio_on else "popcornbox-audio-off-symbolic"
                )

            idle_add_once(set_icon)

        @self.mpv.message_handler("popcornbox-sub-delay")
        def on_sub_delay_step(delta="0"):
            idle_add_once(self._on_sub_delay_step, delta)

        @self.mpv.message_handler("popcornbox-sub-step")
        def on_sub_step(step="0"):
            idle_add_once(self._on_sub_step, step)

        @self.mpv.property_observer("vid")
        def on_vid_change(_name, value):
            idle_add_once(self.audio_only_icon.set_visible, not bool(value))
            if not value:
                # clear the last frame, which sometimes can still be present
                idle_add_once(self.gl_area.queue_render)

        @self.mpv.property_observer("video-zoom")
        def on_zoom_change(_name, value):
            if round(value, 2) == 0.00:
                self.mpv["video-align-x"] = 0
                self.mpv["video-align-y"] = 0

        @self.mpv.property_observer("vo")
        def on_vo_change(_name, vo_list):
            try:
                if vo_list[0].get("name") != "libmpv":
                    self.mpv["vo"] = "libmpv"
            except mpv.ShutdownError:
                pass

        @self.mpv.event_callback("shutdown")
        def on_quit(_event):
            idle_add_once(self.close)
