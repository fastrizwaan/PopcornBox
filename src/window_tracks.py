# window_tracks.py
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

"""Audio and subtitle tracks: remembered preferences, external subtitle files, subtitle delay and audio-track switching."""

import os
import gi
import mpv
import ctypes
from gettext import gettext as _
from .utils import (
    logger,
    idle_add_once,
    playback_trace,
)
import threading
from . import api
from . import i18n
from . import seek_proxy
from . import sync_debug
from .subtitle_files import is_from_stream, is_remote, is_synced_copy, unsynced
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib

# Resuming further in than this on a host that ignores HTTP Range tries the
# next queued stream instead of downloading everything up to that point.
DEEP_RESUME_SECONDS = 60
RANGE_IGNORING_HOSTS_KEY = "range_ignoring_hosts"


def _host(url):
    import urllib.parse
    try:
        return (urllib.parse.urlsplit(url).netloc or "").lower()
    except Exception:
        return ""


def remember_range_ignoring_host(url):
    """Note a host that ignores HTTP Range (kept across restarts)."""
    from . import database
    host = _host(url)
    if not host:
        return
    hosts = list(database.get_setting(RANGE_IGNORING_HOSTS_KEY, []) or [])
    if host not in hosts:
        database.set_setting(RANGE_IGNORING_HOSTS_KEY, (hosts + [host])[-50:])


def is_range_ignoring_url(url):
    from . import database
    host = _host(url) if isinstance(url, str) else ""
    return bool(host) and host in (database.get_setting(RANGE_IGNORING_HOSTS_KEY, []) or [])


def order_for_deep_resume(queue, start):
    """For a resume past DEEP_RESUME_SECONDS, streams on hosts known to ignore
    Range go after the others (order otherwise unchanged)."""
    if not start or start <= DEEP_RESUME_SECONDS:
        return list(queue)

    def url_of(s):
        return (s.get("url") or s.get("magnet") or "") if isinstance(s, dict) else ""
    slow = [s for s in queue if is_range_ignoring_url(url_of(s))]
    if not slow or len(slow) == len(queue):
        return list(queue)
    return [s for s in queue if s not in slow] + slow


def _subtitles_enabled():
    """Preferences > Subtitles > Show Subtitles (on by default)."""
    try:
        from . import app_prefs
        return bool(app_prefs.get("subtitles_enabled"))
    except Exception:
        return True


