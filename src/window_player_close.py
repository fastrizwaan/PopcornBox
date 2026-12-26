# window_player_close.py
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

"""Closing the player: stopping playback, saving progress and returning to the page the player was opened from."""

from .utils import logger, playing_duration
from .preferences import settings
import threading
from . import seek_proxy


class PlayerCloseMixin:
    """Closing the player: stopping playback, saving progress and returning to the page the player was opened from."""

    def _close_player(self, *args, remove_torrent=True):
        PlayerCloseMixin._stop_playback(self, remove_torrent=remove_torrent)
        self._leave_player_page()

    def _stop_playback(self, remove_torrent=True):
        """Save the playing title's progress and end it; the page stays."""
        # Capture this before the reset below: while the requested stream has
        # not started, mpv is still playing the previous media.
        media_loading = (
            getattr(self, "is_loading_stream", False) is True
            and getattr(self, "_stream_media_started", False) is not True
        )
        self._next_episode_transition_in_progress = False
        self._pending_seek_position = None
        self._request_seek_position = None
        self._stream_media_started = False
        self._youtube_safe_mode_active = False
        self._youtube_safe_mode_url = None
        self._youtube_safe_mode_video_url = None
        self.hide_player_loading()
        self._clear_stream_failover()
        self._reset_skip_segments()
        self._cancel_content_advisory()
        self._cancel_next_episode_prefetch()
        self._show_ui()
        if hasattr(self, "revealer_ui"):
            self.revealer_ui.set_reveal_child(True)
        if hasattr(self, "time_popover"):
            try: self.time_popover.popdown()
            except Exception: pass

        if hasattr(self, 'details_box') and self.details_box.get_first_child():
            page = self.details_box.get_first_child()
            if hasattr(page, 'reset_trailer_btn_ui'):
                page.reset_trailer_btn_ui()
            page._auto_play_on_streams_loaded = False
            page._auto_play_next = False

        is_series = False
        curr_season = None
        if getattr(self, "_current_playing_item", None):
            is_series = bool(
                self._current_playing_item.get("type") in ["series", "anime", "tv"]
                or self._current_playing_item.get("season") is not None
                or self._current_playing_item.get("episode") is not None
            )
            curr_season = self._current_playing_item.get("season")
            if hasattr(self, "mpv"):
                try:
                    if media_loading:
                        curr_pos = 0.0
                        curr_dur = 0.0
                    else:
                        curr_pos = float(self.mpv.time_pos or 0.0)
                        curr_dur = playing_duration(self)
                        if getattr(self, "_is_hls_proxy_active", False):
                            curr_pos += getattr(self, "_hls_time_offset", 0.0)
                            if getattr(self, "_hls_total_duration", None):
                                curr_dur = self._hls_total_duration
                    if curr_pos <= 0:
                        curr_pos = float(self._current_playing_item.get("position") or 0.0)
                    if curr_dur <= 0:
                        curr_dur = float(self._current_playing_item.get("duration") or 0.0)

                    existing_dur = float(self._current_playing_item.get("duration") or 0.0)
                    metadata_dur = float(self._current_playing_item.get("runtime") or 0.0) * 60.0
                    effective_dur = max(curr_dur, existing_dur, metadata_dur)
                    if effective_dur > 0 and curr_dur < effective_dur * 0.85:
                        curr_dur = effective_dur

                    if curr_pos > 0:
                        prog = min(1.0, max(0.0, curr_pos / curr_dur)) if curr_dur > 0 else float(self._current_playing_item.get("progress") or 0.01)
                        self._current_playing_item["position"] = curr_pos
                        self._current_playing_item["duration"] = curr_dur
                        self._current_playing_item["progress"] = prog
                        import time
                        self._current_playing_item["last_watched"] = int(time.time())

                    # Capture active audio and subtitle track preferences before closing
                    self._capture_current_track_preferences(self._current_playing_item)

                    if curr_pos > 0 and getattr(self, "stream_queue", None):
                        self._mark_current_stream_as_working()

                    if curr_pos > 0:
                        from . import database
                        # Require genuine completion: at least 600s watched, progress >= 0.92, duration >= 600s
                        # (or for short clips, progress >= 0.92 and duration > 30s)
                        is_genuinely_finished = (
                            prog >= 0.92
                            and (curr_pos >= 600 or (curr_dur < 600 and curr_dur > 30 and (curr_dur - curr_pos) <= 30))
                        )
                        if is_genuinely_finished:
                            if is_series:
                                self._advance_continue_watching_for_item(self._current_playing_item)
                            else:
                                item_id = self._current_playing_item.get("id") or self._current_playing_item.get("imdb_id")
                                database.remove_continue_watching(item_id, blacklist=False)
                        else:
                            database.save_continue_watching_async(self._current_playing_item)
                except Exception as e:
                    logger.debug(f"Error saving progress on close player: {e}")

        if hasattr(self, "_cancel_hls_seek_debounce"):
            self._cancel_hls_seek_debounce()
        self._hls_loading_target = None
        if hasattr(self, "_reset_subtitle_timing"):
            self._reset_subtitle_timing()

        # Ensure MPV watch later config is written before stopping playback
        if hasattr(self, 'mpv'):
            try:
                if settings.get_boolean("save-video-position"):
                    self.mpv.write_watch_later_config()
            except Exception:
                pass
            try: self.mpv.stop()
            except Exception: pass

        self._seek_proxy_candidate = None
        try:
            seek_proxy.close_all()
        except Exception:
            pass
        if getattr(self, "_is_hls_proxy_active", False):
            old_sess = getattr(self, "_hls_session_id", None)
            if old_sess:
                try:
                    from . import hls_proxy
                    hls_proxy.close_session(old_sess)
                except Exception:
                    pass
            self._is_hls_proxy_active = False
            self._hls_session_id = None
            self._hls_time_offset = 0.0
            self._hls_total_duration = None

        self._hls_prep_url = None
        self._extracted_hls_subtitles = []
        self._hls_master_session = None
        self._cancel_external_subtitle_fetch()
        self._current_playing_item = None
        from . import player
        # stop_player inspects torrent stats, hits the disk and may wait on the
        # trailer process. Run it off the GTK thread; pinning info_hash keeps it
        # from racing a stream started right after this close.
        stream_hash = getattr(player, "_streaming_hash", None)
        threading.Thread(
            target=player.stop_player,
            kwargs={
                "remove_torrent": remove_torrent,
                "is_series": is_series,
                "season": curr_season,
                "info_hash": stream_hash,
            },
            daemon=True,
            name="PlayerStopWorker",
        ).start()
        self.stream_queue = []
        self.stream_queue_index = 0
        if hasattr(self, "_update_continue_watching_section"):
            self._update_continue_watching_section()
        if hasattr(self, "main_stack") and self.main_stack.get_visible_child_name() == "continue_watching":
            if hasattr(self, "_populate_local_db_page"):
                self._populate_local_db_page("continue_watching")

    def _leave_player_page(self):
        """Go back to the page the player was opened from; past it to the
        list when it was opened only to play (see _on_movie_clicked's
        return_to_list)."""
        details_page = self.details_box.get_first_child() if hasattr(self, "details_box") else None
        skip_details = bool(
            details_page is not None
            and getattr(details_page, "_return_past_details", False)
            and not getattr(details_page, "_destroyed", False)
        )
        restored = False
        if hasattr(self, "nav_stack") and self.nav_stack:
            while self.nav_stack and self.nav_stack[-1].get("main_page") == "player":
                self.nav_stack.pop()
            if self.nav_stack:
                prev = self.nav_stack.pop()
                self._restore_nav_entry(prev)
                restored = True

        if not restored:
            prev_page = getattr(self, 'previous_page_before_player', None)
            if prev_page and prev_page != "player":
                self._restore_nav_entry({"main_page": prev_page})
            else:
                page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
                if page and not getattr(page, "_destroyed", False):
                    self.main_stack.set_visible_child_name("details")
                    if hasattr(page, 'update_continue_btn'):
                        page.update_continue_btn()
                else:
                    self.main_stack.set_visible_child_name("library")

        self.previous_page_before_player = None
        if hasattr(self, "_restore_pre_playback_window_size"):
            self._restore_pre_playback_window_size()
        if (
            skip_details
            and self.main_stack.get_visible_child_name() == "details"
            and self.details_box.get_first_child() is details_page
        ):
            self._go_back()

    def _return_from_empty_player(self):
        """Playback gave up before any media started: leave the player screen.

        The loading screen opens the player page before a stream is chosen. If
        no stream turns up, hiding the loading screen alone left a blank
        player; go back to the page it was opened from instead (normally the
        details page). Nothing to save: no media ever played.
        """
        self.hide_player_loading()
        self._next_episode_transition_in_progress = False
        if not hasattr(self, "main_stack") or self.main_stack.get_visible_child_name() != "player":
            return
        # Something is still playing (not idle and, with keep-open, not parked
        # on the last frame of a finished file): stay on the player.
        mpv_player = getattr(self, "mpv", None)
        try:
            if (
                mpv_player is not None
                and getattr(mpv_player, "idle_active", True) is False
                and not getattr(mpv_player, "eof_reached", False)
            ):
                return
        except Exception:
            pass
        self._leave_player_page()
