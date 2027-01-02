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

"""Starting a stream in mpv: the player's title, request headers and options, YouTube safe mode and Play from Beginning."""

import re
import urllib.parse
import gi
from gettext import gettext as _
from .utils import (
    is_local_path,
    logger,
    playback_trace,
    playback_trace_step,
)
import threading
from . import download_hold, growing_file, seek_proxy, subtitle_sidecars
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib
from .stream_types import is_player_page_url, is_youtube_full_video
from .window_common import (
    resume_min_position_seconds,
    sanitize_stream_url,
)


def _stream_says_hls(stream, url):
    """True when the stream being played says it is HLS (its provider's
    ``is_hls``, or a label in its title/filename).

    Only for the queue entry of this exact URL, so a stale entry cannot mark
    another link. A wrong label is harmless: the proxy plays a non-playlist
    response through the direct URL.
    """
    if not isinstance(stream, dict) or not url:
        return False
    if (stream.get("url") or "") != url:
        return False
    if stream.get("is_hls") is True:
        return True
    # "https://site.example/getm3u8/ab12", which a plugin may call a video file.
    if "m3u8" in urllib.parse.urlsplit(url).path.lower():
        return True
    bh = stream.get("behaviorHints") if isinstance(stream.get("behaviorHints"), dict) else {}
    text = " ".join(str(v or "") for v in (
        stream.get("stream_title"), stream.get("title"), stream.get("name"),
        stream.get("filename"), bh.get("filename"),
    ))
    return bool(re.search(r"(?<![a-z])(?:HLS|M3U8)(?![a-z0-9])", text))


# A playlist of several qualities still not open after this many seconds is
# opened in its best quality only.
ONE_QUALITY_AFTER_SECONDS = 5


