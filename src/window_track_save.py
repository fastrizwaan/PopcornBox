# window_track_save.py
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


"""The download icons in the player's subtitle and audio menus: what is shown
or heard is saved as a file of its own in Downloads (clips.py)."""

import os

from gettext import gettext as _

from gi.repository import Gio, GLib

from . import clips, growing_file, i18n, seek_proxy
from .subtitle_files import is_remote


def save_entry(label, action):
    """A menu entry with a download icon at its end."""
    button = Gio.MenuItem.new(label, action)
    button.set_attribute_value("verb-icon", GLib.Variant("s", "folder-download-symbolic"))
    buttons = Gio.Menu.new()
    buttons.append_item(button)
    entry = Gio.MenuItem.new_section(label, buttons)
    entry.set_attribute_value("display-hint", GLib.Variant("s", "inline-buttons"))
    return entry


class TrackSaveMixin:
    """Needs the window's mpv, _clip_source, _torrent_engine and _show_toast."""

    def _whole_video_source(self):
        """What plays, to be read from beginning to end. None, and the reason
        is shown, when that is not possible."""
        source = self._clip_source()
        if source is None:
            self._show_toast(_("This cannot be saved from this video"))
            return None
        playing = str(self.mpv.path or "")
        if seek_proxy.is_proxy_url(playing):
            # Our copy of the file is only as long as what was played.
            source.update(url=source["of"], headers=dict(getattr(self, "_stream_http_headers", None) or {}))
        elif growing_file.path_of(playing):
            if growing_file.is_growing(playing):
                self._show_toast(_("Wait until the video is downloaded completely"))
                return None
            source["url"] = growing_file.existing(source["url"])
        elif source["url"].startswith("http://127.0.0.1:") and "/stream" in source["url"]:
            # A torrent serves one reader, and that is the player.
            try:
                engine = self._torrent_engine(source["url"])
                path = engine and engine.finished_path()
            except Exception:
                path = None
            if not path:
                self._show_toast(_("Wait until the video is downloaded completely"))
                return None
            source["url"] = path
        source.pop("of", None)
        source.update(start=0.0, end=self._clip_film_length())
        return source

    def _start_track_save(self, source, track):
        from . import api
        item = getattr(self, "_current_playing_item", None) or {}
        title = self.title_widget.get_title() or item.get("title") or _("Video")
        lang = str(track.get("lang") or "").strip()
        source.update(lang=lang, item_id=item.get("id"), media_type=item.get("type"))
        language = i18n.known_name(api.get_language_name(lang)) if lang else ""
        clips.start(source, f"{title} ({language})" if language else title, self)

    def _on_save_audio(self, *_args):
        tracks = [t for t in (self.mpv.track_list or []) if t.get("type") == "audio"]
        track = next((t for t in tracks if t.get("id") == self._current_audio_track_id()), None)
        if track is None:
            self._show_toast(_("No audio track is selected"))
            return
        source = self._whole_video_source()
        if source is None:
            return
        source.update(kind="audio", codec=track.get("codec"))
        self._start_track_save(source, track)
        self._show_toast(_("Saving the audio in Downloads..."))

    def _on_save_subtitle(self, *_args):
        tracks = [t for t in (self.mpv.track_list or []) if t.get("type") == "sub"]
        track = next((t for t in tracks if t.get("selected")), None)
        if track is None:
            self._show_toast(_("No subtitle is shown. Choose one first"))
            return
        path = str(track.get("external-filename") or track.get("external_filename") or "")
        if path.startswith("file://"):
            path = GLib.filename_from_uri(path)[0]
        if path and (is_remote(path) or os.path.isfile(path)):
            # As it is shown: a synced copy has the times of this video.
            source = {"url": path, "start": 0.0, "end": 0.0, "file": True,
                      "headers": dict(getattr(self, "_stream_http_headers", None) or {}) if is_remote(path) else {}}
        else:
            source = self._whole_video_source()
            if source is None:
                return
            if source["hls"] or track.get("external") or track.get("codec") in ("eia_608", "eia_708"):
                self._show_toast(_("This subtitle cannot be saved"))
                return
            source["subtitle"] = [t.get("id") for t in tracks if not t.get("external")].index(track.get("id"))
        source.update(kind="subtitle", codec=track.get("codec"))
        self._start_track_save(source, track)
        self._show_toast(_("Saving the subtitle in Downloads..."))
