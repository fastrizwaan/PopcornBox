# window_playback.py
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

"""Stream playback: loading overlay and watchdogs, starting streams, YouTube safe mode, the failover queue and closing the player."""

import os
import re
import gi
from gettext import gettext as _
import time
from .save_session import (
    is_same_playlist,
)
from .utils import (
    logger,
    playback_trace,
    playback_trace_step,
)
from .preferences import settings
import threading
from . import seek_proxy
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, GLib
from .stream_types import is_youtube_full_video
from .window_common import (
    stream_loading_timeout_seconds,
    torrent_loading_timeout_seconds,
    resume_min_position_seconds,
    sanitize_stream_url,
    _stream_identity,
    _is_torrent_stream,
    _stream_matches_provider,
    is_torrent_stream,
    is_direct_stream,
    _fresh_stream_candidates,
    _merge_fresh_stream_queue,
    _merge_stream_lists,
    _normalize_stream_quality,
    _streams_match,
    is_user_picked_stream,
)

# After a fallback search finds its first playable stream, how long it waits
# for one in the user's first-choice resolution before playing the best found.
_BETTER_QUALITY_GRACE_SECONDS = 10


def _stream_says_hls(stream, url):
    """True when the stream being played labels itself HLS (title/filename).

    Only for the queue entry of this exact URL, so a stale entry cannot mark
    another link. A wrong label is harmless: the proxy plays a non-playlist
    response through the direct URL.
    """
    if not isinstance(stream, dict) or not url:
        return False
    if (stream.get("url") or "") != url:
        return False
    bh = stream.get("behaviorHints") if isinstance(stream.get("behaviorHints"), dict) else {}
    text = " ".join(str(v or "") for v in (
        stream.get("stream_title"), stream.get("title"), stream.get("name"),
        stream.get("filename"), bh.get("filename"),
    ))
    return bool(re.search(r"(?<![a-z])(?:HLS|M3U8)(?![a-z0-9])", text))


