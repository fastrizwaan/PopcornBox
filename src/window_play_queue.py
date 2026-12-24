# window_play_queue.py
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

"""Playing from a stream queue: building the queue for a title (play_stream_with_failover) and starting its current stream."""

import os
import re
from gettext import gettext as _
from . import i18n, loading_info
from .utils import logger, playback_trace, playback_trace_step
import threading
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw
from .stream_types import is_player_page_url, is_youtube_full_video
from .window_common import (
    resume_min_position_seconds,
    sanitize_stream_url,
    _stream_identity,
    is_torrent_stream,
    is_direct_stream,
    _normalize_stream_quality,
)


class PlayQueueMixin:
    """Playing from a stream queue: building the queue for a title (play_stream_with_failover) and starting its current stream."""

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
        own_page = None  # the details page, when it is this title's
        if page:
            p_details = getattr(page, 'movie_details', {}) or {}
            p_stub = getattr(page, 'movie_stub', {}) or {}
            p_id = p_details.get("imdb_id") or p_details.get("id") or p_stub.get("imdb_id") or p_stub.get("id")
            if not imdb_id or not p_id or str(p_id) == str(imdb_id):
                details = p_details
                stub = p_stub
                own_page = page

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

        from .live_items import is_live_entry
        is_live = (getattr(own_page, "is_live", False) is True
                   or is_live_entry(media_type, target_id, season, episode))
        if is_live:
            # Saved before live streams were left out: no position to go to.
            saved_pos = saved_dur = 0.0
            self._pending_seek_position = None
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
                or (isinstance(current_stream, dict) and (current_stream.get("behaviorHints") or {}).get("bingeGroup") == "trailer")
                or any("trailer" in str(a).lower() or "streailer" in str(a).lower() for a in current_stream.get("addon_names", []))
                or "(trailer)" in str(title).lower()
            )
        else:
            is_stream_trailer = bool(
                current_stream.get("is_trailer")
                or current_stream.get("ytId")
                or (isinstance(current_stream, dict) and (current_stream.get("behaviorHints") or {}).get("bingeGroup") == "trailer")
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
            "is_live": is_live,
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

        title_text = self.stream_queue_title or _("Stream")
        stream_name = torrent.get("filename") or torrent.get("name") or torrent.get("stream_title") or "" if isinstance(torrent, dict) else ""
        if stream_name:
            display_title = f"{title_text} ({stream_name})"
        else:
            display_title = title_text

        # The link this request tried before, if any, and why it failed.
        before = getattr(self, "_loading_attempt", None)
        self._loading_attempt = (request_id, torrent)
        note = None
        if before and before[0] == request_id and before[1] is not torrent:
            note = loading_info.failure_note(
                before[1], getattr(self, "_last_stream_cause", None) or getattr(self, "_last_stream_error", None))
        self._last_stream_error = self._last_stream_cause = None
        text = loading_info.status_line(loading_info.provider_name(torrent), 0,
                                        position=(self.stream_queue_index + 1, len(self.stream_queue)))
        self.show_player_loading(text, self._player_display_title(title_text), stream=torrent, note=note)
        self._start_stream_loading_watchdog(request_id)

        from . import api
        headers = api.extract_stream_headers(torrent, url=magnet)

        is_external_or_embed = (
            torrent.get("is_external")
            or bool(isinstance(torrent, dict) and torrent.get("externalUrl") and not torrent.get("is_http") and not torrent.get("infoHash"))
            or is_player_page_url(magnet)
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

        if isinstance(torrent, dict) and torrent.get("is_local"):
            # A finished download (local_downloads.py); gone since: next stream.
            if magnet and os.path.isfile(magnet):
                self._play_stream(magnet, display_title, preserve_queue=True)
            else:
                self._try_next_stream_in_queue()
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
                        self._show_toast(i18n.stream_status(status_text) or _("Stream engine failed. Trying next stream..."))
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
                episode=q_episode,
                # From Downloads: closing the player must not delete it.
                is_download=bool(isinstance(torrent, dict) and torrent.get("from_download")),
            )
        else:
            self._try_next_stream_in_queue()
