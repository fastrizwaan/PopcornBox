# window_failover.py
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

"""The stream failover queue: queue ordering, mid-playback stall detection, moving to the next stream and running out of streams."""

import gi
from gettext import gettext as _
import time
from .utils import (
    playback_trace,
    idle_add_once,
    logger,
)
import threading
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib
from .window_common import (
    sanitize_stream_url,
    _stream_identity,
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


class StreamFailoverMixin:
    """The stream failover queue: queue ordering, mid-playback stall detection, moving to the next stream and running out of streams."""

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

    # Mid-playback stall failover: a direct stream whose host delivers less
    # than its bitrate pauses for cache over and over. Switch to the next
    # stream at the same position instead of buffering for the whole title.
    STALL_SINGLE_SECONDS = 20

    STALL_WINDOW_SECONDS = 180

    STALL_COUNT_LIMIT = 4

    STALL_TOTAL_SECONDS = 30
    # Sooner when the stream itself has a lower quality to go on in.
    STALL_COUNT_LIMIT_LOWER = 2
    STALL_SINGLE_SECONDS_LOWER = 8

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
        if getattr(self, "_watching_recording", False) is True:
            return False  # waiting for more of the file, not for a slow host
        current = self._current_queue_stream()
        if current is None or not is_direct_stream(current) or is_torrent_stream(current):
            return False
        queue = getattr(self, "stream_queue", None) or []
        if getattr(self, "stream_queue_index", 0) + 1 >= len(queue) and not self._lower_quality():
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
                self.STALL_SINGLE_SECONDS_LOWER if self._lower_quality() else self.STALL_SINGLE_SECONDS,
                self._on_long_stall, request_id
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
        if self._lower_quality():
            too_many = len(history) >= self.STALL_COUNT_LIMIT_LOWER or total >= self.STALL_SINGLE_SECONDS_LOWER
        else:
            too_many = len(history) >= self.STALL_COUNT_LIMIT or total >= self.STALL_TOTAL_SECONDS
        if too_many:
            self._switch_from_slow_stream(
                f"{len(history)} stalls, {total:.0f}s buffering in {self.STALL_WINDOW_SECONDS}s"
            )

    def _on_long_stall(self, request_id):
        self._stall_timer_id = None
        if request_id == getattr(self, "stream_request_id", 0) and getattr(self, "_stall_started_at", None) is not None:
            self._switch_from_slow_stream("one long stall")
        return GLib.SOURCE_REMOVE

    def _lower_quality(self):
        """(height, URL) of the playing HLS stream one quality lower, or None."""
        from . import hls_proxy
        return hls_proxy.lower_quality(getattr(self, "_hls_master_session", None))

    def _continue_in_lower_quality(self, reason, stream):
        """Go on with the same stream in its next lower quality. Where the
        connection is what is slow, another stream as large would stall too."""
        lower = self._lower_quality()
        if not lower or not stream:
            return False
        height, url = lower
        playback_trace("stream too slow", f"{reason}; going on in {height}p")
        logger.warning(f"[FAILOVER] Stream too slow ({reason}); going on in {height}p")
        self._reset_stall_monitor()
        self._show_toast(_("Slow connection: continuing in {quality}").format(quality=f"{height}p"))
        self._reopen_stream(url, stream)
        return True

    def _reopen_stream(self, url, stream, **options):
        """Open the playing stream again, another way."""
        from . import api
        title = getattr(self, "stream_queue_title", None) or _("Stream")
        self.show_player_loading(_("Connecting"), title, stream=stream)
        self._start_stream_loading_watchdog(getattr(self, "stream_request_id", 0))
        self._play_stream(url, title, headers=api.extract_stream_headers(stream), preserve_queue=True, **options)

    def _switch_from_slow_stream(self, reason):
        if not self._stall_failover_possible():
            return
        current = self._current_queue_stream()
        if self._continue_in_lower_quality(reason, current):
            return
        playback_trace("stream too slow", f"{reason}; next stream")
        logger.warning(f"[FAILOVER] Stream too slow ({reason}); switching to the next stream")
        self._reset_stall_monitor()
        item = getattr(self, "_current_playing_item", None) or {}
        p_id = item.get("id") or item.get("imdb_id") or getattr(self, "stream_queue_item_id", None)
        if p_id and current:
            from . import database
            database.clear_working_stream(p_id, item.get("season"), item.get("episode"), failed_stream=current)
        self._last_stream_error = _("Stream too slow ({reason})").format(reason=reason)
        self._last_stream_cause = "too slow"
        self._show_toast(_("Stream is buffering too much, switching to another one…"))
        # Straight to the next stream: a refreshed link from the same slow
        # host would buffer just the same. Playback resumes at the position
        # reached (_play_stream seeks there while media has started).
        self._advance_to_next_stream_in_queue(getattr(self, "stream_request_id", 0), current)

    # A film that reaches its end this soon after opening did not play.
    EARLY_END_SECONDS = 5
    EARLY_END_MIN_REMAINING = 60

    def _is_early_end(self, duration):
        """Whether mpv reached the end of a direct stream that has only just
        opened: a connection lost while opening looks like the end of the file,
        and keep-open then parks on it."""
        loaded_at = getattr(self, "_file_loaded_at", None)
        current = self._current_queue_stream()
        if loaded_at is None or not current or not is_direct_stream(current):
            return False
        if getattr(self, "_picture_drawn", False) and time.monotonic() - loaded_at > self.EARLY_END_SECONDS:
            return False
        remaining = float(duration or 0) - float(getattr(self, "_load_start", 0.0) or 0.0)
        return remaining > self.EARLY_END_MIN_REMAINING

    def _note_end_reached(self, duration):
        """mpv reached the end of the file (its event thread). True when the
        file ended early and another try is on its way."""
        if getattr(self, "_watching_recording", False) is True:
            self._ended_early = True  # no rewind until the live stream opens
            idle_add_once(self._back_to_live)
            return True
        if getattr(self, "_ended_early", False):
            return True
        if not self._is_early_end(duration):
            return False
        # Set here, before the clock jumps to the end of the film.
        self._ended_early = True
        idle_add_once(self._on_early_end, int(getattr(self, "_file_load_seq", 0) or 0))
        return True

    def _on_early_end(self, load_seq):
        """Open the stream once more, then go on to the next one."""
        if load_seq != int(getattr(self, "_file_load_seq", 0) or 0):
            return
        stream = self._current_queue_stream()
        if not stream:
            return
        self._last_stream_error = self._last_stream_cause = "ended early"
        url = stream.get("url")
        if url and not stream.get("_early_end_retried"):
            from . import api
            stream["_early_end_retried"] = True
            logger.warning("[FAILOVER] Stream ended as soon as it opened; opening it again")
            title = self.stream_queue_title or _("Stream")
            self.show_player_loading(_("Connecting"), title, stream=stream,
                                     note=_("The connection dropped, trying again"))
            self._start_stream_loading_watchdog(getattr(self, "stream_request_id", 0))
            self._play_stream(url, title, headers=api.extract_stream_headers(stream), preserve_queue=True)
            return
        logger.warning("[FAILOVER] Stream ended as soon as it opened, twice; going on")
        self._try_next_stream_in_queue()

    def _try_next_stream_in_queue(self):
        request_id = getattr(self, "stream_request_id", 0)
        if not getattr(self, 'stream_queue', None):
            return
        if self.stream_queue_index >= len(self.stream_queue):
            self._handle_streams_exhausted_or_discover(request_id)
            return

        failed_st = self.stream_queue[self.stream_queue_index]
        self._player_user_agent_trial = None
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

        # 1. If HTTP stream failed, check if retrying with alternate User-Agent recovers it (e.g. after 403/428/429)
        last_err = str(getattr(self, "_last_stream_error", "") or "").lower()
        is_server_error = any(code in last_err for code in [
            "500", "502", "503", "504", "404", "410", "429", "too many requests",
            "not found", "internal server error", "bad gateway", "timed out", "timeout",
            "unrecognized", "invalid data", "could not find codec", "demuxer", "not a valid",
        ])
        # mpv's own error is only "loading failed"; the status is in its log.
        if (
            getattr(self, "_stream_http_status", None) in (404, 410, 500, 502, 503, 504)
            and getattr(self, "_mpv_file_loaded", False) is not True
        ):
            is_server_error = True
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

        # "Too many requests" before anything played: asking the same host
        # again (other headers, a fresh link) only prolongs it. Next stream.
        rate_limited = (getattr(self, "_stream_http_status", None) == 429
                        and getattr(self, "_mpv_file_loaded", False) is not True)
        if rate_limited:
            logger.info("[FAILOVER] HTTP 429 (too many requests); moving to the next stream")
            playback_trace("rate limited (HTTP 429), next stream")

        if (
            isinstance(failed_st, dict)
            and not rate_limited
            and getattr(self, "_last_stream_cause", None) != "timed out"  # slow, not refused
            and not failed_st.get("_no_referer_tried")
            and any(k.lower() == "referer" for k in api.extract_stream_headers(failed_st))
        ):
            # A CDN that checks the Referer may not accept the one a stream
            # carries (copied from another site): every link of that provider
            # would fail. Once without the Referer (User-Agent and the rest
            # kept), whatever the error it answered with.
            failed_st["_no_referer_tried"] = True
            st_headers = api.extract_stream_headers(failed_st)
            if any(k.lower() == "referer" for k in st_headers):
                logger.info("[FAILOVER] Retrying stream without its Referer")
                self._start_stream_loading_watchdog(request_id)
                no_referer = {k: v for k, v in st_headers.items() if k.lower() != "referer"}
                if not any(k.lower() == "user-agent" for k in no_referer):
                    # With a Referer it was asked for as the player; without
                    # one it would turn into a browser, which some CDNs refuse.
                    from .stream_processing import PLAYER_USER_AGENT
                    no_referer["User-Agent"] = PLAYER_USER_AGENT
                self._play_stream(st_url, self.stream_queue_title or _("Stream"), headers=no_referer, preserve_queue=True)
                return

        if (
            not is_server_error
            and not rate_limited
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
                # Its provider's own Referer was already tried without:
                # dropping the rest of its headers cannot help.
                from .stream_processing import PLAYER_USER_AGENT, plays_with_headers_as_given
                brings_referer = bool(failed_st.get("_no_referer_tried")) or plays_with_headers_as_given(magnet, st_headers)
                if not any(k.lower() == 'user-agent' for k in st_headers):
                    if not brings_referer:
                        logger.info("[FAILOVER] Retrying stream with browser User-Agent fallback")
                        self._start_stream_loading_watchdog(request_id)
                        fallback_headers = dict(st_headers)
                        fallback_headers['User-Agent'] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                        self._play_stream(magnet, self.stream_queue_title or _("Stream"), headers=fallback_headers, preserve_queue=True)
                        return
                elif not brings_referer and any(k.lower() in ('user-agent', 'referer') for k in st_headers):
                    # Not for a stream with its provider's Referer: such CDNs
                    # reject requests without its Referer and User-Agent.
                    logger.info("[FAILOVER] Retrying stream with the player's User-Agent")
                    self._start_stream_loading_watchdog(request_id)
                    fallback_headers = {k: v for k, v in st_headers.items() if k.lower() not in ('user-agent', 'referer')}
                    fallback_headers["User-Agent"] = PLAYER_USER_AGENT
                    self._player_user_agent_trial = magnet  # remembered for the host once it opens
                    self._play_stream(magnet, self.stream_queue_title or _("Stream"), headers=fallback_headers, preserve_queue=True)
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
            and not rate_limited
            and not is_non_media_format_error
            and prov_key not in self._refreshed_providers_in_session
        ):
            failed_st["_refreshed"] = True
            self._refreshed_providers_in_session.add(prov_key)
            p_id = getattr(self, "_current_playing_item", {}).get("id") or getattr(self, "_current_playing_item", {}).get("imdb_id")
            season = getattr(self, "_current_playing_item", {}).get("season")
            episode = getattr(self, "_current_playing_item", {}).get("episode")
            media_type = getattr(self, "_current_playing_item", {}).get("type", "movie")

            self.show_player_loading(_("Refreshing stream link..."), self.stream_queue_title or _("Stream"))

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
                            if self._keep_stream_that_started(failed_st) is True:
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

                def _no_fresh_link():
                    if (request_id == getattr(self, "stream_request_id", 0)
                            and self._keep_stream_that_started(failed_st) is True):
                        return
                    self._advance_to_next_stream_in_queue(request_id, failed_st)

                GLib.idle_add(_no_fresh_link)

            threading.Thread(target=_heal_worker, daemon=True).start()
            return

        self._advance_to_next_stream_in_queue(request_id, failed_st)

    def _keep_stream_that_started(self, stream):
        """True when a stream given up on for loading too long began to play
        while a fresh link was looked up: it stays, nothing replaces it."""
        if (stream is None or getattr(self, "_timed_out_stream", None) is not stream
                or getattr(self, "is_loading_stream", False)
                or getattr(self, "_mpv_file_loaded", False) is not True):
            return False
        self._timed_out_stream = None
        playback_trace("late stream kept", "it started while a fresh link was looked up")
        import urllib.parse
        failed = getattr(self, "_failed_stream_identities", None)
        if isinstance(failed, set):
            failed.discard(_stream_identity(stream))
            failed.discard(("link", urllib.parse.unquote(str(stream.get("url") or "")).strip().rstrip("/")))
        return True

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
            msg = _("Stream failed. Trying next stream ({n}/{total})...").format(n=self.stream_queue_index + 1, total=len(self.stream_queue))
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
            self.show_player_loading(_("Finding more streams..."), self.stream_queue_title or _("Stream"))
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
                self.show_player_loading(_("Finding more streams..."), self.stream_queue_title or _("Stream"))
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
            title = self.stream_queue_title or getattr(self, "_current_playing_item", {}).get("title") or _("Stream")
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