class PlaybackMixin:
    """Starting a stream in mpv: the player's title, request headers and options, YouTube safe mode and Play from Beginning."""

    # --- A stream that holds a different movie (wrong_file_check) -----------

    def _start_line_watch(self, url):
        """Torrents and downloads are slow while a stream plays (download_hold)."""
        # A local file needs no connection, and one still being downloaded
        # needs that download.
        self._line_wanted = not (is_local_path(url) or growing_file.path_of(url))
        self._line_idle_rounds = 0
        if self._line_wanted and download_hold.enabled():
            download_hold.set_active(True)
        if not getattr(self, "_line_watch_id", None):
            self._line_watch_id = GLib.timeout_add_seconds(2, self._watch_line)

    def _something_plays(self):
        try:
            return getattr(self, "is_loading_stream", False) is True or not self.mpv.idle_active
        except Exception:
            return False

    def _page_searches(self):
        """Whether the open title's streams are being searched."""
        page = self.details_box.get_first_child() if getattr(self, "details_box", None) else None
        return (getattr(page, "_fetching_streams", False) is True and not getattr(page, "_background_fetch", False)
                and not getattr(page, "_destroyed", False))

    def _give_line_to_search(self):
        """Downloads are slow while streams are searched, too: with a torrent
        at full speed the providers did not answer in time."""
        if self._something_plays():
            return
        self._line_wanted, self._line_idle_rounds = True, 0
        if download_hold.enabled():
            download_hold.set_active(True, stop=False)
        if not getattr(self, "_line_watch_id", None):
            self._line_watch_id = GLib.timeout_add_seconds(2, self._watch_line)

    def _watch_line(self):
        playing = self._something_plays()
        # The next episode or stream may open in a moment.
        self._line_idle_rounds = 0 if playing or self._page_searches() else self._line_idle_rounds + 1
        done = self._line_idle_rounds >= 3
        download_hold.set_active(not done and self._line_wanted and download_hold.enabled(), stop=playing)
        if done:
            self._line_watch_id = None
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def _open_one_quality(self, request_id, url, variant_url, file_opts):
        """FFmpeg reads the start of every quality before it plays one; from
        slow servers that outlasts the loading timeout. Open the best alone."""
        if (request_id != getattr(self, "stream_request_id", 0) or getattr(self, "_mpv_file_loaded", False)
                or getattr(self, "_stream_source_url", None) != url or not getattr(self, "is_loading_stream", False)):
            return GLib.SOURCE_REMOVE
        playback_trace("still opening: best quality only", str(variant_url)[:100])
        self._start_stream_loading_watchdog(request_id)
        self._arm_track_plan(variant_url)
        try:
            self.mpv.loadfile(variant_url, "replace", **file_opts)
        except Exception as e:
            logger.warning(f"Error loading HLS variant: {e}")
        return GLib.SOURCE_REMOVE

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
        self._watching_recording = self._unpause_when_loaded = False  # window_record.py sets them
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
        if hasattr(self, "_end_clip"):
            self._end_clip()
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
        from . import growing_file, http_downloader
        self._unfinished_length = http_downloader.unfinished_length(growing_file.path_of(url) or url)
        self._hls_master_session = None
        if url and isinstance(url, str) and is_player_page_url(url, "/embed/"):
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
                    "title": title or (stub.get("title") if not is_download and 'stub' in locals() else None) or (stub.get("name") if not is_download and 'stub' in locals() else None) or _("Stream"),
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
        if "stop abusing" in raw_stream_url.lower() or "stop%20abusing" in raw_stream_url.lower():
            # A decoy link a site hands to clients it takes for bots.
            logger.warning(f"[STREAM] Skipped a decoy stream link: {raw_stream_url}")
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

        # Headers set up by the stream's provider (a Referer) are sent as
        # given, with the player's User-Agent and not a browser's.
        from .stream_processing import PLAYER_USER_AGENT, plays_with_headers_as_given
        brings_referer = plays_with_headers_as_given(url, all_headers)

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

        # Route MPV through local DoH proxy if DoH is enabled so streams get the right addresses too
        try:
            from . import doh
            if doh.is_global_doh_enabled() and not is_youtube_media and not growing_file.path_of(url):
                doh_proxy = doh.get_doh_proxy_url()
                self.mpv["http-proxy"] = doh_proxy or ""
            else:
                self.mpv["http-proxy"] = ""
        except Exception:
            pass

        # Per-file options for this stream's loadfile; mpv drops them when the
        # file ends, so nothing leaks into the next file.
        live_file_opts = {}
        ytdl_file_opts = {}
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
                elif is_youtube_raw_url:
                    from . import player
                    self.mpv["ytdl-raw-options"] = player.youtube_first_ytdl_raw_options()
                else:
                    self.mpv["ytdl-raw-options"] = "no-playlist="
                if is_youtube_raw_url:
                    from . import player
                    # Not over the user's own. The YouTube one reads back while
                    # the last YouTube video is still loaded.
                    if self.mpv["ytdl-format"] in (player.YTDL_FORMAT, player.YOUTUBE_SAFE_MODE_FORMAT):
                        ytdl_file_opts["ytdl-format"] = player.YOUTUBE_SAFE_MODE_FORMAT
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
            # and get a challenge page instead of the video
            try:
                self.mpv["ytdl"] = False
            except Exception:
                pass

            if not user_agent and not brings_referer and not is_web_media_url:
                user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

            elif not user_agent:
                # Not an empty one: that is sent too, and CDNs refuse it (403).
                user_agent = PLAYER_USER_AGENT

            self.mpv["user-agent"] = user_agent or ""
            self.mpv["referrer"] = referrer or ""
            self.mpv["http-header-fields"] = custom_header_fields
            # The same headers for the seek proxy's upstream request. An empty
            # value means the header is not sent.
            proxy_headers = {"User-Agent": user_agent or "", "Referer": referrer or ""}
            for field in custom_header_fields:
                h_name, _sep, h_value = field.partition(":")
                proxy_headers[h_name.strip()] = h_value.strip()
            self._stream_http_headers = proxy_headers
            if getattr(self, "_player_user_agent_trial", None) != url:
                self._player_user_agent_trial = None  # another stream was started since
            self._stream_source_url = url  # what these headers are for

            try:
                self.mpv["network-timeout"] = (
                    growing_file.NETWORK_TIMEOUT if growing_file.path_of(url) else 10.0)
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
        self._stream_answered = False  # its playlist came
        self._start_line_watch(url)
        self._hls_fallback_audio_lang = None
        self._hls_fast_start_error = False
        self._mpv_file_loaded = False
        self._stream_http_status = None
        self._hold_sound_for_picture()
        self._load_start = float(seek_target or 0.0)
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
                self._stream_answered = True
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
                    self._hls_master_session = session_id  # for its lower qualities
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
                        if target_url != url and not is_channel_context and not getattr(self, "_mpv_file_loaded", False):
                            GLib.timeout_add_seconds(ONE_QUALITY_AFTER_SECONDS, self._open_one_quality,
                                                     req_id, url, target_url, live_file_opts)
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
                            pos = hls_proxy.start_without_skipping(session_id, pos)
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
            audio_languages = self._audio_languages_to_keep()
            hls_proxy.prepare_hls_stream_async(
                url,
                headers=all_headers,
                seek_target=target_offset,
                callback=_on_hls_prepared,
                **({"variant_pin": variant_pin} if variant_pin else {}),
                **({"audio_languages": audio_languages} if audio_languages else {}),
            )
            self.mpv.pause = False
            self.is_inactive = False
            if hasattr(self, "gl_area"):
                self.gl_area.queue_render()
            if not is_trailer:
                self._prefetch_next_episode_streams()
            return

        local_path = growing_file.path_of(url) or str(url)
        downloaded = not is_trailer and subtitle_sidecars.in_downloads(local_path)
        # All downloads are in one folder: only what has the same name belongs
        # to the video, not that of a film whose name begins like it.
        self.mpv["sub-auto"] = "exact" if downloaded else "fuzzy"
        if downloaded and not sub_file:
            sub_file = subtitle_sidecars.best_for(local_path)
        if sub_file:
            self._pending_local_subtitle = (str(url), str(sub_file))
        self._subtitles_configured_for_file = False
        if (not is_trailer and not is_web_media_url and isinstance(url, str)
                and url.startswith(("http://", "https://")) and not seek_proxy.is_proxy_url(url)
                and not growing_file.path_of(url)):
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
                file_opts = {"start": f"{float(seek_target):.2f}", **ytdl_file_opts}
                self.mpv.command("loadfile", url, "replace", -1, ",".join(f"{k}={v}" for k, v in file_opts.items()))
            except Exception:
                try:
                    self.mpv.loadfile(url, "replace", start=f"{float(seek_target):.2f}")
                except Exception:
                    self.mpv.loadfile(url, "replace")
        else:
            self._seek_after_loaded = None
            self.mpv.loadfile(url, "replace", **ytdl_file_opts)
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

    def _try_youtube_safe_mode(self, timed_out=False):
        """Get the video's direct link ourselves after mpv's own way failed,
        or ``timed_out``."""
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

        # To the viewer it is still loading: the first way failing is only
        # worth telling when this one fails too (_handle_youtube_failure).
        logger.info(f"[YouTube SafeMode] First way {'timed out' if timed_out else 'failed'}, resolving {clean_id}")
        self.show_player_loading(_("Loading trailer...") if is_tr else _("Loading video..."), title=title)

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


