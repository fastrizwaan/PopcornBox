# window_next_episode.py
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

"""Next-episode banner, autoplay and prefetch, skip intro/recap/credits segments and end-of-file handling."""

import gi
from gettext import gettext as _
import time
from .utils import (
    logger,
    playing_duration,
)
from .preferences import settings
import threading
from . import database, window_clip
from . import api
from .stream_matching import clean_media_title
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib
from .window_common import (
    _stream_matches_provider,
    _normalize_stream_quality,
)


# Autoplay countdown on the Next Episode pill, in seconds of playback.
NEXT_EPISODE_COUNTDOWN_SECONDS = 15.0


def next_episode_pill_state(curr_time, duration, ending_active, countdown, autoplay,
                            countdown_len=NEXT_EPISODE_COUNTDOWN_SECONDS):
    """Whether the Next Episode pill shows, and its autoplay countdown.

    The pill shows while the credits play (ending segment from IntroDB or
    chapters) and, without segment data, in the last countdown_len seconds.
    The countdown runs on the playback clock: pausing pauses it, and a seek
    (a jump of more than 2 s) restarts it from the new position.

    countdown: the previous state {"start", "last"} or None. Returns
    (visible, new_countdown, seconds_left); seconds_left is None when
    autoplay is off, 0 when the next episode should start."""
    remaining = duration - curr_time
    if duration <= 0 or remaining <= 0:
        return False, None, None
    if not (ending_active or remaining <= countdown_len):
        return False, None, None
    if not autoplay:
        return True, None, None
    if countdown is None or abs(curr_time - countdown["last"]) > 2.0:
        start = curr_time
    else:
        start = countdown["start"]
    deadline = min(start + countdown_len, duration - 0.5)
    return True, {"start": start, "last": curr_time}, max(0.0, deadline - curr_time)


