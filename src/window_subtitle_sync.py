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
language (subtitle_index, subtitle_autosync), or, when it has none, with what
is said in it (sound_reader, subtitle_listen). When the file was made for another
release, a copy with the right times is shown instead. The file itself stays
in the menu, and only it is ever remembered: the copy fits this video alone."""

import hashlib
import os
import tempfile
import threading
import time
from concurrent.futures import Future
from gettext import gettext as _

from . import app_prefs, growing_file, subtitle_autosync, subtitle_index, seek_proxy, sync_debug
from .subtitle_files import is_from_stream, is_remote, is_synced_copy, note_synced_copy, unsynced
from .utils import logger, playback_trace
from gi.repository import GLib

# A smaller move than this is not worth another track in the menu.
SMALLEST_MOVE = 0.3
# A torrent's index is at the end of the file, which is asked for early.
TORRENT_TRIES, TORRENT_WAIT = 60, 5.0
# Seconds the player must have ahead before a stream is read once more, and
# how long a running download is waited for.
ENOUGH_AHEAD, DOWNLOAD_SECONDS = 15.0, 3600
# The most that is read of a stream to listen to it.
MOST_BYTES = 500_000_000
_TEXT = (".srt", ".vtt", ".webvtt", ".ass", ".ssa")


def _path_of(track):
    return str(track.get("external-filename") or track.get("external_filename") or "")


class _NotHeard(Exception):
    """Why a video cannot be listened to."""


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
        engine = SubtitleSyncMixin._torrent_engine(film)
        return engine and (engine.target["size"], engine.read_downloaded)

    @staticmethod
    def _torrent_engine(film):
        if not film.startswith("http://127.0.0.1:") or "/stream" not in film:
            return None
        from . import player
        with player._engines_lock:
            engines = list(player._engines.values())
        for engine in engines:
            url = getattr(engine, "stream_url", None)
            if url and film.startswith(url + "/") and engine.target:
                return engine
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
        result, references = None, []
        try:
            try:
                references = self._autosync_references(job)
            except subtitle_index.NoIndex as e:
                sync_debug.log(f"auto sync: {e}")
            for file in [job, *job["others"]]:
                if not references or not self._autosync_current(job):
                    break
                result = self._synced_text(file, references)
                if result:
                    break
            if not result:
                # A video's own subtitles can be signs and songs only.
                result = self._autosync_listen(job, only_files=bool(references))
            if not result:
                sync_debug.log(f"auto sync: no certain match ({len(references)} reference(s))")
        except Exception as e:
            logger.warning(f"[SUBS] Auto sync failed: {e}")
        if result:
            GLib.idle_add(self._show_synced_subtitle, job, result)

    # Listening, for videos without subtitles of their own

    def _autosync_wait(self, job, ready, seconds):
        """Until ``ready()``; False when it takes longer or another subtitle
        or video is shown."""
        end = time.monotonic() + seconds
        while self._autosync_current(job):
            if ready():
                return True
            if time.monotonic() > end:
                return False
            time.sleep(1.0)
        return False

    def _sound_source(self, job):
        """What to listen to, as clips.py describes a video, or None."""
        answer = Future()

        def ask():
            try:
                source = self._clip_source() if self._autosync_current(job) else None
                answer.set_result(source and {
                    **source, "length": self._clip_film_length(), "size": self._film_size()})
            except Exception as e:
                answer.set_exception(e)
            return False
        GLib.idle_add(ask)
        return answer.result(timeout=30)

    def _film_size(self):
        """The size of the file that plays; 0 for a playlist."""
        try:
            return int(self.mpv.file_size or 0)
        except Exception:
            return 0

    def _file_on_disk(self, job):
        """The path of the whole video, None when it is a stream. Waits for a
        download that is still running."""
        film = job["film"]
        if not is_remote(film):
            return film
        if growing_file.path_of(film):
            if not self._autosync_wait(job, lambda: not growing_file.is_growing(film), DOWNLOAD_SECONDS):
                raise _NotHeard("still being downloaded")
            return growing_file.existing(growing_file.path_of(film))
        engine = self._torrent_engine(film)
        if engine is None:
            return None
        if not self._autosync_wait(job, engine.finished_path, DOWNLOAD_SECONDS):
            raise _NotHeard("still being downloaded")
        return engine.finished_path()

    def _autosync_listen(self, job, only_files=False):
        choice = app_prefs.get("subtitles_autosync_listen")
        if choice == app_prefs.LISTEN_NEVER or not self._autosync_current(job):
            return None
        # Read when numpy is loaded. One thread: the player needs the others.
        os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
        try:
            from . import sound_reader, subtitle_listen
        except ImportError as e:
            sync_debug.log(f"auto sync: cannot listen: {e}")
            return None
        try:
            path = self._file_on_disk(job)
            if path is None and (only_files or choice != app_prefs.LISTEN_ALWAYS):
                return None
            if path is None and seek_proxy.is_proxy_url(job["film"]):
                raise _NotHeard("the host does not serve parts of the file")
            if not self._autosync_wait(job, lambda: bool(getattr(self, "_playback_ready", False)), 60):
                return None
            source = self._sound_source(job)
            if not source:
                raise _NotHeard("not a video that can be listened to")
            if path:
                source.update(url=path, headers={}, hls=False)
            speech, whole = self._heard_speech(job, source, bool(path) or bool(source.get("audio_url")))
        except (_NotHeard, sound_reader.Unheard) as e:
            sync_debug.log(f"auto sync: not heard: {e}")
            return None
        for file in [job, *job["others"]]:
            if not self._autosync_current(job):
                return None
            text, encoding = subtitle_autosync.read_text(file["path"])
            shown = {}
            for start, end, speaks in subtitle_autosync.cues(text):
                if speaks and end > start:
                    shown.setdefault(start, end)
            lines = sorted(shown.items())
            found = subtitle_listen.match(lines, speech, whole)
            if found:
                return self._synced_result(file, text, encoding, [start for start, _end in lines], found)
        return None

    def _heard_speech(self, job, source, whole):
        """(what subtitle_listen.match() compares with, whether that is all of
        the sound). Kept while the same video plays: a seek in some streams
        opens it again."""
        import numpy as np
        from . import sound_reader, speech
        key = (source["of"] or source["url"], (source.get("audio") or {}).get("index"))
        kept = self.__dict__.get("_speech_heard")
        if not kept or kept["key"] != key:
            kept = self.__dict__["_speech_heard"] = {"key": key, "whole": None, "samples": {}}
        if kept["whole"] is not None:
            return kept["whole"], True

        def stopped():
            return not self._autosync_current(job)
        starts = sound_reader.sample_starts(source["length"])
        if not whole and not source["hls"]:
            needed = source["size"] / source["length"] * sound_reader.SAMPLE_SECONDS * len(starts)
            if needed > MOST_BYTES:
                raise _NotHeard(f"that takes {needed / 1e6:.0f} MB of the stream")
        missing = [s for s in starts if round(s) not in kept["samples"]]
        begun = time.monotonic()
        if whole or missing:
            sound = sound_reader.Sound(source, stopped)
            try:
                if whole:
                    kept["whole"] = sound.speech()
                for start in [] if whole else missing:
                    if not self._autosync_wait(job, self._player_has_enough, 120):
                        raise _NotHeard("the stream is too slow for more than playing it")
                    kept["samples"][round(start)] = sound.speech(start, sound_reader.SAMPLE_SECONDS)
            finally:
                sound.close()
        playback_trace("subtitle auto sync heard", f"whole={whole} in {time.monotonic() - begun:.0f}s")
        sync_debug.log(f"auto sync: heard {'all' if whole else len(starts)} in {time.monotonic() - begun:.1f}s")
        if whole:
            return kept["whole"], True
        line = np.full(int(source["length"] / speech.STEP) + 2000, np.nan, np.float32)
        for start in starts:
            said = kept["samples"][round(start)]
            at = round(start / speech.STEP)
            line[at:at + len(said)] = said[:len(line) - at]
        return line, False

    def _player_has_enough(self):
        """Whether the stream can be read once more without a pause in it."""
        try:
            if self.mpv.paused_for_cache:
                return False
            ahead = float(self.mpv.demuxer_cache_duration or 0)
            left = float(self.mpv.duration or 0) - float(self.mpv.time_pos or 0)
        except Exception:
            return False
        return ahead >= min(ENOUGH_AHEAD, max(0.0, left - 5))

    # Results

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
        return self._synced_result(file, text, encoding, lines, found)

    def _synced_result(self, file, text, encoding, lines, found):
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