class PlaybackMixin:
    """Stream playback: loading overlay and watchdogs, starting streams, YouTube safe mode, the failover queue and closing the player."""

    def show_player_loading(self, text="Fetching metadata...", title=None):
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
            
        if title and hasattr(self, "title_widget") and hasattr(self.title_widget, "set_title"):
            self.title_widget.set_title(title)
            self.title_widget.set_visible(True)
            self._show_ui()

    # --- A stream that holds a different movie (wrong_file_check) -----------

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
            
        status_msg = stats.get("status") or "Connecting..."
        
        # If it's a simple text dict without torrent metric fields
        if "progress" not in stats and "downloaded" not in stats and "activePeers" not in stats:
            return status_msg
            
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
            metric_str += " - Checking downloaded data..."
        else:
            metric_str += " - Connecting..."
            
        if tot > 0:
            tot_gb = tot / (1024 * 1024 * 1024)
            dl_mb = dl / (1024 * 1024)
            metric_str += f" ({dl_mb:.1f} MB / {tot_gb:.2f} GB)"
        elif dl > 0:
            dl_mb = dl / (1024 * 1024)
            metric_str += f" ({dl_mb:.1f} MB downloaded)"
            
        metric_str += f" | Peers: {peers} / Seeds: {seeds}"
            
        if status_msg and status_msg.lower() not in ["downloading", "buffering..."]:
            return f"{status_msg}\n{metric_str}"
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
        self._stream_loading_watchdog_id = GLib.timeout_add_seconds(
            timeout,
            self._on_stream_loading_timeout,
            request_id,
            timeout
        )

    def _cancel_stream_loading_watchdog(self):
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
            and self._try_youtube_safe_mode()
        ):
            # A stalled ytdl hook: resolve the video with yt-dlp directly
            # once before moving on to the next stream.
            logger.warning(f"[FAILOVER] YouTube stream did not start within {timeout}s; retrying in safe mode")
            self._start_stream_loading_watchdog(request_id)
            return GLib.SOURCE_REMOVE
        logger.warning(
            f"[FAILOVER] Stream loading timed out after {timeout} seconds for stream {self.stream_queue_index + 1}/{len(self.stream_queue)}. Advancing to next stream..."
        )
        self._last_stream_error = f"Stream timed out after {timeout}s"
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
            and self._try_youtube_safe_mode()
        ):
            logger.warning("[Trailer] Playback did not start within 30 seconds; retrying in safe mode")
            self._start_trailer_loading_watchdog(request_id)
            return GLib.SOURCE_REMOVE
        logger.warning("[Trailer] Playback did not start within 30 seconds; giving up")
        self._handle_youtube_failure(True, message=_("Trailer timed out after 30s"))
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

    def _stream_queue_priority(self, t):
        """Sort key for streams joining the queue: audio language, then
        Provider Priority, then the user's quality order (Preferences), then the provider played
        before (or the torrent release group), then size / seeders.
        A queue started from a details page follows that page's stream-type
        chip and the Preferences order Play picks in (play_rank_key)."""
        from . import api
        source_idx = getattr(self, "stream_queue_source_idx", None)
        if isinstance(source_idx, int):
            from .window_common import play_rank_key
            return tuple(-v for v in play_rank_key(
                t, source_idx,
                sel_s=getattr(self, "selected_season", None),
                sel_e=getattr(self, "selected_episode", None),
                pref_prov=getattr(self, "preferred_direct_provider", None),
                title_lang=getattr(self, "stream_queue_title_lang", "")))
        from .window_common import stream_quality_rank, stream_provider_rank
        from .media_languages import stream_language_score
        q_rank = stream_quality_rank(t)
        prov_rank = stream_provider_rank(t)
        lang = -stream_language_score(t, title_language=getattr(self, "stream_queue_title_lang", ""))
        pref_prov = getattr(self, "preferred_direct_provider", None) or getattr(self, "preferred_provider", None)
        same_prov = 1 if (pref_prov and _stream_matches_provider(t, pref_prov)) else 0
        if t.get("is_http"):
            return (0, lang, -prov_rank, q_rank, 0 if same_prov else 1, -float(t.get("size_gb") or 0.0))
        active_bg = getattr(self, "active_binge_group", None)
        same_bg = 1 if (active_bg and api.stream_matches_binge_group(t, active_bg)) else 0
        seeds = int(t.get("seeders") or 0)
        tier = 0 if same_bg else (1 if seeds > 0 else 2)
        return (1, lang, -prov_rank, q_rank, tier, -seeds)

    def _stream_is_top_quality(self, t):
        """True for a stream in the user's first-choice resolution."""
        from .window_common import is_first_choice_quality
        return is_first_choice_quality(t)

    def _resume_waiting_queue(self):
        """Play the best not-yet-tried stream after a wait for more."""
        self._cancel_stream_waiting_watchdog()
        self._waiting_for_more_streams = False
        idx = self.stream_queue_index
        rest = sorted(self.stream_queue[idx:], key=self._stream_queue_priority)
        self.stream_queue[idx:] = rest
        if getattr(self, "_current_playing_item", None) and isinstance(self._current_playing_item, dict):
            self._current_playing_item["stream_queue"] = list(self.stream_queue)
        logger.info(f"[FAILOVER] Resuming playback from extended queue at index {idx} ({len(self.stream_queue)} candidate streams available)...")
        self._play_current_stream_from_queue()

    def _extend_stream_queue(self, new_streams, resume=True):
        if getattr(self, "stream_queue", None) is None or not isinstance(new_streams, (list, tuple)):
            return
        from . import api
        new_streams = api.drop_torrent_streams(list(new_streams))
        source_idx = getattr(self, "stream_queue_source_idx", None)
        if not isinstance(source_idx, int):
            source_idx = None
        queue_is_direct = any(is_direct_stream(s) for s in self.stream_queue)
        queue_is_torrent = any(is_torrent_stream(s) for s in self.stream_queue)
        if source_idx is not None:
            # The details page's chip: Direct takes direct links only; All
            # and Torrents take both, ordered by _stream_queue_priority.
            from .window_common import play_rank_allows
            new_streams = [s for s in new_streams if play_rank_allows(s, source_idx)]
        # Without a chip, do not pollute direct stream queues with torrents or vice versa!
        elif queue_is_direct and not queue_is_torrent:
            new_streams = [s for s in new_streams if is_direct_stream(s)]
        elif queue_is_torrent and not queue_is_direct:
            new_streams = [s for s in new_streams if is_torrent_stream(s)]

        existing_keys = set()
        failed_ids = getattr(self, "_failed_stream_identities", set())
        import urllib.parse
        for s in self.stream_queue:
            if isinstance(s, dict):
                k = s.get("url") or s.get("magnet") or s.get("infoHash") or s.get("hash") or s.get("ytId")
                if k:
                    existing_keys.add(k)
                    if isinstance(k, str):
                        existing_keys.add(urllib.parse.unquote(k).strip())
        to_add = []
        for st in new_streams:
            if not isinstance(st, dict):
                continue
            ident = _stream_identity(st)
            if ident in failed_ids:
                continue
            k = st.get("url") or st.get("magnet") or st.get("infoHash") or st.get("hash") or st.get("ytId")
            norm_k = urllib.parse.unquote(k).strip() if isinstance(k, str) else k
            if k and k not in existing_keys and norm_k not in existing_keys:
                existing_keys.add(k)
                if norm_k:
                    existing_keys.add(norm_k)
                to_add.append(st)

        if not to_add:
            return

        # Merge into the streams not tried yet instead of appending: a better
        # link (first-choice language and resolution) found late must not
        # wait behind worse ones. The stream at the current index stays put.
        start = min(len(self.stream_queue), self.stream_queue_index + 1)
        self.stream_queue[start:] = sorted(self.stream_queue[start:] + to_add, key=self._stream_queue_priority)

        if getattr(self, "_current_playing_item", None) and isinstance(self._current_playing_item, dict):
            self._current_playing_item["stream_queue"] = list(self.stream_queue)

        logger.info(f"[FAILOVER] Appended {len(to_add)} new streams to queue (total: {len(self.stream_queue)})")

        if resume and getattr(self, "_waiting_for_more_streams", False):
            self._resume_waiting_queue()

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

    def _clear_stream_failover(self):
        self._cancel_stream_loading_watchdog()
        self._cancel_trailer_loading_watchdog()
        self._cancel_stream_waiting_watchdog()
        self._waiting_for_more_streams = False
        self.stream_request_id += 1
        self._failed_stream_identities = set()
        self._failed_ua_fallback_hosts = set()
        self._refreshed_providers_in_session = set()
        self._failed_host_counts = {}
        self.stream_queue = []
        self.stream_queue_index = 0
        self.stream_queue_key = None
        self.stream_queue_details_page = None

    def _player_display_title(self, fallback=""):
        """What the player's header shows for an addon stream: the movie's
        name, or the show with season, episode and episode name, never the
        stream's release name."""
        item = getattr(self, "_current_playing_item", None)
        if not isinstance(item, dict) or not item or item.get("is_trailer"):
            return fallback
        m_type = str(item.get("type") or "")
        if m_type in ("channel", "channels", "tvchannel"):
            # A channel's video is named by the queue title (the video's own).
            return getattr(self, "stream_queue_title", None) or fallback
        import re
        name = re.sub(r"\s*\(S\d+E\d+\)\s*$", "", str(item.get("title") or "")).strip()
        if not name:
            return fallback
        season, episode = item.get("season"), item.get("episode")
        if m_type not in ("series", "anime", "tv") or episode is None:
            return name
        try:
            code = f"S{int(season or 1):02d}E{int(episode):02d}"
        except (TypeError, ValueError):
            code = f"S{season}E{episode}"
        ep_name = ""
        try:
            page = self.details_box.get_first_child() if hasattr(self, "details_box") else None
            for v in self._get_videos_for_current_page(page) or []:
                if str(v.get("season", 1)) == str(season or 1) and str(v.get("episode")) == str(episode):
                    ep_name = str(v.get("title") or v.get("name") or "").strip()
                    break
        except Exception:
            ep_name = ""
        # Placeholder names ("Episode 3") add nothing to the code.
        if ep_name and not re.fullmatch(r"(?i)episode\s*\d+", ep_name):
            return f"{name} · {code} · {ep_name}"
        return f"{name} · {code}"

    def _play_stream(self, url, title=None, headers=None, preserve_queue=False, start_time=None, audio_url=None, item_id=None, media_type=None, season=None, episode=None, is_download=False, sub_file=None):
        playback_trace_step(
            "_play_stream",
            f"{str(title or '')[:60]} url={str(url or '')[:100]}",
            begin_source="_play_stream",
        )
        self._playback_trace_first_frame = False
        from . import sync_debug
        sync_debug.mark_start(f"{str(title or '')[:60]} url={str(url or '')[:100]}")
        self._pending_local_subtitle = None
        # Same title/episode on another stream keeps the subtitles added to it.
        self._snapshot_external_subtitles()
        # A provider listing each HLS quality as its own stream marks the chosen
        # variant with a `#pb-variant=` fragment. Strip it here so MPV and every
        # network request see the real URL; the HLS proxy applies the pin.
        from . import hls_proxy as _hls_pin_proxy
        url, self._hls_variant_pin = _hls_pin_proxy.split_variant_pin(url)
        # Don't carry stale status/error toasts over to the next video. The
        # template child can be an unbound descriptor on partially constructed
        # windows, so verify the widget actually exposes dismiss_all().
        toast_overlay = getattr(self, "toast_overlay", None)
        dismiss_all = getattr(toast_overlay, "dismiss_all", None)
        if callable(dismiss_all):
            dismiss_all()

        curr_page = self.main_stack.get_visible_child_name() if hasattr(self, "main_stack") else None
        if curr_page and curr_page != "player":
            self.previous_page_before_player = "downloads" if is_download else curr_page
            self._push_current_nav_state()
        elif is_download:
            self.previous_page_before_player = "downloads"

        if not preserve_queue:
            self._clear_stream_failover()
            # A standalone load starts a fresh resume decision. Failovers keep
            # the request's frozen position (preserve_queue=True).
            self._pending_seek_position = None
            self._request_seek_position = None
            self._stream_media_started = False
            if hasattr(self, "_reset_subtitle_timing"):
                self._reset_subtitle_timing()
        if hasattr(self, "_cancel_hls_seek_debounce"):
            self._cancel_hls_seek_debounce()
        self._hls_loading_target = None
        self._seek_proxy_candidate = None
        seek_proxy.close_all()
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
        if url and isinstance(url, str) and url.startswith(("http://", "https://")):
            url = sanitize_stream_url(url)
        if url and isinstance(url, str) and any(d in url.lower() for d in ["vidfast.pro", "vidfast.vc", "vidsrc.", "/embed/"]):
            self.hide_player_loading()
            if getattr(self, "stream_queue", None) and self.stream_queue_index < len(self.stream_queue) - 1:
                self._try_next_stream_in_queue()
            else:
                self._show_toast(_("Web page streams cannot be played."))
                self._close_player(remove_torrent=False)
            return
        # Hide the idle-player welcome screen before switching stacks or asking
        # MPV to load. show_player_loading() is often queued through GLib, which
        # can otherwise leave one frame of the Open… page visible after Play.
        self.is_loading_stream = True
        if hasattr(self, "start_page") and hasattr(self.start_page, "set_visible"):
            self.start_page.set_visible(False)
        if hasattr(self, "gl_area") and hasattr(self.gl_area, "set_visible"):
            self.gl_area.set_visible(True)
        from . import player
        if url and isinstance(url, str) and not url.startswith("http://127.0.0.1") and not url.startswith("http://localhost") and not url.startswith(player.DOWNLOAD_BASE) and not url.startswith("file://"):
            # Torrent cleanup can inspect files and wait for an engine to stop.
            # Keep it off the GTK thread so direct playback remains responsive.
            stream_hash = getattr(player, "_streaming_hash", None)
            threading.Thread(
                target=player.stop_player,
                kwargs={"remove_torrent": False, "info_hash": stream_hash},
                daemon=True,
                name="PlayerStopWorker",
            ).start()

        page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
        is_channel_context = bool(
            (media_type in ["channel", "channels"])
            or (item_id and str(item_id).startswith("yt_id:"))
            or (page and getattr(page, 'is_channel', False))
            or (isinstance(getattr(self, "_current_playing_item", None), dict) and (
                self._current_playing_item.get("type") in ["channel", "channels"]
                or str(self._current_playing_item.get("id", "")).startswith("yt_id:")
                or str(self._current_playing_item.get("imdb_id", "")).startswith("yt_id:")
                or self._current_playing_item.get("is_channel") is True
            ))
        )
        is_youtube_raw_url = url and isinstance(url, str) and ("youtube.com" in url.lower() or "youtu.be" in url.lower()) and ("googlevideo.com" not in url.lower())
        if is_youtube_raw_url:
            from . import player
            clean_yt_id = player.extract_youtube_id(url)
            if not clean_yt_id or len(clean_yt_id) != 11 or " " in clean_yt_id or "%20" in clean_yt_id:
                logger.warning(f"[YouTube] Rejecting malformed YouTube URL with invalid ID: {url}")
                self._try_next_stream_in_queue()
                return
        if url != getattr(self, "_youtube_safe_mode_url", None) and url != getattr(self, "_youtube_safe_mode_video_url", None):
            self._youtube_safe_mode_active = False
            self._youtube_safe_mode_url = None
            self._youtube_safe_mode_video_url = None
        is_youtube_trailer = url and isinstance(url, str) and ("googlevideo.com" in url.lower())
        # A full movie or episode from the YouTube plugin, played from the
        # stream queue (or its safe-mode googlevideo URL), is not a trailer.
        playing = getattr(self, "_current_playing_item", None)
        queue_stream = self._current_queue_stream()
        is_youtube_full = bool(
            (is_youtube_raw_url or is_youtube_trailer)
            and is_youtube_full_video(queue_stream)
            and isinstance(playing, dict) and playing.get("is_trailer") is False
            and url in (queue_stream.get("url"), getattr(self, "_youtube_safe_mode_video_url", None))
            and "(trailer)" not in str(title or "").lower()
        )
        if is_youtube_full:
            is_youtube_trailer = False
        is_trailer = not is_channel_context and not is_youtube_full and bool(
            is_youtube_trailer
            or (title and "(trailer)" in str(title).lower())
            or (isinstance(playing, dict) and playing.get("is_trailer"))
            or is_youtube_raw_url
        )
        if is_trailer:
            if not getattr(self, "_current_playing_item", None) or not isinstance(self._current_playing_item, dict):
                self._current_playing_item = {"is_trailer": True, "title": title, "stream_url": url}
            else:
                self._current_playing_item["is_trailer"] = True
                self._current_playing_item["stream_url"] = url
            if is_youtube_raw_url:
                self.show_player_loading(_("Loading trailer..."), title=title)
        else:
            self.is_loading_stream = True
            if is_download or item_id:
                if is_download:
                    self.previous_page_before_player = "downloads"
                p_id = item_id
                m_type = media_type or "movie"
                s_num = season
                e_num = episode
                cover = None
                if p_id:
                    from . import database
                    cached = database.get_cached_metadata(p_id)
                    if cached:
                        cover = cached.get("medium_cover_image")
            else:
                page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
                details = getattr(page, 'movie_details', {}) or {} if page else {}
                stub = getattr(page, 'movie_stub', {}) or {} if page else {}
                p_id = details.get("imdb_id") or details.get("id") or stub.get("imdb_id") or stub.get("id")
                cover = details.get("medium_cover_image") or stub.get("medium_cover_image") or details.get("poster") or stub.get("poster")
                m_type = getattr(page, 'media_type', 'movie') if page else 'movie'
                s_num = getattr(page, 'selected_season', None) if page else None
                e_num = getattr(page, 'selected_episode', None) if page else None

            import time
            if is_download or not getattr(self, "_current_playing_item", None):
                self._current_playing_item = {
                    "id": p_id,
                    "imdb_id": p_id,
                    "title": title or (stub.get("title") if not is_download and 'stub' in locals() else None) or (stub.get("name") if not is_download and 'stub' in locals() else None) or "Stream",
                    "type": m_type,
                    "medium_cover_image": cover,
                    "season": s_num,
                    "episode": e_num,
                    "last_watched": int(time.time()),
                    "progress": 0.01,
                    "position": 0.0,
                    "is_download": is_download,
                }
            else:
                if p_id and not self._current_playing_item.get("id"):
                    self._current_playing_item["id"] = p_id
                    self._current_playing_item["imdb_id"] = p_id
                if cover and not self._current_playing_item.get("medium_cover_image"):
                    self._current_playing_item["medium_cover_image"] = cover
                if m_type and not self._current_playing_item.get("type"):
                    self._current_playing_item["type"] = m_type
                if s_num is not None and self._current_playing_item.get("season") is None:
                    self._current_playing_item["season"] = s_num
                if e_num is not None and self._current_playing_item.get("episode") is None:
                    self._current_playing_item["episode"] = e_num

            self._current_playing_item["stream_url"] = url
            if title:
                self._current_playing_item["stream_title"] = title

            from . import database
            # Record active binge group if present
            cur_st = self._current_playing_item.get("selected_torrent")
            sq = getattr(self, 'stream_queue', None)
            sq_idx = getattr(self, 'stream_queue_index', None)
            if not cur_st and isinstance(sq, (list, tuple)) and isinstance(sq_idx, int) and 0 <= sq_idx < len(sq):
                cur_st = sq[sq_idx]
            if isinstance(cur_st, dict):
                bg = cur_st.get("binge_group") or (cur_st.get("behaviorHints") or {}).get("bingeGroup")
                if bg and bg != "trailer":
                    self.active_binge_group = bg
                    self._current_playing_item["binge_group"] = bg
                    p_id_bg = self._current_playing_item.get("id") or self._current_playing_item.get("imdb_id")
                    if p_id_bg:
                        database.set_setting(f"active_binge_group_{p_id_bg}", bg)

            if self._current_playing_item.get("id") or self._current_playing_item.get("imdb_id"):
                database.save_continue_watching_async(self._current_playing_item)
                if not is_download and page and hasattr(page, "update_continue_btn"):
                    page.update_continue_btn()

            if not getattr(self, "_pending_subtitle_request", None) and not is_trailer:
                p_imdb = (p_id if not is_download else item_id) or getattr(self, "current_imdb_id", None)
                if not p_imdb and getattr(self, "_current_playing_item", None):
                    p_imdb = self._current_playing_item.get("imdb_id") or self._current_playing_item.get("id")
                if p_imdb:
                    self._pending_subtitle_request = {
                        "imdb_id": p_imdb,
                        "media_type": m_type or "movie",
                        "season": s_num,
                        "episode": e_num,
                        "stream_subtitles": None,
                        "stream_title": title,
                    }
                self._subtitles_configured_for_file = False

        if getattr(self, "main_stack", None) and self.main_stack.get_visible_child_name() != "player":
            if hasattr(self, "_capture_pre_playback_window_size"):
                self._capture_pre_playback_window_size()
        self.main_stack.set_visible_child_name("player")

        raw_stream_url = str(url or "")
        if ("tv.imgcdn.kim" in raw_stream_url or "netmirror" in raw_stream_url) and ("?in=" not in raw_stream_url or "stop abusing" in raw_stream_url.lower()):
            logger.warning(f"[STREAM] Blocked FreeCDN honeypot stream without valid ?in= token: {raw_stream_url}")
            GLib.idle_add(self._try_next_stream_in_queue)
            return
        
        # Queued addon streams show the title's name, not the release name
        # (title itself still carries it, for subtitle matching).
        shown_title = title
        if preserve_queue and getattr(self, "stream_queue", None):
            shown_title = self._player_display_title(title)
        if shown_title:
            self.mpv["force-media-title"] = shown_title
            
        from . import api
        all_headers = {}
        if headers is not None:
            all_headers.update(headers)
        else:
            cur_item = getattr(self, "_current_playing_item", None)
            if isinstance(cur_item, dict) and isinstance(cur_item.get("selected_torrent"), dict):
                st = cur_item["selected_torrent"]
                st_url = st.get("url") or st.get("magnet")
                if not st_url or st_url == url:
                    extracted = api.extract_stream_headers(st, url=url)
                    all_headers.update(extracted)

        if url and isinstance(url, str):
            try:
                import urllib.parse
                parsed = urllib.parse.urlparse(url)
                params = urllib.parse.parse_qs(parsed.query)
                for k_target in ["User-Agent", "Referer", "Origin", "Cookie"]:
                    for p_key, p_val in params.items():
                        if p_key.lower() == k_target.lower() and p_val:
                            all_headers[k_target] = p_val[0]
            except Exception:
                pass

        user_agent = None
        referrer = None
        custom_header_fields = []
        proxy_headers = {}

        is_hakuna = isinstance(url, str) and "hakunaymatata.com" in url.lower()

        for k, v in all_headers.items():
            k_clean = str(k).strip()
            v_clean = str(v).strip()
            if not k_clean or not v_clean:
                continue
            if k_clean.lower() == "user-agent":
                user_agent = v_clean
            elif k_clean.lower() == "referer":
                referrer = v_clean
            else:
                # Do NOT include user-agent or referer here, otherwise MPV sends duplicate
                # headers which causes Cloudflare to block with HTTP 400 Bad Request!
                custom_header_fields.append(f"{k_clean}: {v_clean}")

        is_web_media_url = (
            is_youtube_raw_url
            or (url and isinstance(url, str) and any(d in url.lower() for d in ("dailymotion.com/video/", "dai.ly/", "twitch.tv/")) and not url.lower().endswith((".m3u8", ".mp4", ".mkv", ".webm")))
        )

        # YouTube (watch URLs and resolved googlevideo URLs) plays without the
        # DoH proxy: with googlevideo behind its CONNECT tunnel, FFmpeg never
        # opens the new connection a seek needs, so only sequential playback
        # worked.
        is_youtube_media = bool(is_youtube_raw_url or is_youtube_trailer)

        # Route MPV through local DoH proxy if DoH is enabled to prevent DNS poisoning on stream CDNs
        try:
            from . import doh
            if doh.is_global_doh_enabled() and not is_youtube_media:
                doh_proxy = doh.get_doh_proxy_url()
                self.mpv["http-proxy"] = doh_proxy or ""
            else:
                self.mpv["http-proxy"] = ""
        except Exception:
            pass

        # Per-file options for this stream's loadfile; mpv drops them when the
        # file ends, so nothing leaks into the next file.
        live_file_opts = {}
        if is_web_media_url:
            # Let MPV's ytdl_hook.lua handle raw web video URLs (YouTube, Dailymotion, Twitch)
            if is_trailer:
                self.show_player_loading(_("Loading trailer..."), title=title)
            else:
                self.show_player_loading(_("Loading video..."), title=title)
            try:
                self.mpv["ytdl"] = True
                if getattr(self, "_youtube_safe_mode_active", False):
                    from . import player
                    self.mpv["ytdl-raw-options"] = player.youtube_safe_mode_ytdl_raw_options()
                else:
                    self.mpv["ytdl-raw-options"] = "no-playlist="
                self.mpv["user-agent"] = ""
                self.mpv["referrer"] = ""
                self.mpv["http-header-fields"] = []
                self.mpv["demuxer-lavf-o"] = "allowed_segment_extensions=ALL,extension_picky=0"
                if not is_trailer:
                    # A full movie or episode: the same read-ahead as other
                    # on-demand streams, not whatever the last file left on
                    # the shared mpv instance (a live channel's 10 s).
                    self.mpv["demuxer-readahead-secs"] = 60
                    self.mpv["demuxer-max-bytes"] = 256 * 1024 * 1024
                    self.mpv["demuxer-max-back-bytes"] = 64 * 1024 * 1024
                    self.mpv["cache-pause-wait"] = 2.0
                    self.mpv["cache-pause-initial"] = "no"
                    self.mpv["cache"] = "yes"
                    self.mpv["cache-pause"] = "yes"
            except Exception:
                pass
        else:
            # Disable ytdl for direct video streams so yt-dlp does not intercept without Referer
            # and trigger Cloudflare anti-bot challenge
            try:
                self.mpv["ytdl"] = False
            except Exception:
                pass

            if not user_agent and not is_hakuna and not is_web_media_url:
                user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

            self.mpv["user-agent"] = user_agent or ""
            self.mpv["referrer"] = referrer or ""
            self.mpv["http-header-fields"] = custom_header_fields
            # The same headers for the seek proxy's upstream request. An empty
            # value means the header is not sent.
            proxy_headers = {"User-Agent": user_agent or "", "Referer": referrer or ""}
            for field in custom_header_fields:
                h_name, _sep, h_value = field.partition(":")
                proxy_headers[h_name.strip()] = h_value.strip()

            try:
                self.mpv["network-timeout"] = 10.0
                self.mpv["demuxer-lavf-o"] = "allowed_segment_extensions=ALL,extension_picky=0"
                self.mpv["sub-clear-on-seek"] = "no"
                is_live_hls_channel = is_channel_context and str(url).split("?", 1)[0].lower().endswith(".m3u8")
                if is_live_hls_channel:
                    # Live HLS playlists refresh continuously and benefit from
                    # a short jitter buffer; a VOD sized cache wastes memory
                    # and can leave a long stale read-ahead window on channel
                    # changes.
                    self.mpv["demuxer-readahead-secs"] = 10
                    self.mpv["demuxer-max-bytes"] = 64 * 1024 * 1024
                    self.mpv["demuxer-max-back-bytes"] = 16 * 1024 * 1024
                    # Options persist on the shared mpv instance; reset the
                    # VOD buffering gate so a live channel starts immediately.
                    self.mpv["cache-pause-wait"] = 1.0
                    self.mpv["cache-pause-initial"] = "no"
                    # Timeshift buffer: keep downloading for as long as the
                    # user pauses, and keep what was watched for seeking back.
                    # A live playlist lists only its last few segments; once
                    # the cache stopped reading, the ones it needed next
                    # expired, FFmpeg skipped ahead and playback jumped 5-10 s
                    # at that gap. Packets go to an unlinked temp file, not RAM.
                    live_file_opts = {
                        "cache-on-disk": "yes",
                        "demuxer-readahead-secs": "36000",
                        "demuxer-max-bytes": "1GiB",
                        "demuxer-max-back-bytes": "1GiB",
                    }
                else:
                    # Marginal hosts underrun mpv's default 1 s resume
                    # threshold constantly, causing stop/start buffering. A
                    # large cache and a long refill gate keep playback steady.
                    # cache-pause-initial stays off: with it on, mpv holds the
                    # first frame until cache-pause-wait (15 s) is pre-read,
                    # which made every fresh start look frozen for 5-10 s.
                    self.mpv["demuxer-readahead-secs"] = 60
                    self.mpv["demuxer-max-bytes"] = 256 * 1024 * 1024
                    self.mpv["demuxer-max-back-bytes"] = 64 * 1024 * 1024
                    self.mpv["demuxer-mkv-subtitle-preroll"] = "yes"
                    self.mpv["demuxer-mkv-subtitle-preroll-secs"] = 15.0
                    self.mpv["cache-pause-wait"] = 2.0
                    self.mpv["cache-pause-initial"] = "no"
                self.mpv["cache"] = "yes"
                self.mpv["cache-pause"] = "yes"
            except Exception:
                pass

        # Apply user preferred audio and subtitle languages to MPV
        try:
            pref_audios = api.get_user_preferred_audio_languages()
            self._has_audio_language_preference = bool(pref_audios)
            # Reset any per-stream fallback set for a previous file.
            self.mpv["alang"] = ""
            if pref_audios:
                expanded_a = api.expand_language_codes_for_mpv(pref_audios)
                if expanded_a:
                    self.mpv["alang"] = expanded_a
            pref_subs = api.get_user_preferred_languages()
            if pref_subs:
                expanded_s = api.expand_language_codes_for_mpv(pref_subs)
                if expanded_s:
                    self.mpv["slang"] = expanded_s
        except Exception as e:
            logger.debug(f"Error setting mpv alang/slang: {e}")

        playback_trace("mpv options configured")
        is_playing_tr = self._is_playing_trailer() or is_trailer
        self.next_ep_dismissed = is_playing_tr
        self.next_ep_auto_triggered = is_playing_tr
        self._next_ep_countdown = None
        self._set_next_episode_banner_visible(False)
        self._reset_skip_segments()

        try:
            if audio_url:
                self.mpv["audio-files"] = [audio_url]
            else:
                self.mpv["audio-files"] = []
        except Exception as e:
            logger.debug(f"Error setting mpv audio-files: {e}")

        seek_target = start_time
        pending_seek = getattr(self, "_pending_seek_position", None)
        if pending_seek is not None:
            # The pending seek belongs to the playback request that set it.
            # Consume it even when start_time was passed explicitly, otherwise
            # it leaks into the next episode started by auto play.
            self._pending_seek_position = None
            if seek_target is None:
                seek_target = pending_seek
        if seek_target is None and getattr(self, "_stream_media_started", False) is True and getattr(self, "_current_playing_item", None):
            # A failover within the same request resumes from the position the
            # current media actually reached.
            pos = float(self._current_playing_item.get("position") or 0.0)
            prog = float(self._current_playing_item.get("progress") or 0.0)
            if pos > resume_min_position_seconds() and prog < 0.92:
                seek_target = pos
        if seek_target is None:
            # Otherwise only the position frozen when the request started can
            # be trusted; live state may still describe the previous media.
            request_seek = getattr(self, "_request_seek_position", None)
            if isinstance(request_seek, (int, float)) and float(request_seek) > resume_min_position_seconds():
                seek_target = float(request_seek)

        is_hls = bool(
            url and isinstance(url, str)
            and any(x in url.lower() for x in [".m3u8", "/hls/", "manifest.m3u8"])
        )
        if not is_hls and not is_trailer and not is_web_media_url and _stream_says_hls(self._current_queue_stream(), url):
            # Links such as pengu.uk/play/... redirect to an HLS master without
            # saying so in the URL. Through the proxy its master is trimmed to
            # one variant and audio group (hls_proxy._trim_master_renditions);
            # opened directly, FFmpeg probed every rendition for 40 s or more.
            is_hls = True

        self._hls_prep_url = url if is_hls else None
        self._hls_fallback_audio_lang = None
        self._hls_fast_start_error = False
        self._mpv_file_loaded = False
        self._tracks_restored_for_file = False
        self._subtitles_configured_for_file = False
        self._audio_configured_for_file = False
        self._user_selected_subtitle = False
        self._user_selected_audio = False
        self.pending_subtitles = []
        self._extracted_hls_subtitles = []
        try:
            self.mpv["sub-files"] = []
        except Exception:
            pass
        try:
            self.mpv.aid = "auto"
            self.mpv.sid = "auto"
        except Exception:
            pass
        # Tracks are chosen in mpv's on_preloaded hook, before decoding, from
        # preferences resolved here (see TracksMixin._prepare_track_plan).
        self._prepare_track_plan(is_trailer)
        plan = getattr(self, "_track_plan", None)
        sub_pref = (plan or {}).get("sub_pref") or {}
        if (plan is not None and getattr(self, "_pending_subtitle_request", None)
                and not plan.get("has_saved_external")
                and not (sub_pref.get("disabled") or sub_pref.get("sub_visibility") == "no")):
            # Search and download while the stream connects; file-loaded
            # decides whether they are used (embedded tracks may win).
            self._prefetch_external_subtitles(self._pending_subtitle_request)

        if is_hls and not is_trailer:
            from . import hls_proxy
            req_id = getattr(self, "stream_request_id", 0)
            target_offset = float(seek_target) if (seek_target and float(seek_target) > 5.0) else 0.0
            # The proxy is only needed to make fMP4 seeking reliable. A fresh
            # start plays the original URL immediately while the manifest is
            # probed in the background; waiting for that probe added the
            # provider's full playlist round-trip to every first frame.
            # A pinned quality must not fast-start: the original master would
            # play its default variant until the proxy master replaces it.
            variant_pin = getattr(self, "_hls_variant_pin", None)
            fast_start = target_offset <= 5.0 and not variant_pin

            def _on_hls_prepared(is_fmp4, session_id, playback_url, total_dur, actual_offset, is_blocked=False, extracted_subtitles=None):
                playback_trace("hls prepared", f"fmp4={is_fmp4} blocked={is_blocked} fast_start={fast_start}")
                if req_id != getattr(self, "stream_request_id", 0):
                    return
                # Failover keeps the same request id, so a stale probe from the
                # previous candidate must not touch the stream now loading.
                if getattr(self, "_hls_prep_url", None) != url:
                    return
                self._hls_prep_url = None
                fast_start_errored = bool(getattr(self, "_hls_fast_start_error", False))
                self._hls_fast_start_error = False
                if extracted_subtitles:
                    self._extracted_hls_subtitles = list(extracted_subtitles)

                if is_blocked or not playback_url:
                    if fast_start and not fast_start_errored and getattr(self, "_mpv_file_loaded", False):
                        # Direct playback is already actively running and rendering frames; keep it
                        logger.warning(f"[HLS] Manifest probe failed/blocked (is_blocked={is_blocked}), keeping active direct playback")
                        return
                    logger.warning(f"[HLS] Stream preparation failed/blocked (is_blocked={is_blocked}), advancing queue")
                    self._is_hls_proxy_active = False
                    self._hls_session_id = None
                    self._hls_time_offset = 0.0
                    self._hls_total_duration = None
                    self._try_next_stream_in_queue()
                    return
                if is_fmp4 and session_id:
                    is_seg_proxy = bool(hls_proxy.is_segment_proxy_session(session_id))
                    if fast_start and is_channel_context and not is_seg_proxy:
                        # Live playlists refresh continuously; a sliced VOD
                        # session would go stale. Direct playback needs no seek.
                        playback_trace("hls proxy skipped for live channel")
                        return
                    self._is_hls_proxy_active = True
                    self._hls_session_id = session_id
                    self._hls_time_offset = actual_offset
                    self._hls_total_duration = total_dur
                    if total_dur and total_dur > 0:
                        self._update_duration(total_dur)
                    if fast_start and not self._extracted_hls_subtitles and not is_seg_proxy and not fast_start_errored:
                        # Direct playback is already running; keep the session
                        # so the first seek switches to the sliced playlist.
                        playback_trace("hls proxy attached for seeks")
                        if (
                            getattr(self, "_mpv_file_loaded", False) is True
                            and getattr(self, "_subtitles_configured_for_file", False) is False
                            and hasattr(self, "_check_and_configure_subtitles")
                        ):
                            self._check_and_configure_subtitles()
                        return
                    self._seek_after_loaded = None
                    playback_trace("loadfile issue (hls proxy)")
                    # Preparing the playlist ate into the loading timeout; the
                    # file itself gets the full timeout from here.
                    self._start_stream_loading_watchdog(req_id)
                    self._snapshot_external_subtitles()
                    self._mpv_file_loaded = False
                    reloaded = True
                    self._arm_track_plan(playback_url)
                    try:
                        self.mpv.loadfile(playback_url, "replace", **live_file_opts)
                    except Exception as e:
                        logger.warning(f"Error loading HLS proxy stream: {e}")
                else:
                    reloaded = False
                    self._is_hls_proxy_active = False
                    self._hls_session_id = None
                    self._hls_time_offset = 0.0
                    self._hls_total_duration = None
                    target_url = playback_url or url
                    if fast_start and fast_start_errored and target_url == url:
                        if getattr(self, "stream_queue", None) and len(self.stream_queue) > 0:
                            self._try_next_stream_in_queue()
                        else:
                            err_msg = getattr(self, "_last_stream_error", "") or _("Stream failed to load")
                            self._show_toast(_("File Error") + f": {err_msg}")
                        return
                    # Switch off the fast-start URL when the proxy master differs
                    # from it: subtitles moved out, or mislabeled variants re-ranked.
                    # Routed masters (disguised segments) also carry an untagged audio
                    # track inside the video; without a user preference, prefer the
                    # master's declared default rendition instead.
                    # MPV keeps the audio packed with the chosen video even when
                    # alang matches a rendition, so the track is picked on file-loaded.
                    fallback_lang = hls_proxy.session_default_audio_language(session_id)
                    if fallback_lang and not getattr(self, "_has_audio_language_preference", False):
                        self._hls_fallback_audio_lang = fallback_lang
                        if getattr(self, "_track_plan", None) is not None:
                            self._track_plan["fallback_audio_lang"] = fallback_lang
                    need_switch = bool(
                        (self._extracted_hls_subtitles or hls_proxy.session_has_corrected_variants(session_id))
                        and target_url != url
                    )
                    if fast_start and not need_switch:
                        pass
                    else:
                        playback_trace("loadfile issue (hls)", str(target_url)[:100])
                        self._start_stream_loading_watchdog(req_id)
                        self._snapshot_external_subtitles()
                        self._mpv_file_loaded = False
                        reloaded = True
                        try:
                            curr_pos = float(getattr(self.mpv, "time_pos", 0.0) or 0.0)
                        except Exception:
                            curr_pos = 0.0
                        pos = max(target_offset, curr_pos)
                        self._arm_track_plan(target_url)
                        if pos > 5.0:
                            try:
                                self.mpv.loadfile(target_url, "replace", start=f"{pos:.2f}", **live_file_opts)
                            except Exception:
                                self.mpv.loadfile(target_url, "replace", **live_file_opts)
                        else:
                            self.mpv.loadfile(target_url, "replace", **live_file_opts)

                if self._extracted_hls_subtitles:
                    self._apply_extracted_hls_subtitles(self._extracted_hls_subtitles)
                elif not reloaded and not getattr(self, "_subtitles_configured_for_file", False):
                    self._check_and_configure_subtitles()

            if fast_start:
                self._seek_after_loaded = None
                playback_trace("loadfile issue (hls fast start)", str(url)[:100])
                self._arm_track_plan(url)
                self.mpv.loadfile(url, "replace", **live_file_opts)
            playback_trace("hls prepare start", str(url)[:100])
            hls_proxy.prepare_hls_stream_async(
                url,
                headers=all_headers,
                seek_target=target_offset,
                callback=_on_hls_prepared,
                **({"variant_pin": variant_pin} if variant_pin else {}),
            )
            self.mpv.pause = False
            self.is_inactive = False
            if hasattr(self, "gl_area"):
                self.gl_area.queue_render()
            if not is_trailer:
                self._prefetch_next_episode_streams()
            return

        if sub_file:
            self._pending_local_subtitle = (str(url), str(sub_file))
        self._subtitles_configured_for_file = False
        if (not is_trailer and not is_web_media_url and isinstance(url, str)
                and url.startswith(("http://", "https://")) and not seek_proxy.is_proxy_url(url)):
            # If mpv finds this stream unseekable, the on_preloaded hook
            # reloads it through the seek proxy.
            self._seek_proxy_candidate = {
                "url": url,
                "headers": proxy_headers,
                "request_id": getattr(self, "stream_request_id", 0),
                "start": float(seek_target) if seek_target and float(seek_target) > 5.0 else None,
            }
        playback_trace("loadfile issue", str(url)[:100])
        self._arm_track_plan(url)
        if seek_target and float(seek_target) > 5.0 and not is_trailer:
            self._seek_after_loaded = float(seek_target)
            try:
                self.mpv.command("loadfile", url, "replace", -1, f"start={float(seek_target):.2f}")
            except Exception:
                try:
                    self.mpv.loadfile(url, "replace", start=f"{float(seek_target):.2f}")
                except Exception:
                    self.mpv.loadfile(url, "replace")
        else:
            self._seek_after_loaded = None
            self.mpv.loadfile(url, "replace")
        playback_trace("loadfile returned")

        self.mpv.pause = False
        self.is_inactive = False
        if hasattr(self, "gl_area"):
            self.gl_area.queue_render()

        if is_trailer:
            # MPV's ytdl_hook can wait forever on a stalled YouTube fetch, so
            # bound trailer startup instead of leaving the loading screen up.
            self._start_trailer_loading_watchdog(getattr(self, "stream_request_id", 0))
        else:
            # With Auto Play Next Episodes enabled, resolve the next episode's
            # streams now so the end-of-episode transition is instant.
            self._prefetch_next_episode_streams()

    def _try_youtube_safe_mode(self):
        curr_item = getattr(self, "_current_playing_item", None) or {}
        st_url = curr_item.get("stream_url") or self.loaded_path or ""

        from . import player
        clean_id = player.extract_youtube_id(st_url)
        if not clean_id and curr_item.get("id"):
            clean_id = player.extract_youtube_id(curr_item.get("id"))
        if not clean_id and curr_item.get("imdb_id"):
            clean_id = player.extract_youtube_id(curr_item.get("imdb_id"))

        if not clean_id and not st_url:
            return False

        watch_url = st_url if ("youtube.com" in str(st_url).lower() or "youtu.be" in str(st_url).lower()) else f"https://www.youtube.com/watch?v={clean_id}"

        self._youtube_safe_mode_active = True
        self._youtube_safe_mode_url = watch_url

        title = curr_item.get("title") or curr_item.get("stream_title") or "YouTube"
        is_tr = self._is_playing_trailer() or bool(curr_item.get("is_trailer"))

        msg = _("Retrying trailer in safe mode...") if is_tr else _("Retrying in safe mode...")
        self.show_player_loading(msg, title=title)

        req_id = getattr(self, "stream_request_id", 0)

        def _worker():
            video_url, audio_url, ua = player.resolve_youtube_url(clean_id, watch_url)
            def _apply():
                if req_id != getattr(self, "stream_request_id", 0):
                    return
                if video_url:
                    logger.info(f"[YouTube SafeMode] Resolved direct stream for {clean_id}")
                    self._youtube_safe_mode_video_url = video_url
                    headers = {"User-Agent": ua} if ua else None
                    self._play_stream(video_url, title=title, headers=headers, audio_url=audio_url, preserve_queue=True)
                else:
                    logger.warning(f"[YouTube SafeMode] Direct URL extraction failed, attempting MPV safe-mode client fallback for {watch_url}")
                    try:
                        self.mpv["ytdl"] = True
                        self.mpv["ytdl-raw-options"] = player.youtube_safe_mode_ytdl_raw_options()
                        self.mpv.loadfile(watch_url, "replace")
                    except Exception as e:
                        logger.error(f"[YouTube SafeMode] Fallback load failed: {e}")
                        self._handle_youtube_failure(is_tr)
            GLib.idle_add(_apply)

        threading.Thread(target=_worker, daemon=True, name="YTSafeModeWorker").start()
        return True

    def _handle_youtube_failure(self, is_trailer=True, message=None):
        self._youtube_safe_mode_active = False
        self._youtube_safe_mode_url = None
        self._youtube_safe_mode_video_url = None
        self.hide_player_loading()
        if hasattr(self, 'details_box') and self.details_box.get_first_child():
            page = self.details_box.get_first_child()
            if hasattr(page, 'reset_trailer_btn_ui'):
                page.reset_trailer_btn_ui()
        if getattr(self, "stream_queue", None) and len(self.stream_queue) > 0 and not is_trailer:
            self._try_next_stream_in_queue()
        else:
            msg = message or (_("Failed to play trailer") if is_trailer else _("Failed to play video"))
            self._show_toast(msg)
            self._close_player(remove_torrent=False)

    def _consume_start_from_beginning(self, ids, season, episode):
        """True once when the details page asked to play this title/episode
        from 0:00 (see MovieDetailsPage._on_restart_clicked)."""
        import time
        req = getattr(self, "_start_from_beginning", None)
        if not req:
            return False
        if time.time() > req.get("until", 0):
            self._start_from_beginning = None
            return False
        if not set(map(str, ids or [])) & set(map(str, req.get("ids") or [])):
            return False
        if req.get("season") is not None or req.get("episode") is not None:
            if (str(req.get("season")), str(req.get("episode"))) != (str(season), str(episode)):
                return False
        self._start_from_beginning = None
        return True

    def play_stream_with_failover(self, queue, initial_index=0, title="", previous_page=None, season=None, episode=None, imdb_id=None, media_type=None, stream_subtitles=None, source_idx=None, title_lang=""):
        playback_trace_step("play_stream_with_failover", str(title or "")[:80], begin_source="play_stream_with_failover")
        from . import api
        if api.torrents_disabled():
            # Preferences > Disable Torrents: a saved or resumed queue may
            # still hold torrents/magnets; never start one.
            current = queue[initial_index] if queue and 0 <= int(initial_index or 0) < len(queue) else None
            queue = [s for s in (queue or []) if not (isinstance(s, dict) and is_torrent_stream(s))]
            initial_index = queue.index(current) if current in queue else 0
            if not queue:
                playback_trace("torrents disabled: nothing to play")
                self._show_toast(_("Torrents are disabled in Preferences."))
                self._return_from_empty_player()
                return
        self._cancel_all_background_fetching(cancel_streams=False)
        # Mark playback as loading immediately. This prevents the idle-state
        # observer from briefly restoring the player’s Open screen while the
        # playback request is being prepared.
        self.is_loading_stream = True
        self._stream_media_started = False
        self._request_seek_position = None
        if season is not None:
            self.selected_season = season
        if episode is not None:
            self.selected_episode = episode
        self.stream_request_id += 1
        self._failed_stream_identities = set()
        self.stream_queue = list(queue)
        self.stream_queue_index = max(0, min(int(initial_index or 0), len(self.stream_queue) - 1)) if self.stream_queue else 0
        self.stream_queue_title = title
        # The details page's stream-type chip (0 All, 1 Direct, 2 Torrents)
        # for streams that join the queue later; None keeps the old rule of
        # extending a queue with streams of its own type only.
        self.stream_queue_source_idx = source_idx if isinstance(source_idx, int) else None
        # The title's original language: streams naming no language are
        # ranked as carrying that audio (stream_language_score).
        self.stream_queue_title_lang = title_lang or ""

        curr_page = self.main_stack.get_visible_child_name() if hasattr(self, "main_stack") else None
        if not previous_page:
            previous_page = curr_page if (curr_page and curr_page != "player") else getattr(self, "previous_page_before_player", "library")
        self.previous_page_before_player = previous_page
        if curr_page and curr_page != "player":
            self._push_current_nav_state()

        # Resolve IMDb ID from the details page if not passed directly
        if not imdb_id:
            page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
            if page:
                imdb_id = (
                    getattr(page, 'movie_details', {}).get('imdb_id')
                    or getattr(page, 'movie_details', {}).get('id')
                    or getattr(page, 'movie_stub', {}).get('imdb_id')
                    or getattr(page, 'movie_stub', {}).get('id')
                )
        if not media_type:
            page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
            media_type = getattr(page, 'media_type', 'movie') if page else 'movie'

        # Merge stream-level subtitles from the current queue entry
        current_stream = self.stream_queue[self.stream_queue_index] if self.stream_queue and self.stream_queue_index < len(self.stream_queue) else {}
        # Stream isolation. A queue from the details page follows its
        # stream-type chip: Direct keeps direct links only; All (direct links,
        # then torrents) and Torrents (torrents, then direct links) keep both,
        # already in that order. Without a chip, direct streams never fail
        # over to torrents and torrents never fail over to direct streams.
        if isinstance(source_idx, int) and current_stream and isinstance(current_stream, dict):
            from .window_common import play_rank_allows
            kept = [s for s in self.stream_queue if play_rank_allows(s, source_idx)]
            if current_stream in kept:
                self.stream_queue = kept
                self.stream_queue_index = kept.index(current_stream)
        elif current_stream and isinstance(current_stream, dict):
            if is_direct_stream(current_stream):
                self.stream_queue = [s for s in self.stream_queue if is_direct_stream(s)]
            elif is_torrent_stream(current_stream):
                self.stream_queue = [s for s in self.stream_queue if is_torrent_stream(s)]
            try:
                self.stream_queue_index = self.stream_queue.index(current_stream)
            except ValueError:
                self.stream_queue_index = 0

        # Filter out any mismatched streams (wrong episode or wrong movie) from queue
        page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
        target_m_title = title or (getattr(page, 'movie_details', {}) or {}).get('title') or (getattr(page, 'movie_stub', {}) or {}).get('title')
        from . import api
        page_details = (getattr(page, 'movie_details', {}) or {}) if page else {}
        target_year = str(page_details.get('year') or '')[:4] or None
        filtered_queue = []
        for s in self.stream_queue:
            if season is not None and episode is not None:
                if api.match_stream_to_episode(s, season, episode) == api.MATCH_MISMATCH:
                    continue
            else:
                # The shared verdict (stream_matching.movie_stream_verdict).
                if target_m_title and api.movie_stream_verdict(s, target_m_title, target_year) == api.MATCH_MISMATCH:
                    continue
            filtered_queue.append(s)
        # Deduplicate queue by stream identity while preserving order
        unique_queue = []
        seen_stream_idents = set()
        for s in (filtered_queue or self.stream_queue):
            ident = _stream_identity(s)
            if ident and ident[0] != "object":
                if ident in seen_stream_idents:
                    continue
                seen_stream_idents.add(ident)
            unique_queue.append(s)
        if unique_queue:
            if current_stream in unique_queue:
                self.stream_queue_index = unique_queue.index(current_stream)
            else:
                self.stream_queue_index = max(0, min(self.stream_queue_index, len(unique_queue) - 1))
            self.stream_queue = unique_queue
            current_stream = self.stream_queue[self.stream_queue_index]

        entry_subs = current_stream.get("subtitles") if isinstance(current_stream, dict) else None
        all_subs = stream_subtitles or entry_subs

        # Record playing item for Continue Watching
        page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
        details = {}
        stub = {}
        if page:
            p_details = getattr(page, 'movie_details', {}) or {}
            p_stub = getattr(page, 'movie_stub', {}) or {}
            p_id = p_details.get("imdb_id") or p_details.get("id") or p_stub.get("imdb_id") or p_stub.get("id")
            if not imdb_id or not p_id or str(p_id) == str(imdb_id):
                details = p_details
                stub = p_stub

        from . import database
        if not details and imdb_id:
            cached_meta = database.get_cached_metadata(imdb_id, media_type)
            if cached_meta:
                details = cached_meta

        cover = details.get("medium_cover_image") or stub.get("medium_cover_image") or details.get("poster") or stub.get("poster")
        item_title = details.get("title") or stub.get("title") or details.get("name") or stub.get("name") or title
        target_id = imdb_id or details.get("id") or stub.get("id")
        ids_to_check = []
        for src in (imdb_id, details.get("imdb_id"), details.get("id"), stub.get("imdb_id"), stub.get("id")):
            if src and str(src) not in ids_to_check:
                ids_to_check.append(str(src))
        for a in (details.get("alias_ids") or []) + (stub.get("alias_ids") or []):
            if a and str(a) not in ids_to_check:
                ids_to_check.append(str(a))
        existing_cw = database.get_continue_watching_item(ids_to_check) if ids_to_check else None
        playback_trace("database lookups done")
        # Continue Watching keeps one row per series, so the stored position can
        # belong to a different episode than the one being started. Only resume
        # when the row is for the same episode; otherwise a fresh episode would
        # inherit the previous episode's timestamp and progress.
        same_cw_episode = False
        if existing_cw:
            if season is None and episode is None:
                same_cw_episode = (
                    existing_cw.get("season") is None
                    and existing_cw.get("episode") is None
                )
            else:
                same_cw_episode = (
                    str(existing_cw.get("season")) == str(season)
                    and str(existing_cw.get("episode")) == str(episode)
                )
        if same_cw_episode:
            saved_pos = float(existing_cw.get("position") or 0.0)
            saved_prog = float(existing_cw.get("progress") or 0.01)
            saved_dur = float(existing_cw.get("duration") or 0.0)
        else:
            saved_pos = 0.0
            saved_prog = 0.01
            saved_dur = 0.0

        if self._consume_start_from_beginning(ids_to_check, season, episode) is True:
            # "Play from the beginning": ignore the saved position. The row
            # keeps it until playback passes 5 s (save_continue_watching).
            saved_pos = 0.0
            saved_prog = 0.01
            self._pending_seek_position = None
        pending_seek = getattr(self, "_pending_seek_position", None)
        if pending_seek is not None:
            saved_pos = max(saved_pos, float(pending_seek))
        elif saved_pos > resume_min_position_seconds():
            self._pending_seek_position = saved_pos
        # Freeze the resume point for this request: `_current_playing_item`
        # keeps receiving the previous media's ticks while a torrent engine is
        # starting, so `_play_stream` may only seek to this snapshot.
        self._request_seek_position = (
            saved_pos if saved_pos > resume_min_position_seconds() else None
        )
        # Resuming deep in: links on hosts known to ignore HTTP Range would
        # have to download everything up to the resume point first, so try
        # the other streams before them (window_tracks.order_for_deep_resume).
        from .window_tracks import order_for_deep_resume
        if self.stream_queue and self._request_seek_position:
            idx = self.stream_queue_index
            rest = order_for_deep_resume(self.stream_queue[idx:], self._request_seek_position)
            if rest != self.stream_queue[idx:]:
                logger.info("[STREAM] Deep resume: trying links that can skip ahead first")
                self.stream_queue = self.stream_queue[:idx] + rest
                current_stream = self.stream_queue[idx]

        import time
        self._last_marked_stream_idx = None

        # Check if the current queue stream is a trailer
        is_channel_item = bool(
            media_type in ["channel", "channels"]
            or str(imdb_id or "").startswith("yt_id:")
            or (page and getattr(page, 'is_channel', False))
        )
        if is_channel_item:
            is_stream_trailer = bool(
                current_stream.get("is_trailer")
                or (isinstance(current_stream, dict) and current_stream.get("behaviorHints", {}).get("bingeGroup") == "trailer")
                or any("trailer" in str(a).lower() or "streailer" in str(a).lower() for a in current_stream.get("addon_names", []))
                or "(trailer)" in str(title).lower()
            )
        else:
            is_stream_trailer = bool(
                current_stream.get("is_trailer")
                or current_stream.get("ytId")
                or (isinstance(current_stream, dict) and current_stream.get("behaviorHints", {}).get("bingeGroup") == "trailer")
                or any("trailer" in str(a).lower() or "streailer" in str(a).lower() for a in current_stream.get("addon_names", []))
                or "(trailer)" in str(title).lower()
                or "trailer" in str(current_stream.get("title", "")).lower()
                or "trailer" in str(current_stream.get("name", "")).lower()
                or "trailer" in str(current_stream.get("stream_title", "")).lower()
                or ("youtube.com" in str(current_stream.get("url", "")).lower() or "youtu.be" in str(current_stream.get("url", "")).lower())
            ) and not is_youtube_full_video(current_stream)

        cur_prov = None
        if isinstance(current_stream, dict):
            an = current_stream.get("addon_names", [])
            cur_prov = an[0] if an else current_stream.get("addon_name")
        if not cur_prov:
            cur_prov = getattr(self, "preferred_direct_provider", None) or getattr(self, "preferred_provider", None)

        # Recorded on the playing item only, not as a quality preference.
        cur_q = _normalize_stream_quality(current_stream) or getattr(self, "user_selected_quality", None)
        if cur_prov:
            if isinstance(current_stream, dict) and current_stream.get("is_http"):
                self.preferred_direct_provider = cur_prov
            self.preferred_provider = cur_prov

        self._current_playing_item = {
            "id": target_id,
            "imdb_id": imdb_id or details.get("imdb_id") or stub.get("imdb_id") or target_id,
            # The film's running time, to notice a link holding another film.
            "expected_runtime": details.get("runtime") or stub.get("runtime"),
            "title": item_title,
            "type": media_type or (getattr(page, 'media_type', 'movie') if page else 'movie'),
            "medium_cover_image": cover,
            "season": season,
            "episode": episode,
            "stream_queue": list(queue) if queue else [],
            "stream_queue_index": self.stream_queue_index,
            "stream_title": title,
            "selected_torrent": current_stream if isinstance(current_stream, dict) else None,
            "stream_url": (current_stream.get("url") or current_stream.get("magnet")) if isinstance(current_stream, dict) else None,
            "provider": cur_prov,
            "quality": cur_q,
            "stream_quality": cur_q,
            "last_watched": int(time.time()),
            "last_refreshed": int(time.time()),
            "progress": saved_prog,
            "position": saved_pos,
            "duration": saved_dur,
            "is_trailer": is_stream_trailer,
        }

        if ids_to_check:
            self._current_playing_item["alias_ids"] = list(ids_to_check)
        if existing_cw:
            track_fields = [
                "audio_track_lang", "audio_track_title", "audio_disabled",
                "sub_track_lang", "sub_track_title", "sub_visibility", "sub_disabled", "sub_is_external"
            ]
            if same_cw_episode:
                track_fields.extend(["audio_track_id", "sub_track_id"])
            for tf in track_fields:
                if tf in existing_cw and tf not in self._current_playing_item:
                    self._current_playing_item[tf] = existing_cw[tf]

        if not is_stream_trailer:
            if self._current_playing_item.get("id") or self._current_playing_item.get("imdb_id") or self._current_playing_item.get("title"):
                # Persist asynchronously; playback startup should not wait for
                # the JSON database rewrite or remote scrobble work.
                database.save_continue_watching_async(self._current_playing_item)

            if target_id and (media_type in ("series", "anime", "tv") or season is not None):
                cached_meta_chk = database.get_cached_metadata(target_id, media_type)
                if not cached_meta_chk or not cached_meta_chk.get("videos"):
                    def _warm_meta():
                        try:
                            from . import api
                            api.fetch_movie_details(target_id, media_type=media_type, title=item_title)
                        except Exception:
                            pass
                    threading.Thread(target=_warm_meta, daemon=True, name="MetadataWarmer").start()

            logger.info(f"[SUBS] Queued subtitle request for stream: imdb_id={imdb_id}, media_type={media_type}, S{season}E{episode}, title={title}")
            self._pending_subtitle_request = {
                "imdb_id": imdb_id,
                "media_type": media_type,
                "season": season,
                "episode": episode,
                "stream_subtitles": all_subs,
                "stream_title": title,
            }
            self._subtitles_configured_for_file = False

        self.stream_queue_season = season
        self.stream_queue_episode = episode
        self.stream_queue_media_type = media_type or (getattr(page, 'media_type', 'movie') if page else 'movie')
        self.stream_queue_item_id = imdb_id or target_id
        self.stream_queue_details_page = page
        self.stream_queue_item_key = getattr(page, "_stream_item_key", None) if page else None
        self._waiting_for_more_streams = False
        self._cancel_stream_waiting_watchdog()

        playback_trace("queue prepared")
        # Check if the queued stream is a torrent and prompt for first-time P2P privacy notice
        target_s = self.stream_queue[self.stream_queue_index] if self.stream_queue and self.stream_queue_index < len(self.stream_queue) else {}
        is_p2p_torrent = bool(isinstance(target_s, dict) and is_torrent_stream(target_s))
        if is_p2p_torrent and not database._is_testing() and not database.get_setting("torrent_warning_accepted", False):
            def on_torrent_prompt_response(dlg, response):
                if response == "proceed":
                    database.set_setting("torrent_warning_accepted", True)
                    self._play_current_stream_from_queue(self.stream_request_id)
                else:
                    self.is_loading_stream = False
                    if hasattr(self, "main_stack") and previous_page:
                        self.main_stack.set_visible_child_name(previous_page)

            torrent_dlg = Adw.MessageDialog(
                heading=_("BitTorrent P2P Streaming Notice"),
                body=_(
                    "Streaming media via BitTorrent connects directly to peer-to-peer swarms, "
                    "making your public IP address visible to other peers on the network.\n\n"
                    "If you require privacy, consider using a VPN before streaming torrents."
                ),
                transient_for=self if hasattr(self, "get_root") or hasattr(self, "present") else None,
            )
            torrent_dlg.add_response("cancel", _("Cancel"))
            torrent_dlg.add_response("proceed", _("Proceed"))
            torrent_dlg.set_response_appearance("proceed", Adw.ResponseAppearance.SUGGESTED)
            torrent_dlg.connect("response", on_torrent_prompt_response)
            torrent_dlg.present()
            return

        self._play_current_stream_from_queue(self.stream_request_id)

    def _play_current_stream_from_queue(self, request_id=None):
        if request_id is None:
            request_id = getattr(self, "stream_request_id", 0)
        if request_id != getattr(self, "stream_request_id", 0):
            return
        if not getattr(self, 'stream_queue', None) or len(self.stream_queue) == 0:
            return

        playback_trace(
            "connecting stream",
            f"{getattr(self, 'stream_queue_index', 0) + 1}/{len(self.stream_queue)}",
        )
        from . import api
        while self.stream_queue_index < len(self.stream_queue):
            cand = self.stream_queue[self.stream_queue_index]
            c_url = cand.get("url") or cand.get("magnet") if isinstance(cand, dict) else None
            if c_url and (c_url.startswith("http://") or c_url.startswith("https://")):
                cand_saved = cand.get("saved_at") or cand.get("created_at") or cand.get("timestamp")
                if api.is_provider_in_cooldown(c_url) or api.is_stream_url_expired(c_url, buffer_seconds=30, saved_at=cand_saved):
                    logger.info(f"Skipping expired/cooldown stream in queue: {c_url}")
                    self.stream_queue_index += 1
                    continue
            break

        if self.stream_queue_index >= len(self.stream_queue):
            self._handle_streams_exhausted_or_discover(request_id)
            return

        torrent = self.stream_queue[self.stream_queue_index]
        magnet = torrent.get("url") or torrent.get("magnet") if isinstance(torrent, dict) else None
        if magnet and isinstance(magnet, str) and magnet.startswith(("http://", "https://")):
            magnet = sanitize_stream_url(magnet)
            if isinstance(torrent, dict):
                torrent["url"] = magnet
                if "magnet" in torrent:
                    torrent["magnet"] = magnet
        hash_val = torrent.get("hash") or torrent.get("infoHash") if isinstance(torrent, dict) else None
        sources = torrent.get("sources") if isinstance(torrent, dict) else None
        file_index = torrent.get("file_index") if isinstance(torrent, dict) else None
        if file_index is None and isinstance(torrent, dict):
            file_index = torrent.get("fileIdx")

        if getattr(self, "_current_playing_item", None) and isinstance(self._current_playing_item, dict):
            self._current_playing_item["selected_torrent"] = torrent
            self._current_playing_item["stream_url"] = magnet
            self._current_playing_item["stream_queue_index"] = self.stream_queue_index

        if not magnet and hash_val:
            from . import api
            t_name = torrent.get("filename") or torrent.get("stream_title") or torrent.get("name") or torrent.get("title") or self.stream_queue_title or ""
            magnet = api.build_magnet(hash_val, t_name, sources=sources)
        elif magnet and sources:
            from . import api
            magnet = api.add_trackers_to_magnet(magnet, sources=sources)

        title_text = self.stream_queue_title or "Stream"
        stream_name = torrent.get("filename") or torrent.get("name") or torrent.get("stream_title") or "" if isinstance(torrent, dict) else ""
        if stream_name:
            display_title = f"{title_text} ({stream_name})"
        else:
            display_title = title_text

        self.show_player_loading(
            f"Connecting to stream ({self.stream_queue_index + 1}/{len(self.stream_queue)})...",
            self._player_display_title(title_text)
        )
        self._start_stream_loading_watchdog(request_id)

        from . import api
        headers = api.extract_stream_headers(torrent, url=magnet)

        is_external_or_embed = (
            torrent.get("is_external")
            or bool(isinstance(torrent, dict) and torrent.get("externalUrl") and not torrent.get("is_http") and not torrent.get("infoHash"))
            or bool(magnet and isinstance(magnet, str) and any(d in magnet.lower() for d in ["vidfast.pro", "vidfast.vc", "vidsrc.", "embed"]))
        )
        if is_external_or_embed:
            logger.info(f"[STREAM] Skipping non-media external stream in queue: {torrent.get('stream_title') or torrent.get('title') or magnet}")
            self._try_next_stream_in_queue()
            return

        is_yt_stream = bool(
            torrent.get("ytId")
            or (magnet and isinstance(magnet, str) and ("youtube.com" in magnet.lower() or "youtu.be" in magnet.lower()) and "googlevideo.com" not in magnet.lower())
        )

        if is_yt_stream:
            yt_target = magnet or torrent.get("ytId")
            from . import player
            clean_id = player.extract_youtube_id(yt_target)
            if not clean_id or len(clean_id) != 11:
                logger.warning(f"[STREAM] Skipping invalid YouTube target in stream queue: {yt_target}")
                self._try_next_stream_in_queue()
                return
            clean_target = f"https://www.youtube.com/watch?v={clean_id}"
            self._play_stream(clean_target, display_title, headers=headers, preserve_queue=True)
            return

        if magnet and (magnet.startswith("http://") or magnet.startswith("https://")):
            self._play_stream(magnet, display_title, headers=headers, preserve_queue=True)
        elif magnet and (str(magnet).startswith("magnet:") or re.match(r'^[0-9a-fA-F]{40}$', str(magnet)) or str(magnet).endswith(".torrent") or (isinstance(magnet, str) and not str(magnet).startswith("/") and os.path.exists(str(magnet)))):
            from . import player
            file_index = torrent.get("file_index") if isinstance(torrent, dict) else None
            if file_index is None and isinstance(torrent, dict):
                file_index = torrent.get("fileIdx")
            failover_handled = [False]
            last_progress_bytes = [0]

            def progress_callback(stats):
                if request_id != getattr(self, "stream_request_id", 0):
                    return
                if not isinstance(stats, dict):
                    return
                url = stats.get("url")
                if url:
                    t = display_title
                    if stats.get("filePath"):
                        import os
                        t = os.path.basename(stats.get("filePath"))
                    self._play_stream(url, t, preserve_queue=True, sub_file=stats.get("sub_file"))
                    return

                status_text = str(stats.get("status") or "")
                # play_magnet reports engine death and startup failures only
                # through this callback. Without handling them the loading
                # screen stays up forever and the queue never advances.
                if stats.get("closed") or (stats.get("ready") is False and status_text.startswith("Error")):
                    if not failover_handled[0]:
                        failover_handled[0] = True
                        self._show_toast(status_text or _("Stream engine failed. Trying next stream..."))
                        self._try_next_stream_in_queue()
                    return

                text = self.format_stream_stats(stats)
                self.update_player_loading(text)

                # A slow torrent that is still moving bytes should not be
                # abandoned at the deadline; push the failover timer back.
                try:
                    progressed = max(
                        int(stats.get("downloaded") or 0),
                        int(stats.get("bufferedFromStart") or 0)
                    )
                except (TypeError, ValueError):
                    progressed = 0
                if progressed > last_progress_bytes[0]:
                    last_progress_bytes[0] = progressed
                    self._start_stream_loading_watchdog(request_id)
            page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
            q_season = getattr(self, "stream_queue_season", None)
            if q_season is None and getattr(self, "_current_playing_item", None):
                q_season = self._current_playing_item.get("season")
            if q_season is None and page:
                q_season = getattr(page, "selected_season", None)

            q_episode = getattr(self, "stream_queue_episode", None)
            if q_episode is None and getattr(self, "_current_playing_item", None):
                q_episode = self._current_playing_item.get("episode")
            if q_episode is None and page:
                q_episode = getattr(page, "selected_episode", None)

            q_media_type = getattr(self, "stream_queue_media_type", None)
            if q_media_type is None and getattr(self, "_current_playing_item", None):
                q_media_type = self._current_playing_item.get("type")
            if q_media_type is None and page:
                q_media_type = getattr(page, "media_type", None)

            q_item_id = torrent.get("id") if isinstance(torrent, dict) and torrent.get("id") else None
            if not q_item_id:
                q_item_id = getattr(self, "stream_queue_item_id", None)
            if not q_item_id and getattr(self, "_current_playing_item", None):
                q_item_id = self._current_playing_item.get("id") or self._current_playing_item.get("imdb_id")
            if not q_item_id and page:
                q_item_id = (page.movie_stub.get("alias_ids") or [page.movie_stub.get("id") or page.movie_stub.get("imdb_id")])[0]

            playback_trace("torrent engine start", str(magnet)[:80])
            player.play_magnet(
                magnet,
                file_index=file_index,
                progress_callback=progress_callback,
                item_id=q_item_id,
                media_type=q_media_type,
                season=q_season,
                episode=q_episode
            )
        else:
            self._try_next_stream_in_queue()

    # Mid-playback stall failover: a direct stream whose host delivers less
    # than its bitrate pauses for cache over and over. Switch to the next
    # stream at the same position instead of buffering for the whole title.
    STALL_SINGLE_SECONDS = 20
    STALL_WINDOW_SECONDS = 180
    STALL_COUNT_LIMIT = 4
    STALL_TOTAL_SECONDS = 30
    STALL_MIN_COUNTED_SECONDS = 1.0
    STALL_AFTER_SEEK_SECONDS = 3.0

    def _reset_stall_monitor(self):
        timer = getattr(self, "_stall_timer_id", None)
        if timer:
            try:
                GLib.source_remove(timer)
            except Exception:
                pass
        self._stall_timer_id = None
        self._stall_started_at = None
        self._stall_history = []

    def _current_queue_stream(self):
        queue = getattr(self, "stream_queue", None) or []
        idx = getattr(self, "stream_queue_index", 0)
        if isinstance(idx, int) and 0 <= idx < len(queue) and isinstance(queue[idx], dict):
            return queue[idx]
        return None

    def _stall_failover_possible(self):
        """Playing a direct stream with somewhere better to go."""
        if getattr(self, "is_loading_stream", False):
            return False  # startup is the loading watchdog's job
        if self._is_playing_trailer():
            return False
        current = self._current_queue_stream()
        if current is None or not is_direct_stream(current) or is_torrent_stream(current):
            return False
        queue = getattr(self, "stream_queue", None) or []
        if getattr(self, "stream_queue_index", 0) + 1 >= len(queue):
            return False  # nothing else to try: keep buffering
        try:
            duration = float(getattr(self.mpv, "duration", 0) or 0)
            # Live HLS reports a duration that grows with what was read, but
            # is never seekable. Switching would reconnect at the live edge,
            # dropping the buffered part: playback jumps ahead and rebuffers.
            is_live = self.mpv.file_format == "hls" and not self.mpv.seekable
        except Exception:
            duration, is_live = 0.0, False
        return duration > 0 and not is_live

    def _on_user_pause_change(self, paused):
        """Buffering while the user has paused is not the stream's fault:
        people pause slow streams to let the buffer fill. Stop timing the
        stall on pause; if mpv is still refilling on resume, time it anew."""
        if paused:
            timer = getattr(self, "_stall_timer_id", None)
            if timer:
                GLib.source_remove(timer)
                self._stall_timer_id = None
            self._stall_started_at = None
            return
        try:
            refilling = bool(self.mpv.paused_for_cache)
        except Exception:
            refilling = False
        if refilling:
            self._on_cache_stall_change(True)

    def _on_cache_stall_change(self, paused):
        now = time.monotonic()
        if paused:
            if not self._stall_failover_possible():
                return
            self._stall_started_at = now
            last_seek = getattr(self, "_last_seek_at", None)
            self._stall_after_seek = bool(
                last_seek is not None and now - last_seek <= self.STALL_AFTER_SEEK_SECONDS
            )
            if getattr(self, "_stall_timer_id", None):
                GLib.source_remove(self._stall_timer_id)
            request_id = getattr(self, "stream_request_id", 0)
            self._stall_timer_id = GLib.timeout_add_seconds(
                self.STALL_SINGLE_SECONDS, self._on_long_stall, request_id
            )
            return
        timer = getattr(self, "_stall_timer_id", None)
        if timer:
            GLib.source_remove(timer)
            self._stall_timer_id = None
        started = getattr(self, "_stall_started_at", None)
        self._stall_started_at = None
        if started is None:
            return
        length = now - started
        if length < self.STALL_MIN_COUNTED_SECONDS or getattr(self, "_stall_after_seek", False):
            # Short refills and the one a seek causes are normal; only a
            # 20s stall (the timer above) counts after a seek.
            return
        history = [
            (t, d) for t, d in (getattr(self, "_stall_history", None) or [])
            if now - t <= self.STALL_WINDOW_SECONDS
        ]
        history.append((now, length))
        self._stall_history = history
        total = sum(d for _t, d in history)
        if len(history) >= self.STALL_COUNT_LIMIT or total >= self.STALL_TOTAL_SECONDS:
            self._switch_from_slow_stream(
                f"{len(history)} stalls, {total:.0f}s buffering in {self.STALL_WINDOW_SECONDS}s"
            )

    def _on_long_stall(self, request_id):
        self._stall_timer_id = None
        if request_id == getattr(self, "stream_request_id", 0) and getattr(self, "_stall_started_at", None) is not None:
            self._switch_from_slow_stream(f"buffering for {self.STALL_SINGLE_SECONDS}s")
        return GLib.SOURCE_REMOVE

    def _switch_from_slow_stream(self, reason):
        if not self._stall_failover_possible():
            return
        current = self._current_queue_stream()
        logger.warning(f"[FAILOVER] Stream too slow ({reason}); switching to the next stream")
        self._reset_stall_monitor()
        item = getattr(self, "_current_playing_item", None) or {}
        p_id = item.get("id") or item.get("imdb_id") or getattr(self, "stream_queue_item_id", None)
        if p_id and current:
            from . import database
            database.clear_working_stream(p_id, item.get("season"), item.get("episode"), failed_stream=current)
        self._last_stream_error = f"Stream too slow ({reason})"
        self._show_toast(_("Stream is buffering too much, switching to another one…"))
        # Straight to the next stream: a refreshed link from the same slow
        # host would buffer just the same. Playback resumes at the position
        # reached (_play_stream seeks there while media has started).
        self._advance_to_next_stream_in_queue(getattr(self, "stream_request_id", 0), current)

    def _try_next_stream_in_queue(self):
        request_id = getattr(self, "stream_request_id", 0)
        if not getattr(self, 'stream_queue', None):
            return
        if self.stream_queue_index >= len(self.stream_queue):
            self._handle_streams_exhausted_or_discover(request_id)
            return

        failed_st = self.stream_queue[self.stream_queue_index]
        from . import api, database
        p_id = (
            getattr(self, "_current_playing_item", {}).get("id")
            or getattr(self, "_current_playing_item", {}).get("imdb_id")
            or getattr(self, "stream_queue_item_id", None)
        )
        season = getattr(self, "_current_playing_item", {}).get("season")
        episode = getattr(self, "_current_playing_item", {}).get("episode")
        if p_id and failed_st:
            database.clear_working_stream(p_id, season, episode, failed_stream=failed_st)

        # 1. If HTTP stream failed, check if retrying with alternate User-Agent recovers it (e.g. 403/428/429 bot blocks)
        last_err = str(getattr(self, "_last_stream_error", "") or "").lower()
        is_server_error = any(code in last_err for code in [
            "500", "502", "503", "504", "404", "410", "429", "too many requests",
            "not found", "internal server error", "bad gateway", "timed out", "timeout",
            "unrecognized", "invalid data", "could not find codec", "demuxer", "not a valid",
        ])
        if not isinstance(getattr(self, "_failed_stream_identities", None), set):
            self._failed_stream_identities = set()
        if not isinstance(getattr(self, "_failed_ua_fallback_hosts", None), set):
            self._failed_ua_fallback_hosts = set()
        if not isinstance(getattr(self, "_refreshed_providers_in_session", None), set):
            self._refreshed_providers_in_session = set()

        st_url = (failed_st.get("url") or failed_st.get("magnet") or "") if isinstance(failed_st, dict) else ""
        st_host = ""
        if isinstance(st_url, str) and st_url.startswith(("http://", "https://")):
            import urllib.parse
            st_host = (urllib.parse.urlsplit(st_url).netloc or "").lower()

        if (
            isinstance(failed_st, dict)
            and st_host.endswith("hakunaymatata.com")
            and not failed_st.get("_no_referer_tried")
        ):
            # hakunaymatata.com takes MovieBox streams only with their own
            # Referer (429 without it), but answers 429 to one it does not
            # accept: IMDbPlay's links carry vidbolt.xyz's, so every 1080p
            # Hindi link failed and a 720p one played. Once without the
            # Referer (User-Agent and the rest kept), whatever the error.
            failed_st["_no_referer_tried"] = True
            st_headers = api.extract_stream_headers(failed_st)
            if any(k.lower() == "referer" for k in st_headers):
                logger.info("[FAILOVER] Retrying hakunaymatata stream without its Referer")
                self._start_stream_loading_watchdog(request_id)
                no_referer = {k: v for k, v in st_headers.items() if k.lower() != "referer"}
                self._play_stream(st_url, self.stream_queue_title or "Stream", headers=no_referer, preserve_queue=True)
                return

        if (
            not is_server_error
            and isinstance(failed_st, dict)
            and failed_st.get("is_http")
            and not failed_st.get("_ua_fallback_tried")
            and st_host not in self._failed_ua_fallback_hosts
        ):
            failed_st["_ua_fallback_tried"] = True
            if st_host:
                self._failed_ua_fallback_hosts.add(st_host)
            st_headers = api.extract_stream_headers(failed_st)
            magnet = failed_st.get("url") or failed_st.get("magnet")
            if magnet:
                if isinstance(magnet, str) and magnet.startswith(("http://", "https://")):
                    magnet = sanitize_stream_url(magnet)
                    failed_st["url"] = magnet
                    if "magnet" in failed_st:
                        failed_st["magnet"] = magnet
                is_hakuna = "hakunaymatata.com" in magnet.lower()
                if not any(k.lower() == 'user-agent' for k in st_headers):
                    if not is_hakuna:
                        logger.info("[FAILOVER] Retrying stream with browser User-Agent fallback")
                        self._start_stream_loading_watchdog(request_id)
                        fallback_headers = dict(st_headers)
                        fallback_headers['User-Agent'] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                        self._play_stream(magnet, self.stream_queue_title or "Stream", headers=fallback_headers, preserve_queue=True)
                        return
                elif not is_hakuna and any(k.lower() in ('user-agent', 'referer') for k in st_headers):
                    # Not for hakunaymatata.com: it rejects requests without the
                    # stream's own Referer and User-Agent (429/403).
                    logger.info("[FAILOVER] Retrying stream without User-Agent/Referer (bypass 428/429 bot blocks)")
                    self._start_stream_loading_watchdog(request_id)
                    fallback_headers = {k: v for k, v in st_headers.items() if k.lower() not in ('user-agent', 'referer')}
                    self._play_stream(magnet, self.stream_queue_title or "Stream", headers=fallback_headers, preserve_queue=True)
                    return

        # Record this stream as failed so it is never retried in this playback session
        failed_ident = _stream_identity(failed_st)
        if failed_ident:
            self._failed_stream_identities.add(failed_ident)
        if isinstance(failed_st, dict) and failed_st.get("url"):
            import urllib.parse
            self._failed_stream_identities.add(("link", urllib.parse.unquote(str(failed_st["url"])).strip().rstrip("/")))

        # 2. If HTTP stream failed and has not been refreshed yet, attempt auto-heal refresh once per provider
        is_non_media_format_error = any(
            k in last_err for k in ("unrecognized", "invalid data", "could not find codec", "demuxer", "not a valid")
        )
        anames = failed_st.get("addon_names", []) if isinstance(failed_st, dict) else []
        target_prov = anames[0] if anames else (failed_st.get("addon_name") if isinstance(failed_st, dict) else None)
        if not target_prov:
            target_prov = getattr(self, "preferred_direct_provider", None)
        prov_key = str(target_prov or "").strip().casefold()

        if (
            isinstance(failed_st, dict)
            and failed_st.get("is_http")
            and not failed_st.get("_refreshed")
            and not is_non_media_format_error
            and prov_key not in self._refreshed_providers_in_session
        ):
            failed_st["_refreshed"] = True
            self._refreshed_providers_in_session.add(prov_key)
            p_id = getattr(self, "_current_playing_item", {}).get("id") or getattr(self, "_current_playing_item", {}).get("imdb_id")
            season = getattr(self, "_current_playing_item", {}).get("season")
            episode = getattr(self, "_current_playing_item", {}).get("episode")
            media_type = getattr(self, "_current_playing_item", {}).get("type", "movie")

            self.show_player_loading(_("Refreshing stream link..."), self.stream_queue_title or "Stream")

            def _heal_worker():
                from . import api
                from . import database
                try:
                    refreshed, fresh_queue = api.refresh_stream(
                        p_id,
                        media_type=media_type,
                        season=season,
                        episode=episode,
                        old_stream=failed_st,
                        provider=target_prov
                    )
                    fresh_candidates = _fresh_stream_candidates(
                        refreshed, fresh_queue, failed_st, failed_identities=self._failed_stream_identities
                    )
                    if fresh_candidates:
                        chosen_stream = fresh_candidates[0]
                        if is_user_picked_stream(failed_st) and _streams_match(chosen_stream, failed_st):
                            # A fresh link of the stream the user picked
                            # stays the user's pick for Continue. A copy:
                            # the refresh cache holds the original.
                            chosen_stream = dict(chosen_stream, user_picked=True)
                            fresh_candidates[0] = chosen_stream
                        logger.info(f"[AUTO-HEAL] Using a fresh stream candidate for provider {target_prov}")
                        if p_id:
                            database.save_working_stream(p_id, season, episode, chosen_stream)

                        def _apply_refreshed():
                            if request_id != getattr(self, "stream_request_id", 0):
                                return
                            queue = list(getattr(self, "stream_queue", []) or [])
                            current_index = int(getattr(self, "stream_queue_index", 0) or 0)
                            remaining = queue[current_index + 1:] if current_index < len(queue) else []
                            retry_queue = _merge_fresh_stream_queue(
                                fresh_candidates, remaining, exclude_streams=[failed_st], failed_identities=self._failed_stream_identities
                            )
                            if not retry_queue:
                                self._advance_to_next_stream_in_queue(request_id, failed_st)
                                return
                            self.stream_queue = queue[:current_index] + retry_queue
                            self.stream_queue_index = current_index
                            self._add_streams_to_details_page(fresh_candidates)
                            chosen = retry_queue[0]
                            if getattr(self, "_current_playing_item", None):
                                self._current_playing_item["selected_torrent"] = chosen
                                self._current_playing_item["stream_url"] = chosen.get("url") or chosen.get("magnet")
                                if chosen.get("magnet"):
                                    self._current_playing_item["magnet"] = chosen["magnet"]
                                else:
                                    self._current_playing_item.pop("magnet", None)
                                self._current_playing_item["stream_queue"] = list(self.stream_queue)
                                self._current_playing_item["stream_queue_index"] = current_index
                                self._current_playing_item["last_refreshed"] = time.time()
                                database.save_continue_watching(self._current_playing_item)
                            self._play_current_stream_from_queue(request_id)

                        GLib.idle_add(_apply_refreshed)
                        return
                except Exception as ex:
                    logger.error(f"[AUTO-HEAL] Failed to refresh stream link: {ex}")

                GLib.idle_add(lambda: self._advance_to_next_stream_in_queue(request_id, failed_st))

            threading.Thread(target=_heal_worker, daemon=True).start()
            return

        self._advance_to_next_stream_in_queue(request_id, failed_st)

    def _add_streams_to_details_page(self, streams):
        """Streams failover found itself (a provider's fresh links) join the
        open details page's list, so the playing stream shows there too."""
        page = self.details_box.get_first_child() if hasattr(self, "details_box") else None
        if page is None or not hasattr(page, "update_quality_dropdown") or not self._is_page_for_current_item(page):
            return
        cur = getattr(self, "_current_playing_item", None) or {}
        if (str(getattr(page, "selected_season", None)) != str(cur.get("season"))
                or str(getattr(page, "selected_episode", None)) != str(cur.get("episode"))):
            return
        streams = [s for s in streams or [] if isinstance(s, dict)]
        if not streams:
            return
        before = list(getattr(page, "torrents", None) or [])
        merged = _merge_stream_lists(before, streams)
        if len(merged) == len(before):
            return
        page.torrents = merged
        page._last_torrents_hash = None
        page.update_quality_dropdown()
        if hasattr(page, "update_continue_btn"):
            page.update_continue_btn()

    def _advance_to_next_stream_in_queue(self, request_id, failed_st=None):
        if request_id != getattr(self, "stream_request_id", 0):
            return
        if not getattr(self, 'stream_queue', None):
            return

        if not hasattr(self, "_failed_stream_identities"):
            self._failed_stream_identities = set()
        if failed_st and isinstance(failed_st, dict):
            f_ident = _stream_identity(failed_st)
            if f_ident:
                self._failed_stream_identities.add(f_ident)
            u = failed_st.get("url")
            if u:
                import urllib.parse
                self._failed_stream_identities.add(("link", urllib.parse.unquote(str(u)).strip().rstrip("/")))

        # Prioritize remaining streams from the same provider!
        target_prov = None
        if failed_st and isinstance(failed_st, dict):
            anames = failed_st.get("addon_names", [])
            target_prov = anames[0] if anames else failed_st.get("addon_name")
        if not target_prov:
            target_prov = getattr(self, "preferred_direct_provider", None) or getattr(self, "preferred_provider", None)

        curr_idx = self.stream_queue_index
        remaining = self.stream_queue[curr_idx + 1:]
        # Strict isolation during failover advance
        if failed_st and isinstance(failed_st, dict):
            if is_direct_stream(failed_st):
                remaining = [s for s in remaining if is_direct_stream(s)]
            elif is_torrent_stream(failed_st):
                remaining = [s for s in remaining if is_torrent_stream(s)]
            self.stream_queue = self.stream_queue[:curr_idx + 1] + remaining
        from . import api
        if target_prov and remaining:
            failed_url = (failed_st.get("url") or "") if isinstance(failed_st, dict) else ""
            failed_host = ""
            if isinstance(failed_url, str) and failed_url.startswith(("http://", "https://")):
                import urllib.parse
                failed_host = (urllib.parse.urlsplit(failed_url).netloc or "").lower()

            if not isinstance(getattr(self, "_failed_host_counts", None), dict):
                self._failed_host_counts = {}
            host_fail_count = 0
            if failed_host:
                self._failed_host_counts[failed_host] = self._failed_host_counts.get(failed_host, 0) + 1
                host_fail_count = self._failed_host_counts[failed_host]

            def _same_repeatedly_failed_host(stream):
                if host_fail_count < 2 or not failed_host or not isinstance(stream, dict):
                    return False
                u = stream.get("url") or ""
                if not isinstance(u, str) or not u.startswith(("http://", "https://")):
                    return False
                import urllib.parse
                return (urllib.parse.urlsplit(u).netloc or "").lower() == failed_host

            # Once a host fails repeatedly (>= 2x), try other providers/CDNs before more links on that dead host
            same_prov_diff_host = [s for s in remaining if api.stream_matches_provider(s, target_prov) and not _same_repeatedly_failed_host(s)]
            other_streams = [s for s in remaining if not api.stream_matches_provider(s, target_prov)]
            same_prov_same_host = [s for s in remaining if api.stream_matches_provider(s, target_prov) and _same_repeatedly_failed_host(s)]
            if same_prov_diff_host or same_prov_same_host:
                self.stream_queue = self.stream_queue[:curr_idx + 1] + same_prov_diff_host + other_streams + same_prov_same_host

        self.stream_queue_index += 1
        if self.stream_queue_index < len(self.stream_queue):
            msg = f"Stream failed. Trying next stream ({self.stream_queue_index + 1}/{len(self.stream_queue)})..."
            logger.info(msg)
            self._show_toast(msg)
            self._play_current_stream_from_queue(request_id)
        else:
            self._handle_streams_exhausted_or_discover(request_id)

    def _handle_streams_exhausted_or_discover(self, request_id):
        if request_id != getattr(self, "stream_request_id", 0):
            return
        page = self.details_box.get_first_child() if hasattr(self, "details_box") else None
        is_fetching = False
        if page:
            is_fetching = bool(getattr(page, "_fetching_streams", False))
        if is_fetching:
            logger.info("[FAILOVER] Candidate streams exhausted but stream discovery is still in progress; waiting for incoming streams...")
            self._waiting_for_more_streams = True
            self.show_player_loading(_("Finding more streams..."), self.stream_queue_title or "Stream")
            self._start_stream_waiting_watchdog(request_id)
            return

        # A details page with a tiered search: its next provider sets, one
        # search round at a time, like the search itself. Never every
        # provider at once.
        if (page is not None and hasattr(page, "has_unsearched_provider_sets")
                and getattr(page, "_tier_state", None) and self._is_page_for_current_item(page)):
            if page.search_more_for_player():
                logger.info("[FAILOVER] Candidate streams exhausted; asking the next provider sets")
                self._waiting_for_more_streams = True
                self.show_player_loading(_("Finding more streams..."), self.stream_queue_title or "Stream")
                self._start_stream_waiting_watchdog(request_id)
                return
            self._handle_all_streams_exhausted()
            return

        # If we haven't attempted fresh stream discovery for this playback request yet, fetch from addons!
        attempted_req = getattr(self, "_stream_discovery_attempted_for_req", None)
        item_id = (
            getattr(self, "stream_queue_item_id", None)
            or getattr(self, "_current_playing_item", {}).get("imdb_id")
            or getattr(self, "_current_playing_item", {}).get("id")
        )
        if attempted_req != request_id and item_id:
            self._stream_discovery_attempted_for_req = request_id
            media_type = getattr(self, "stream_queue_media_type", None) or getattr(self, "_current_playing_item", {}).get("type", "movie")
            season = self.stream_queue_season if getattr(self, "stream_queue_season", None) is not None else getattr(self, "_current_playing_item", {}).get("season")
            episode = self.stream_queue_episode if getattr(self, "stream_queue_episode", None) is not None else getattr(self, "_current_playing_item", {}).get("episode")
            title = self.stream_queue_title or getattr(self, "_current_playing_item", {}).get("title") or "Stream"
            logger.info(f"[FAILOVER] Candidate streams exhausted for {item_id}; starting background discovery for fresh working streams...")
            self._waiting_for_more_streams = True
            self.show_player_loading(_("Finding working streams..."), title)
            self._start_stream_waiting_watchdog(request_id)

            queue_is_direct = any(is_direct_stream(s) for s in (self.stream_queue or []))
            queue_is_torrent = any(is_torrent_stream(s) for s in (self.stream_queue or []))
            source_scope = "direct" if (queue_is_direct and not queue_is_torrent) else ("torrent" if (queue_is_torrent and not queue_is_direct) else None)

            def _discovery_worker():
                from . import api, database
                # 1. Check if SQLite cache has other streams not in stream_queue
                cache_key = api.get_stream_cache_key(item_id, media_type, season, episode)
                cached = database.get_cached_streams(cache_key)
                existing_keys = set()
                failed_ids = getattr(self, "_failed_stream_identities", set())
                import urllib.parse
                for s in (self.stream_queue or []):
                    if isinstance(s, dict):
                        for k in (s.get("url"), s.get("magnet"), s.get("hash"), s.get("infoHash")):
                            if k:
                                existing_keys.add(k)
                                if isinstance(k, str):
                                    existing_keys.add(urllib.parse.unquote(k).strip())
                for fid in failed_ids:
                    if isinstance(fid, tuple) and len(fid) >= 2:
                        existing_keys.add(fid[1])

                cached_cands = []
                if cached and isinstance(cached, list):
                    for s in cached:
                        if not isinstance(s, dict):
                            continue
                        ident = _stream_identity(s)
                        if ident in failed_ids:
                            continue
                        k = s.get("url") or s.get("magnet") or s.get("hash") or s.get("infoHash")
                        norm_k = urllib.parse.unquote(k).strip() if isinstance(k, str) else k
                        if not k or k in existing_keys or norm_k in existing_keys:
                            continue
                        if source_scope == "direct" and not is_direct_stream(s):
                            continue
                        if source_scope == "torrent" and not is_torrent_stream(s):
                            continue
                        if s.get("url") and api.is_provider_in_cooldown(s["url"]):
                            continue
                        existing_keys.add(k)
                        if norm_k:
                            existing_keys.add(norm_k)
                        cached_cands.append(s)

                # Found streams are held until one in the user's first-choice
                # resolution arrives, the search finishes, or a short grace
                # after the first usable one: playing the first batch would
                # start a 480p link a moment before the 1080p one shows up.
                grace = {"id": None}

                def _maybe_resume(final=False):
                    if request_id != getattr(self, "stream_request_id", 0):
                        return
                    if not getattr(self, "_waiting_for_more_streams", False):
                        return
                    pending = (self.stream_queue or [])[self.stream_queue_index:]
                    if not pending:
                        return
                    if final or any(self._stream_is_top_quality(s) for s in pending):
                        if grace["id"] is not None:
                            GLib.source_remove(grace["id"])
                            grace["id"] = None
                        self._resume_waiting_queue()
                    elif grace["id"] is None:
                        def _grace_over():
                            grace["id"] = None
                            _maybe_resume(final=True)
                            return GLib.SOURCE_REMOVE
                        grace["id"] = GLib.timeout_add_seconds(_BETTER_QUALITY_GRACE_SECONDS, _grace_over)

                if cached_cands:
                    def _apply_cached():
                        if request_id == getattr(self, "stream_request_id", 0) and getattr(self, "_waiting_for_more_streams", False):
                            self._extend_stream_queue(cached_cands, resume=False)
                            _maybe_resume()
                    GLib.idle_add(_apply_cached)

                # 2. Fetch fresh streams from addons via api.get_torrents_streamed
                def _on_addon_batch(batch, is_cached=False, is_complete=False):
                    if request_id != getattr(self, "stream_request_id", 0):
                        return
                    new_streams = []
                    for s in (batch or []):
                        if not isinstance(s, dict):
                            continue
                        ident = _stream_identity(s)
                        if ident in failed_ids:
                            continue
                        k = s.get("url") or s.get("magnet") or s.get("hash") or s.get("infoHash")
                        norm_k = urllib.parse.unquote(k).strip() if isinstance(k, str) else k
                        if not k or k in existing_keys or norm_k in existing_keys:
                            continue
                        if source_scope == "direct" and not is_direct_stream(s):
                            continue
                        if source_scope == "torrent" and not is_torrent_stream(s):
                            continue
                        existing_keys.add(k)
                        if norm_k:
                            existing_keys.add(norm_k)
                        new_streams.append(s)
                    if new_streams:
                        self._extend_stream_queue(new_streams, resume=False)
                        self._add_streams_to_details_page(new_streams)
                    _maybe_resume(final=is_complete)
                    if is_complete and getattr(self, "_waiting_for_more_streams", False):
                        if self.stream_queue_index >= len(self.stream_queue or []):
                            self._cancel_stream_waiting_watchdog()
                            self._waiting_for_more_streams = False
                            self._handle_all_streams_exhausted()

                try:
                    api.get_torrents_streamed(
                        item_id,
                        media_type,
                        season,
                        episode,
                        # api calls back with is_cached= / is_complete= keywords.
                        callback=lambda b, is_cached=False, is_complete=False: GLib.idle_add(
                            _on_addon_batch, b, is_cached, is_complete),
                        title=title,
                        force_refresh=True,
                        source_scope=source_scope,
                    )
                except Exception as ex:
                    logger.error(f"[FAILOVER] Error during background stream discovery: {ex}")
                    def _fail_on_err():
                        if request_id == getattr(self, "stream_request_id", 0) and getattr(self, "_waiting_for_more_streams", False):
                            if self.stream_queue_index >= len(self.stream_queue or []):
                                self._cancel_stream_waiting_watchdog()
                                self._waiting_for_more_streams = False
                                self._handle_all_streams_exhausted()
                    GLib.idle_add(_fail_on_err)

            threading.Thread(target=_discovery_worker, daemon=True, name="FailoverDiscoveryWorker").start()
            return

        self._handle_all_streams_exhausted()

    def _handle_all_streams_exhausted(self):
        logger.warning("All candidate streams failed or were exhausted.")
        self._show_toast(_("All available streams failed to play."))
        self._close_player(remove_torrent=True)

    def _mark_current_stream_as_working(self):
        """Save the verified working stream to DB and reorder the queue so it is played first next time."""
        if not getattr(self, "stream_queue", None) or self.stream_queue_index >= len(self.stream_queue):
            return
        working_stream = self.stream_queue[self.stream_queue_index]
        if not working_stream or not isinstance(working_stream, dict):
            return

        from . import database
        p_id = getattr(self, "_current_playing_item", {}).get("id") or getattr(self, "_current_playing_item", {}).get("imdb_id")
        season = getattr(self, "_current_playing_item", {}).get("season")
        episode = getattr(self, "_current_playing_item", {}).get("episode")

        # Batch save verified working stream and preferred settings to DB in one write
        settings_to_save = {}

        # Update preferred provider
        addon_names = working_stream.get("addon_names", [])
        prov = addon_names[0] if addon_names else working_stream.get("addon_name")
        if prov:
            # Tiered stream search asks providers whose streams play first.
            from . import stream_tiers
            threading.Thread(target=stream_tiers.record_played, args=([prov],), daemon=True).start()
            if working_stream.get("is_http"):
                self.preferred_direct_provider = prov
                if p_id:
                    settings_to_save[f"preferred_direct_provider_{p_id}"] = prov
                settings_to_save["last_direct_provider"] = prov
            if p_id:
                settings_to_save[f"preferred_provider_{p_id}"] = prov
            settings_to_save["last_provider"] = prov
            page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
            if page:
                if working_stream.get("is_http"):
                    page.preferred_direct_provider = prov
                page.preferred_provider = prov

        page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
        if page:
            page.remembered_working_stream = working_stream
            page.selected_torrent = working_stream
            if hasattr(page, 'update_continue_btn'):
                page.update_continue_btn()

        # A working stream's quality is not a preference (see
        # Preferences > Quality Priority); saving it made failovers sticky.
        working_q = _normalize_stream_quality(working_stream)

        if p_id or settings_to_save:
            database.save_playback_preferences(p_id, season, episode, working_stream, settings_to_save)

        # Update _current_playing_item with working stream placed at index 0
        if getattr(self, "_current_playing_item", None):
            reordered_queue = [working_stream] + [t for t in self.stream_queue if t != working_stream and (t.get("url") or t.get("magnet")) != (working_stream.get("url") or working_stream.get("magnet"))]
            self.stream_queue = reordered_queue
            self.stream_queue_index = 0
            self._current_playing_item["stream_queue"] = reordered_queue
            self._current_playing_item["stream_queue_index"] = 0
            self._current_playing_item["selected_torrent"] = working_stream
            if working_q:
                self._current_playing_item["quality"] = working_q
                self._current_playing_item["stream_quality"] = working_q
            st_url = working_stream.get("url") or working_stream.get("magnet") or getattr(self, "loaded_path", None)
            if st_url:
                self._current_playing_item["stream_url"] = st_url
            if working_stream.get("magnet"):
                self._current_playing_item["magnet"] = working_stream["magnet"]
            database.save_continue_watching_async(self._current_playing_item)

    def _on_no_streams_found(self):
        self.hide_player_loading()
        logger.warning("No direct HTTP streams found for this item.")

    def _is_page_for_current_item(self, page):
        if not page or not hasattr(self, "_current_playing_item") or not self._current_playing_item:
            return False
        cur_id = self._current_playing_item.get("id") or self._current_playing_item.get("imdb_id")
        if not cur_id:
            return False
        cur_aliases = set(str(a) for a in (self._current_playing_item.get("alias_ids") or [cur_id]) if a)
        cur_aliases.add(str(cur_id))

        page_stub = getattr(page, "movie_stub", {}) or {}
        page_details = getattr(page, "movie_details", {}) or {}
        page_id = page_details.get("imdb_id") or page_details.get("id") or page_stub.get("imdb_id") or page_stub.get("id")
        if not page_id:
            return False
        page_aliases = set(str(a) for a in (page_stub.get("alias_ids") or [page_id]) if a)
        page_aliases.add(str(page_id))

        return bool(cur_aliases.intersection(page_aliases))

    def _get_videos_for_current_page(self, page=None):
        if page and (self._is_page_for_current_item(page) or not getattr(self, "_current_playing_item", None)):
            videos = getattr(page, 'videos', None) or (getattr(page, 'movie_details', {}) or {}).get("videos") or (getattr(page, 'movie_stub', {}) or {}).get("videos") or []
            if videos:
                return videos
            if hasattr(page, 'movie_stub'):
                from . import database
                p_id = page.movie_stub.get("id") or page.movie_stub.get("imdb_id")
                cached = database.get_cached_metadata(p_id)
                if cached and cached.get("videos"):
                    return cached.get("videos", [])
        # Fall back to current playing item metadata if page is missing or unrelated
        cur_item = getattr(self, "_current_playing_item", None) or {}
        if cur_item:
            from . import database
            item_id = cur_item.get("id") or cur_item.get("imdb_id")
            if item_id:
                alias_ids = list(cur_item.get("alias_ids") or [item_id])
                cached = database.get_cached_metadata(alias_ids, cur_item.get("type", "series"))
                if cached and cached.get("videos"):
                    return cached.get("videos", [])
        if page:
            videos = getattr(page, 'videos', None) or (getattr(page, 'movie_details', {}) or {}).get("videos") or (getattr(page, 'movie_stub', {}) or {}).get("videos") or []
            if videos:
                return videos
        return []

    def _is_playing_trailer(self):
        playing_item = getattr(self, "_current_playing_item", {}) or {}
        if playing_item.get("is_trailer") is True:
            return True
        if playing_item.get("is_trailer") is False:
            return False
        if playing_item.get("type") in ["channel", "channels"] or str(playing_item.get("id", "")).startswith("yt_id:") or str(playing_item.get("imdb_id", "")).startswith("yt_id:"):
            return False
        title = str(playing_item.get("title") or playing_item.get("stream_title") or getattr(self.mpv, "media_title", "") or "").lower()
        if "(trailer)" in title:
            return True
        stream_url = str(playing_item.get("stream_url") or getattr(self, "loaded_path", "") or getattr(self.mpv, "path", "") or "").lower()
        if "googlevideo.com" in stream_url or "youtube.com" in stream_url or "youtu.be" in stream_url:
            return True
        return False

    def _close_player(self, *args, remove_torrent=True):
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
                        curr_dur = float(self.mpv.duration or 0.0)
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
                if is_same_playlist(self.mpv.playlist) or settings.get_boolean("save-video-position"):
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

        self._leave_player_page()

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
