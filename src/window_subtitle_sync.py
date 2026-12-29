# window_subtitle_sync.py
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


"""Subtitle files from the web, given the timing of the video that plays.

A file added to the video is compared with the video's own subtitles, in any
language (subtitle_index, subtitle_autosync). When it was made for another
release, a copy with the right times is shown instead. The file itself stays
in the menu, and only it is ever remembered: the copy fits this video alone."""

import hashlib
import os
import tempfile
import threading
import time
from gettext import gettext as _

from . import app_prefs, growing_file, subtitle_autosync, subtitle_index, seek_proxy, sync_debug
from .subtitle_files import is_from_stream, is_remote, is_synced_copy, note_synced_copy, unsynced
from .utils import logger, playback_trace
from gi.repository import GLib

# A smaller move than this is not worth another track in the menu.
SMALLEST_MOVE = 0.3
# A torrent's index is at the end of the file, which is asked for early.
TORRENT_TRIES, TORRENT_WAIT = 60, 5.0
_TEXT = (".srt", ".vtt", ".webvtt", ".ass", ".ssa")


def _path_of(track):
    return str(track.get("external-filename") or track.get("external_filename") or "")


class SubtitleSyncMixin:
    """Needs the window's mpv, _show_toast, get_user_sub_delay and _apply_external_subtitle."""

    def _subtitle_shown(self):
        tracks = list(getattr(self.mpv, "track_list", None) or [])
        return next((t for t in tracks if t.get("type") == "sub" and t.get("selected")), None), tracks

    def _autosync_subtitle(self):
        """The subtitle shown has changed (main thread)."""
        try:
            if not app_prefs.get("subtitles_autosync") or not getattr(self, "_mpv_file_loaded", False):
                return False
            shown, tracks = self._subtitle_shown()
            path = _path_of(shown or {})
            seq = getattr(self, "_file_load_seq", 0)
            if (not path or is_remote(path) or is_from_stream(path) or is_synced_copy(path)
                    or not path.lower().endswith(_TEXT) or getattr(self, "_autosync_tried", None) == (seq, path)):
                return False
            # Its synced copy is there, and the file itself was picked.
            if any(unsynced(_path_of(t))[0] == path and _path_of(t) != path for t in tracks):
                return False
            if path in self.__dict__.get("_autosync_declined", ()):
                return False
            saved = self._get_saved_external_subtitle()
            if saved and saved.get("own_timing") and saved.get("path") == path:
                return False
            film = str(self.mpv.path or "")
            if self.get_user_sub_delay():
                return False  # timed by hand
        except Exception as e:
            logger.debug(f"[SUBS] Auto sync not started: {e}")
            return False
        self._autosync_tried = (seq, path)
        job = {
            "seq": seq, "path": path, "film": film, "lang": shown.get("lang"), "title": shown.get("title"),
            "headers": dict(getattr(self, "_stream_http_headers", None) or {}),
            # Others in the same language, for when this one does not fit.
            "others": [] if getattr(self, "_user_selected_subtitle", False) is True else [
                {"path": _path_of(t), "lang": t.get("lang"), "title": t.get("title")} for t in tracks
                if t.get("type") == "sub" and t.get("lang") == shown.get("lang") and _path_of(t).lower().endswith(_TEXT)
                and _path_of(t) != path and os.path.isfile(_path_of(t))
                and not is_from_stream(_path_of(t)) and not is_synced_copy(_path_of(t))],
            "own_files": [_path_of(t) for t in tracks if t.get("type") == "sub"
                          and is_from_stream(_path_of(t)) and os.path.isfile(_path_of(t))],
        }
        threading.Thread(target=self._autosync_work, args=(job,), daemon=True, name="SubtitleAutoSync").start()
        return False

    def _autosync_current(self, job):
        return job["seq"] == getattr(self, "_file_load_seq", 0) and job["path"] == getattr(self, "_autosync_tried", (0, 0))[1]

    @staticmethod
    def _torrent_download(film):
        """(size, read) of the torrent that plays from ``film``, or None. Its
        server answers one reader at a time, and that is the player."""
        if not film.startswith("http://127.0.0.1:") or "/stream" not in film:
            return None
        from . import player
        with player._engines_lock:
            engines = list(player._engines.values())
        for engine in engines:
            url = getattr(engine, "stream_url", None)
            if url and film.startswith(url + "/") and engine.target:
                return engine.target["size"], engine.read_downloaded
        raise subtitle_index.NoIndex("a torrent that is gone")

    def _autosync_references(self, job):
        """[starts of the lines] of each subtitle the video itself has."""
        found = []
        for path in job["own_files"]:
            try:
                found.append(subtitle_autosync.spoken(subtitle_autosync.cues(subtitle_autosync.read_text(path)[0])))
            except OSError:
                pass
        if not found:
            film = growing_file.path_of(job["film"]) or job["film"]
            # The seek proxy holds a file only as far as it has come.
            if (is_remote(film) and ("/hls/" in film or ".m3u8" in film.lower() or seek_proxy.is_proxy_url(film))) or not (
                    is_remote(film) or os.path.isfile(film)):
                raise subtitle_index.NoIndex("not a file with an index")
            tries = 0
            while True:
                source = subtitle_index.Source(film, job["headers"], cancelled=lambda: not self._autosync_current(job),
                                               download=self._torrent_download(film))
                try:
                    tracks = subtitle_index.subtitle_tracks(source)
                    break
                except subtitle_index.NotYet:
                    tries += 1
                    if tries > TORRENT_TRIES or not self._autosync_current(job):
                        raise
                    time.sleep(TORRENT_WAIT)
            sync_debug.log(f"auto sync: {len(tracks)} subtitle track(s) in the index, {source.bytes // 1024} KB read")
            found = [t["starts"] for t in tracks]
        return sorted((f for f in found if len(f) >= subtitle_autosync.MIN_LINES), key=len, reverse=True)[:3]

    def _autosync_work(self, job):
        """Compare and write the copy (worker thread)."""
        result = None
        try:
            references = self._autosync_references(job)
            for file in [job, *job["others"]]:
                if not references or not self._autosync_current(job):
                    break
                result = self._synced_text(file, references)
                if result:
                    break
            if not result:
                sync_debug.log(f"auto sync: no certain match ({len(references)} reference(s))")
        except subtitle_index.NoIndex as e:
            sync_debug.log(f"auto sync: {e}")
        except Exception as e:
            logger.warning(f"[SUBS] Auto sync failed: {e}")
        if result:
            GLib.idle_add(self._show_synced_subtitle, job, result)

    def _synced_text(self, file, references):
        """{"file", "copy": path or None when it fits as it is, "move"}"""
        text, encoding = subtitle_autosync.read_text(file["path"])
        lines = subtitle_autosync.spoken(subtitle_autosync.cues(text))
        for reference in references:
            found = subtitle_autosync.match(lines, reference)
            if found:
                break
        else:
            return None
        move = subtitle_autosync.largest_move(found, lines)
        sync_debug.log(f"auto sync: {os.path.basename(file['path'])} matches {found.share:.0%} (chance {found.chance:.0%}), "
                       f"rate {found.rate:.4f}, offsets {[round(o, 2) for _line, o in found.parts]}")
        if move < SMALLEST_MOVE:
            return {"file": file, "copy": None, "move": move}
        folder = self.__dict__.get("_synced_folder")
        if folder is None:
            folder = self.__dict__["_synced_folder"] = tempfile.TemporaryDirectory(prefix="popcornbox-synced-")
        data = subtitle_autosync.retime(text, found, lines).encode(encoding, "replace")
        name = hashlib.sha256(file["path"].encode() + data).hexdigest()[:24]
        copy = os.path.join(folder.name, name + os.path.splitext(file["path"])[1].lower())
        with open(copy, "wb") as f:
            f.write(data)
        return {"file": file, "copy": copy, "move": move}

    def _show_synced_subtitle(self, job, result):
        """Main thread."""
        try:
            shown, _tracks = self._subtitle_shown()
            if not self._autosync_current(job) or _path_of(shown or {}) != job["path"] or self.get_user_sub_delay():
                return False  # something else was picked meanwhile
            self._autosync_matched_seq = job["seq"]
            file = result["file"]
            playback_trace("subtitle auto sync", f"move={result['move']:.1f}s")
            if result["copy"] is None:
                if file is not job:
                    self._apply_external_subtitle(file["path"], lang=file["lang"], title=file["title"], remember=False)
                return False
            note_synced_copy(result["copy"], file["path"], file["title"])
            title = file["title"] or os.path.basename(file["path"])
            self._apply_external_subtitle(
                result["copy"], lang=file["lang"], remember=False,
                # Translators: a subtitle's name in the menu, e.g. "External (eng), synced"
                title=_("{subtitle}, synced").format(subtitle=title))
            self._show_toast(_("Subtitles synced to this video"))
        except Exception as e:
            logger.warning(f"[SUBS] Could not show the synced subtitle: {e}")
        return False
