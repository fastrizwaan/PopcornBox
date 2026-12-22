# window_player_loading.py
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

"""Player loading overlay, stream/trailer loading watchdogs and the wrong-file check."""

import gi
from gettext import gettext as _
from . import i18n, loading_info
from .utils import (
    logger,
    playback_trace,
)
import threading
import time
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, GLib, Gtk, Pango
from .stream_types import is_youtube_full_video
from .window_common import (
    stream_loading_timeout_seconds,
    torrent_loading_timeout_seconds,
    _is_torrent_stream,
)


class PlayerLoadingMixin:
    """Player loading overlay, stream/trailer loading watchdogs and the wrong-file check."""

    def show_player_loading(self, text=None, title=None, stream=None, note=None):
        """Show the loading screen. ``stream`` is the link being opened, which
        the lines under ``text`` describe; ``note`` is one more line there."""
        if text is None:
            text = _("Fetching metadata...")
        self._loading_info = {
            "stream": stream, "note": note, "since": time.monotonic(),
            "load_seq": int(getattr(self, "_file_load_seq", 0) or 0),
        }
        self._cache_speed = None
        playback_trace("show_player_loading", str(text or ""))
        # Set transition state synchronously. The idle-active observer can run
        # before the queued UI callback and otherwise briefly reveal the player
        # welcome page while a stream is being prepared.
        self.is_loading_stream = True
        if hasattr(self, "start_page") and hasattr(self.start_page, "set_visible"):
            self.start_page.set_visible(False)
        self._cancel_all_background_fetching(cancel_streams=False)
        playback_trace("background fetching cancelled")
        curr_page = self.main_stack.get_visible_child_name() if hasattr(self, "main_stack") else None
        if curr_page and curr_page != "player":
            if hasattr(self, "_capture_pre_playback_window_size"):
                self._capture_pre_playback_window_size()
            self.previous_page_before_player = curr_page
            self._push_current_nav_state()
        GLib.idle_add(self._show_player_loading_ui, text, title)

    def _show_player_loading_ui(self, text, title=None):
        playback_trace("loading screen shown (idle latency)")
        curr_page = self.main_stack.get_visible_child_name() if hasattr(self, "main_stack") else None
        if curr_page and curr_page != "player":
            if hasattr(self, "_capture_pre_playback_window_size"):
                self._capture_pre_playback_window_size()
            self.previous_page_before_player = curr_page
            self._push_current_nav_state()
        self.is_loading_stream = True
        self.main_stack.set_visible_child_name("player")
        if hasattr(self, "start_page") and hasattr(self.start_page, "set_visible"):
            self.start_page.set_visible(False)
        if hasattr(self, "gl_area") and hasattr(self.gl_area, "set_visible"):
            self.gl_area.set_visible(True)
        if hasattr(self, "player_loading_box") and hasattr(self.player_loading_box, "set_visible"):
            self.player_loading_box.set_visible(True)
        if hasattr(self, "spinner") and hasattr(self.spinner, "set_visible"):
            self.spinner.set_visible(True)
        if hasattr(self, "player_buffering_label") and hasattr(self.player_buffering_label, "set_text"):
            self.player_buffering_label.set_text(text)
        self._start_loading_detail()

        if title and hasattr(self, "title_widget") and hasattr(self.title_widget, "set_title"):
            self.title_widget.set_title(title)
            self.title_widget.set_visible(True)
            self._show_ui()

    def _start_loading_detail(self):
        """Keep the lines under the loading text up to date, once a second."""
        box = getattr(self, "player_loading_box", None)
        if not isinstance(box, Gtk.Box):
            return
        if getattr(self, "_loading_detail_label", None) is None:
            label = Gtk.Label(justify=Gtk.Justification.CENTER, halign=Gtk.Align.CENTER, wrap=True,
                              max_width_chars=60, ellipsize=Pango.EllipsizeMode.NONE)
            label.add_css_class("player-loading-detail")
            box.append(label)
            self._loading_detail_label = label
        self._refresh_loading_detail()
        if not getattr(self, "_loading_detail_id", None):
            self._loading_detail_id = GLib.timeout_add_seconds(1, self._on_loading_detail_tick)

    def _on_loading_detail_tick(self):
        if not self.player_loading_box.get_visible():
            self._loading_detail_id = None
            return GLib.SOURCE_REMOVE
        self._refresh_loading_detail()
        return GLib.SOURCE_CONTINUE

    def _refresh_loading_detail(self):
        text = self._loading_detail_text()
        self._loading_detail_label.set_text(text)
        self._loading_detail_label.set_visible(bool(text))

    def _loading_detail_text(self):
        if not getattr(self, "is_loading_stream", False):
            # Playback ran out of data: only the speed is news.
            return loading_info.speed_text(getattr(self, "_cache_speed", None))
        info = getattr(self, "_loading_info", None) or {}
        now = time.monotonic()
        waited = now - info.get("since", now)
        stream = info.get("stream")
        lines = [loading_info.describe_stream(stream)]
        started = int(getattr(self, "_file_load_seq", 0) or 0) > info.get("load_seq", 0)
        if not _is_torrent_stream(stream) if stream is not None else started:
            deadline = getattr(self, "_stream_loading_deadline", None) if stream is not None else None
            lines.append(loading_info.progress_line(
                waited, started=started, opened=started and bool(getattr(self, "_mpv_file_loaded", False)),
                speed=getattr(self, "_cache_speed", None),
                remaining=deadline - now if deadline else None,
                has_next=self.stream_queue_index + 1 < len(self.stream_queue or [])))
        elif stream is None:
            found = self._links_found_so_far()
            if found is not None:
                lines.append(loading_info.search_line(waited, found))
            elif waited >= 3:
                lines.append(_("Still working on it") + " · " + _("{n} s").format(n=int(waited)))
        lines.append(info.get("note"))
        return "\n".join(line for line in lines if line)

    def _links_found_so_far(self):
        """How many links the open details page's search has, or None when it
        is not searching."""
        box = getattr(self, "details_box", None)
        page = box.get_first_child() if box is not None else None
        if page is None or not getattr(page, "_fetching_streams", False):
            return None
        return len(getattr(page, "torrents", None) or [])

    def _check_wrong_file(self):
        """Compare the opened file with the movie it should be: its title
        tag and running time (looked up off the main thread when the page
        did not have it)."""
        from . import wrong_file_check
        item = getattr(self, "_current_playing_item", None) or {}
        media = str(item.get("type") or "movie").lower()
        if (item.get("is_trailer") or item.get("season") is not None or media not in ("movie", "")
                or getattr(self, "is_local_path", False)):
            return
        request_id = getattr(self, "stream_request_id", 0)
        # Seeking a direct stream reloads it through the seek proxy, which
        # fires file-loaded again: check (and warn) once per stream only.
        check_key = (request_id, getattr(self, "stream_queue_index", 0))
        if getattr(self, "_wrong_file_checked_key", None) == check_key:
            return
        self._wrong_file_checked_key = check_key
        path = self.mpv.path
        try:
            duration = float(self.mpv.duration or 0)
        except Exception:
            duration = 0.0
        try:
            meta = self.mpv.metadata or {}
            container_title = next((v for k, v in meta.items() if str(k).lower() == "title"), "")
        except Exception:
            container_title = ""
        title = item.get("title") or ""
        expected = item.get("expected_runtime")

        def worker():
            runtime = expected
            if not runtime:
                try:
                    from . import hero_details
                    facts = hero_details.fetch({"id": item.get("imdb_id") or item.get("id"), "type": "movie",
                                                "title": title})
                    runtime = facts.get("runtime_min")
                except Exception:
                    runtime = None
            verdict, detail = wrong_file_check.judge(title, runtime, duration, container_title)
            if verdict:
                GLib.idle_add(lambda: self._on_wrong_file(request_id, path, verdict, detail, title) and False)

        threading.Thread(target=worker, daemon=True, name="WrongFileCheck").start()

    def _on_wrong_file(self, request_id, path, verdict, detail, title):
        from . import wrong_file_check
        if request_id != getattr(self, "stream_request_id", 0) or self.mpv.path != path:
            return
        has_next = getattr(self, "stream_queue_index", 0) + 1 < len(getattr(self, "stream_queue", None) or [])
        logger.warning(f"[STREAM] Opened file looks like a different movie ({verdict}: {detail}) for {title!r}")
        if verdict == wrong_file_check.VERDICT_TITLE:
            if has_next:
                self._show_toast(_("This link holds a different movie (“{name}”). Trying another stream…").format(name=detail), timeout=6)
                self._skip_wrong_file(request_id)
            else:
                self._show_toast(_("This link holds a different movie (“{name}”).").format(name=detail), timeout=8)
            return
        actual, expected = (detail.split("|") + [""])[:2]
        msg = _("This file runs {actual}, but {title} runs {expected}. It may be a different movie.").format(
            actual=actual, title=title, expected=expected)
        overlay = getattr(self, "toast_overlay", None)
        if overlay is None or not has_next:
            self._show_toast(msg, timeout=8)
            return
        toast = Adw.Toast.new(msg)
        toast.set_timeout(12)
        toast.set_button_label(_("Try Another Stream"))
        toast.connect("button-clicked", lambda *_a: self._skip_wrong_file(request_id))
        overlay.add_toast(toast)

    def _skip_wrong_file(self, request_id):
        """Leave a stream that holds the wrong film: not remembered as the
        working stream, and playback moves to the next one in the queue."""
        if request_id != getattr(self, "stream_request_id", 0):
            return
        queue = getattr(self, "stream_queue", None) or []
        idx = getattr(self, "stream_queue_index", 0)
        item = getattr(self, "_current_playing_item", None) or {}
        if 0 <= idx < len(queue):
            try:
                from . import database
                database.clear_working_stream(item.get("id") or item.get("imdb_id"), item.get("season"),
                                              item.get("episode"), failed_stream=queue[idx])
            except Exception:
                pass
        if idx + 1 >= len(queue):
            return
        self.stream_queue_index = idx + 1
        self._play_current_stream_from_queue(request_id)

    def format_stream_stats(self, stats):
        if not isinstance(stats, dict):
            return str(stats)
            
        status_msg = stats.get("status") or _("Connecting...")
        
        # If it's a simple text dict without torrent metric fields
        if "progress" not in stats and "downloaded" not in stats and "activePeers" not in stats:
            return i18n.stream_status(status_msg)
            
        prog = float(stats.get("progress", 0) or 0)
        dl = float(stats.get("downloaded", 0) or 0)
        tot = float(stats.get("totalLength", 0) or 0)
        spd_dl = float(stats.get("downloadSpeed", 0) or 0) / 1024
        spd_ul = float(stats.get("uploadSpeed", 0) or 0) / 1024
        peers = int(stats.get("activePeers", 0) or 0)
        seeds = int(stats.get("seeds", 0) or 0)

        metric_str = f"{prog * 100.0:.1f}%"
        
        if spd_dl > 0 or spd_ul > 0:
            if spd_dl >= 1024:
                dl_txt = f"{spd_dl / 1024:.1f} MB/s"
            else:
                dl_txt = f"{spd_dl:.1f} KB/s"
                
            if spd_ul >= 1024:
                ul_txt = f"{spd_ul / 1024:.1f} MB/s"
            else:
                ul_txt = f"{spd_ul:.1f} KB/s"
                
            metric_str += f" - ↓ {dl_txt} | ↑ {ul_txt}"
        elif "checking" in str(stats.get("status", "")).lower():
            # Verifying data already on disk, not downloading it.
            metric_str += _(" - Checking downloaded data...")
        else:
            metric_str += _(" - Connecting...")
            
        if tot > 0:
            tot_gb = tot / (1024 * 1024 * 1024)
            dl_mb = dl / (1024 * 1024)
            metric_str += f" ({dl_mb:.1f} MB / {tot_gb:.2f} GB)"
        elif dl > 0:
            dl_mb = dl / (1024 * 1024)
            metric_str += _(" ({size:.1f} MB downloaded)").format(size=dl_mb)
            
        metric_str += _(" | Peers: {peers} / Seeds: {seeds}").format(peers=peers, seeds=seeds)
            
        if status_msg and status_msg.lower() not in ["downloading", "buffering..."]:
            return f"{i18n.stream_status(status_msg)}\n{metric_str}"
        return metric_str

    def update_player_loading(self, text):
        def _apply():
            if hasattr(self, "player_buffering_label"):
                self.player_buffering_label.set_text(text)
            if getattr(self, "is_loading_stream", False):
                if hasattr(self, "player_loading_box") and not self.player_loading_box.get_visible():
                    self.player_loading_box.set_visible(True)
                if hasattr(self, "spinner") and not self.spinner.get_visible():
                    self.spinner.set_visible(True)
            return False
        GLib.idle_add(_apply)

    def _start_stream_loading_watchdog(self, request_id):
        self._cancel_stream_loading_watchdog()
        queue = getattr(self, "stream_queue", None)
        idx = getattr(self, "stream_queue_index", 0)
        current = None
        if isinstance(queue, list) and isinstance(idx, int) and 0 <= idx < len(queue):
            current = queue[idx]
        timeout = (
            torrent_loading_timeout_seconds()
            if _is_torrent_stream(current)
            else stream_loading_timeout_seconds()
        )
        if is_youtube_full_video(current):
            # mpv's ytdl hook spends 5-12 s in yt-dlp before the video even
            # opens; the usual direct-stream limit skipped working videos.
            timeout = max(int(timeout or 0), 30)
        self._stream_loading_deadline = time.monotonic() + timeout
        self._stream_loading_watchdog_id = GLib.timeout_add_seconds(
            timeout,
            self._on_stream_loading_timeout,
            request_id,
            timeout
        )

    def _cancel_stream_loading_watchdog(self):
        self._stream_loading_deadline = None
        wid = getattr(self, "_stream_loading_watchdog_id", None)
        if wid is not None:
            try:
                GLib.source_remove(wid)
            except Exception:
                pass
            self._stream_loading_watchdog_id = None

    def _on_stream_loading_timeout(self, request_id, timeout=None):
        if timeout is None:
            timeout = stream_loading_timeout_seconds()
        self._stream_loading_watchdog_id = None
        if request_id != getattr(self, "stream_request_id", 0):
            return GLib.SOURCE_REMOVE
        if not getattr(self, "is_loading_stream", False):
            return GLib.SOURCE_REMOVE
        if not getattr(self, "stream_queue", None) or len(self.stream_queue) == 0:
            return GLib.SOURCE_REMOVE

        current = self._current_queue_stream()
        if (
            is_youtube_full_video(current)
            and not getattr(self, "_youtube_safe_mode_active", False)
            and self._try_youtube_safe_mode(timed_out=True)
        ):
            # A stalled ytdl hook: resolve the video with yt-dlp directly
            # once before moving on to the next stream.
            logger.warning(f"[FAILOVER] YouTube stream did not start within {timeout}s; retrying in safe mode")
            self._start_stream_loading_watchdog(request_id)
            return GLib.SOURCE_REMOVE
        logger.warning(
            f"[FAILOVER] Stream loading timed out after {timeout} seconds for stream {self.stream_queue_index + 1}/{len(self.stream_queue)}. Advancing to next stream..."
        )
        self._last_stream_error = _("Stream timed out after {n}s").format(n=timeout)
        self._last_stream_cause = "timed out"
        self._try_next_stream_in_queue()
        return GLib.SOURCE_REMOVE

    def _start_trailer_loading_watchdog(self, request_id):
        self._cancel_trailer_loading_watchdog()
        self._trailer_loading_watchdog_id = GLib.timeout_add_seconds(
            30,
            self._on_trailer_loading_timeout,
            request_id
        )

    def _cancel_trailer_loading_watchdog(self):
        wid = getattr(self, "_trailer_loading_watchdog_id", None)
        if wid is not None:
            try:
                GLib.source_remove(wid)
            except Exception:
                pass
            self._trailer_loading_watchdog_id = None

    def _on_trailer_loading_timeout(self, request_id):
        self._trailer_loading_watchdog_id = None
        if request_id != getattr(self, "stream_request_id", 0):
            return GLib.SOURCE_REMOVE
        if not getattr(self, "is_loading_stream", False):
            return GLib.SOURCE_REMOVE
        if not self._is_playing_trailer():
            return GLib.SOURCE_REMOVE
        curr_item = getattr(self, "_current_playing_item", None)
        stream_url = str(curr_item.get("stream_url") or "") if isinstance(curr_item, dict) else ""
        is_youtube_watch_url = (
            ("youtube.com" in stream_url.lower() or "youtu.be" in stream_url.lower())
            and "googlevideo.com" not in stream_url.lower()
        )
        # MPV's ytdl_hook can sit in "loading" forever when YouTube stalls.
        # Retry once through the bounded yt-dlp resolver before giving up.
        if (
            not getattr(self, "_youtube_safe_mode_active", False)
            and is_youtube_watch_url
            and self._try_youtube_safe_mode(timed_out=True)
        ):
            logger.warning("[Trailer] Playback did not start within 30 seconds; retrying in safe mode")
            self._start_trailer_loading_watchdog(request_id)
            return GLib.SOURCE_REMOVE
        logger.warning("[Trailer] Playback did not start within 30 seconds; giving up")
        self._handle_youtube_failure(True, message=_("YouTube did not send the trailer in time"))
        return GLib.SOURCE_REMOVE

    def _start_stream_waiting_watchdog(self, request_id):
        self._cancel_stream_waiting_watchdog()
        self._stream_waiting_watchdog_id = GLib.timeout_add_seconds(
            20,
            self._on_stream_waiting_timeout,
            request_id
        )

    def _cancel_stream_waiting_watchdog(self):
        wid = getattr(self, "_stream_waiting_watchdog_id", None)
        if wid is not None:
            try:
                GLib.source_remove(wid)
            except Exception:
                pass
            self._stream_waiting_watchdog_id = None

    def _on_stream_waiting_timeout(self, request_id):
        self._stream_waiting_watchdog_id = None
        if request_id != getattr(self, "stream_request_id", 0):
            return GLib.SOURCE_REMOVE
        if getattr(self, "_waiting_for_more_streams", False):
            if self.stream_queue_index >= len(self.stream_queue or []):
                self._waiting_for_more_streams = False
                self._handle_all_streams_exhausted()
            else:
                # Discovery held what it found for a better resolution: play
                # the best of it now.
                self._resume_waiting_queue()
        return GLib.SOURCE_REMOVE

    def hide_player_loading(self):
        self._cancel_stream_loading_watchdog()
        self._cancel_trailer_loading_watchdog()
        self._cancel_stream_waiting_watchdog()
        GLib.idle_add(self._hide_player_loading_ui)

    def _hide_player_loading_ui(self):
        self.is_loading_stream = False
        self._cancel_stream_loading_watchdog()
        self._cancel_trailer_loading_watchdog()
        self._cancel_stream_waiting_watchdog()
        if hasattr(self, "player_loading_box"):
            self.player_loading_box.set_visible(False)