class TracksMixin:
    """Audio and subtitle tracks: remembered preferences, external subtitle files, subtitle delay and audio-track switching."""

    def _playback_preference_keys(self, item=None, prefix="", item_context=None):
        target_item = item if item is not None else item_context
        target_item = target_item if isinstance(target_item, dict) else getattr(self, "_current_playing_item", None)
        if not isinstance(target_item, dict):
            return []
        item_ids = [target_item.get("imdb_id"), target_item.get("id"), target_item.get("item_id"), target_item.get("tmdb_id")]
        aliases = target_item.get("alias_ids")
        if isinstance(aliases, (list, tuple, set)):
            item_ids.extend(aliases)
        season = target_item.get("season")
        episode = target_item.get("episode")
        suffix = f"_{season if season is not None else ''}_{episode if episode is not None else ''}"
        keys = []
        for item_id in item_ids:
            if not item_id:
                continue
            raw_id = str(item_id).strip()
            for candidate_id in (raw_id, raw_id.split(":", 1)[-1] if raw_id.startswith("cinemeta:") else None):
                if candidate_id:
                    key = f"{prefix}{candidate_id}{suffix}"
                    if key not in keys:
                        keys.append(key)
            if raw_id.startswith("tt") and ":" in raw_id:
                key = f"{prefix}{raw_id.split(':', 1)[0]}{suffix}"
                if key not in keys:
                    keys.append(key)

        title = target_item.get("title") or target_item.get("name")
        if title:
            from . import database
            media_type = str(target_item.get("type") or "movie").lower()
            if media_type in ("tv", "anime"):
                media_type = "series"
            title_key = database.title_setting_key(title)
            year = str(target_item.get("year") or "")
            if title_key:
                key = f"{prefix}title_{media_type}_{year}_{title_key}{suffix}"
                if key not in keys:
                    keys.append(key)
        return keys

    def _external_subtitle_setting_keys(self, item=None, item_context=None):
        target_item = item if item is not None else item_context
        return self._playback_preference_keys(item=target_item, prefix="saved_external_subtitle_")

    def _get_saved_external_subtitle(self, item=None, item_context=None):
        target_item = item if item is not None else item_context
        from . import database
        for key in self._external_subtitle_setting_keys(target_item):
            saved = database.get_setting(key, None)
            if isinstance(saved, dict) and saved.get("path"):
                logger.info(f"[SUBS] Found saved subtitle preference for {key}")
                return saved
        return None

    def _clear_saved_external_subtitle(self, item=None, item_context=None):
        target_item = item if item is not None else item_context
        from . import database
        keys = []
        for key in self._external_subtitle_setting_keys(target_item) + self._external_subtitle_setting_keys():
            if key not in keys:
                keys.append(key)
        for key in keys:
            database.set_setting(key, None)

    def _remember_audio_preference(self, pref, item_context=None):
        if not isinstance(pref, dict):
            return
        from . import database
        item_keys = self._playback_preference_keys(item_context, prefix="preferred_audio_")
        global_keys = [] if pref.get("disabled") else self._playback_preference_keys(prefix="preferred_audio_")
        keys = []
        for key in item_keys + global_keys:
            if key not in keys:
                keys.append(key)
        for key in keys:
            database.set_setting(key, pref)
        item = item_context if isinstance(item_context, dict) else getattr(self, "_current_playing_item", None)
        if item and isinstance(item, dict):
            item["audio_track_id"] = pref.get("track_id")
            item["audio_track_lang"] = pref.get("lang")
            item["audio_track_title"] = pref.get("title")
            item["audio_disabled"] = pref.get("disabled", False)

    def _get_saved_audio_preference(self, item=None):
        item = item if isinstance(item, dict) else getattr(self, "_current_playing_item", None)
        if isinstance(item, dict) and (item.get("audio_track_lang") or item.get("audio_track_title") or item.get("audio_disabled")):
            return {
                "track_id": item.get("audio_track_id"),
                "lang": item.get("audio_track_lang"),
                "title": item.get("audio_track_title"),
                "disabled": bool(item.get("audio_disabled")),
            }
        from . import database
        for key in self._playback_preference_keys(item, prefix="preferred_audio_"):
            saved = database.get_setting(key, None)
            if isinstance(saved, dict) and (saved.get("lang") or saved.get("title") or saved.get("disabled")):
                if saved.get("disabled") and not saved.get("lang") and not saved.get("title") and not item:
                    continue
                return saved
        return None

    def _remember_subtitle_preference(self, pref, item_context=None):
        if not isinstance(pref, dict):
            return
        from . import database
        keys = []
        for key in self._playback_preference_keys(item_context, prefix="preferred_sub_") + self._playback_preference_keys(prefix="preferred_sub_"):
            if key not in keys:
                keys.append(key)
        for key in keys:
            database.set_setting(key, pref)
        item = item_context if isinstance(item_context, dict) else getattr(self, "_current_playing_item", None)
        if item and isinstance(item, dict):
            item["sub_track_id"] = pref.get("track_id")
            item["sub_track_lang"] = pref.get("lang")
            item["sub_track_title"] = pref.get("title")
            item["sub_visibility"] = pref.get("sub_visibility", "yes")
            item["sub_disabled"] = pref.get("disabled", False)
            item["sub_is_external"] = pref.get("is_external", False)

    def _get_saved_subtitle_preference(self, item=None):
        if not _subtitles_enabled():
            # Preferences > Subtitles > Show Subtitles is off: every video
            # starts without subtitles, and none are downloaded.
            return {"track_id": 0, "sub_visibility": "no", "disabled": True}
        item = item if isinstance(item, dict) else getattr(self, "_current_playing_item", None)
        if isinstance(item, dict) and (item.get("sub_track_lang") or item.get("sub_track_title") or item.get("sub_disabled") or item.get("sub_visibility")):
            return {
                "track_id": item.get("sub_track_id"),
                "lang": item.get("sub_track_lang"),
                "title": item.get("sub_track_title"),
                "sub_visibility": item.get("sub_visibility", "yes" if not item.get("sub_disabled") else "no"),
                "disabled": bool(item.get("sub_disabled") or item.get("sub_visibility") == "no"),
                "is_external": bool(item.get("sub_is_external")),
            }
        from . import database
        for key in self._playback_preference_keys(item, prefix="preferred_sub_"):
            saved = database.get_setting(key, None)
            if isinstance(saved, dict) and (saved.get("lang") or saved.get("title") or saved.get("disabled") or saved.get("sub_visibility")):
                return saved
        return None

    def _capture_current_track_preferences(self, item):
        if not item or not isinstance(item, dict) or not hasattr(self, "mpv"):
            return
        if getattr(self.mpv, "idle_active", False):
            return
        try:
            tracks = getattr(self.mpv, "track_list", []) or []
            if not tracks:
                return
            audio_tracks = [t for t in tracks if t.get("type") == "audio"]
            graph = getattr(self, "_audio_graph", None)
            if graph:
                cur_aid = "no" if graph.get("muted") else graph.get("selected")
            else:
                cur_aid = getattr(self.mpv, "aid", None)
            if audio_tracks and cur_aid is not False and cur_aid is not None:
                if cur_aid == "no":
                    item["audio_track_id"] = 0
                    item["audio_disabled"] = True
                    self._remember_audio_preference({"track_id": 0, "disabled": True}, item_context=item)
                else:
                    try:
                        t_id = int(cur_aid)
                    except (ValueError, TypeError):
                        t_id = 0
                    if t_id > 0:
                        sel_audio = next((t for t in audio_tracks if int(t.get("id", 0)) == t_id), None)
                        pref = {
                            "track_id": t_id,
                            "lang": sel_audio.get("lang") if sel_audio else None,
                            "title": sel_audio.get("title") if sel_audio else None,
                            "disabled": False,
                        }
                        item["audio_track_id"] = t_id
                        item["audio_track_lang"] = pref["lang"]
                        item["audio_track_title"] = pref["title"]
                        item["audio_disabled"] = False
                        self._remember_audio_preference(pref, item_context=item)

            sub_tracks = [t for t in tracks if t.get("type") == "sub"]
            cur_sid = getattr(self.mpv, "sid", None)
            sub_vis = getattr(self.mpv, "sub_visibility", None)
            if sub_tracks and cur_sid is not False and cur_sid is not None:
                if (cur_sid == "no" or sub_vis == "no") and not _subtitles_enabled():
                    # Off because of the global switch, not a choice for this
                    # title: turning the switch back on restores subtitles.
                    pass
                elif cur_sid == "no" or sub_vis == "no":
                    item["sub_track_id"] = 0
                    item["sub_visibility"] = "no"
                    item["sub_disabled"] = True
                    self._remember_subtitle_preference({"track_id": 0, "sub_visibility": "no", "disabled": True}, item_context=item)
                else:
                    try:
                        t_id = int(cur_sid)
                    except (ValueError, TypeError):
                        t_id = 0
                    if t_id > 0:
                        sel_sub = next((t for t in sub_tracks if int(t.get("id", 0)) == t_id), None)
                        ext_path = (sel_sub.get("external-filename") or sel_sub.get("external_filename")) if sel_sub else None
                        is_ext = bool(sel_sub and (sel_sub.get("external") or ext_path))
                        pref = {
                            "track_id": t_id,
                            "lang": sel_sub.get("lang") if sel_sub else None,
                            "title": unsynced(ext_path, sel_sub.get("title"))[1] if sel_sub else None,
                            "sub_visibility": "yes",
                            "disabled": False,
                            "is_external": is_ext,
                        }
                        item["sub_track_id"] = t_id
                        item["sub_track_lang"] = pref["lang"]
                        item["sub_track_title"] = pref["title"]
                        item["sub_visibility"] = "yes"
                        item["sub_disabled"] = False
                        item["sub_is_external"] = is_ext
                        self._remember_subtitle_preference(pref, item_context=item)
                        if is_ext and ext_path and getattr(self, "_user_selected_subtitle", False) is True:
                            self._remember_external_subtitle(ext_path, lang=pref["lang"], title=pref["title"], copy_to_managed=True, item_context=item)
        except Exception as e:
            logger.debug(f"Error capturing track preferences: {e}")

    def _restore_audio_and_subtitle_preferences(self, track_list=None):
        if self._is_playing_trailer() or getattr(self.mpv, "idle_active", False) is True:
            return
        if getattr(self, "_tracks_restored_for_file", False) is True:
            return
        if getattr(self, "_preselect_hook_installed", False) and not getattr(self, "_mpv_file_loaded", False):
            # The on_preloaded hook chooses the tracks; by file-loaded it has.
            return
        tracks = track_list if track_list is not None else (getattr(self.mpv, "track_list", []) or [])
        if not tracks:
            return
        self._tracks_restored_for_file = True
            
        item = getattr(self, "_current_playing_item", None)
        
        # 1. Restore Audio Track. Normally the on_preloaded hook already chose
        # it before decoding and set _tracks_restored_for_file; this is the
        # fallback when the hook is unavailable, and switching here costs a
        # refetch, so it only switches when the choice differs.
        if getattr(self, "_user_selected_audio", False) is not True:
            from . import track_selection, media_languages
            plan = getattr(self, "_track_plan", None) or {}
            try:
                t_id = track_selection.choose_audio_track(
                    tracks,
                    self._get_saved_audio_preference(item),
                    media_languages._parse_preferred_audio_languages(),
                    plan.get("fallback_audio_lang") or getattr(self, "_hls_fallback_audio_lang", None),
                )
                if t_id is not None and self._current_audio_track_id() != t_id:
                    self._set_audio_track(t_id)
                    playback_trace("audio track switched after load", f"aid={t_id}")
            except Exception as e:
                logger.debug(f"[AUDIO] Error restoring audio track: {e}")

        # 2. Restore Subtitle Track & Visibility
        if getattr(self, "_user_selected_subtitle", False) is not True:
            sub_pref = self._get_saved_subtitle_preference(item)
            if sub_pref:
                if sub_pref.get("disabled") or sub_pref.get("sub_visibility") == "no":
                    try:
                        self.mpv.sid = "no"
                        self.mpv["sub-visibility"] = "no"
                        self._subtitles_configured_for_file = True
                        self._pending_subtitle_request = None
                        logger.info("[SUBS] Restored user preference: subtitles disabled")
                        return
                    except Exception:
                        pass
                elif not sub_pref.get("is_external"):
                    from . import api
                    p_lang = (sub_pref.get("lang") or "").lower()
                    p_title = (sub_pref.get("title") or "").lower()
                    p_id = sub_pref.get("track_id")
                    
                    sub_tracks = [t for t in tracks if t.get("type") == "sub"]
                    matched_track = None
                    if p_lang and p_title:
                        matched_track = next((t for t in sub_tracks if api.languages_match(t.get("lang"), p_lang) and p_title in (t.get("title") or "").lower()), None)
                    if not matched_track and p_lang and p_id is not None:
                        matched_track = next((t for t in sub_tracks if api.languages_match(t.get("lang"), p_lang) and int(t.get("id", -1)) == int(p_id)), None)
                    if not matched_track and p_lang:
                        matched_track = next((t for t in sub_tracks if api.languages_match(t.get("lang"), p_lang)), None)
                    if not matched_track and p_title:
                        matched_track = next((t for t in sub_tracks if p_title in (t.get("title") or "").lower()), None)
                        
                    if matched_track:
                        t_id = int(matched_track.get("id", 0))
                        try:
                            self.mpv.sid = t_id
                            self.mpv["sub-visibility"] = "yes"
                            self._subtitles_configured_for_file = True
                            self._pending_subtitle_request = None
                            logger.info(f"[SUBS] Restored preferred embedded subtitle track: id={t_id}, lang={matched_track.get('lang')}, title={matched_track.get('title')}")
                            return
                        except Exception as e:
                            logger.debug(f"[SUBS] Error setting sid {t_id}: {e}")

    def _copy_external_subtitle_to_managed_dir(self, path):
        if not path:
            return None
        path = str(path)
        if path.startswith("file://"):
            try:
                import urllib.parse
                parsed = urllib.parse.urlparse(path)
                path = urllib.parse.unquote(parsed.path)
            except Exception:
                pass
        if not os.path.isfile(path):
            return path
        try:
            import shutil
            import uuid
            from . import database
            subtitle_dir = os.path.realpath(os.path.join(database.CONFIG_DIR, "subtitles"))
            source_path = os.path.realpath(path)
            if os.path.commonpath([source_path, subtitle_dir]) == subtitle_dir:
                return source_path
            os.makedirs(subtitle_dir, exist_ok=True)
            basename = os.path.basename(source_path)
            stem, ext = os.path.splitext(basename)
            safe_stem = "".join(char for char in stem if char.isalnum() or char in (" ", "-", "_", ".")).strip() or "subtitle"
            target_path = os.path.join(subtitle_dir, f"manual_{uuid.uuid4().hex[:10]}_{safe_stem[:48]}{ext or '.srt'}")
            shutil.copy2(source_path, target_path)
            return target_path
        except Exception as e:
            logger.warning(f"[SUBS] Could not copy subtitle into app storage: {e}")
            return path

    def _remember_external_subtitle(self, path, lang=None, title=None, copy_to_managed=False, item_context=None):
        if not path:
            return None
        if is_synced_copy(path):
            path, title = unsynced(path, title)
            saved = self._get_saved_external_subtitle(item_context=item_context)
            if (saved and saved.get("title") == title and saved.get("lang") == str(lang or "und")
                    and not saved.get("own_timing")):
                return saved["path"]
        own_timing = str(path) in self.__dict__.get("_autosync_declined", ())
        saved_path = self._copy_external_subtitle_to_managed_dir(path) if copy_to_managed else str(path)
        keys = []
        for key in self._external_subtitle_setting_keys(item_context) + self._external_subtitle_setting_keys():
            if key not in keys:
                keys.append(key)
        if not keys:
            return saved_path
        from . import database
        # Only user actions reach here (menu pick, search dialog, opened
        # file). The flag lets older automatic saves, which lack it, be
        # ignored when the video has its own subtitles.
        preference = {
            "path": saved_path,
            "lang": str(lang or "und"),
            "title": str(title or os.path.basename(saved_path)),
            "user": True,
        }
        if own_timing:
            preference["own_timing"] = True
        for key in keys:
            database.set_setting(key, preference)
        logger.info(f"[SUBS] Saved external subtitle preference for {keys[0]} -> {saved_path}")
        return saved_path

    def _subtitle_content_key(self):
        """(id, season, episode) of what is playing; None when unknown."""
        item = getattr(self, "_current_playing_item", None) or {}
        content_id = str(item.get("imdb_id") or item.get("id") or "").split(":")[0]
        if not content_id:
            return None
        return (content_id, item.get("season"), item.get("episode"))

    def _snapshot_external_subtitles(self):
        """Remember the subtitle files added to the current file before MPV
        replaces it. sub-add tracks belong to one file, so a sliced-HLS seek,
        a fast-start switch or another stream of the same title would
        otherwise drop every searched subtitle except the remembered one."""
        try:
            tracks = list(self.mpv.track_list or [])
        except Exception:
            return
        subs = []
        # A synced copy fits this file only: the one it was made from goes on.
        synced = {unsynced(p)[0]: t for t in tracks
                  if is_synced_copy(p := t.get("external-filename") or t.get("external_filename"))}
        for t in tracks:
            path = t.get("external-filename") or t.get("external_filename")
            if t.get("type") != "sub" or not t.get("external") or not path or is_synced_copy(path):
                continue
            if t.get("selected") and path in synced:
                # Picked over its synced copy: not synced again.
                self.__dict__.setdefault("_autosync_declined", set()).add(str(path))
            subs.append({
                "path": path,
                "title": t.get("title") or os.path.basename(str(path)),
                "lang": t.get("lang") or "und",
                "selected": bool(t.get("selected") or (synced.get(path) or {}).get("selected")),
                "user": getattr(self, "_user_selected_subtitle", False) is True,
            })
        # The key of the file these tracks belong to: callers often switch
        # _current_playing_item to the next title before replacing the file.
        key = getattr(self, "_loaded_subtitle_key", None)
        if subs and key:
            self._carried_subtitles = {"key": key, "tracks": subs}
        # An empty list (e.g. a second reload before the first finished loading)
        # keeps the snapshot that is still waiting to be restored.

    def _restore_carried_subtitles(self):
        """After file-loaded: add back the snapshot's subtitles that are missing,
        when the new file is the same title/episode, and reselect the one that
        was showing."""
        current_key = self._subtitle_content_key()
        self._loaded_subtitle_key = current_key
        carry = getattr(self, "_carried_subtitles", None)
        if not carry:
            return
        self._carried_subtitles = None
        if not current_key or carry.get("key") != current_key:
            return
        try:
            def sub_tracks():
                return [t for t in (self.mpv.track_list or []) if t.get("type") == "sub"]
            def same_sub(t, sub):
                # The remembered subtitle comes back as a managed copy (another
                # path), so the same title and language also count as present.
                path = t.get("external-filename") or t.get("external_filename")
                return bool(t.get("external")) and (
                    path == sub["path"]
                    or (t.get("title") == sub["title"] and (t.get("lang") or "und") == sub["lang"])
                )

            # The stream opened again brings its own subtitles again; those are
            # being added by _apply_extracted_hls_subtitles.
            own = set()
            if getattr(self, "_own_subtitles_added_for", None) == getattr(self, "_file_load_seq", 0):
                own = {(s.get("title") or _("Subtitles"), s.get("lang") or "und")
                       for s in getattr(self, "_extracted_hls_subtitles", None) or []}
            restored = 0
            for sub in carry.get("tracks", []):
                path = sub["path"]
                if (sub["title"], sub["lang"]) in own:
                    continue
                if any(same_sub(t, sub) for t in sub_tracks()):
                    continue
                if not str(path).startswith(("http://", "https://")) and not os.path.isfile(path):
                    continue
                if is_remote(path):
                    self._add_remote_subtitle(
                        path, "select" if sub.get("selected") and sub.get("user") else "auto", sub["title"], sub["lang"])
                else:
                    self.mpv.command("sub-add", path, "auto", sub["title"], sub["lang"])
                restored += 1
            selected = next((sub for sub in carry.get("tracks", []) if sub.get("selected")), None)
            has_inbuilt = any(not t.get("external") for t in sub_tracks())
            if selected and has_inbuilt and not selected.get("user"):
                # An automatically picked download never replaces the
                # video's own subtitles; it stays in the menu.
                selected = None
            if selected:
                match = next((t for t in sub_tracks() if same_sub(t, selected)), None)
                if match and not match.get("selected"):
                    self.mpv.sid = int(match.get("id"))
            if restored:
                logger.info(f"[SUBS] Restored {restored} added subtitle(s) after the stream was reloaded")
                sync_debug.log(f"carried {restored} external subtitle(s) over from the previous stream")
        except Exception as e:
            logger.warning(f"[SUBS] Could not restore added subtitles: {e}")

    def _apply_external_subtitle(self, path, lang=None, title=None, remember=True, copy_to_managed=False, item_context=None):
        if not path:
            return None
        lang = str(lang or "und")
        saved_path = self._copy_external_subtitle_to_managed_dir(path) if copy_to_managed else str(path)
        track_title = title or _("External ({language})").format(language=lang)
        sync_debug.log(f"sub-add SELECT external {track_title!r} lang={lang} remember={remember} file={saved_path}")
        if is_remote(saved_path):
            self._add_remote_subtitle(saved_path, "select", track_title, lang)
        else:
            self.mpv.command("sub-add", saved_path, "select", track_title, lang)
        self.mpv["sub-visibility"] = "yes"
        if remember:
            # remember=True only comes from user actions (search dialog,
            # opened file); automatic paths pass remember=False.
            self._user_selected_subtitle = True
            self._subtitles_configured_for_file = True
            self._remember_external_subtitle(saved_path, lang=lang, title=track_title, item_context=item_context)
        return saved_path

    # --- Sliced HLS playback and subtitle timing ---------------------------
    # The HLS proxy can start a stream from a slice (resume or seek point); MPV's
    # clock then starts at 0 there while subtitle files keep the full-length
    # timeline. sub-delay therefore always holds -offset on top of the user's
    # own delay; these helpers keep that split.

    @property
    def _hls_time_offset(self):
        return self.__dict__.get("_hls_time_offset_value", 0.0)

    @_hls_time_offset.setter
    def _hls_time_offset(self, value):
        old = self.__dict__.get("_hls_time_offset_value", 0.0)
        new = float(value or 0.0)
        self.__dict__["_hls_time_offset_value"] = new
        if new == old:
            return
        player = self.__dict__.get("mpv")
        if player is None:
            return
        if "_user_sub_delay_value" not in self.__dict__:
            try:
                cur = player["sub-delay"]
                self.__dict__["_user_sub_delay_value"] = (
                    float(cur) + old if isinstance(cur, (int, float)) else 0.0
                )
            except Exception:
                self.__dict__["_user_sub_delay_value"] = 0.0
        self._sync_mpv_sub_delay(force=True)
        logger.info(f"[SUBS] stream sliced at {new:.2f}s: subtitle timeline shifted by {-(new - old):+.2f}s")

    def _sync_mpv_sub_delay(self, force=False):
        """Ensure mpv sub-delay equals user delay minus the active HLS slice offset."""
        player = self.__dict__.get("mpv")
        if player is None:
            return
        user_delay = float(self.__dict__.get("_user_sub_delay_value", 0.0) or 0.0)
        hls_offset = self._hls_time_offset if getattr(self, "_is_hls_proxy_active", True) else 0.0
        target = round(user_delay - hls_offset, 4)
        try:
            cur = player["sub-delay"]
            if not force and isinstance(cur, (int, float)) and abs(float(cur) - target) <= 1e-4:
                return
            player["sub-delay"] = target
        except Exception as e:
            logger.debug(f"[SUBS] could not sync sub-delay: {e}")

    def _reset_subtitle_timing(self):
        """Reset both HLS slice offset and user subtitle delay/speed for a fresh video."""
        self.__dict__["_hls_time_offset_value"] = 0.0
        self.__dict__["_user_sub_delay_value"] = 0.0
        player = self.__dict__.get("mpv")
        if player is None:
            return
        try:
            player["sub-delay"] = 0.0
        except Exception:
            pass
        try:
            player["sub-speed"] = 1.0
        except Exception:
            pass

    def _reconcile_non_rebased_hls_clock(self, first_time_pos):
        """If mpv kept original stream PTS (time-pos ~= slice offset instead of 0),
        zero _hls_time_offset so sub-delay and progress stay aligned."""
        offset = float(self.__dict__.get("_hls_time_offset_value", 0.0) or 0.0)
        if offset > 10.0 and float(first_time_pos) >= offset - 4.0:
            logger.info(
                f"[SUBS] sliced HLS clock stayed at {first_time_pos:.2f}s (slice offset {offset:.2f}s); "
                "clearing HLS sub-delay offset"
            )
            self._hls_time_offset = 0.0

    def get_user_sub_delay(self):
        """The subtitle delay the user chose, without the HLS slice offset."""
        if "_user_sub_delay_value" in self.__dict__:
            return round(float(self.__dict__["_user_sub_delay_value"] or 0.0), 4)
        try:
            cur = self.mpv["sub-delay"]
            val = float(cur) if isinstance(cur, (int, float)) else 0.0
            return round(val + self._hls_time_offset, 4)
        except Exception:
            return 0.0

    def set_user_sub_delay(self, value):
        self.__dict__["_user_sub_delay_value"] = float(value or 0.0)
        self._sync_mpv_sub_delay(force=True)

    def _on_sub_delay_step(self, delta):
        """Shortcut: nudge the user's subtitle delay and show it (main thread)."""
        try:
            value = round(self.get_user_sub_delay() + float(delta), 4)
            self.set_user_sub_delay(value)
            self.mpv.command("show-text", _("Subtitle Delay") + f": {value:+.1f} s")
        except Exception as e:
            logger.debug(f"[SUBS] subtitle delay step failed: {e}")
        return False

    def _capture_user_sub_delay_from_mpv(self):
        """Sync _user_sub_delay_value from mpv's live sub-delay (e.g. after sub-step)."""
        player = self.__dict__.get("mpv")
        if player is None:
            return
        try:
            cur = player["sub-delay"]
            if not isinstance(cur, (int, float)):
                return
            hls_offset = self._hls_time_offset if getattr(self, "_is_hls_proxy_active", True) else 0.0
            self.__dict__["_user_sub_delay_value"] = round(float(cur) + hls_offset, 4)
        except Exception as e:
            logger.debug(f"[SUBS] could not capture sub-delay from mpv: {e}")

    def _on_sub_step(self, step):
        """Shortcut: shift subtitle timing to the previous/next subtitle cue."""
        try:
            step_int = int(float(step))
            if step_int == 0:
                return False
            self.mpv.command("sub-step", step_int)
            self._capture_user_sub_delay_from_mpv()
            value = self.get_user_sub_delay()
            self.mpv.command("show-text", _("Subtitle Delay") + f": {value:+.2f} s")
        except Exception as e:
            logger.debug(f"[SUBS] subtitle step failed: {e}")
        return False

    def _on_subtitle_selected(self, action, parameter):
        track_id = parameter.get_int32()
        self._subtitles_configured_for_file = True
        self._user_selected_subtitle = True
        self._pending_subtitle_request = None
        item = getattr(self, "_current_playing_item", None)
        if track_id > 0:
            self.mpv.sid = track_id
            try:
                self.mpv["sub-visibility"] = "yes"
            except Exception:
                pass
            tracks = getattr(self.mpv, "track_list", []) or []
            selected_track = next((track for track in tracks if track.get("type") == "sub" and int(track.get("id", 0)) == track_id), None)
            lang = selected_track.get("lang") if selected_track else None
            title = selected_track.get("title") if selected_track else None
            external_path = (selected_track.get("external-filename") or selected_track.get("external_filename")) if selected_track else None
            is_external = bool(selected_track and (selected_track.get("external") or external_path))
            is_http_external = is_from_stream(external_path)
            declined = self.__dict__.setdefault("_autosync_declined", set())
            if is_synced_copy(external_path):
                declined.discard(str(unsynced(external_path)[0]))
            elif external_path and any(
                    is_synced_copy(p := t.get("external-filename") or t.get("external_filename"))
                    and unsynced(p)[0] == external_path for t in tracks):
                # Picked over its synced copy: not synced again.
                declined.add(str(external_path))
            subtitle_path, (external_path, title) = external_path, unsynced(external_path, title)
            if is_external and external_path and not is_http_external:
                self._remember_external_subtitle(
                    subtitle_path,
                    lang=lang,
                    title=title,
                    copy_to_managed=True,
                    item_context=item,
                )
            else:
                self._clear_saved_external_subtitle(item_context=item)
            pref = {
                "track_id": track_id,
                "lang": lang,
                "title": title,
                "sub_visibility": "yes",
                "disabled": False,
                "is_external": is_external,
            }
            if item and isinstance(item, dict):
                item["sub_track_id"] = track_id
                item["sub_track_lang"] = lang
                item["sub_track_title"] = title
                item["sub_visibility"] = "yes"
                item["sub_disabled"] = False
                item["sub_is_external"] = is_external
            self._remember_subtitle_preference(pref, item_context=item)
            try:
                if selected_track:
                    sub_label = self._format_sub_label(selected_track, 1)
                    self.mpv.show_text(f"{_('Subtitles')}: {sub_label}")
            except Exception:
                pass
        else:
            self.mpv.sid = "no"
            try:
                self.mpv["sub-visibility"] = "no"
            except Exception:
                pass
            self._clear_saved_external_subtitle(item_context=item)
            pref = {
                "track_id": 0,
                "lang": None,
                "title": None,
                "sub_visibility": "no",
                "disabled": True,
                "is_external": False,
            }
            if item and isinstance(item, dict):
                item["sub_track_id"] = 0
                item["sub_visibility"] = "no"
                item["sub_disabled"] = True
            self._remember_subtitle_preference(pref, item_context=item)
            try:
                self.mpv.show_text(_("Subtitles: Off"))
            except Exception:
                pass
        action.set_state(parameter)

    # --- Audio track switching on non-seekable streams ---
    #
    # mpv demuxes only the selected audio track, so selecting another one
    # needs a "refresh seek" to fetch that track's packets at the current
    # position. Hosts that ignore HTTP Range requests (for example
    # video-downloads.googleusercontent.com) are not seekable: the new track
    # then starts at the demuxer's read-ahead position and stays silent until
    # playback catches up, often for minutes. For those streams every audio
    # track is routed through lavfi-complex (astreamselect) so all of them keep
    # flowing and a switch only changes the map. The graph has to exist before
    # decoding starts, which is what the on_preloaded hook is for.

    def _install_audio_switch_hook(self):
        self._audio_graph = None
        try:
            backend = mpv.backend
            backend.mpv_hook_add.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_char_p, ctypes.c_int]
            backend.mpv_hook_add.restype = ctypes.c_int
            backend.mpv_hook_continue.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
            backend.mpv_hook_continue.restype = ctypes.c_int
            event_handle = self.mpv._event_handle
            hook_event_id = mpv.MpvEventID.HOOK
        except Exception as e:
            logger.warning(f"[AUDIO] on_preloaded hook unavailable, audio switching uses aid: {e}")
            return

        def on_event(event):
            if event.event_id.value != hook_event_id:
                return
            hook = event.data
            hook_id = hook.id
            handed_off = False
            try:
                name = hook.name.decode("utf-8", "replace") if isinstance(hook.name, bytes) else str(hook.name)
                if name == "on_preloaded":
                    handed_off = self._maybe_reload_through_seek_proxy(
                        lambda: backend.mpv_hook_continue(event_handle, hook_id))
                    if not handed_off:
                        self._on_audio_preloaded_hook()
            except Exception as e:
                logger.debug(f"[AUDIO] on_preloaded hook failed: {e}")
            finally:
                # mpv waits for this before it continues loading the file.
                if not handed_off:
                    backend.mpv_hook_continue(event_handle, hook_id)

        # Register the callback before the hook so a hook event is never missed.
        self.mpv.register_event_callback(on_event)
        rc = backend.mpv_hook_add(event_handle, 0, b"on_preloaded", 50)
        if rc < 0:
            logger.warning(f"[AUDIO] mpv_hook_add(on_preloaded) failed: {rc}")
        else:
            self._preselect_hook_installed = True

    def _maybe_reload_through_seek_proxy(self, continue_hook):
        """Called inside on_preloaded. When the stream mpv just opened is not
        seekable, reload it through the local caching proxy (seek_proxy) so
        seeking works.

        The reload is issued while mpv still waits in the hook, so the
        original file never reaches file-loaded and subtitle/track setup runs
        only for the proxied file. Returns True when it took over the hook;
        continue_hook() is then called from the worker thread.
        """
        cand = getattr(self, "_seek_proxy_candidate", None)
        if not cand or cand.get("tried"):
            return False
        try:
            if self.mpv.path != cand["url"] or self.mpv.seekable is not False:
                return False
        except Exception:
            return False
        cand["tried"] = True

        def is_current():
            try:
                return (getattr(self, "_seek_proxy_candidate", None) is cand
                        and getattr(self, "stream_request_id", 0) == cand["request_id"]
                        and self.mpv.path == cand["url"])
            except Exception:
                return False

        def worker():
            try:
                result, proxy_url = seek_proxy.prepare(cand["url"], cand["headers"])
                if result == seek_proxy.RESULT_PROXIED:
                    remember_range_ignoring_host(cand["url"])
                start = cand.get("start") or 0
                if (result == seek_proxy.RESULT_PROXIED and is_current()
                        and start > DEEP_RESUME_SECONDS and self._has_next_stream_candidate()):
                    # Resuming deep into a host that cannot jump ahead means
                    # downloading everything before that point first (often
                    # gigabytes). Try the next stream at the same position;
                    # the abandoned file stays paused so it never plays from 0.
                    seek_proxy.close_all()
                    self.mpv.pause = True
                    logger.info(f"[STREAM] Host ignores Range and resume is at {start:.0f}s; trying the next stream")
                    GLib.idle_add(self._skip_range_ignoring_stream, cand["request_id"])
                    return
                if result == seek_proxy.RESULT_PROXIED and is_current():
                    # localhost needs no proxy, and a seek past the cached
                    # part waits for the download instead of timing out.
                    self.mpv["http-proxy"] = ""
                    self.mpv["network-timeout"] = 0
                    self._arm_track_plan(proxy_url)
                    start = cand.get("start")
                    if start:
                        self.mpv.command("loadfile", proxy_url, "replace", -1, f"start={start:.2f}")
                    else:
                        self.mpv.command("loadfile", proxy_url, "replace")
                    logger.info("[STREAM] Host ignores Range; playing through the local caching proxy for seeking")
                    GLib.idle_add(self._watch_seek_proxy_progress, cand["request_id"])
                    return
                if result == seek_proxy.RESULT_PROXIED:
                    seek_proxy.close_all()  # playback moved on meanwhile
                self._on_audio_preloaded_hook()
            except Exception as e:
                logger.warning(f"[STREAM] Seek proxy reload failed, playing directly: {e}")
                try:
                    self._on_audio_preloaded_hook()
                except Exception:
                    pass
            finally:
                continue_hook()

        threading.Thread(target=worker, daemon=True, name="SeekProxyReload").start()
        return True

    def _play_video_in_zip(self):
        """mpv took the link for an archive or a playlist ("redirect"). When it
        is a video inside a ZIP, play it through zip_proxy, which can seek."""
        cand = getattr(self, "_seek_proxy_candidate", None)
        if not cand or cand.get("zip_tried"):
            return
        cand["zip_tried"] = True

        def is_current():
            return (getattr(self, "_seek_proxy_candidate", None) is cand
                    and getattr(self, "stream_request_id", 0) == cand["request_id"]
                    and not getattr(self, "_mpv_file_loaded", False))

        def load(proxy_url):
            if not is_current():
                return False  # playback moved on; its next load closes the session
            try:
                playback_trace("loadfile issue (video in a zip)")
                self._start_stream_loading_watchdog(cand["request_id"])
                self.mpv["http-proxy"] = ""  # localhost needs none
                self._arm_track_plan(proxy_url)
                start = cand.get("start")
                options = [f"start={start:.2f}"] if start else []
                self.mpv.command("loadfile", proxy_url, "replace", *([-1] if options else []), *options)
            except Exception as e:
                logger.warning(f"[STREAM] Could not play the video in the archive: {e}")
            return False

        def worker():
            from . import zip_proxy
            proxy_url = zip_proxy.prepare(cand["url"], cand["headers"], is_current)
            if proxy_url:
                GLib.idle_add(load, proxy_url)

        threading.Thread(target=worker, daemon=True, name="ZipVideo").start()

    def _has_next_stream_candidate(self):
        queue = getattr(self, "stream_queue", None) or []
        return getattr(self, "stream_queue_index", 0) + 1 < len(queue)

    def _skip_range_ignoring_stream(self, request_id):
        """Move on to the next queued stream, keeping the resume position
        (the request's frozen _request_seek_position)."""
        if request_id != getattr(self, "stream_request_id", 0) or not self._has_next_stream_candidate():
            return False
        self.stream_queue_index += 1
        self._show_toast(_("This link can't skip to where you left off; trying another stream"))
        self._play_current_stream_from_queue(request_id)
        return False

    def _watch_seek_proxy_progress(self, request_id):
        """While a proxied stream waits for its download to reach the playing
        position (a resume or a seek past the cached part), show how far it
        has got instead of a frozen picture."""
        state = {"shown": False}

        def show(pct):
            # The player's own loading overlay (spinner + label), not mpv's
            # OSD text.
            box = getattr(self, "player_loading_box", None)
            label = getattr(self, "player_buffering_label", None)
            if box is None or label is None:
                return
            head = GLib.markup_escape_text(_("Downloading to this point · {pct}%").format(pct=pct))
            note = GLib.markup_escape_text(_("This link can't skip ahead, so it downloads up to here first"))
            label.set_markup(f"{head}\n<span size='small' weight='normal' alpha='75%'>{note}</span>")
            box.set_visible(True)
            if hasattr(self, "spinner"):
                self.spinner.set_visible(True)
            state["shown"] = self._seek_progress_shown = True

        def clear():
            if state["shown"]:
                state["shown"] = self._seek_progress_shown = False
                label = getattr(self, "player_buffering_label", None)
                if label is not None:
                    label.set_text(_("Buffering..."))
                if not getattr(self, "is_loading_stream", False) and hasattr(self, "hide_player_loading"):
                    self.hide_player_loading()

        def tick():
            try:
                if (request_id != getattr(self, "stream_request_id", 0)
                        or not seek_proxy.is_proxy_url(self.mpv.path)):
                    clear()
                    return False
                progress = seek_proxy.active_progress()
                if not progress:
                    clear()
                    return False
                downloaded, size = progress
                if downloaded >= size:
                    clear()
                    return False  # all cached: every seek is instant now
                pos = self.mpv.time_pos or 0.0
                need = seek_proxy.bytes_needed_for(pos, self.mpv.duration or 0.0, size)
                waiting = bool(self.mpv.paused_for_cache) or (bool(self.mpv.core_idle) and not self.mpv.pause)
                if waiting and need > downloaded:
                    show(min(99, int(downloaded * 100 / need)))
                else:
                    clear()
            except Exception:
                clear()
                return False
            return True

        GLib.timeout_add(1000, tick)
        return False

    # --- Track choice before decoding ----------------------------------------
    # Selecting an audio or subtitle track after playback started makes mpv
    # refetch the stream from the current position: seconds of silence, or a
    # frozen picture until the subtitle packets arrive. So the automatic
    # choice is made in on_preloaded, where mpv has opened the file but not
    # yet selected tracks. The preferences it needs are resolved beforehand
    # on the GTK thread (_prepare_track_plan), since the hook blocks loading.

    def _prepare_track_plan(self, is_trailer=False):
        """Resolve remembered and preferred tracks for the stream about to load.
        Call on the GTK thread before loadfile."""
        self._track_plan = None
        if is_trailer:
            return
        try:
            from . import app_prefs, media_languages
            item = getattr(self, "_current_playing_item", None)
            saved_external = self._get_saved_external_subtitle(item)
            saved_path = str((saved_external or {}).get("path") or "")
            self._track_plan = {
                "paths": set(),
                "audio_pref": self._get_saved_audio_preference(item),
                "sub_pref": self._get_saved_subtitle_preference(item),
                "has_saved_external": bool(saved_path) and bool((saved_external or {}).get("user")) and (
                    saved_path.startswith(("http://", "https://")) or os.path.exists(saved_path)),
                "embedded_wins": bool(app_prefs.get("subtitles_prefer_embedded")
                                      or not app_prefs.get("subtitles_auto_download")),
                "audio_langs": media_languages._parse_preferred_audio_languages(),
                "sub_langs": api._parse_preferred_languages(),
                "fallback_audio_lang": None,
            }
        except Exception as e:
            logger.warning(f"[TRACKS] could not prepare track preferences: {e}")
            self._track_plan = None

    def _audio_languages_to_keep(self):
        """Audio languages to keep of a stream with too many to open quickly:
        the one saved for this title, the preferred ones, the title's original
        language when known, and English. None: keep all."""
        plan = getattr(self, "_track_plan", None)
        if not isinstance(plan, dict):
            return None
        saved = plan.get("audio_pref") or {}
        if saved.get("title") and not saved.get("lang"):
            return None  # remembered by name only: cannot tell which to keep
        item = getattr(self, "_current_playing_item", None)
        original = item.get("original_language") if isinstance(item, dict) else None
        languages = [saved.get("lang"), *(plan.get("audio_langs") or []), original, "en"]
        return list(dict.fromkeys(str(lang).strip().lower() for lang in languages if lang and str(lang).strip()))

    def _arm_track_plan(self, url):
        """Mark a URL the app is about to load as one the plan applies to, so a
        playlist entry mpv opens on its own never inherits this stream's choice."""
        plan = getattr(self, "_track_plan", None)
        if plan is not None and url:
            plan["paths"].add(str(url))

    def _on_audio_preloaded_hook(self):
        """Runs on the mpv event thread after a file opens, before decoding:
        chooses the audio and embedded subtitle tracks for it."""
        graph = None
        audio_choice = None
        try:
            tracks = self.mpv.track_list or []
            audio_tracks = [t for t in tracks if t.get("type") == "audio"]
            plan = getattr(self, "_track_plan", None)
            if plan is None:
                playback_trace("tracks left to mpv", "no track plan")
            elif str(self.mpv.path or "") not in plan["paths"]:
                playback_trace("tracks left to mpv", "file not loaded by this request")
                plan = None
            if plan is not None:
                audio_choice = self._preselect_tracks(tracks, plan)
            # Through the seek proxy an MKV may still lack its index (Cues sit
            # at the end of the file), and an aid switch needs an indexed
            # refresh seek, so keep the graph there too.
            needs_graph = self.mpv.seekable is False or seek_proxy.is_proxy_url(self.mpv.path)
            if len(audio_tracks) > 1 and needs_graph:
                ids = [int(t.get("id", 0)) for t in audio_tracks]
                initial = audio_choice if audio_choice else None
                if initial not in ids:
                    try:
                        from . import track_selection
                        initial = track_selection.choose_audio_track(tracks)
                    except Exception:
                        initial = None
                if initial not in ids:
                    initial = next((int(t.get("id", 0)) for t in audio_tracks if t.get("default")), ids[0])
                graph = {"ids": ids, "selected": initial, "muted": audio_choice == 0}
        except Exception as e:
            logger.debug(f"[AUDIO] could not inspect tracks for audio graph: {e}")
            graph = None

        self._audio_graph = graph
        try:
            # lavfi-complex is global: always reset it so a previous file's
            # graph never applies to this one.
            self.mpv["lavfi-complex"] = self._build_audio_graph(graph) if graph else ""
        except Exception as e:
            logger.warning(f"[AUDIO] could not set audio graph, falling back to aid: {e}")
            self._audio_graph = None
            try:
                self.mpv["lavfi-complex"] = ""
            except Exception:
                pass
        if self._audio_graph:
            logger.info(f"[AUDIO] Non-seekable or proxied stream with {len(graph['ids'])} audio tracks; "
                        f"using audio graph (selected aid={graph['selected']})")
        elif audio_choice is not None:
            try:
                self.mpv["aid"] = audio_choice if audio_choice > 0 else "no"
            except Exception as e:
                logger.debug(f"[AUDIO] could not preselect aid={audio_choice}: {e}")
        idle_add_once(self._sync_audio_track_ui)

    def _preselect_tracks(self, tracks, plan):
        """Choose this file's tracks from the plan (mpv event thread, inside
        on_preloaded). Sets sid here; returns the audio choice (track id, 0 for
        off, None for mpv's own) for the caller to apply as aid or graph."""
        from . import track_selection
        # A manual choice made during this request is in plan["audio_pref"]
        # (see _on_audio_selected), so a reload keeps it.
        audio_choice = track_selection.choose_audio_track(
            tracks, plan.get("audio_pref"), plan.get("audio_langs"), plan.get("fallback_audio_lang"))

        if getattr(self, "_user_selected_subtitle", False) is not True:
            sub_choice = track_selection.choose_subtitle_track(
                tracks, plan.get("sub_pref"), plan.get("embedded_wins"),
                plan.get("has_saved_external"), plan.get("sub_langs"))
            if sub_choice is not None:
                self.mpv["sid"] = sub_choice
                self.mpv["sub-visibility"] = "no" if sub_choice == "no" else "yes"
                # The file-loaded path must neither download subtitles nor
                # switch to another track for this file.
                self._subtitles_configured_for_file = True
                idle_add_once(self._cancel_external_subtitle_fetch)
        else:
            sub_choice = "user"
        playback_trace("tracks chosen before decoding", f"aid={audio_choice} sid={sub_choice}")
        # For the loading screen, which must not ask a busy mpv.
        audio = [t for t in tracks if t.get("type") == "audio"]
        chosen = next((t for t in audio if t.get("id") == audio_choice), None) or (audio[0] if len(audio) == 1 else {})
        self._chosen_audio_language = str(chosen.get("lang") or "")
        sync_debug.log(f"before decoding: chose aid={audio_choice} sid={sub_choice} "
                       f"(inbuilt subs={sum(1 for t in tracks if t.get('type') == 'sub' and not t.get('external'))}, "
                       f"saved user external={plan.get('has_saved_external')})")
        # The late (post file-loaded) audio restore must not switch again.
        self._tracks_restored_for_file = True
        return audio_choice

    @staticmethod
    def _build_audio_graph(graph):
        ids = graph["ids"]
        idx = ids.index(graph["selected"]) if graph["selected"] in ids else 0
        inputs = " ".join(f"[aid{i}]" for i in ids)
        mute = ",volume=0" if graph.get("muted") else ""
        return f"{inputs} astreamselect=inputs={len(ids)}:map={idx}{mute} [ao]"

    def _collapse_hls_variant_audio(self, track_list):
        """Audio tracks for the menu, without HLS quality-variant duplicates
        (see track_selection.collapse_variant_audio). The playing copy is the
        one shown, so the menu's radio state always matches a listed entry.
        Nor the unlabelled copy inside the video of a stream whose listed
        audio is all separate, unless it is what plays."""
        from . import hls_proxy, track_selection
        current = self._current_audio_track_id()
        tracks = track_selection.collapse_variant_audio(
            track_list or [],
            track_selection.hls_playing_program(track_list or []),
            current,
        )
        if hls_proxy.audio_all_separate(getattr(self, "_hls_master_session", None)):
            listed = [t for t in tracks if t.get("lang") or t.get("title") or t.get("external")
                      or int(t.get("id", 0)) == current]
            if any(t.get("lang") or t.get("title") for t in listed):
                return listed
        return tracks

    def _current_audio_track_id(self):
        """Selected audio track id, 0 when audio is off."""
        graph = getattr(self, "_audio_graph", None)
        if graph:
            return 0 if graph.get("muted") else int(graph.get("selected") or 0)
        aid = getattr(self.mpv, "aid", None)
        if isinstance(aid, bool) or aid in (None, "no", "auto"):
            return 0
        try:
            return int(aid)
        except (TypeError, ValueError):
            return 0

    def _set_audio_track(self, track_id):
        """Select an audio track (0 = off). Call on the GTK main thread."""
        graph = getattr(self, "_audio_graph", None)
        if not graph:
            self.mpv.aid = track_id if track_id > 0 else "no"
            return
        if track_id > 0:
            if track_id not in graph["ids"]:
                logger.warning(f"[AUDIO] aid={track_id} is not part of the audio graph {graph['ids']}")
                return
            graph["selected"] = track_id
            graph["muted"] = False
        else:
            graph["muted"] = True
        self.mpv["lavfi-complex"] = self._build_audio_graph(graph)
        self._sync_audio_track_ui()

    def _sync_audio_track_ui(self):
        graph = getattr(self, "_audio_graph", None)
        if not graph:
            return
        val = self._current_audio_track_id()
        if action := self.lookup_action("select-audio"):
            action.set_state(GLib.Variant("i", val))  # pyright: ignore[reportAttributeAccessIssue]
        if hasattr(self, "audio_tracks_menu_btn"):
            self.audio_tracks_menu_btn.props.icon_name = (
                "popcornbox-audio-symbolic" if val else "popcornbox-audio-off-symbolic"
            )

    def _on_audio_selected(self, action, parameter):
        track_id = parameter.get_int32()
        self._audio_configured_for_file = True
        self._user_selected_audio = True
        if track_id > 0:
            self._set_audio_track(track_id)
            tracks = getattr(self.mpv, "track_list", []) or []
            selected_track = next((track for track in tracks if track.get("type") == "audio" and int(track.get("id", 0)) == track_id), None)
            lang = selected_track.get("lang") if selected_track else None
            title = selected_track.get("title") if selected_track else None
            pref = {
                "track_id": track_id,
                "lang": lang,
                "title": title,
                "disabled": False,
            }
            item = getattr(self, "_current_playing_item", None)
            if item and isinstance(item, dict):
                item["audio_track_id"] = track_id
                item["audio_track_lang"] = lang
                item["audio_track_title"] = title
                item["audio_disabled"] = False
            self._remember_audio_preference(pref, item_context=item)
            if getattr(self, "_track_plan", None) is not None:
                self._track_plan["audio_pref"] = pref
            try:
                if selected_track:
                    audio_label = self._format_audio_label(selected_track, 1)
                    self.mpv.show_text(f"{_('Audio')}: {audio_label}")
            except Exception:
                pass
        else:
            try:
                self._set_audio_track(0)
            except Exception:
                pass
            pref = {
                "track_id": 0,
                "lang": None,
                "title": None,
                "disabled": True,
            }
            item = getattr(self, "_current_playing_item", None)
            if item and isinstance(item, dict):
                item["audio_track_id"] = 0
                item["audio_disabled"] = True
            self._remember_audio_preference(pref, item_context=item)
            if getattr(self, "_track_plan", None) is not None:
                self._track_plan["audio_pref"] = pref
            try:
                self.mpv.show_text(_("Audio: Off"))
            except Exception:
                pass
        action.set_state(parameter)

    def _left_out_audio(self):
        """[(language, name)] of the playing stream that are not among its
        tracks: it was opened without them to start sooner."""
        from . import hls_proxy
        return hls_proxy.left_out_audio(getattr(self, "_hls_master_session", None))

    def _on_left_out_audio_selected(self, _action, parameter):
        """Open the stream again with that language, from the same position."""
        from . import hls_proxy
        index = parameter.get_int32() - 1
        languages = self._left_out_audio()
        url = hls_proxy.same_quality(getattr(self, "_hls_master_session", None))
        stream = self._current_queue_stream()
        if not 0 <= index < len(languages) or not url or not stream:
            return
        lang, name = languages[index]
        self._remember_audio_preference({
            "track_id": None, "lang": lang or None, "title": None if lang else name, "disabled": False,
        }, item_context=getattr(self, "_current_playing_item", None))
        playback_trace("audio language chosen", f"{lang or name}: opening the stream with it")
        self._show_toast(_("Switching to {language}…").format(
            language=(i18n.known_name(api.get_language_name(lang)) if lang else "") or name or lang))
        position = getattr(self.mpv, "time_pos", None)
        self._reopen_stream(url, stream, start_time=float(position) if position else None)

    def _on_video_selected(self, action, parameter):
        track_id = parameter.get_int32()
        self.mpv.vid = track_id
        action.set_state(parameter)

    def _on_chapter_selected(self, action, parameter):
        chapter_index = parameter.get_int32()
        self.mpv.chapter = chapter_index
        action.set_state(parameter)
