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
from .utils import (
    logger,
    playback_trace,
)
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
            for sub in subtitles:
                try:
                    self.mpv.command("sub-add", sub["url"], "auto", sub.get("title") or "Subtitles", sub.get("lang") or "und")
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
        for sub in subtitles:
            s_url = sub.get("url")
            s_title = sub.get("title") or "Subtitles"
            s_lang = sub.get("lang") or "und"
            is_best = (sub == best_track)
            mode = "select" if is_best else "auto"
            try:
                self.mpv.command("sub-add", s_url, mode, s_title, s_lang)
                applied_any = True
                logger.info(f"[HLS] Injected extracted subtitle: {s_title} ({s_lang}) mode={mode} url={s_url}")
            except Exception as e:
                logger.warning(f"[HLS] Failed to inject extracted subtitle {s_url}: {e}")

        if applied_any:
            self._subtitles_configured_for_file = True
            self._cancel_external_subtitle_fetch()
            try:
                self.mpv["sub-visibility"] = "yes"
            except Exception:
                pass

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

        language = "eng" if subtitle_path.casefold().endswith(".eng.srt") else "und"
        try:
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
        if saved_subtitle:
            saved_path = str(saved_subtitle.get("path") or "")
            if saved_path.startswith(("http://", "https://")) or os.path.exists(saved_path):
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

    def _download_subtitles_blocking(self, imdb_id, media_type, season, episode, stream_subtitles=None, stream_title=None, fetch_id=None):
        """Search and download subtitles (worker thread). Returns a list of
        (path, lang, select_first) or [] when none were found or downloaded."""
        import re
        import time
        from . import api, app_prefs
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
            )
        except Exception as e:
            logger.error(f"[SUBS] Exception in get_subtitles: {e}")
            return []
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
            url = s.get("url")
            lang = s.get("lang") or "und"
            if not url:
                continue
            clean_id = str(imdb_id or extracted_title or 'sub').replace(":", "_").replace("/", "_").replace(" ", "_")
            filename = f"{clean_id}_{int(time.time())}_{idx}_{lang}.srt"
            path = api.download_subtitle(url, filename)
            if path:
                logger.info(f"[SUBS] Downloaded subtitle #{idx}: {lang} -> {path}")
                # Select the first track that actually downloaded; an earlier
                # preferred-language download may fail.
                files.append((path, lang, not files))
            else:
                logger.warning(f"[SUBS] Failed to download subtitle #{idx}: {url}")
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
            except Exception as e:
                logger.debug(f"[SUBS] Failed to set fallback sid {t_id}: {e}")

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

            for path, lang, select in list(self.pending_subtitles):
                should_select = (select and not has_active_sub and not user_disabled and not getattr(self, "_user_selected_subtitle", False))
                mode = "select" if should_select else "auto"
                if should_select:
                    self._apply_external_subtitle(path, lang=lang, title=f"External ({lang})", remember=True)
                    self._subtitles_configured_for_file = True
                else:
                    self.mpv.command("sub-add", path, mode, f"External ({lang})", lang)
                added_count += 1
                logger.info(f"[SUBS] Injected subtitle into MPV: {lang} ({mode}) -> {path}")
            self.pending_subtitles.clear()
            if added_count > 0:
                logger.info(f"[SUBS] Subtitles loaded ({added_count})")
                playback_trace("external subtitles added", str(added_count))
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
