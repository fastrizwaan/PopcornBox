# window_subtitles.py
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

"""Subtitle discovery during playback: embedded tracks, HLS-extracted tracks, local and downloaded subtitles."""

import os
import gi
from gettext import gettext as _
from .utils import (
    logger,
    playback_trace,
)
from . import subtitle_sidecars, sync_debug
from concurrent.futures import Future
import threading
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib




def _embedded_subtitles_win():
    """True when a matching embedded track should be used instead of downloading.

    Embedded tracks always win when automatic downloads are off, so turning
    downloads off never leaves a video without its own subtitles.
    """
    from . import app_prefs
    return bool(app_prefs.get("subtitles_prefer_embedded") or not app_prefs.get("subtitles_auto_download"))

def _saved_external_applies(saved, track_list):
    """A saved subtitle file is used over the video's own subtitles only when
    the user picked it. Saves without the user flag came from automatic
    downloads (older versions saved those too) and only apply when the video
    has no subtitles of its own."""
    if saved.get("user"):
        return True
    return not any(t.get("type") == "sub" and not t.get("external") for t in (track_list or []))


class SubtitlesMixin:
    """Subtitle discovery during playback: embedded tracks, HLS-extracted tracks, local and downloaded subtitles."""

    def _on_track_list_for_subtitles(self, track_list):
        """Called when track-list updates in MPV. If a preferred embedded subtitle is found, select it immediately and prevent downloading."""
        if self._is_playing_trailer() or getattr(self.mpv, "idle_active", False) is True:
            return
        if getattr(self, "_user_selected_subtitle", False) is True or getattr(self, "_subtitles_configured_for_file", False) is True:
            return

        sub_pref = self._get_saved_subtitle_preference()
        if sub_pref:
            if sub_pref.get("disabled") or sub_pref.get("sub_visibility") == "no":
                try:
                    self.mpv.sid = "no"
                    self.mpv["sub-visibility"] = "no"
                except Exception:
                    pass
                self._subtitles_configured_for_file = True
                self._pending_subtitle_request = None
                return
            elif not sub_pref.get("is_external"):
                p_lang = (sub_pref.get("lang") or "").lower()
                p_title = (sub_pref.get("title") or "").lower()
                p_id = sub_pref.get("track_id")
                sub_tracks = [t for t in (track_list or []) if t.get("type") == "sub"]
                from . import api
                matched = None
                if p_lang and p_title:
                    matched = next((t for t in sub_tracks if api.languages_match(t.get("lang"), p_lang) and p_title in (t.get("title") or "").lower()), None)
                if not matched and p_lang and p_id is not None:
                    matched = next((t for t in sub_tracks if api.languages_match(t.get("lang"), p_lang) and int(t.get("id", -1)) == int(p_id)), None)
                if not matched and p_lang:
                    matched = next((t for t in sub_tracks if api.languages_match(t.get("lang"), p_lang)), None)
                if not matched and p_title:
                    matched = next((t for t in sub_tracks if p_title in (t.get("title") or "").lower()), None)
                if matched:
                    t_id = int(matched.get("id", 0))
                    try:
                        self.mpv.sid = t_id
                        self.mpv["sub-visibility"] = "yes"
                        self._subtitles_configured_for_file = True
                        self._cancel_external_subtitle_fetch()
                        logger.info(f"[SUBS] Preferred inbuilt subtitle track found via track-list: id={t_id}, title={matched.get('title')}, lang={matched.get('lang')}. Skipping external download.")
                        return
                    except Exception as e:
                        logger.debug(f"[SUBS] Failed to set MPV sid to {t_id}: {e}")

        saved_subtitle = self._get_saved_external_subtitle()
        if saved_subtitle and not _saved_external_applies(saved_subtitle, track_list):
            saved_subtitle = None
        if saved_subtitle:
            saved_path = str(saved_subtitle.get("path") or "")
            if saved_path.startswith(("http://", "https://")) or os.path.exists(saved_path):
                return
            self._clear_saved_external_subtitle()

        from . import api
        best_embedded = api.find_best_subtitle_track(track_list, only_embedded=True)
        if best_embedded and not _embedded_subtitles_win():
            # Preferences: download in preference to the embedded track.
            return
        if best_embedded:
            self._subtitles_configured_for_file = True
            self._cancel_external_subtitle_fetch()
            track_id = int(best_embedded.get("id", 0))
            is_sdh = api.is_sdh_track(best_embedded)
            logger.info(f"[SUBS] Preferred inbuilt subtitle track found via track-list: id={track_id}, title={best_embedded.get('title')}, lang={best_embedded.get('lang')}, sdh={is_sdh}. Skipping external download.")
            try:
                self.mpv.sid = track_id
                self.mpv["sub-visibility"] = "yes"
            except Exception as e:
                logger.error(f"[SUBS] Failed to set MPV sid to {track_id}: {e}")

    def _cancel_external_subtitle_fetch(self):
        self._subtitle_fetch_id = getattr(self, "_subtitle_fetch_id", 0) + 1
        self.pending_subtitles = []
        self._pending_subtitle_request = None

    def _apply_extracted_hls_subtitles(self, subtitles):
        if not subtitles or getattr(self, "_user_selected_subtitle", False) is True:
            return

        try:
            is_idle = bool(getattr(self.mpv, "idle_active", False))
        except Exception:
            is_idle = True

        if is_idle:
            req_id = getattr(self, "stream_request_id", 0)
            def _retry():
                if getattr(self, "stream_request_id", 0) == req_id:
                    self._apply_extracted_hls_subtitles(subtitles)
                return False
            GLib.timeout_add(200, _retry)
            return

        if getattr(self, "_mpv_file_loaded", None) is False:
            # A loadfile is in flight (e.g. the switch from the fast-start URL
            # to the proxy master). sub-add now would target the file being
            # replaced and fail; the file-loaded handler applies these
            # through _check_and_configure_subtitles instead.
            return

        # Check if user has disabled subtitles for this media
        sub_pref = self._get_saved_subtitle_preference()
        if sub_pref and (sub_pref.get("disabled") or sub_pref.get("sub_visibility") == "no"):
            try:
                self.mpv.sid = "no"
                self.mpv["sub-visibility"] = "no"
            except Exception:
                pass
            self._subtitles_configured_for_file = True
            self._cancel_external_subtitle_fetch()
            self._own_subtitles_added_for = getattr(self, "_file_load_seq", 0)
            for sub in subtitles:
                try:
                    self._add_remote_subtitle(sub["url"], "auto", sub.get("title") or "Subtitles", sub.get("lang") or "und")
                except Exception:
                    pass
            return

        from . import api
        best_track = None
        if sub_pref and sub_pref.get("lang"):
            p_lang = sub_pref.get("lang")
            best_track = next((s for s in subtitles if api.languages_match(s.get("lang"), p_lang)), None)

        if not best_track:
            best_track = api.find_best_subtitle_track(subtitles)

        if not best_track and subtitles:
            best_track = subtitles[0]

        applied_any = False
        results = []
        # The one to show is downloaded first.
        for sub in sorted(subtitles, key=lambda s: s != best_track):
            s_url = sub.get("url")
            s_title = sub.get("title") or _("Subtitles")
            s_lang = sub.get("lang") or "und"
            is_best = (sub == best_track)
            mode = "select" if is_best else "auto"
            try:
                sync_debug.log(f"sub-add {mode} HLS stream subtitle {s_title!r} lang={s_lang}")
                results.append(self._add_remote_subtitle(s_url, mode, s_title, s_lang))
                applied_any = True
                logger.info(f"[HLS] Injected extracted subtitle: {s_title} ({s_lang}) mode={mode} url={s_url}")
            except Exception as e:
                logger.warning(f"[HLS] Failed to inject extracted subtitle {s_url}: {e}")

        if applied_any:
            self._own_subtitles_added_for = getattr(self, "_file_load_seq", 0)
            self._search_subtitles_if_none_loads(results)
            self._subtitles_configured_for_file = True
            self._cancel_external_subtitle_fetch()
            try:
                self.mpv["sub-visibility"] = "yes"
            except Exception:
                pass

    def _add_remote_subtitle(self, url, mode, title, lang):
        """Add a subtitle from the web to what is playing now, once it is
        downloaded (see subtitle_files). Returns a Future that fails when it
        could not be loaded."""
        from . import subtitle_files
        outcome = Future()
        playing = (getattr(self, "stream_request_id", 0), getattr(self, "_file_load_seq", 0))

        def copy(result):
            error = result.exception()
            outcome.set_result(None) if error is None else outcome.set_exception(error)

        def add(path):
            if playing != (getattr(self, "stream_request_id", 0), getattr(self, "_file_load_seq", 0)):
                outcome.set_exception(RuntimeError("another stream is playing"))
                return False
            chosen = "auto" if mode == "select" and getattr(self, "_user_selected_subtitle", False) is True else mode
            try:
                self.mpv.command_async("sub-add", path, chosen, title, lang).add_done_callback(copy)
            except Exception as e:
                outcome.set_exception(e)
            return False

        def fetched(result):
            error = result.exception()
            if error is not None:
                logger.warning(f"[SUBS] Could not download the stream's subtitle {title} ({lang}): {error}")
                outcome.set_exception(error)
            else:
                GLib.idle_add(add, result.result())

        subtitle_files.fetch(url, getattr(self, "_stream_http_headers", None)).add_done_callback(fetched)
        return outcome

    def _search_subtitles_if_none_loads(self, results):
        """Go on to the usual subtitle search when every one of the stream's
        own subtitle files, being added in the background, fails to load."""
        pending = getattr(self, "_pending_subtitle_request", None)
        playing = (getattr(self, "stream_request_id", 0), getattr(self, "_file_load_seq", 0))
        lock = threading.Lock()
        left = [len(results)]

        def search():
            if playing != (getattr(self, "stream_request_id", 0), getattr(self, "_file_load_seq", 0)):
                return False
            logger.warning("[HLS] None of the stream's subtitles loaded; searching for others")
            self._extracted_hls_subtitles = []
            self._subtitles_configured_for_file = False
            self._pending_subtitle_request = pending
            self._check_and_configure_subtitles()
            return False

        def done(result):
            # On mpv's event thread.
            with lock:
                left[0] = -1 if result.exception() is None else left[0] - 1
                failed = left[0] == 0
            if failed:
                GLib.idle_add(search)

        for result in results:
            result.add_done_callback(done)

    def _saved_sidecar_applies(self):
        """Whether the subtitle saved with a download is shown: not when
        subtitles are off, another was picked, or the video's own are used."""
        chosen = self._get_saved_subtitle_preference() or {}
        if chosen.get("disabled") or chosen.get("sub_visibility") == "no":
            return False
        if (self._get_saved_external_subtitle() or {}).get("user"):
            return False
        from . import api
        tracks = getattr(self.mpv, "track_list", []) or []
        if chosen and not chosen.get("is_external") and api.has_embedded_subtitles(tracks):
            return False
        return not (_embedded_subtitles_win() and api.find_best_subtitle_track(tracks, only_embedded=True))

    def _apply_pending_local_subtitle(self):
        pending = getattr(self, "_pending_local_subtitle", None)
        if not pending:
            return False

        self._pending_local_subtitle = None
        expected_media, subtitle_path = pending
        current_media = str(getattr(self.mpv, "path", "") or "")
        if current_media != expected_media:
            logger.info(f"[SUBS] Skipping torrent sidecar for a different loaded file: {current_media}")
            return False
        if not os.path.isfile(subtitle_path):
            logger.info(f"[SUBS] Torrent sidecar is missing: {subtitle_path}")
            return False

        language = subtitle_sidecars.language_of(subtitle_path)
        if language and not self._saved_sidecar_applies():
            return False
        language = language or "und"
        try:
            # mpv finds a file named like the video by itself.
            there = next((t for t in self.mpv.track_list or [] if t.get("type") == "sub" and os.path.abspath(
                str(t.get("external-filename") or "")) == os.path.abspath(subtitle_path)), None)
            if there:
                self.mpv.sid = int(there["id"])
                self.mpv["sub-visibility"] = "yes"
                self._pending_subtitle_request = None
                self._subtitles_configured_for_file = True
                return True
            self._apply_external_subtitle(
                subtitle_path,
                lang=language,
                title=os.path.basename(subtitle_path),
                remember=False,
            )
            self._pending_subtitle_request = None
            self._subtitles_configured_for_file = True
            logger.info(f"[SUBS] Loaded torrent sidecar: {subtitle_path}")
            return True
        except Exception as e:
            logger.warning(f"[SUBS] Could not load torrent sidecar {subtitle_path}: {e}")
            return False

    def _check_and_configure_subtitles(self):
        """Called on file-loaded event. Checks embedded subtitles; selects preferred (dialogue > SDH); only downloads if no embedded subtitles exist."""
        if getattr(self, "_user_selected_subtitle", False) is True or getattr(self, "_subtitles_configured_for_file", False) is True:
            return
        if self._is_playing_trailer() or getattr(self.mpv, "idle_active", False):
            return
        if getattr(self, "_mpv_file_loaded", None) is False:
            logger.debug("[SUBS] File not loaded in MPV yet; deferring subtitle configuration until file-loaded.")
            return

        if getattr(self, "_extracted_hls_subtitles", None):
            self._apply_extracted_hls_subtitles(self._extracted_hls_subtitles)
            return

        if getattr(self, "_hls_prep_url", None):
            logger.info("[SUBS] HLS manifest preparation in progress; deferring subtitle configuration.")
            return

        sub_pref = self._get_saved_subtitle_preference()
        if sub_pref:
            if sub_pref.get("disabled") or sub_pref.get("sub_visibility") == "no":
                try:
                    self.mpv.sid = "no"
                    self.mpv["sub-visibility"] = "no"
                except Exception:
                    pass
                self._subtitles_configured_for_file = True
                self._pending_subtitle_request = None
                logger.info("[SUBS] User disabled subtitles for this media; skipping subtitle download and display.")
                return

        saved_subtitle = self._get_saved_external_subtitle()
        if saved_subtitle and not _saved_external_applies(saved_subtitle, getattr(self.mpv, "track_list", []) or []):
            logger.info("[SUBS] Ignoring an automatically saved subtitle file: the video has its own subtitles")
            sync_debug.log("saved subtitle file ignored: not a user choice and the video has inbuilt subtitles")
            saved_subtitle = None
        if saved_subtitle and not saved_subtitle.get("user"):
            # An automatic save was made for whichever source played then;
            # another source may be another edit. Only reuse it if it fits
            # this one, else download and pick the best-fitting file.
            from . import subtitle_fit
            duration = self._subtitle_video_duration()
            timeline = subtitle_fit.subtitle_timeline(str(saved_subtitle.get("path") or ""))
            if duration and timeline and timeline.get("cues") and not subtitle_fit.fits(timeline, duration):
                sync_debug.log(f"saved subtitle file ignored: last line {timeline['last']:.1f}s does not fit "
                               f"this video ({duration:.1f}s)")
                saved_subtitle = None
        if saved_subtitle:
            saved_path = str(saved_subtitle.get("path") or "")
            if saved_path.startswith(("http://", "https://")) or os.path.exists(saved_path):
                sync_debug.log(f"re-applying saved subtitle file (user choice={bool(saved_subtitle.get('user'))}): {saved_path}")
                try:
                    self._apply_external_subtitle(
                        saved_path,
                        lang=saved_subtitle.get("lang"),
                        title=saved_subtitle.get("title"),
                        remember=False,
                    )
                    self._pending_subtitle_request = None
                    self._subtitles_configured_for_file = True
                    logger.info(f"[SUBS] Reused saved external subtitle: {saved_path}")
                    return
                except Exception as e:
                    err_str = str(e)
                    if "-12" in err_str or "error running mpv command" in err_str.lower():
                        # MPV isn't ready for sub-add yet; defer injection rather than re-downloading.
                        self.pending_subtitles = [(saved_path, str(saved_subtitle.get("lang") or "und"), True)]
                        self._pending_subtitle_request = None
                        self._try_add_pending_subtitles()
                        return
                    logger.warning(f"[SUBS] Could not reuse saved external subtitle {saved_path}: {e}")
            else:
                logger.info(f"[SUBS] Saved subtitle file is missing: {saved_path}")
                self._clear_saved_external_subtitle()

        tracks = getattr(self.mpv, "track_list", []) or []
        from . import api
        if sub_pref and not sub_pref.get("is_external"):
            p_lang = (sub_pref.get("lang") or "").lower()
            p_title = (sub_pref.get("title") or "").lower()
            p_id = sub_pref.get("track_id")
            sub_tracks = [t for t in tracks if t.get("type") == "sub"]
            matched = None
            if p_lang and p_title:
                matched = next((t for t in sub_tracks if api.languages_match(t.get("lang"), p_lang) and p_title in (t.get("title") or "").lower()), None)
            if not matched and p_lang and p_id is not None:
                matched = next((t for t in sub_tracks if api.languages_match(t.get("lang"), p_lang) and int(t.get("id", -1)) == int(p_id)), None)
            if not matched and p_lang:
                matched = next((t for t in sub_tracks if api.languages_match(t.get("lang"), p_lang)), None)
            if not matched and p_title:
                matched = next((t for t in sub_tracks if p_title in (t.get("title") or "").lower()), None)
            if matched:
                t_id = int(matched.get("id", 0))
                try:
                    self.mpv.sid = t_id
                    self.mpv["sub-visibility"] = "yes"
                    self._subtitles_configured_for_file = True
                    self._pending_subtitle_request = None
                    logger.info(f"[SUBS] Restored preferred embedded subtitle track on file-loaded: id={t_id}, lang={matched.get('lang')}, title={matched.get('title')}")
                    return
                except Exception as e:
                    logger.debug(f"[SUBS] Failed to set MPV sid to {t_id}: {e}")

        best_embedded = api.find_best_subtitle_track(tracks, only_embedded=True)

        if best_embedded and _embedded_subtitles_win():
            self._subtitles_configured_for_file = True
            self._pending_subtitle_request = None  # Do NOT download!
            track_id = int(best_embedded.get("id", 0))
            is_sdh = api.is_sdh_track(best_embedded)
            logger.info(f"[SUBS] Preferred inbuilt subtitle track found on file-loaded: id={track_id}, title={best_embedded.get('title')}, lang={best_embedded.get('lang')}, sdh={is_sdh}. Skipping external download.")
            try:
                self.mpv.sid = track_id
                self.mpv["sub-visibility"] = "yes"
            except Exception as e:
                logger.error(f"[SUBS] Failed to set MPV sid to {track_id}: {e}")
            return

        has_embedded = api.has_embedded_subtitles(tracks)
        if has_embedded:
            logger.info("[SUBS] Embedded subtitles exist in container but none matched language preferences.")
        else:
            logger.info("[SUBS] No embedded subtitles found in media.")

        from . import app_prefs
        if not app_prefs.get("subtitles_auto_download"):
            self._pending_subtitle_request = None
            logger.info("[SUBS] Automatic subtitle download is off in Preferences.")
            return

        # Download external subtitles ONLY when there are no suitable embedded subtitles
        if getattr(self, "_pending_subtitle_request", None):
            req = self._pending_subtitle_request
            self._pending_subtitle_request = None
            logger.info(f"[SUBS] Downloading external subtitles (has_embedded={has_embedded})...")
            self.fetch_and_add_subtitles(**req)
        elif getattr(self, "_current_playing_item", None):
            item = self._current_playing_item
            imdb_id = item.get("imdb_id") or item.get("id")
            if imdb_id and not item.get("is_trailer"):
                logger.info(f"[SUBS] Downloading external subtitles for item={imdb_id} (has_embedded={has_embedded})...")
                stream_subs = item.get("selected_torrent", {}).get("subtitles") if isinstance(item.get("selected_torrent"), dict) else None
                self.fetch_and_add_subtitles(
                    imdb_id,
                    item.get("type", "movie"),
                    item.get("season"),
                    item.get("episode"),
                    stream_subtitles=stream_subs,
                    stream_title=item.get("stream_title") or item.get("title")
                )

    @staticmethod
    def _subtitle_cache_key(imdb_id, media_type, season, episode):
        return (str(imdb_id or ""), str(media_type or ""), season, episode)

    def _list_subtitles_blocking(self, imdb_id, media_type, season, episode, stream_subtitles=None, stream_title=None):
        """Ranked subtitle candidates for the title (worker thread; the list
        is cached by api.get_subtitles). Returns (subs, name_for_files)."""
        import re
        from . import api
        # Parse season/episode from stream title if not provided
        parse_target = str(stream_title or "")
        if (season is None or episode is None) and parse_target:
            m = re.search(r'[sS](\d+)[eE](\d+)', parse_target)
            if m:
                if season is None: season = int(m.group(1))
                if episode is None: episode = int(m.group(2))
                media_type = "series"
            else:
                m2 = re.search(r'(\d+)x(\d+)', parse_target)
                if m2:
                    if season is None: season = int(m2.group(1))
                    if episode is None: episode = int(m2.group(2))
                    media_type = "series"

        # Extract clean title for Cinemeta search fallback
        extracted_title = None
        if stream_title and not (imdb_id and str(imdb_id).startswith("tt")):
            t_clean = re.sub(r'[\(\[\{].*?[\)\]\}]', '', stream_title)
            t_clean = re.sub(r'[sS]\d+[eE]\d+.*', '', t_clean)
            t_clean = re.sub(r'\b\d{3,4}p\b.*', '', t_clean)
            t_clean = t_clean.replace(".", " ").replace("_", " ").strip()
            if t_clean:
                extracted_title = t_clean

        logger.info(f"[SUBS] Starting subtitle fetch: imdb_id={imdb_id}, media_type={media_type}, S{season}E{episode}, title={extracted_title}")
        try:
            subs = api.get_subtitles(
                imdb_id, media_type, season, episode,
                stream_subtitles=stream_subtitles, title=extracted_title,
            ) or []
        except Exception as e:
            logger.error(f"[SUBS] Exception in get_subtitles: {e}")
            subs = []
        name = str(imdb_id or extracted_title or 'sub').replace(":", "_").replace("/", "_").replace(" ", "_")
        return subs, name

    def _download_one_subtitle(self, s, name, tag):
        """Download one candidate (worker thread) and record its metadata.
        Returns the local path or None."""
        import time
        from . import api
        url = s.get("url")
        lang = s.get("lang") or "und"
        if not url:
            return None
        path = api.download_subtitle(url, f"{name}_{int(time.time())}_{tag}_{lang}.srt")
        if not path:
            logger.warning(f"[SUBS] Failed to download subtitle {tag}: {url}")
            return None
        fps = s.get("fps") or s.get("MovieFPS") or s.get("movieFps")
        if not fps and s.get("fpsMilli"):
            fps = s["fpsMilli"] / 1000
        if not isinstance(getattr(self, "_subtitle_meta", None), dict):
            self._subtitle_meta = {}
        self._subtitle_meta[path] = {
            "fps": fps,
            "release": s.get("movieReleaseName") or s.get("SubFileName") or s.get("subtitleFileName") or s.get("title"),
            "source": s.get("_source") or url,
            "url": url,
        }
        sync_debug.log(f"subtitle downloaded {tag} lang={lang} fps={fps or 'unknown'} -> {path}")
        logger.info(f"[SUBS] Downloaded subtitle {tag}: {lang} -> {path}")
        return path

    def _download_subtitles_blocking(self, imdb_id, media_type, season, episode, stream_subtitles=None, stream_title=None, fetch_id=None):
        """Search and download subtitles (worker thread). Returns a list of
        (path, lang, select_first) or [] when none were found or downloaded."""
        from . import app_prefs
        subs, name = self._list_subtitles_blocking(
            imdb_id, media_type, season, episode, stream_subtitles=stream_subtitles, stream_title=stream_title)
        if not subs:
            logger.info(f"[SUBS] No external subtitles found for imdb_id={imdb_id}")
            return []

        logger.info(f"[SUBS] Found {len(subs)} subtitle(s), downloading...")
        # get_subtitles() returns every release matching the preferred
        # languages, often dozens of near-identical tracks. Downloading all of
        # them on each playback hammers the subtitle host; the list is already
        # ranked, so a few gives mpv usable choices.
        files = []
        for idx, s in enumerate(subs[:app_prefs.get("subtitles_download_count")]):
            if fetch_id is not None and fetch_id != getattr(self, "_subtitle_fetch_id", None):
                return files
            path = self._download_one_subtitle(s, name, f"#{idx}")
            if path:
                # Select the first track that actually downloaded; an earlier
                # preferred-language download may fail.
                files.append((path, s.get("lang") or "und", not files))
        if not files:
            logger.warning(f"[SUBS] Subtitle download failed for imdb_id={imdb_id}")
        return files

    def _prefetch_external_subtitles(self, req):
        """Start the subtitle search and download while the stream connects.

        Whether external subtitles are used is only known at file-loaded
        (embedded tracks may win), but the search and download take seconds,
        so starting them then left the first minutes without subtitles. The
        result goes to the session cache that fetch_and_add_subtitles reads."""
        from . import app_prefs
        if not isinstance(req, dict) or not app_prefs.get("subtitles_auto_download"):
            return
        key = self._subtitle_cache_key(req.get("imdb_id"), req.get("media_type"), req.get("season"), req.get("episode"))
        cache = getattr(self, "_session_downloaded_subtitles", None)
        if isinstance(cache, dict) and any(p and os.path.exists(p) for p, _l, _s in cache.get(key, [])):
            return
        current = getattr(self, "_subtitle_prefetch", None)
        if current and current["key"] == key and not current["done"].is_set():
            return
        prefetch = {"key": key, "done": threading.Event(), "files": []}
        self._subtitle_prefetch = prefetch
        playback_trace("subtitle prefetch started")

        def worker():
            try:
                prefetch["files"] = self._download_subtitles_blocking(
                    req.get("imdb_id"), req.get("media_type"), req.get("season"), req.get("episode"),
                    stream_subtitles=req.get("stream_subtitles"), stream_title=req.get("stream_title"))
            except Exception as e:
                logger.warning(f"[SUBS] Subtitle prefetch failed: {e}")
            finally:
                prefetch["done"].set()
            playback_trace("subtitle prefetch done", f"{len(prefetch['files'])} file(s)")
            if prefetch["files"]:
                def store():
                    if not isinstance(getattr(self, "_session_downloaded_subtitles", None), dict):
                        self._session_downloaded_subtitles = {}
                    self._session_downloaded_subtitles.setdefault(key, list(prefetch["files"]))
                    return False
                GLib.idle_add(store)

        threading.Thread(target=worker, daemon=True, name="SubtitlePrefetch").start()

    def fetch_and_add_subtitles(self, imdb_id, media_type, season, episode, stream_subtitles=None, stream_title=None):
        """Fetch subtitles in a background thread and inject them into MPV when ready."""
        self.pending_subtitles = []
        sub_cache_key = self._subtitle_cache_key(imdb_id, media_type, season, episode)
        # What the fitting-subtitle search lists candidates for.
        self._active_subtitle_request = {
            "key": sub_cache_key, "imdb_id": imdb_id, "media_type": media_type, "season": season,
            "episode": episode, "stream_subtitles": stream_subtitles, "stream_title": stream_title,
        }
        sess_sub_cache = getattr(self, "_session_downloaded_subtitles", None)
        if isinstance(sess_sub_cache, dict) and sub_cache_key in sess_sub_cache:
            cached_files = [(p, l, sel) for p, l, sel in sess_sub_cache[sub_cache_key] if p and os.path.exists(p)]
            if cached_files:
                self.pending_subtitles = cached_files
                self._try_add_pending_subtitles()
                return
        self._subtitle_fetch_id = getattr(self, '_subtitle_fetch_id', 0) + 1
        current_fetch_id = self._subtitle_fetch_id
        prefetch = getattr(self, "_subtitle_prefetch", None)
        if not prefetch or prefetch["key"] != sub_cache_key:
            prefetch = None

        def fetch():
            if prefetch is not None:
                # Started with the stream; use its result instead of a second download.
                prefetch["done"].wait(120)
                files = list(prefetch["files"])
            else:
                files = self._download_subtitles_blocking(
                    imdb_id, media_type, season, episode,
                    stream_subtitles=stream_subtitles, stream_title=stream_title,
                    fetch_id=current_fetch_id)

            def apply():
                if current_fetch_id != self._subtitle_fetch_id:
                    return False
                if files:
                    if not isinstance(getattr(self, "_session_downloaded_subtitles", None), dict):
                        self._session_downloaded_subtitles = {}
                    self._session_downloaded_subtitles[sub_cache_key] = list(files)
                    self.pending_subtitles = list(files)
                    self._try_add_pending_subtitles()
                else:
                    self._fallback_to_embedded_subtitle()
                return False
            GLib.idle_add(apply)

        threading.Thread(target=fetch, daemon=True).start()

    def _fallback_to_embedded_subtitle(self):
        """No external subtitle could be used: show an embedded track if any."""
        if getattr(self, "_user_selected_subtitle", False):
            return
        if getattr(self.mpv, "idle_active", False):
            return
        cur_sid = getattr(self.mpv, "sid", None)
        if cur_sid not in ("no", 0, None, False):
            return
        tracks = getattr(self.mpv, "track_list", []) or []
        from . import api
        best = api.find_best_subtitle_track(tracks, only_embedded=True)
        if not best:
            sub_tracks = [t for t in tracks if t.get("type") == "sub"]
            if sub_tracks:
                best = next((t for t in sub_tracks if not t.get("forced")), sub_tracks[0])
        if best:
            t_id = int(best.get("id", 0))
            try:
                self.mpv.sid = t_id
                self.mpv["sub-visibility"] = "yes"
                self._subtitles_configured_for_file = True
                logger.info(f"[SUBS] Fallback to embedded subtitle track id={t_id} ({best.get('lang')})")
                sync_debug.log(f"no usable download: falling back to inbuilt subtitle sid={t_id}")
            except Exception as e:
                logger.debug(f"[SUBS] Failed to set fallback sid {t_id}: {e}")

    def _subtitle_video_duration(self):
        """Full length of the playing video. A sliced HLS start reports only
        the remainder to mpv, so the proxy's total wins there."""
        total = getattr(self, "_hls_total_duration", None) if getattr(self, "_is_hls_proxy_active", False) else None
        if total and total > 0:
            return float(total)
        try:
            duration = self.mpv.duration
            return float(duration) if duration and duration > 0 else None
        except Exception:
            return None

    def _choose_fitting_subtitle(self, files):
        """Index in files ([(path, lang, select)]) of the subtitle whose
        timeline best fits the video, among those in the same language as the
        top-ranked one; None to keep the ranking (no duration or timelines).
        Warns once per file when even the best one does not fit."""
        from . import subtitle_fit
        from .media_languages import languages_match
        duration = self._subtitle_video_duration()
        if not files or not duration:
            return None
        primary = next((f for f in files if f[2]), files[0])
        candidates = [(i, f[0]) for i, f in enumerate(files)
                      if i == files.index(primary) or languages_match(f[1], primary[1])]
        best, good_fit, timelines = subtitle_fit.pick_best_fit(candidates, duration)
        for i, path in candidates:
            tl = timelines.get(i) or {}
            sync_debug.log(f"subtitle fit #{i} last line={tl.get('last', '-')}s video={duration:.1f}s "
                           f"score={subtitle_fit.fit_score(tl, duration)} {'<- chosen' if i == best else ''} "
                           f"{os.path.basename(str(path))}")
        if best is not None and not good_fit:
            # Nothing fits: a "least bad" file is no better (often a
            # truncated one), so keep the provider ranking for now and look
            # for a release that fits this video.
            self._start_fitting_subtitle_search(files, primary[1], duration)
            return None
        return best

    # At most this many extra downloads per video while searching for a
    # subtitle that fits; the candidate list holds every release.
    FIT_SEARCH_MAX_DOWNLOADS = 3

    def _start_fitting_subtitle_search(self, files, lang, duration):
        """No downloaded subtitle fits this video (another source is often
        another edit): download further candidates in the background, in
        ranking order, until one fits, then switch to it. Once per file."""
        import hashlib
        from . import subtitle_fit
        from .media_languages import languages_match
        req = getattr(self, "_active_subtitle_request", None)
        seq = getattr(self, "_file_load_seq", None)
        if not req or getattr(self, "_fit_search_seq", None) == seq:
            return
        self._fit_search_seq = seq
        known_paths = [f[0] for f in files]
        sync_debug.log(f"no downloaded subtitle fits this video ({duration:.1f}s): searching other releases")
        playback_trace("subtitle fit search started")

        def digest(path):
            try:
                with open(path, "rb") as fh:
                    return hashlib.md5(fh.read()).hexdigest()
            except OSError:
                return None

        def worker():
            found = None
            tried = 0
            try:
                subs, name = self._list_subtitles_blocking(
                    req["imdb_id"], req["media_type"], req["season"], req["episode"],
                    stream_subtitles=req.get("stream_subtitles"), stream_title=req.get("stream_title"))
                meta = dict(getattr(self, "_subtitle_meta", None) or {})
                done_urls = {m.get("url") for m in meta.values() if m.get("url")}
                seen = {d for d in map(digest, known_paths) if d}
                for s in subs:
                    if tried >= self.FIT_SEARCH_MAX_DOWNLOADS or seq != getattr(self, "_file_load_seq", None):
                        break
                    url = s.get("url")
                    if not url or url in done_urls or not languages_match(s.get("lang") or "und", lang):
                        continue
                    done_urls.add(url)
                    tried += 1
                    path = self._download_one_subtitle(s, name, f"fit{tried}")
                    if not path:
                        continue
                    d = digest(path)
                    if d in seen:
                        continue  # the same file under another listing
                    seen.add(d)
                    timeline = subtitle_fit.subtitle_timeline(path)
                    sync_debug.log(f"fit search {tried}: last line={(timeline or {}).get('last', '-')}s "
                                   f"video={duration:.1f}s fits={subtitle_fit.fits(timeline, duration)}")
                    if subtitle_fit.fits(timeline, duration):
                        found = (path, s.get("lang") or lang)
                        break
            except Exception as e:
                logger.warning(f"[SUBS] Fitting subtitle search failed: {e}")
            GLib.idle_add(apply, found, tried)

        def apply(found, tried):
            if seq != getattr(self, "_file_load_seq", None):
                return False  # another file is playing now
            playback_trace("subtitle fit search done", f"found={bool(found)} downloads={tried}")
            if not found:
                sync_debug.log(f"fit search: none of {tried} more release(s) fits")
                self._warn_subtitle_mismatch()
                return False
            path, flang = found
            cache = getattr(self, "_session_downloaded_subtitles", None)
            if isinstance(cache, dict):
                cache.setdefault(req["key"], []).append((path, flang, False))
            try:
                tracks = getattr(self.mpv, "track_list", []) or []
                showing = next((t for t in tracks if t.get("type") == "sub" and t.get("selected")), None)
                keep_current = (
                    getattr(self, "_user_selected_subtitle", False) is True
                    or showing is None              # subtitles off
                    or getattr(self, "_autosync_matched_seq", None) == seq  # synced meanwhile
                    or not showing.get("external")  # never replace the video's own subtitles
                )
                if keep_current:
                    # Only offer it in the menu.
                    self.mpv.command("sub-add", path, "auto", f"External ({flang}, fits video)", flang)
                else:
                    self._apply_external_subtitle(path, lang=flang, title=_("External ({language}, fits video)").format(language=flang), remember=False)
                    self._show_toast(_("Switched to subtitles made for this version of the video"))
                sync_debug.log(f"fit search: using {path}")
            except Exception as e:
                logger.warning(f"[SUBS] Could not add the fitting subtitle: {e}")
            return False

        threading.Thread(target=worker, daemon=True, name="SubtitleFitSearch").start()

    def _warn_subtitle_mismatch(self):
        seq = getattr(self, "_file_load_seq", None)
        if seq in (getattr(self, "_subtitle_mismatch_warned_seq", None), getattr(self, "_autosync_matched_seq", None)):
            return
        self._subtitle_mismatch_warned_seq = seq
        sync_debug.log("no downloaded subtitle fits this video's length: made for another version")
        try:
            self._show_toast(_("Subtitles may be out of sync: they were made for another version of this video"))
        except Exception:
            pass

    def _try_add_pending_subtitles(self, retry_count: int = 0):
        """Try to inject pending subtitles into MPV. Retries via timer if MPV isn't ready."""
        if not hasattr(self, 'pending_subtitles') or not self.pending_subtitles:
            return
            
        try:
            is_idle = bool(getattr(self.mpv, "idle_active", False))
        except Exception:
            is_idle = True

        if is_idle or getattr(self, "_mpv_file_loaded", None) is False:
            if retry_count < 20:
                logger.debug("[SUBS] MPV not ready for sub-add (idle=%s, file_loaded=%s), scheduling retry", is_idle, getattr(self, "_mpv_file_loaded", None))
                def _retry():
                    self._try_add_pending_subtitles(retry_count + 1)
                    return False
                GLib.timeout_add(400, _retry)
            return
            
        try:
            added_count = 0
            cur_sid = getattr(self.mpv, "sid", None)
            has_active_sub = (cur_sid is not None and cur_sid not in ("no", False, 0))
            sub_pref = self._get_saved_subtitle_preference()
            user_disabled = bool(sub_pref and (sub_pref.get("disabled") or sub_pref.get("sub_visibility") == "no"))

            files = list(self.pending_subtitles)
            fit_index = self._choose_fitting_subtitle(files)
            for idx, (path, lang, select) in enumerate(files):
                if fit_index is not None:
                    select = idx == fit_index
                should_select = (select and not has_active_sub and not user_disabled and not getattr(self, "_user_selected_subtitle", False))
                mode = "select" if should_select else "auto"
                if should_select:
                    self._apply_external_subtitle(path, lang=lang, title=_("External ({language})").format(language=lang), remember=False)
                    self._subtitles_configured_for_file = True
                else:
                    sync_debug.log(f"sub-add {mode} downloaded subtitle lang={lang} (an active subtitle stays: {has_active_sub})")
                    self.mpv.command("sub-add", path, mode, _("External ({language})").format(language=lang), lang)
                added_count += 1
                logger.info(f"[SUBS] Injected subtitle into MPV: {lang} ({mode}) -> {path}")
            self.pending_subtitles.clear()
            if added_count > 0:
                logger.info(f"[SUBS] Subtitles loaded ({added_count})")
                playback_trace("external subtitles added", str(added_count))
                if hasattr(self, "_sync_mpv_sub_delay"):
                    self._sync_mpv_sub_delay()
                if not user_disabled:
                    try:
                        self.mpv["sub-visibility"] = "yes"
                    except Exception:
                        pass
        except Exception as e:
            if ("-12" in str(e) or "error running mpv command" in str(e).lower()) and retry_count < 8:
                def _retry_err():
                    self._try_add_pending_subtitles(retry_count + 1)
                    return False
                GLib.timeout_add(350, _retry_err)
                return
            logger.error(f"[SUBS] Failed to add pending subtitles: {e}")