class NextEpisodeMixin:
    """Next-episode banner, autoplay and prefetch, skip intro/recap/credits segments and end-of-file handling."""

    def _next_episode_revealer(self):
        """The bound Next Episode banner, or None on a partially built window.

        Gtk.Template.Child descriptors stay unbound `Child` objects until the
        template is constructed, so probe for the real widget API first.
        """
        revealer = getattr(self, "next_episode_revealer", None)
        return revealer if callable(getattr(revealer, "set_reveal_child", None)) else None

    def _set_next_episode_banner_visible(self, visible):
        """Show/hide the Next Episode banner, tolerating an unbound template child."""
        revealer = self._next_episode_revealer()
        if revealer is None:
            return
        try:
            if revealer.get_reveal_child() != bool(visible):
                revealer.set_reveal_child(bool(visible))
        except Exception:
            pass

    def _is_auto_play_next_enabled(self):
        """True when the user enabled 'Auto Play Next Episode' in preferences."""
        try:
            return bool(settings.get_boolean("auto-play-next"))
        except Exception:
            return False

    def _get_next_episode_target(self, direction=1):
        """Resolve the next (direction=1) or previous (direction=-1) episode
        of the item currently being watched.

        Returns a (season, episode, title) tuple, or None when the current item
        is a trailer/channel or the series has no episode that way. Single
        source of truth for the Next Episode prompt, the player's previous/next
        buttons and for pre-fetching streams.
        """
        if self._is_playing_trailer():
            return None
        page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
        valid_page = page if (page and (self._is_page_for_current_item(page) or not getattr(self, "_current_playing_item", None))) else None
        if valid_page and getattr(valid_page, 'is_channel', False):
            return None

        cur_item = getattr(self, "_current_playing_item", None) or {}
        media_type = (getattr(valid_page, 'media_type', None) if valid_page else None) or cur_item.get("type") or 'series'
        if media_type not in ("series", "anime", "tv"):
            return None

        current_season = None
        current_episode = None
        if valid_page:
            current_season = getattr(valid_page, 'selected_season', None)
            current_episode = getattr(valid_page, 'selected_episode', None)
        if current_season is None:
            current_season = cur_item.get("season", 1) or 1
        if current_episode is None:
            current_episode = cur_item.get("episode", None)

        if current_episode is None:
            return None

        step = -1 if direction < 0 else 1
        videos = self._get_videos_for_current_page(valid_page)
        target_season = current_season
        target_episode = current_episode + step
        next_title = None

        if videos:
            eps_in_season = [v for v in videos if v.get("season", 1) == current_season]
            if not any(e.get("episode") == target_episode for e in eps_in_season):
                target_season = current_season + step
                eps_in_other = [v for v in videos if v.get("season", 1) == target_season]
                # Season 0 holds specials: previous never steps into it.
                if not eps_in_other or (step < 0 and target_season < 1):
                    return None
                ep_nums = [e.get("episode", 1) for e in eps_in_other]
                target_episode = min(ep_nums) if step > 0 else max(ep_nums)

            next_v = next(
                (v for v in videos if v.get("season", 1) == target_season and v.get("episode") == target_episode),
                None,
            )
            next_title = (next_v.get("title") or next_v.get("name")) if next_v else None
        elif target_episode < 1:
            return None

        return target_season, target_episode, next_title

    def _channel_adjacent_index(self, valid_page, direction=1):
        """Index of the channel video before/after the selected one, or None."""
        eps = getattr(valid_page, 'current_episodes', []) or self._get_videos_for_current_page(valid_page)
        if not eps or len(eps) <= 1:
            return None, eps
        sel_v = getattr(valid_page, 'selected_video', None)
        curr_idx = -1
        if sel_v:
            curr_idx = next((i for i, v in enumerate(eps) if v.get("id") == sel_v.get("id")), -1)
        if curr_idx < 0:
            curr_ep = getattr(valid_page, 'selected_episode', None)
            if curr_ep is not None:
                curr_idx = next((i for i, v in enumerate(eps) if v.get("episode") == curr_ep), -1)
        if curr_idx < 0:
            # Nothing selected yet: only "next" (the first video) makes sense.
            return (0 if direction > 0 else None), eps
        target = curr_idx + (1 if direction > 0 else -1)
        return (target if 0 <= target < len(eps) else None), eps

    def _has_next_episode(self, direction=1):
        if self._is_playing_trailer():
            return False
        page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
        valid_page = page if (page and (self._is_page_for_current_item(page) or not getattr(self, "_current_playing_item", None))) else None
        if valid_page and getattr(valid_page, 'is_channel', False):
            idx, _eps = self._channel_adjacent_index(valid_page, direction)
            return idx is not None
        return self._get_next_episode_target(direction) is not None

    # --- Skip Intro / Recap / Outro ---------------------------------------

    def _skip_segments_enabled(self):
        try:
            return bool(settings.get_boolean("show-skip-segments"))
        except Exception:
            return True

    def _set_skip_segment_visible(self, visible):
        revealer = getattr(self, "skip_segment_revealer", None)
        if not callable(getattr(revealer, "set_reveal_child", None)):
            return
        try:
            if revealer.get_reveal_child() != bool(visible):
                revealer.set_reveal_child(bool(visible))
        except Exception:
            pass

    def _reset_skip_segments(self):
        self._skip_lookup_token = getattr(self, "_skip_lookup_token", 0) + 1
        self._skip_api_segments = []
        self._skip_dismissed = set()
        self._skip_closed = set()
        self._skip_active = None
        self._skip_chapter_cache = (None, [])
        self._set_skip_segment_visible(False)

    def _start_skip_segment_lookup(self):
        """Fetch IntroDB / TheIntroDB / AniSkip segments for the loaded file."""
        if self._is_playing_trailer() or not self._skip_segments_enabled():
            return
        item = getattr(self, "_current_playing_item", None) or {}
        if item.get("is_trailer"):
            return
        candidates = [item.get("imdb_id"), item.get("id")]
        if not any(candidates):
            return
        media_type = item.get("type")
        season = item.get("season")
        episode = item.get("episode")
        key = (tuple(candidates), media_type, season, episode)
        if key == getattr(self, "_skip_lookup_key", None) and self._skip_api_segments:
            return
        self._skip_lookup_key = key
        self._skip_lookup_token = getattr(self, "_skip_lookup_token", 0) + 1
        token = self._skip_lookup_token

        def worker():
            from . import skip_segments
            try:
                segs = skip_segments.fetch_segments(candidates, media_type, season, episode)
            except Exception as e:
                logger.debug(f"[Skip] Segment lookup failed: {e}")
                segs = []

            def apply():
                if token != getattr(self, "_skip_lookup_token", 0):
                    return
                self._skip_api_segments = segs
                if segs:
                    logger.info(f"[Skip] {len(segs)} segment(s): " + ", ".join(
                        f"{s['type']} {s['start']:.0f}-{(s['end'] if s['end'] is not None else -1):.0f} [{s['provider']}]" for s in segs))
            GLib.idle_add(apply)

        threading.Thread(target=worker, daemon=True, name="SkipSegmentLookup").start()

    def _current_skip_segments(self, duration):
        from . import skip_segments
        chapters = getattr(self, "chapters", None) or []
        sig = (tuple((c.get("time"), c.get("title")) for c in chapters if isinstance(c, dict)), round(duration or 0))
        cached_sig, chapter_segs = getattr(self, "_skip_chapter_cache", (None, []))
        if cached_sig != sig:
            chapter_segs = skip_segments.from_chapters(chapters, duration)
            self._skip_chapter_cache = (sig, chapter_segs)
        if not chapter_segs:
            return self._skip_api_segments
        return skip_segments.merge_by_priority(chapter_segs, self._skip_api_segments)

    def _ending_segment_active(self, curr_time, duration):
        try:
            from . import skip_segments
            seg = skip_segments.active_segment(self._current_skip_segments(duration), float(curr_time or 0.0), duration or None)
            return seg is not None and skip_segments.segment_category(seg["type"]) == "ending"
        except Exception:
            return False

    def _update_next_episode_pill(self, curr_time, duration, suppressed=False):
        """Show the Next Episode pill near the end, with the autoplay
        countdown; start the next episode when it reaches zero."""
        import math
        visible = False
        left = None
        if (
            not suppressed
            and not window_clip.choosing(self)
            and not getattr(self, "next_ep_dismissed", False)
            and not getattr(self, "_next_episode_transition_in_progress", False)
            and duration > 30
        ):
            visible, self._next_ep_countdown, left = next_episode_pill_state(
                curr_time, duration, self._ending_segment_active(curr_time, duration),
                getattr(self, "_next_ep_countdown", None), self._is_auto_play_next_enabled())
            if visible and not self._has_next_episode():
                visible, left = False, None
        if not visible:
            self._next_ep_countdown = None
            self._set_next_episode_banner_visible(False)
            return
        label = getattr(self, "next_ep_label", None)
        if callable(getattr(label, "set_text", None)):
            label.set_visible(left is not None)
            if left is not None:
                label.set_text(f"{max(1, math.ceil(left))}s")
        dismiss = getattr(self, "next_ep_dismiss_btn", None)
        if callable(getattr(dismiss, "set_tooltip_text", None)):
            dismiss.set_tooltip_text(_("Cancel autoplay") if left is not None else _("Dismiss"))
        if left is not None and left <= 0:
            if not getattr(self, "next_ep_auto_triggered", False):
                self.next_ep_auto_triggered = True
                self._next_ep_countdown = None
                self._set_next_episode_banner_visible(False)
                self._try_play_next_episode()
            return
        self._set_next_episode_banner_visible(True)

    def _update_skip_segment_button(self, curr_time, duration, suppressed=False):
        try:
            next_ep_revealer = self._next_episode_revealer()
            next_ep_showing = bool(next_ep_revealer and next_ep_revealer.get_reveal_child())
            if suppressed or next_ep_showing or not self._skip_segments_enabled():
                self._skip_active = None
                self._set_skip_segment_visible(False)
                return
            from . import skip_segments
            seg = skip_segments.active_segment(self._current_skip_segments(duration), float(curr_time or 0.0), duration or None)
            # A skipped segment stays hidden only until playback leaves it
            # (the async seek can report a few old positions first). Seeking
            # back into it later shows the button again.
            seg_key = (skip_segments.segment_category(seg["type"]), seg["start"]) if seg is not None else None
            self._skip_dismissed = {k for k in self._skip_dismissed if k == seg_key}
            if seg_key is not None and (
                seg_key in self._skip_dismissed
                or seg_key in getattr(self, "_skip_closed", ())
            ):
                # Closed with the X: hidden for the rest of this file.
                seg = None
            self._skip_active = seg
            if seg is None:
                self._set_skip_segment_visible(False)
                return
            category = skip_segments.segment_category(seg["type"])
            if category == "opening":
                text = _("Skip Intro")
            elif category == "recap":
                text = _("Skip Recap")
            elif self._has_next_episode():
                # The Next Episode pill (with the autoplay countdown) covers
                # the credits; after Cancel the credits just play.
                self._skip_active = None
                self._set_skip_segment_visible(False)
                return
            else:
                text = _("Skip Credits")
            label = getattr(self, "skip_segment_label", None)
            if callable(getattr(label, "get_text", None)) and label.get_text() != text:
                label.set_text(text)
            self._set_skip_segment_visible(True)
        except Exception as e:
            logger.debug(f"[Skip] Button update failed: {e}")

    def _advance_continue_watching_for_item(self, item):
        from . import database
        item_id = item.get("id") or item.get("imdb_id")
        if not item_id:
            return
            
        page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
        valid_page = page if (page and (self._is_page_for_current_item(page) or not getattr(self, "_current_playing_item", None))) else None
        videos = self._get_videos_for_current_page(valid_page) if valid_page else []
        if not videos:
            cached = database.get_cached_metadata(item_id, item.get("type", "series"))
            if cached:
                videos = cached.get("videos", [])
        
        current_season = item.get("season", 1) or 1
        current_episode = item.get("episode", 1) or 1
        
        target_season = current_season
        target_episode = current_episode + 1
        
        has_next = True
        if videos:
            eps_in_season = [v for v in videos if v.get("season", 1) == current_season]
            if any(e.get("episode") == target_episode for e in eps_in_season):
                has_next = True
            else:
                next_season = current_season + 1
                eps_in_next_season = [v for v in videos if v.get("season", 1) == next_season]
                if eps_in_next_season:
                    target_season = next_season
                    target_episode = min((e.get("episode", 1) for e in eps_in_next_season), default=1)
                    has_next = True
                else:
                    has_next = False
                    
        if has_next:
            next_item = dict(item)
            next_item["season"] = target_season
            next_item["episode"] = target_episode
            next_item["position"] = 0.0
            next_item["progress"] = 0.0
            next_item["duration"] = 0.0
            base_title = next_item.get("title", "")
            import re
            base_title = re.sub(r'\s*\(S\d+E\d+\)', '', base_title).strip()
            next_item["title"] = base_title
            next_item["stream_title"] = f"{base_title} (S{target_season:02d}E{target_episode:02d})"
            from time import time as _time
            next_item["last_watched"] = int(_time())

            primary_id = (next_item.get("alias_ids") or [item_id])[0]
            pack_stream = database.get_working_stream(primary_id, target_season, target_episode)
            if pack_stream and not pack_stream.get("is_http"):
                next_item["selected_torrent"] = pack_stream
                next_item["stream_url"] = pack_stream.get("url") or pack_stream.get("magnet")
                next_item["stream_queue"] = [pack_stream]
                next_item["stream_queue_index"] = 0
            else:
                next_item["stream_url"] = None
                next_item["stream_queue"] = []
                next_item["selected_torrent"] = None
            
            database.save_continue_watching(next_item)
            database.set_setting(f"last_s_{primary_id}", target_season)
            database.set_setting(f"last_ep_{primary_id}_{target_season}", target_episode)
            self._current_playing_item = next_item
            if hasattr(self, "_update_continue_watching_section"):
                self._update_continue_watching_section()
        else:
            database.remove_continue_watching(item_id, blacklist=False)
            if hasattr(self, "_update_continue_watching_section"):
                self._update_continue_watching_section()

    def _try_play_next_episode(self, force=False, direction=1):
        """Play the next (direction=1) or previous (direction=-1) episode."""
        if self._is_playing_trailer():
            return False
        if not force and not self._is_auto_play_next_enabled():
            return False
        self.next_ep_auto_triggered = False
        playing_word = _("Playing next") if direction > 0 else _("Playing previous")
        page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
        valid_page = page if (page and (self._is_page_for_current_item(page) or not getattr(self, "_current_playing_item", None))) else None
        if valid_page and getattr(valid_page, 'is_channel', False):
            next_idx, eps = self._channel_adjacent_index(valid_page, direction)
            if next_idx is None:
                return False
            next_v = eps[next_idx]
            target_season = next_v.get("season", 1) or 1
            target_episode = next_v.get("episode", next_idx + 1)
            next_title = next_v.get("title") or next_v.get("name") or _("Video {n}").format(n=target_episode)
            msg = f"{playing_word}: {next_title}"
            load_msg = _("Loading {title}...").format(title=next_title)
            videos = eps
            current_season = target_season
            media_type = "channel"
        else:
            target = self._get_next_episode_target(direction)
            if not target:
                return False
            target_season, target_episode, next_title = target
            cur_item = getattr(self, "_current_playing_item", None) or {}
            media_type = (getattr(valid_page, 'media_type', None) if valid_page else None) or cur_item.get("type") or 'series'
            current_season = (getattr(valid_page, 'selected_season', 1) if valid_page else None) or cur_item.get("season", 1) or 1
            videos = self._get_videos_for_current_page(valid_page)

            next_v = next(
                (v for v in videos if v.get("season", 1) == target_season and v.get("episode") == target_episode),
                None,
            )
            if not next_title and next_v:
                next_title = next_v.get("title") or next_v.get("name")

            if media_type in ["series", "anime", "tv"]:
                msg = _("{action}: Season {season} Episode {episode}").format(action=playing_word, season=target_season, episode=target_episode)
                load_msg = _("Loading Season {season} Episode {episode}...").format(season=target_season, episode=target_episode)
            else:
                part_title = next_title or _("Part {n}").format(n=target_episode)
                msg = f"{playing_word}: {part_title}"
                load_msg = _("Loading {title}...").format(title=part_title)

        self._show_toast(msg)
        # From here until the next file reports file-loaded, the progress
        # observer may still deliver the old episode's clock. Block a second
        # auto-advance in that window so an episode cannot be skipped.
        self._next_episode_transition_in_progress = True
        if getattr(self, "main_stack", None) and self.main_stack.get_visible_child_name() != "player":
            if hasattr(self, "_capture_pre_playback_window_size"):
                self._capture_pre_playback_window_size()
        self.main_stack.set_visible_child_name("player")
        self.show_player_loading(load_msg)
        if hasattr(self, 'mpv'):
            try: self.mpv.stop()
            except Exception: pass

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
        
        # Check if the current torrent contains the next episode
        cur_torrent = None
        if getattr(self, 'stream_queue', None) and self.stream_queue_index < len(self.stream_queue):
            cur_torrent = self.stream_queue[self.stream_queue_index]
        if not cur_torrent and hasattr(self, '_current_playing_item') and self._current_playing_item:
            cur_torrent = self._current_playing_item.get("selected_torrent")
        if not cur_torrent and valid_page:
            cur_torrent = getattr(valid_page, 'selected_torrent', None) or getattr(valid_page, 'remembered_working_stream', None)
        if not cur_torrent:
            cur_torrent = getattr(self, 'selected_torrent', None)

        reused_stream = None
        if cur_torrent and isinstance(cur_torrent, dict) and not cur_torrent.get("is_http"):
            from .libtorrent_stream import info_hash_from_magnet
            from . import player
            from . import api
            cur_hash = cur_torrent.get("hash") or cur_torrent.get("infoHash") or info_hash_from_magnet(cur_torrent.get("url") or cur_torrent.get("magnet"))
            
            torrent_files = []
            if cur_hash:
                with player._engines_lock:
                    eng = player._engines.get(cur_hash)
                    if eng and hasattr(eng, '_files'):
                        torrent_files = eng._files()
                if not torrent_files:
                    from . import database
                    torrent_files = database.get_torrent_files(cur_hash)

            if torrent_files:
                files_data = [{"name": f.get("path") or f.get("name") or "", "size": f.get("size", 0)} for f in torrent_files]
                matched_idx = api.find_matching_file_index(
                    files_data,
                    season=target_season if media_type in ["series", "anime", "tv"] else None,
                    episode=target_episode,
                    title=next_title,
                    strict=True
                )
                if matched_idx is not None:
                    reused_stream = dict(cur_torrent)
                    reused_stream["file_index"] = matched_idx
                    reused_stream["fileIdx"] = matched_idx
                    if matched_idx < len(torrent_files):
                        reused_stream["filename"] = torrent_files[matched_idx].get("path") or torrent_files[matched_idx].get("name")
            else:
                ep_match = api.match_stream_to_episode(cur_torrent, target_season, target_episode, ep_title=next_title)
                if ep_match != api.MATCH_MISMATCH:
                    reused_stream = dict(cur_torrent)
                    reused_stream["file_index"] = None
                    reused_stream["fileIdx"] = None

        # No torrent already carrying the next episode: fall back to the direct
        # streams pre-fetched while the current episode was playing.
        prefetched_streams = None
        if not reused_stream:
            prefetched_streams = self._take_prefetched_next_episode_streams(target_season, target_episode)
            if prefetched_streams:
                reused_stream = prefetched_streams[0]

        if reused_stream:
            if valid_page:
                valid_page.selected_torrent = reused_stream
                valid_page.remembered_working_stream = reused_stream
                valid_page._auto_play_next = False
            self.selected_torrent = reused_stream
            self.remembered_working_stream = reused_stream
        else:
            if valid_page:
                valid_page._auto_play_next = True
                valid_page.selected_torrent = None
                valid_page.remembered_working_stream = None
            self.selected_torrent = None
            self.remembered_working_stream = None

        # Carry over active binge group
        active_bg = getattr(self, "active_binge_group", None)
        if not active_bg:
            cur_item = getattr(self, "_current_playing_item", None) or {}
            active_bg = cur_item.get("binge_group") or (cur_item.get("behaviorHints") or {}).get("bingeGroup")
        if active_bg:
            self.active_binge_group = active_bg
            if valid_page:
                valid_page.active_binge_group = active_bg
            primary_id = (
                (valid_page.movie_stub.get("alias_ids") or [valid_page.movie_stub.get("id") or valid_page.movie_stub.get("imdb_id")])[0]
                if valid_page and getattr(valid_page, "movie_stub", None) else None
            ) or ((getattr(self, "_current_playing_item", None) or {}).get("id"))
            if primary_id:
                from . import database
                database.set_setting(f"active_binge_group_{primary_id}", active_bg)

        # Carry over preferred direct provider and general provider
        prov = getattr(self, 'preferred_direct_provider', None)
        if not prov and getattr(self, 'stream_queue', None) and self.stream_queue_index < len(self.stream_queue):
            cur_st = self.stream_queue[self.stream_queue_index]
            if isinstance(cur_st, dict) and cur_st.get("is_http"):
                anames = cur_st.get("addon_names", [])
                prov = anames[0] if anames else cur_st.get("addon_name")
        if prov:
            self.preferred_direct_provider = prov
            if valid_page:
                valid_page.preferred_direct_provider = prov
            primary_id = (
                (valid_page.movie_stub.get("alias_ids") or [valid_page.movie_stub.get("id") or valid_page.movie_stub.get("imdb_id")])[0]
                if valid_page and getattr(valid_page, "movie_stub", None) else None
            ) or ((getattr(self, "_current_playing_item", None) or {}).get("id"))
            if primary_id:
                from . import database
                database.set_setting(f"preferred_direct_provider_{primary_id}", prov)

        gen_prov = getattr(self, 'preferred_provider', None)
        if not gen_prov and getattr(self, 'stream_queue', None) and self.stream_queue_index < len(self.stream_queue):
            cur_st = self.stream_queue[self.stream_queue_index]
            if isinstance(cur_st, dict):
                anames = cur_st.get("addon_names", [])
                gen_prov = anames[0] if anames else cur_st.get("addon_name")
        if gen_prov:
            self.preferred_provider = gen_prov
            if valid_page:
                valid_page.preferred_provider = gen_prov
            primary_id = (
                (valid_page.movie_stub.get("alias_ids") or [valid_page.movie_stub.get("id") or valid_page.movie_stub.get("imdb_id")])[0]
                if valid_page and getattr(valid_page, "movie_stub", None) else None
            ) or ((getattr(self, "_current_playing_item", None) or {}).get("id"))
            if primary_id:
                from . import database
                database.set_setting(f"preferred_provider_{primary_id}", gen_prov)

        # Carry over a resolution filter the user picked. The current
        # stream's quality is not carried: a 720p failover must not make the
        # next episode 720p too (Preferences > Quality Priority decides).
        cur_q = (getattr(valid_page, 'user_selected_quality', None) if valid_page else None) or getattr(self, 'user_selected_quality', None)
        if cur_q:
            self.user_selected_quality = cur_q
            if valid_page:
                valid_page.user_selected_quality = cur_q
        
        primary_id = (
            (valid_page.movie_stub.get("alias_ids") or [valid_page.movie_stub.get("id") or valid_page.movie_stub.get("imdb_id")])[0]
            if valid_page and getattr(valid_page, "movie_stub", None) else None
        ) or ((getattr(self, "_current_playing_item", None) or {}).get("id"))
        if primary_id:
            from . import database
            database.set_setting(f"last_s_{primary_id}", target_season)
            database.set_setting(f"last_ep_{primary_id}_{target_season}", target_episode)
            if reused_stream and not reused_stream.get("is_http"):
                database.save_working_stream(primary_id, target_season, target_episode, reused_stream)
                database.save_series_pack_torrent(primary_id, reused_stream, season=target_season)

            # Immediately record next episode in Continue Watching
            page_details = getattr(valid_page, "movie_details", {}) or {} if valid_page else {}
            playing_item = getattr(self, "_current_playing_item", None)
            playing_item = playing_item if isinstance(playing_item, dict) else {}
            cov = (
                page_details.get("medium_cover_image")
                or (getattr(valid_page, "movie_stub", {}) or {}).get("medium_cover_image")
                or page_details.get("poster")
                or (getattr(valid_page, "movie_stub", {}) or {}).get("poster")
                or playing_item.get("medium_cover_image")
                or playing_item.get("poster")
            )
            m_title = (
                page_details.get("title")
                or (getattr(valid_page, "movie_stub", {}) or {}).get("title")
                or (getattr(valid_page, "movie_stub", {}) or {}).get("name")
                or playing_item.get("title")
                or "Unknown"
            )
            m_type = (getattr(valid_page, "media_type", None) if valid_page else None) or playing_item.get("type", "series")
            import re
            base_t = re.sub(r'\s*\(S\d+E\d+\)', '', m_title).strip()
            from time import time as _time
            next_cw = {
                "id": primary_id,
                "imdb_id": primary_id,
                "title": base_t,
                "type": m_type,
                "medium_cover_image": cov,
                "season": target_season,
                "episode": target_episode,
                "position": 0.0,
                "progress": 0.0,
                "duration": 0.0,
                "stream_title": f"{base_t} (S{target_season:02d}E{target_episode:02d})",
                "last_watched": int(_time()),
            }
            database.save_continue_watching(next_cw)
            self._current_playing_item = next_cw
            if hasattr(self, "_update_continue_watching_section"):
                self._update_continue_watching_section()
        else:
            base_t = next_title or "Stream"
            m_type = media_type
        
        # Keep the page selection in sync before driving the dropdowns.
        if valid_page:
            valid_page.selected_season = target_season
            valid_page.selected_episode = target_episode
            valid_page.selected_video = next_v

            # When a warmed/reused stream is available, the dropdown callbacks must
            # not start another provider lookup for the episode being played.
            valid_page._suppress_stream_reload = bool(reused_stream)
            try:
                if target_season != current_season:
                    seasons = sorted(list(set([v.get("season", 1) for v in videos])))
                    if target_season in seasons:
                        idx = seasons.index(target_season)
                        if hasattr(valid_page, 'season_dropdown'):
                            valid_page.season_dropdown.set_selected(idx)
                else:
                    ep_nums = [e.get('episode') for e in (getattr(valid_page, 'current_episodes', None) or [])]
                    if target_episode in ep_nums:
                        idx = ep_nums.index(target_episode)
                        prev_idx = valid_page.episode_dropdown.get_selected()
                        valid_page.episode_dropdown.set_selected(idx)
                        if prev_idx == idx and hasattr(valid_page, '_on_episode_dropdown_changed'):
                            valid_page._on_episode_dropdown_changed(valid_page.episode_dropdown)
                    elif not reused_stream and hasattr(valid_page, 'fetch_torrents_async'):
                        valid_page.fetch_torrents_async(force=False)
            finally:
                valid_page._suppress_stream_reload = False

            if reused_stream:
                valid_page.selected_torrent = reused_stream
                valid_page.remembered_working_stream = reused_stream
                valid_page._auto_play_next = False

        if reused_stream:
            display_title = next_title or (_("Season {season} Episode {episode}").format(season=target_season, episode=target_episode) if m_type in ["series", "anime", "tv"] else _("Part {n}").format(n=target_episode))
            self.play_stream_with_failover(
                prefetched_streams or [reused_stream],
                initial_index=0,
                title=display_title,
                season=target_season,
                episode=target_episode,
                imdb_id=primary_id,
                media_type=m_type
            )
        elif valid_page and hasattr(valid_page, 'fetch_torrents_async'):
            valid_page._auto_play_next = True
            valid_page.fetch_torrents_async(force=False)
        else:
            display_title = next_title or (_("Season {season} Episode {episode}").format(season=target_season, episode=target_episode) if m_type in ["series", "anime", "tv"] else _("Part {n}").format(n=target_episode))
            def _fetch_next_streams_and_play():
                try:
                    from . import api
                    streams = api.get_torrents_streamed(
                        primary_id,
                        m_type,
                        season=target_season,
                        episode=target_episode,
                        title=base_t or next_title,
                        ep_title=next_title,
                        known_tmdb_id=(getattr(self, "_current_playing_item", {}) or {}).get("tmdb_id"),
                        expected_year=(getattr(self, "_current_playing_item", {}) or {}).get("year"),
                    )
                except Exception as e:
                    logger.error(f"Error fetching streams for next episode: {e}")
                    streams = []

                def _play_on_main():
                    if streams:
                        direct = self._rank_direct_streams_for_playback(streams)
                        queue = direct if direct else streams
                        self.play_stream_with_failover(
                            queue,
                            initial_index=0,
                            title=display_title,
                            season=target_season,
                            episode=target_episode,
                            imdb_id=primary_id,
                            media_type=m_type
                        )
                    else:
                        self.hide_player_loading()
                        self._next_episode_transition_in_progress = False
                        self._show_toast(_("No streams found for next episode."))
                        self._close_player(remove_torrent=False)

                GLib.idle_add(_play_on_main)

            threading.Thread(target=_fetch_next_streams_and_play, daemon=True, name="next-episode-fetcher").start()

        return True

    def _handle_eof(self):
        if self._is_playing_trailer() or getattr(self, "next_ep_dismissed", False):
            self._close_player(remove_torrent=False)
            return

        # Check if EOF was premature (e.g. server closed connection or truncated stream)
        curr_pos = float(getattr(self.mpv, "time_pos", 0) or 0.0)
        curr_dur = playing_duration(self)
        if getattr(self, "_is_hls_proxy_active", False):
            curr_pos += getattr(self, "_hls_time_offset", 0.0)
            if getattr(self, "_hls_total_duration", None):
                curr_dur = self._hls_total_duration
        item = getattr(self, "_current_playing_item", None) or {}
        if curr_pos <= 0:
            curr_pos = float(item.get("position") or 0.0)
        existing_dur = float(item.get("duration") or 0.0)
        metadata_dur = float(item.get("runtime") or 0.0) * 60.0
        effective_dur = max(curr_dur, existing_dur, metadata_dur)
        prog = (curr_pos / effective_dur) if effective_dur > 0 else 0.0

        is_completed = (prog >= 0.88) or (effective_dur > 0 and (effective_dur - curr_pos) <= 60.0)

        if not is_completed and curr_pos > 0:
            logger.warning(
                f"[FAILOVER] Stream ended prematurely at {curr_pos:.1f}s / {effective_dur:.1f}s "
                f"(progress {prog:.1%}). Treating as stream interruption..."
            )
            item["position"] = curr_pos
            if effective_dur > 0:
                item["duration"] = effective_dur
                item["progress"] = min(1.0, max(0.0, curr_pos / effective_dur))
            from . import database
            database.save_continue_watching(item)

            if getattr(self, "stream_queue", None) and len(self.stream_queue) > 0:
                self._show_toast(_("Stream interrupted. Trying next stream..."))
                self._try_next_stream_in_queue()
                return

        if not (self._is_auto_play_next_enabled() and self._try_play_next_episode()):
            self._close_player(remove_torrent=False)

    def _cancel_next_episode_prefetch(self):
        """Abort an in-flight next-episode pre-fetch and drop its staged result."""
        abort = getattr(self, "_next_ep_prefetch_abort", None)
        abort_fn = getattr(abort, "set", None)
        if callable(abort_fn):
            try:
                abort_fn()
            except Exception:
                pass
        lock = getattr(self, "_next_ep_prefetch_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._next_ep_prefetch_lock = lock
        # The worker stages its result under the same lock, so a result that
        # arrives while cancelling cannot repopulate the cleared stage.
        with lock:
            self._next_ep_prefetch_abort = None
            self._next_ep_prefetch_source = None
            self._next_ep_prefetch_key = None
            self._next_ep_prefetch_at = 0.0
            self._next_ep_prefetched = None

    def _rank_direct_streams_for_playback(self, streams):
        """Order direct HTTP streams so the binge group / provider / quality being watched comes first."""
        from . import api
        direct = [
            s for s in (streams or [])
            if isinstance(s, dict) and s.get("is_http") and (s.get("url") or s.get("stream_url"))
            and not api.is_stream_url_expired(s.get("url") or s.get("stream_url"), buffer_seconds=60)
        ]
        if not direct:
            return []

        binge_group = getattr(self, "active_binge_group", None)
        if not binge_group:
            cur_item = getattr(self, "_current_playing_item", None) or {}
            binge_group = cur_item.get("binge_group") or (cur_item.get("behaviorHints") or {}).get("bingeGroup")
        if not binge_group:
            p_id = (getattr(self, "_current_playing_item", None) or {}).get("id") or (getattr(self, "_current_playing_item", None) or {}).get("imdb_id")
            if p_id:
                from . import database
                binge_group = database.get_setting(f"active_binge_group_{p_id}", None)

        provider = getattr(self, "preferred_direct_provider", None)
        if not provider:
            cur_item = getattr(self, "_current_playing_item", None) or {}
            provider = cur_item.get("provider")
        if not provider and getattr(self, "stream_queue", None) and self.stream_queue_index < len(self.stream_queue):
            cur_st = self.stream_queue[self.stream_queue_index]
            if isinstance(cur_st, dict):
                anames = cur_st.get("addon_names", [])
                provider = anames[0] if anames else cur_st.get("addon_name")
        if not provider:
            page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
            if page and (self._is_page_for_current_item(page) or not getattr(self, "_current_playing_item", None)):
                provider = getattr(page, "preferred_direct_provider", None) or getattr(page, "preferred_provider", None)
        if not provider:
            provider = getattr(self, "preferred_provider", None)
        if not provider:
            from . import database
            provider = database.get_setting("last_direct_provider", None) or database.get_setting("last_provider", None)

        # Preferences order, as Play picks: audio language, Provider
        # Priority, then Quality Priority, before the release group and provider of the episode
        # playing now. The quality chip on the details page is a view only.
        from .window_common import stream_quality_rank, stream_provider_rank
        from .media_languages import stream_language_score, preferred_audio_rank_sets
        lang_sets = preferred_audio_rank_sets()

        def _rank(stream):
            same_bg = bool(binge_group and api.stream_matches_binge_group(stream, binge_group))
            same_prov = bool(provider and _stream_matches_provider(stream, provider))
            return (
                1 if api.is_youtube_stream(stream) else 0,
                -stream_language_score(stream, lang_sets),
                -stream_provider_rank(stream),
                stream_quality_rank(stream),
                0 if same_bg else 1,
                0 if same_prov else 1,
            )

        return sorted(direct, key=_rank)

    def _take_prefetched_next_episode_streams(self, season, episode):
        """Return the staged direct streams for an episode, or None when unusable."""
        staged = getattr(self, "_next_ep_prefetched", None)
        if not isinstance(staged, dict):
            return None
        if staged.get("season") != season or staged.get("episode") != episode:
            return None
        streams = staged.get("streams") or []
        if not streams or any(database.is_stream_stale(s) for s in streams):
            self._next_ep_prefetched = None
            return None
        return list(streams)

    def _prefetch_next_episode_streams(self, force=False):
        """Warm the next episode's streams while the current episode is playing.

        Requires Auto Play Next Episodes and an unwatched next episode. The
        direct provider streams are resolved in a background thread and staged,
        so the end-of-episode transition starts immediately instead of waiting
        for providers. Returns True when a new pre-fetch was started.
        """
        if not self._is_auto_play_next_enabled() or self._is_playing_trailer():
            return False
        page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
        valid_page = page if (page and (self._is_page_for_current_item(page) or not getattr(self, "_current_playing_item", None))) else None
        cur_item = getattr(self, "_current_playing_item", None) or {}

        media_type = getattr(valid_page, 'media_type', None) or cur_item.get("type") or cur_item.get("media_type") or 'series'
        if media_type not in ("series", "anime", "tv"):
            return False
        if valid_page and getattr(valid_page, 'is_channel', False):
            return False

        # Cheap O(1) gate: resolving the target walks the episode list, so skip
        # that walk entirely while this episode's pre-fetch is still warm.
        cur_season = getattr(valid_page, 'selected_season', None) or getattr(self, "selected_season", None) or cur_item.get("season", 1) or 1
        cur_episode = getattr(valid_page, 'selected_episode', None) or getattr(self, "selected_episode", None) or cur_item.get("episode")
        source = (
            id(valid_page) if valid_page else (cur_item.get("id") or cur_item.get("imdb_id")),
            cur_season,
            cur_episode,
        )
        now = time.time()
        last_at = getattr(self, "_next_ep_prefetch_at", 0.0) or 0.0
        if not force and source == getattr(self, "_next_ep_prefetch_source", None) and (now - last_at) < self._NEXT_EPISODE_PREFETCH_MIN_INTERVAL:
            return False

        target = self._get_next_episode_target()
        if not target:
            # A loaded episode list with a selected episode but no later entry
            # is a definitive "no next episode". Remember it for the throttle
            # window so the progress observer does not re-walk the episode list
            # (and hit the metadata cache) on every tick of the final two
            # minutes.
            videos = self._get_videos_for_current_page(valid_page)
            if videos and cur_episode is not None:
                self._next_ep_prefetch_source = source
                self._next_ep_prefetch_at = now
            return False
        target_season, target_episode, next_title = target

        item_id = (
            (getattr(valid_page, 'movie_details', {}) or {}).get("imdb_id")
            or (getattr(valid_page, 'movie_details', {}) or {}).get("id")
            or (getattr(valid_page, 'movie_stub', {}) or {}).get("imdb_id")
            or (getattr(valid_page, 'movie_stub', {}) or {}).get("id")
            or cur_item.get("imdb_id")
            or cur_item.get("id")
        )
        if not item_id:
            return False
        series_title = (
            (getattr(valid_page, 'movie_stub', {}) or {}).get("title")
            or (getattr(valid_page, 'movie_stub', {}) or {}).get("name")
            or cur_item.get("series_title")
            or cur_item.get("title")
            or cur_item.get("name")
        )
        # A post's name ("Show • S1") has words no stream of the show has.
        series_title = clean_media_title(series_title, "series")[0] or series_title
        try:
            cache_key = api.get_stream_cache_key(item_id, media_type, target_season, target_episode)
        except Exception:
            return False

        lock = getattr(self, "_next_ep_prefetch_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._next_ep_prefetch_lock = lock
        self._cancel_next_episode_prefetch()
        abort_event = threading.Event()
        self._next_ep_prefetch_abort = abort_event
        self._next_ep_prefetch_source = source
        self._next_ep_prefetch_key = cache_key
        self._next_ep_prefetch_at = now
        logger.debug(f"[PREFETCH] next episode S{target_season}E{target_episode} key={cache_key!r}")

        def worker():
            try:
                streams = api.get_torrents_streamed(
                    item_id,
                    media_type,
                    season=target_season,
                    episode=target_episode,
                    abort_event=abort_event,
                    title=series_title or next_title,
                    ep_title=next_title,
                    known_tmdb_id=(getattr(valid_page, "movie_details", {}) or {}).get("tmdb_id") or cur_item.get("tmdb_id"),
                    expected_year=(getattr(valid_page, "movie_details", {}) or {}).get("year") or cur_item.get("year"),
                )
            except Exception as e:
                logger.debug(f"[PREFETCH] next episode request failed key={cache_key!r}: {e}")
                return
            if abort_event.is_set() or self._next_ep_prefetch_abort is not abort_event:
                return
            direct = self._rank_direct_streams_for_playback(streams)
            staged = {
                "key": cache_key,
                "season": target_season,
                "episode": target_episode,
                "streams": direct,
            }
            with lock:
                # Re-check under the lock: cancel/restart clears the stage while
                # the ranking above may still be running.
                if abort_event.is_set() or self._next_ep_prefetch_abort is not abort_event:
                    return
                self._next_ep_prefetched = staged
            logger.debug(
                f"[PREFETCH] next episode S{target_season}E{target_episode} ready: "
                f"{len(streams or [])} cards, {len(direct)} direct"
            )

        threading.Thread(target=worker, daemon=True, name="next-episode-prefetch").start()
        return True
