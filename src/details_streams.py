# details_streams.py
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

"""Playing a details page's streams: Watch, waiting for a picked episode, downloads, copying a link and starting playback."""

import gi
from gettext import gettext as _
import time
from . import live_items
from . import i18n
from .utils import (
    playback_trace,
    playback_trace_step,
    open_uri,
)
import threading
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, Gdk, GLib, Gtk
from .stream_types import is_player_page_url, is_youtube_full_video
from .window_common import (
    _streams_match,
    _stream_identity,
    _stream_matches_provider,
    is_first_choice_quality,
    is_user_picked_stream,
    play_rank_allows,
    play_rank_key,
)


class DetailsStreamsMixin:
    """Playing a details page's streams: Watch, waiting for a picked episode, downloads, copying a link and starting playback."""

    EPISODE_WAIT_SECONDS = 30

    def _wait_for_episode_then_play(self):
        """Hold a Play click until the series' episode list picks an episode."""
        if getattr(self, "_play_when_episode_ready", False):
            return
        self._play_when_episode_ready = True
        playback_trace("waiting for episode list before playing")
        btn = getattr(self, "continue_btn", None)
        if btn is not None:
            btn.set_sensitive(False)
        label = getattr(self, "continue_label", None)
        if label is not None:
            label.set_text(_("Loading episodes…"))

        def _give_up():
            if not getattr(self, "_play_when_episode_ready", False):
                return False
            self._play_when_episode_ready = False
            if btn is not None:
                btn.set_sensitive(True)
            if hasattr(self, "update_continue_btn"):
                self.update_continue_btn()
            if hasattr(self, "progress_label") and self.progress_label:
                self.progress_label.set_text(_("Episodes could not be loaded."))
            return False

        GLib.timeout_add_seconds(self.EPISODE_WAIT_SECONDS, _give_up)

    def _play_pending_episode(self):
        """Run a held Play click once an episode is selected (series build)."""
        if not getattr(self, "_play_when_episode_ready", False):
            return
        if getattr(self, "selected_season", None) is None or getattr(self, "selected_episode", None) is None:
            return
        self._play_when_episode_ready = False
        btn = getattr(self, "continue_btn", None)
        if btn is not None:
            btn.set_sensitive(True)
        if not self._is_current_details_page():
            return
        playback_trace("episode resolved, playing held click",
                       f"S{self.selected_season}E{self.selected_episode}")
        GLib.idle_add(self.on_watch_clicked, None)

    def _playing_title(self):
        """The title the player shows: a post's name without its release words."""
        from .stream_matching import display_title
        name = self.movie_stub.get("name") or self.movie_stub.get("title") or _("Unknown Title")
        return display_title({**self.movie_stub, "title": name, "type": self.media_type})

    def on_watch_clicked(self, btn=None):
        if hasattr(self, "_open_stream_gate"):
            self._open_stream_gate("watch")  # playing needs its streams now
        playback_trace_step("watch clicked", begin_source="watch clicked")
        from . import database, api
        if getattr(self, "_is_content_filtered", False) or (database.is_adult_content_hidden() and (api.is_adult_item(self.movie_stub) or api.is_adult_item(getattr(self, "movie_details", {})) or api.is_content_filtered(self.movie_stub) or api.is_content_filtered(getattr(self, "movie_details", {})))):
            print("[SAFE SEARCH] Playback blocked for filtered content")
            self._lockdown_filtered_content()
            return
        # A series clicked before its episode list loaded has no episode to
        # play yet, and aborting the page work below would also stop that list
        # from ever loading: the player opened on an empty loading screen and
        # stayed there. Wait on the details page; the series build plays the
        # selected episode once it is resolved (_play_pending_episode).
        if (
            self.media_type in ["series", "anime", "tv"]
            and not self.is_channel
            and (getattr(self, "selected_season", None) is None or getattr(self, "selected_episode", None) is None)
        ):
            self._wait_for_episode_then_play()
            return
        if getattr(self, "is_live", False) is True and not getattr(self, "_user_explicitly_selected_stream", False):
            # A channel's link from last time has expired by now.
            self._play_mode = "rules"
            self.selected_torrent = None
            self.remembered_working_stream = None
        if self._play_download_instead() is True:
            return
        # Abort trailer and live check background work, but keep stream discovery running for failover
        if hasattr(self, 'page_abort_event') and self.page_abort_event:
            self.page_abort_event.set()
        if hasattr(self, '_live_check_abort_event') and self._live_check_abort_event:
            self._live_check_abort_event.set()
        if hasattr(self, '_trailer_fast_abort') and self._trailer_fast_abort:
            self._trailer_fast_abort.set()
        if self.window and hasattr(self.window, "_cancel_all_background_fetching"):
            self.window._cancel_all_background_fetching(cancel_streams=False)

        ready_st = getattr(self, 'selected_torrent', None) or getattr(self, 'remembered_working_stream', None)
        if ready_st and isinstance(ready_st, dict):
            st_url = ready_st.get("url") or ready_st.get("magnet")
            if st_url:
                from . import api
                st_saved = ready_st.get("saved_at") or ready_st.get("created_at") or ready_st.get("timestamp")
                if api.is_provider_in_cooldown(st_url) or api.is_stream_url_expired(st_url, buffer_seconds=30, saved_at=st_saved):
                    ready_st = None
            # A remembered stream in a lower resolution than the user's first
            # choice is not played before the stream list is in: a 1080p one
            # may be there. A stream the user picked by hand is always ready.
            # Continue plays the remembered link whatever its quality, and so
            # does a stream the user picked by hand last time.
            if (ready_st is not None and not getattr(self, '_user_explicitly_selected_stream', False)
                    and getattr(self, "_play_mode", None) != "remembered"
                    and not is_user_picked_stream(ready_st)
                    and not is_first_choice_quality(ready_st)):
                ready_st = None
        # If streams have not populated yet and no stream is ready, wait for streams to populate and auto-play
        if not getattr(self, 'torrents', None) and not ready_st:
            media_title = self._playing_title()
            self._auto_play_on_streams_loaded = True
            if hasattr(self, 'progress_label') and self.progress_label:
                self.progress_label.set_text(_("Loading streams to play..."))
            if self.window:
                self.window.show_player_loading(_("Finding streams"), media_title)
            playback_trace("waiting for streams (auto-play armed)")
            if not getattr(self, '_fetching_streams', False):
                self.fetch_torrents_async(force=False)

            current_gen = getattr(self, '_fetch_gen', 0)
            def _fallback_wait_check():
                if not self._is_current_details_page() or getattr(self, '_fetch_gen', 0) != current_gen:
                    return False
                if getattr(self, '_auto_play_on_streams_loaded', False):
                    if getattr(self, 'torrents', None):
                        self._auto_play_on_streams_loaded = False
                        playback_trace("fallback auto-play from wait check", f"cards={len(self.torrents)}")
                        GLib.idle_add(self.on_watch_clicked, None)
                    elif not getattr(self, '_fetching_streams', False):
                        self._auto_play_on_streams_loaded = False
                        if self.window:
                            self.window._return_from_empty_player()
                        if hasattr(self, 'progress_label') and self.progress_label:
                            self.progress_label.set_text(_("No streams available."))
                return False
            GLib.timeout_add(3000, _fallback_wait_check)
            return

        sel_prov_name = "All Providers"
        if hasattr(self, 'provider_dropdown'):
            model = self.provider_dropdown.get_model()
            sel_idx = self.provider_dropdown.get_selected()
            if model and sel_idx != Gtk.INVALID_LIST_POSITION and sel_idx < model.get_n_items():
                sel_prov_name = model.get_string(sel_idx)
        source_idx = getattr(self, 'source_idx', 0)

        sel_s = getattr(self, 'selected_season', None) if self.media_type in ["series", "anime", "tv"] and not self.is_channel else None
        sel_e = getattr(self, 'selected_episode', None) if self.media_type in ["series", "anime", "tv"] and not self.is_channel else None
        sel_v = getattr(self, 'selected_video', None)
        ep_t = (sel_v.get("title") or sel_v.get("name")) if isinstance(sel_v, dict) else None
        m_title = getattr(self, "movie_details", {}).get("title") or getattr(self, "movie_stub", {}).get("title") or getattr(self, "movie_stub", {}).get("name")

        from . import api

        def _is_this_item(t):
            if sel_s is not None and sel_e is not None:
                return api.match_stream_to_episode(t, sel_s, sel_e, ep_t) != api.MATCH_MISMATCH
            return not m_title or self._movie_verdict(t, m_title) != api.MATCH_MISMATCH

        # Play picks from every stream found for this movie/episode, not the
        # rows the list shows: the quality chip is a view. The provider
        # dropdown and the stream-type chip still apply. Direct plays direct
        # links only; All and Torrents may fall back to the other type.
        found = [t for t in (getattr(self, 'torrents', None) or []) if isinstance(t, dict)]
        found_ids = {id(t) for t in found}
        found += [t for t in (getattr(self, 'current_t_list', None) or [])
                  if isinstance(t, dict) and id(t) not in found_ids]
        item_streams = [t for t in found if _is_this_item(t)]
        if sel_prov_name != "All Providers":
            item_streams = [t for t in item_streams if _stream_matches_provider(t, sel_prov_name)]
        audio = getattr(self, 'selected_audio_filter', None)
        if audio is not None and getattr(self, '_audio_filter_user_set', False):
            # A language the page chose itself is a view: Play already ranks
            # by Preferences > Audio Languages and may fail over to the next.
            # The audio dropdown's language, while any stream has it.
            from .media_languages import stream_matches_audio_filter
            title_lang = self._title_audio_language()
            in_audio = [t for t in item_streams if stream_matches_audio_filter(t, audio, title_lang)]
            item_streams = in_audio or item_streams
        t_list = [t for t in item_streams if play_rank_allows(t, source_idx)]
        raw_t_list = t_list

        user_explicit = getattr(self, '_user_explicitly_selected_stream', False)
        selected = getattr(self, 'selected_torrent', None)
        if selected and not user_explicit and not _is_this_item(selected):
            selected = None
            self.selected_torrent = None

        play_mode = getattr(self, "_play_mode", None)
        rem_before = getattr(self, "remembered_working_stream", None)
        remembered_pick = (
            self._remembered_stream_to_continue(t_list, raw_t_list)
            if not user_explicit and play_mode == "remembered" else None
        )
        if (play_mode == "remembered" and not user_explicit and not remembered_pick
                and isinstance(rem_before, dict) and getattr(self, '_fetching_streams', False)):
            # Continue after a restart: the saved link has expired and its
            # fresh copy has not arrived yet. Wait for it instead of playing
            # whatever ranks best among the streams in so far.
            media_title = self._playing_title()
            self._auto_play_on_streams_loaded = True
            if hasattr(self, 'progress_label') and self.progress_label:
                self.progress_label.set_text(_("Loading streams to play..."))
            if self.window:
                self.window.show_player_loading(_("Finding streams"), media_title)
            playback_trace("waiting for the remembered stream")
            return
        # Play Best Stream follows the ranking rules alone.
        rank_rem = None if play_mode == "rules" else getattr(self, 'remembered_working_stream', None)
        pref_prov = getattr(self, 'preferred_direct_provider', None)

        title_lang = self._title_audio_language()

        is_live = getattr(self, "is_live", False) is True

        def _play_key(t):
            key = play_rank_key(t, source_idx, sel_s=sel_s, sel_e=sel_e, ep_t=ep_t, pref_prov=pref_prov, rem_st=rank_rem, title_lang=title_lang)
            return (*live_items.stream_rank(t), *key) if is_live else key

        if user_explicit and selected:
            self.remembered_working_stream = self.selected_torrent
        elif remembered_pick:
            # Continue: the link that last played, not a re-ranked pick.
            self.selected_torrent = remembered_pick
        else:
            ready_ok = isinstance(ready_st, dict) and play_rank_allows(ready_st, source_idx)
            if (getattr(self, '_fetching_streams', False) and not ready_ok
                    and self._play_waits_for_type(item_streams, source_idx)):
                # Nothing of the type the chip prefers yet (e.g. only torrents
                # under Direct, or under All with Prefer Direct Links). Keep
                # waiting while the search runs; a torrent is only the
                # fallback once it ends without a direct link.
                media_title = self._playing_title()
                self._auto_play_on_streams_loaded = True
                if hasattr(self, 'progress_label') and self.progress_label:
                    self.progress_label.set_text(_("Loading streams to play..."))
                if self.window:
                    self.window.show_player_loading(_("Finding streams"), media_title)
                playback_trace("waiting for streams (auto-play armed)",
                               f"cards={len(item_streams)} none of the preferred type yet")
                return
            if (getattr(self, '_fetching_streams', False) and not ready_ok
                    and self._play_waits_for_id_stream(item_streams)):
                # Search order: streams found by IMDb/TMDB ID first, then in
                # a provider's own catalog, then by title. Only catalog or
                # title results are in so far: hold them a moment for an
                # ID-based provider (the opened card's own provider counts
                # as one), then play the best found.
                media_title = self._playing_title()
                self._auto_play_on_streams_loaded = True
                if hasattr(self, 'progress_label') and self.progress_label:
                    self.progress_label.set_text(_("Loading streams to play..."))
                if self.window:
                    self.window.show_player_loading(_("Finding streams"), media_title)
                playback_trace("waiting for streams (auto-play armed)",
                               f"cards={len(item_streams)} no ID-based stream yet")
                return
            if t_list:
                self.selected_torrent = max(t_list, key=_play_key)
            elif ready_ok:
                self.selected_torrent = ready_st
            elif item_streams and not getattr(self, '_fetching_streams', False):
                # The search is over and nothing passes the Direct chip.
                playback_trace("no stream matches the active filter")
                if self.window:
                    self.window._return_from_empty_player()
                    if hasattr(self.window, '_show_toast'):
                        self.window._show_toast(_("No streams match active filter."))
                return
            else:
                self.selected_torrent = None

        if not getattr(self, 'selected_torrent', None):
            if getattr(self, '_fetching_streams', False):
                media_title = self._playing_title()
                self._auto_play_on_streams_loaded = True
                if hasattr(self, 'progress_label') and self.progress_label:
                    self.progress_label.set_text(_("Loading streams to play..."))
                if self.window:
                    self.window.show_player_loading(_("Finding streams"), media_title)
                return
            if self.window:
                self.window._return_from_empty_player()
                if hasattr(self.window, '_show_toast'):
                    self.window._show_toast(_("No playable stream available."))
            return

        playback_trace("stream chosen", str(self.selected_torrent.get("title") or self.selected_torrent.get("name") or "")[:80])
        # A stream counts as the user's pick when chosen in the list now, or
        # when any play (Continue, hover Play, ...) lands on the stream that
        # was chosen by hand before: that keeps the flag across plays.
        self._stream_user_picked = bool(
            user_explicit
            or (is_user_picked_stream(rem_before) and _streams_match(self.selected_torrent, rem_before))
        )
        self._play_mode = None

        # Remember the stream and playback preferences without making the Play
        # click wait for several fsync-backed JSON database writes.
        from . import database
        primary_id = (
            getattr(self, "movie_details", {}).get("imdb_id")
            or getattr(self, "movie_details", {}).get("id")
            or self.movie_stub.get("imdb_id")
            or self.movie_stub.get("id")
        )
        self.remembered_working_stream = self.selected_torrent
        stream_snapshot = dict(self.selected_torrent)
        if getattr(self, "_stream_user_picked", False):
            stream_snapshot["user_picked"] = True
        else:
            stream_snapshot.pop("user_picked", None)
        stream_season = getattr(self, "selected_season", None)
        stream_episode = getattr(self, "selected_episode", None)
        prefs_to_save = []

        # Remember stream provider for subsequent episodes
        selected_bg = self.selected_torrent.get("binge_group") or (self.selected_torrent.get("behaviorHints") or {}).get("bingeGroup")
        if selected_bg and selected_bg != "trailer":
            self.active_binge_group = selected_bg
            if self.window:
                self.window.active_binge_group = selected_bg
            if primary_id:
                prefs_to_save.append((f"active_binge_group_{primary_id}", selected_bg))

        addon_names = self.selected_torrent.get("addon_names", [])
        prov = addon_names[0] if addon_names else self.selected_torrent.get("addon_name")
        if prov:
            if self.selected_torrent.get("is_http"):
                self.preferred_direct_provider = prov
                if self.window:
                    self.window.preferred_direct_provider = prov
                if primary_id:
                    prefs_to_save.append((f"preferred_direct_provider_{primary_id}", prov))
                prefs_to_save.append(("last_direct_provider", prov))
            if self.window:
                self.window.preferred_provider = prov
            self.preferred_provider = prov
            if primary_id:
                prefs_to_save.append((f"preferred_provider_{primary_id}", prov))
            prefs_to_save.append(("last_provider", prov))

        # The played stream's quality is not saved as a preference: one 720p
        # pick or failover would otherwise filter later plays to 720p.

        def _persist_playback_preferences():
            database.save_playback_preferences(
                primary_id,
                stream_season,
                stream_episode,
                stream_snapshot,
                dict(prefs_to_save),
            )

        threading.Thread(
            target=_persist_playback_preferences,
            daemon=True,
            name="PlaybackPreferenceSave",
        ).start()

        media_title = self._playing_title()
        if self.media_type in ["series", "anime", "tv"] and not self.is_channel and getattr(self, "selected_season", None) is not None:
            try:
                s_int = int(self.selected_season)
                e_int = int(self.selected_episode)
                media_title = f"{media_title} (S{s_int:02d}E{e_int:02d})"
            except (ValueError, TypeError):
                media_title = f"{media_title} (S{self.selected_season}E{self.selected_episode})"
            
        if self.selected_torrent.get("is_external") or is_player_page_url(self.selected_torrent.get("url")):
            if self.window:
                self.window._show_toast(_("Web page streams cannot be played."))
            return

        # Fail over in the same order Play picks in: under the selected chip
        # (Direct: direct links only; All: direct links, then torrents;
        # Torrents: torrents, then direct links), then the Preferences order
        # of audio language and resolution. t_list already holds only this
        # item's streams that the chip and provider dropdown allow.
        cand_pool = list(t_list)

        sel_ident = _stream_identity(self.selected_torrent)
        candidates = []
        seen_identities = {sel_ident} if sel_ident and sel_ident[0] != "object" else set()
        from . import api
        for t in cand_pool:
            t_ident = _stream_identity(t)
            if t_ident and t_ident[0] != "object":
                if t_ident in seen_identities:
                    continue
                seen_identities.add(t_ident)
            elif _streams_match(t, self.selected_torrent) or any(_streams_match(t, c) for c in candidates):
                continue
            if sel_s is not None and sel_e is not None:
                if api.match_stream_to_episode(t, sel_s, sel_e, ep_t) == api.MATCH_MISMATCH:
                    continue
            else:
                m_title = getattr(self, "movie_details", {}).get("title") or getattr(self, "movie_stub", {}).get("title") or getattr(self, "movie_stub", {}).get("name") or media_title
                if m_title and self._movie_verdict(t, m_title) == api.MATCH_MISMATCH:
                    continue
            candidates.append(t)

        candidates.sort(key=_play_key, reverse=True)

        queue = [self.selected_torrent] + candidates
        init_idx = 0

        # Subtitle fetching is handled by play_stream_with_failover — do NOT call it here too
        if self.window and hasattr(self.window, 'play_stream_with_failover'):
            imdb_id = (
                getattr(self, "movie_details", {}).get("imdb_id")
                or getattr(self, "movie_details", {}).get("id")
                or self.movie_stub.get("imdb_id")
                or self.movie_stub.get("id")
            )
            req_media_type = self.media_type
            if self.is_collection or str(imdb_id).startswith("ctmdb.") or self.is_channel:
                sel_v = getattr(self, 'selected_video', None)
                if sel_v and isinstance(sel_v, dict) and sel_v.get("id"):
                    imdb_id = sel_v.get("id")
                    if not self.is_channel:
                        req_media_type = "movie"
                    v_title = sel_v.get("title") or sel_v.get("name")
                    if v_title:
                        media_title = v_title
            stream_subs = self.selected_torrent.get("subtitles") if hasattr(self, "selected_torrent") and isinstance(self.selected_torrent, dict) else None
            playback_trace("failover queue ready", f"{len(queue)} streams")
            self.window.play_stream_with_failover(
                queue,
                initial_index=init_idx,
                title=media_title,
                previous_page="details",
                season=getattr(self, "selected_season", None),
                episode=getattr(self, "selected_episode", None),
                imdb_id=imdb_id,
                media_type=req_media_type,
                stream_subtitles=stream_subs,
                source_idx=source_idx,
                title_lang=self._title_audio_language(),
            )
        else:
            torrent = self.selected_torrent
            magnet = torrent.get("url") or torrent.get("magnet")
            sources = torrent.get("sources") if isinstance(torrent, dict) else None
            if not magnet and torrent.get("hash"):
                from . import api
                t_name = torrent.get("stream_title") or torrent.get("filename") or torrent.get("name") or torrent.get("title") or self.movie_stub.get("title", "")
                magnet = api.build_magnet(torrent.get("hash"), t_name, sources=sources)
            elif magnet and sources:
                from . import api
                magnet = api.add_trackers_to_magnet(magnet, sources=sources)
            file_index = torrent.get("file_index")
            self._start_streaming(magnet, file_index)

    def _download_stream_item(self, torrent):
        if not torrent: return
        self._note_stream_search_cut_off()
        if hasattr(self, 'stream_abort_event') and self.stream_abort_event:
            self.stream_abort_event.set()
        self._fetching_streams = False
        if hasattr(self, '_set_provider_spinner_active'):
            try: self._set_provider_spinner_active(False)
            except Exception: pass
        if self.window and hasattr(self.window, "_cancel_all_background_fetching"):
            self.window._cancel_all_background_fetching()

        url = torrent.get("url") or torrent.get("magnet")
        sources = torrent.get("sources") if isinstance(torrent, dict) else None
        if not url and torrent.get("hash"):
            from . import api
            t_name = torrent.get("stream_title") or torrent.get("filename") or torrent.get("name") or torrent.get("title") or self.movie_stub.get("title", "")
            url = api.build_magnet(torrent.get("hash"), t_name, sources=sources)
        elif url and sources:
            from . import api
            url = api.add_trackers_to_magnet(url, sources=sources)
            
        if not url:
            return

        media_title = (
            getattr(self, "movie_details", {}).get("title")
            or self.movie_stub.get("title")
            or self.movie_stub.get("name")
            or "video"
        )
        season = getattr(self, "selected_season", None)
        if season is None:
            season = self.movie_stub.get("season")
        episode = getattr(self, "selected_episode", None)
        if episode is None:
            episode = self.movie_stub.get("episode")

        if getattr(self, "is_live", False) is True:
            season = episode = None  # a channel's only "episode" is a stand-in

        if season is not None and episode is not None:
            try:
                clean_title = f"{media_title} S{int(season):02d}E{int(episode):02d}"
            except (ValueError, TypeError):
                clean_title = f"{media_title} S{season}E{episode}"
        else:
            clean_title = media_title

        from . import api
        headers = api.extract_stream_headers(torrent, url=url)
        bh = (torrent.get("behaviorHints") or {}) if isinstance(torrent, dict) else {}
        is_direct_http = torrent.get("is_http") or (isinstance(url, str) and url.startswith(("http://", "https://")))
        is_external = bool(
            torrent.get("is_external")
            or torrent.get("externalUrl")
            or is_player_page_url(url)
        )

        if is_direct_http and not is_external:
            from . import http_downloader, live_recorder
            item_id = self.movie_stub.get("id") or self.movie_stub.get("imdb_id") if hasattr(self, "movie_stub") and isinstance(self.movie_stub, dict) else None
            started = http_downloader.start_http_download(
                url,
                torrent=torrent,
                headers=headers,
                clean_title=clean_title,
                item_id=item_id,
                media_type=self.media_type,
                season=season,
                episode=episode,
                window=self.window if hasattr(self, "window") else self,
                record_seconds=(live_recorder.DEFAULT_SECONDS if getattr(self, "is_live", False) is True else None),
            )
            if started:
                self._show_downloads_page()
            return

        if is_external:
            if self.window and hasattr(self.window, "_show_toast"):
                self.window._show_toast(_("Web page streams cannot be downloaded."))
            return

        # Handle torrent streams via PopcornBox's background torrent downloader
        from .libtorrent_stream import info_hash_from_magnet
        from . import player, database

        info_hash = info_hash_from_magnet(url) if url else None
        if info_hash:
            file_index = torrent.get("file_index")
            item_id = self.movie_stub.get("id") or self.movie_stub.get("imdb_id")
            media_type = self.media_type
            t_name = clean_title or torrent.get("stream_title") or torrent.get("name") or "Torrent Download"

            database.add_download(info_hash, t_name, url, file_index, item_id, media_type, season, episode, is_download_only=True)
            player.download_magnet_background(url, file_index, item_id, media_type, season, episode)
            if self.window and hasattr(self.window, "_show_toast"):
                self.window._show_toast(_("Downloading {name} in background...").format(name=t_name), timeout=6)
            elif hasattr(self, 'progress_label') and self.progress_label:
                self.progress_label.set_text(_("Downloading {name} in background...").format(name=t_name))
            self._show_downloads_page()
            return

        try:
            open_uri(url, self.window)
        except Exception as e:
            print("Open URL error:", e)
        if hasattr(self, 'progress_label') and self.progress_label:
            self.progress_label.set_text(_("Opening stream URL..."))

    def _download_http_stream(self, url, torrent, headers, clean_title=None):
        """Download a direct HTTP stream to the sandboxed downloads area."""
        from . import http_downloader
        item_id = self.movie_stub.get("id") or self.movie_stub.get("imdb_id") if hasattr(self, "movie_stub") and isinstance(self.movie_stub, dict) else None
        media_type = getattr(self, "media_type", None)
        season = getattr(self, "selected_season", None)
        episode = getattr(self, "selected_episode", None)
        return http_downloader.start_http_download(
            url,
            torrent=torrent,
            headers=headers,
            clean_title=clean_title,
            item_id=item_id,
            media_type=media_type,
            season=season,
            episode=episode,
            window=self.window if hasattr(self, "window") else self,
        )

    def _copy_stream_url(self, torrent):
        if not torrent: return
        url = torrent.get("url") or torrent.get("magnet")
        sources = torrent.get("sources") if isinstance(torrent, dict) else None
        if not url and torrent.get("hash"):
            from . import api
            t_name = torrent.get("stream_title") or torrent.get("filename") or torrent.get("name") or torrent.get("title") or self.movie_stub.get("title", "")
            url = api.build_magnet(torrent.get("hash"), t_name, sources=sources)
        elif url and sources:
            from . import api
            url = api.add_trackers_to_magnet(url, sources=sources)
            
        if url:
            try:
                display = Gdk.Display.get_default()
                clipboard = display.get_clipboard()
                clipboard.set(url)
                
                toast = Adw.Toast.new(_("Stream URL copied to clipboard"))
                toast.set_timeout(2)
                if hasattr(self.window, 'toast_overlay'):
                    self.window.toast_overlay.add_toast(toast)
                elif hasattr(self, 'toast_overlay'):
                    self.toast_overlay.add_toast(toast)
            except Exception as e:
                print("Copy stream URL error:", e)

    def _play_download_instead(self):
        """Continue and Play on a title that is in Downloads play that copy,
        the version chosen for it; Play Best Stream and a stream picked in the
        list still play the web streams."""
        if getattr(self, "_play_mode", None) == "rules" or getattr(self, "_user_explicitly_selected_stream", False):
            return False
        if not self.window or not hasattr(self.window, "play_stream_with_failover"):
            return False
        from . import local_downloads
        is_series = self.media_type in ["series", "anime", "tv"] and not self.is_channel
        season = getattr(self, "selected_season", None) if is_series else None
        episode = getattr(self, "selected_episode", None) if is_series else None
        local = local_downloads.download_stream(self._playback_ids(), season, episode)
        if not local:
            return False
        self._play_mode = None
        media_title = self._playing_title()
        if season is not None and episode is not None:
            try:
                media_title = f"{media_title} (S{int(season):02d}E{int(episode):02d})"
            except (ValueError, TypeError):
                media_title = f"{media_title} (S{season}E{episode})"
        details = getattr(self, "movie_details", None) or {}
        imdb_id = (details.get("imdb_id") or details.get("id")
                   or self.movie_stub.get("imdb_id") or self.movie_stub.get("id"))
        # The web stream played before stays behind it, for a file gone since.
        fallback = [s for s in (getattr(self, "remembered_working_stream", None),) if isinstance(s, dict)]
        playback_trace("playing the downloaded copy", str(local.get("stream_title") or "")[:80])
        self.window.play_stream_with_failover(
            local_downloads.with_download_first(local, fallback),
            initial_index=0,
            title=media_title,
            previous_page="details",
            season=season,
            episode=episode,
            imdb_id=imdb_id,
            media_type=self.media_type,
            title_lang=self._title_audio_language(),
        )
        return True

    def _show_downloads_page(self):
        """Pause any video and show Downloads, where the new download is."""
        win = getattr(self, "window", None)
        if win is not None and hasattr(win, "_show_downloads_after_starting"):
            win._show_downloads_after_starting()

    def on_download_clicked(self, btn=None):
        t_list = getattr(self, 'current_t_list', []) or []
        if not getattr(self, 'selected_torrent', None):
            if t_list:
                self.selected_torrent = t_list[0]
            else:
                if hasattr(self, 'progress_label') and self.progress_label:
                    self.progress_label.set_text(_("Please select a stream first."))
                return

        self._download_stream_item(self.selected_torrent)

    def _start_streaming(self, magnet, file_index):
        if not magnet: return
        playback_trace_step("streaming selected stream", begin_source="stream row click")
        self._note_stream_search_cut_off()
        if hasattr(self, 'stream_abort_event') and self.stream_abort_event:
            self.stream_abort_event.set()
        self._fetching_streams = False
        if hasattr(self, '_set_provider_spinner_active'):
            try: self._set_provider_spinner_active(False)
            except Exception: pass
        if self.window and hasattr(self.window, "_cancel_all_background_fetching"):
            self.window._cancel_all_background_fetching()
        
        media_title = self._playing_title()
        if self.media_type in ["series", "anime", "tv"] and not self.is_channel and getattr(self, "selected_season", None) is not None:
            try:
                s_int = int(self.selected_season)
                e_int = int(self.selected_episode)
                media_title = f"{media_title} (S{s_int:02d}E{e_int:02d})"
            except (ValueError, TypeError):
                media_title = f"{media_title} (S{self.selected_season}E{self.selected_episode})"
            
        from . import database
        primary_id = (
            getattr(self, "movie_details", {}).get("imdb_id")
            or getattr(self, "movie_details", {}).get("id")
            or self.movie_stub.get("imdb_id")
            or self.movie_stub.get("id")
        )
        season = getattr(self, "selected_season", None)
        episode = getattr(self, "selected_episode", None)
        st_obj = dict(self.selected_torrent) if getattr(self, "selected_torrent", None) else {
            "magnet": magnet,
            "url": magnet,
            "file_index": file_index,
            "title": media_title,
            "stream_title": media_title,
        }
        # Continue replays a stream the user picked by hand whatever its
        # resolution; an automatic pick only by the ranking rules.
        if getattr(self, "_stream_user_picked", False):
            st_obj["user_picked"] = True
        else:
            st_obj.pop("user_picked", None)
        # Check if the stream is a trailer (from Streailer, YouTube, or labeled as trailer)
        is_trailer = False
        if st_obj:
            if st_obj.get("ytId") or (st_obj.get("behaviorHints") or {}).get("bingeGroup") == "trailer":
                is_trailer = True
            if any("trailer" in str(a).lower() or "streailer" in str(a).lower() for a in st_obj.get("addon_names", [])):
                is_trailer = True
            if any(k in str(st_obj.get("title", "")).lower() or k in str(st_obj.get("name", "")).lower() or k in str(st_obj.get("stream_title", "")).lower() for k in ["🎬 trailer", "trailer"]):
                is_trailer = True
            if "youtube.com" in str(magnet).lower() or "youtu.be" in str(magnet).lower():
                is_trailer = True
            if is_youtube_full_video(st_obj):
                # A full movie or episode on YouTube (the YouTube plugin).
                is_trailer = False

        if not is_trailer:
            if getattr(self, "is_live", False) is not True:
                database.save_working_stream(primary_id, season, episode, st_obj)
            playback_trace("saved working stream (sync)")
            self.remembered_working_stream = st_obj

            if self.window:
                import time
                details = getattr(self, "movie_details", {}) or {}
                cover = details.get("medium_cover_image") or self.movie_stub.get("medium_cover_image") or details.get("poster") or self.movie_stub.get("poster")
                self.window._current_playing_item = {
                    "id": primary_id,
                    "imdb_id": primary_id,
                    "title": media_title,
                    "type": self.media_type,
                    "medium_cover_image": cover,
                    "season": season,
                    "episode": episode,
                    "magnet": magnet,
                    "file_index": file_index,
                    "stream_title": media_title,
                    "last_watched": int(time.time()),
                    "progress": 0.01,
                    "position": 0.0,
                    "selected_torrent": st_obj,
                    "is_trailer": False,
                }
                # Which plugin's catalog the card came from: reopened from
                # Continue Watching, the page asks that plugin first again.
                catalog_plugin_id = self.movie_stub.get("catalog_plugin_id") or details.get("catalog_plugin_id")
                if catalog_plugin_id:
                    self.window._current_playing_item["catalog_plugin_id"] = catalog_plugin_id
                # Clicking a stream row starts that title from the beginning;
                # do not carry a resume point from an earlier request.
                self.window._pending_seek_position = None
                self.window._request_seek_position = None
                self.window._stream_media_started = False
                database.save_continue_watching(self.window._current_playing_item)
                playback_trace("saved continue watching (sync)")
                self.update_continue_btn()
        elif self.window:
            self.window._current_playing_item = {
                "is_trailer": True,
                "title": media_title,
            }

        if magnet and is_player_page_url(magnet):
            if self.window:
                self.window._return_from_empty_player()
                self.window._show_toast(_("Web page streams cannot be played."))
            return

        if not (magnet.startswith("http://") or magnet.startswith("https://")):
            from . import api
            from .libtorrent_stream import info_hash_from_magnet
            hash_val = (self.selected_torrent.get("hash") or self.selected_torrent.get("infoHash")) if isinstance(getattr(self, "selected_torrent", None), dict) else None
            if not hash_val:
                hash_val = info_hash_from_magnet(magnet)
            sources = self.selected_torrent.get("sources") if isinstance(getattr(self, "selected_torrent", None), dict) else None
            if not magnet and hash_val:
                t_name = self.selected_torrent.get("filename") or self.selected_torrent.get("stream_title") or self.selected_torrent.get("name") or self.selected_torrent.get("title") or media_title or ""
                magnet = api.build_magnet(hash_val, t_name, sources=sources)
            elif magnet and sources:
                magnet = api.add_trackers_to_magnet(magnet, sources=sources)

        if magnet.startswith("http://") or magnet.startswith("https://"):
            if self.window:
                self.window.show_player_loading(_("Opening the stream"), media_title)
                imdb_id = (
                    getattr(self, "movie_details", {}).get("imdb_id")
                    or getattr(self, "movie_details", {}).get("id")
                    or self.movie_stub.get("imdb_id")
                    or self.movie_stub.get("id")
                )
                season = getattr(self, "selected_season", None)
                episode = getattr(self, "selected_episode", None)
                stream_subs = self.selected_torrent.get("subtitles") if hasattr(self, "selected_torrent") and isinstance(self.selected_torrent, dict) else None

                if not is_trailer and hasattr(self.window, "play_stream_with_failover"):
                    queue = [self.selected_torrent]
                    cand_pool = getattr(self, "torrent_list", []) or []
                    candidates = []
                    from . import api
                    m_title = getattr(self, "movie_details", {}).get("title") or getattr(self, "movie_stub", {}).get("title") or media_title
                    for t in cand_pool:
                        if t == self.selected_torrent or not t.get("is_http"):
                            continue
                        if season is not None and episode is not None:
                            if api.match_stream_to_episode(t, season, episode) == api.MATCH_MISMATCH:
                                continue
                        else:
                            if m_title and self._movie_verdict(t, m_title) == api.MATCH_MISMATCH:
                                continue
                        candidates.append(t)
                    queue.extend(candidates)
                    self.window.play_stream_with_failover(
                        queue,
                        initial_index=0,
                        title=media_title,
                        previous_page="details",
                        season=season,
                        episode=episode,
                        imdb_id=imdb_id,
                        media_type=self.media_type,
                        stream_subtitles=stream_subs,
                        title_lang=self._title_audio_language(),
                    )
                else:
                    if hasattr(self.window, "_pending_subtitle_request") or hasattr(self.window, "fetch_and_add_subtitles"):
                        self.window._pending_subtitle_request = {
                            "imdb_id": imdb_id,
                            "media_type": self.media_type,
                            "season": season,
                            "episode": episode,
                            "stream_subtitles": stream_subs,
                            "stream_title": media_title,
                        }
                        self.window._subtitles_configured_for_file = False
                    from . import api
                    headers = api.extract_stream_headers(self.selected_torrent, url=magnet)
                    self.window._play_stream(magnet, media_title, headers=headers)
        else:
            from . import player
            if self.window:
                self.window.show_player_loading(_("Fetching metadata..."), media_title)
                stream_subs = self.selected_torrent.get("subtitles") if hasattr(self, "selected_torrent") and isinstance(self.selected_torrent, dict) else None
                self.window._pending_subtitle_request = {
                    "imdb_id": self.movie_stub.get("id"),
                    "media_type": self.media_type,
                    "season": getattr(self, "selected_season", None),
                    "episode": getattr(self, "selected_episode", None),
                    "stream_subtitles": stream_subs,
                    "stream_title": media_title,
                }
                self.window._subtitles_configured_for_file = False
                
            def progress_callback(stats):
                url = stats.get("url") if isinstance(stats, dict) else None
                if url and self.window:
                    display_title = media_title
                    if isinstance(stats, dict) and stats.get("filePath"):
                        import os
                        display_title = os.path.basename(stats.get("filePath"))
                    if getattr(self.window, "_current_playing_item", None):
                        self.window._current_playing_item["stream_url"] = url
                    self.window._play_stream(url, display_title)
                    GLib.idle_add(self.update_continue_btn)
                elif isinstance(stats, dict):
                    status_msg = stats.get("status", _("Buffering..."))
                    if hasattr(self, 'progress_label') and self.progress_label:
                        self.progress_label.set_text(i18n.stream_status(status_msg))
                        
                    if self.window:
                        full_text = self.window.format_stream_stats(stats)
                        self.window.update_player_loading(full_text)
                        
            player.play_magnet(
                magnet,
                progress_callback=progress_callback,
                file_index=file_index,
                item_id=self.movie_stub.get("id"),
                media_type=self.media_type,
                season=getattr(self, "selected_season", None),
                episode=getattr(self, "selected_episode", None)
            )
