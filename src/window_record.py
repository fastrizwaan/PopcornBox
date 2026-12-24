# window_record.py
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


"""The player's Record button for live streams. The recording is a download
of its own (live_recorder.py): changing the channel or closing the player
leaves it running. Once it has a few seconds the player moves over to the
file being written, so the stream is read only once and pausing and seeking
back work on all that is recorded. At its end the live stream plays again."""

import logging

from gettext import gettext as _

from gi.repository import GLib, Gtk

from . import live_items

logger = logging.getLogger(__name__)

# Recorded before the player moves over to the file.
MOVE_OVER_SECONDS = 10
# Kept between the player and the end of the file: it grows a few seconds at a
# time.
MARGIN_SECONDS = 6
# A file on this computer that has not started by then will not.
START_SECONDS = 8


class RecordMixin:
    """The Record button in the player's controls."""

    def _add_record_btn(self):
        self.record_btn = Gtk.Button(icon_name="media-record-symbolic", visible=False,
                                     valign=Gtk.Align.END, halign=Gtk.Align.CENTER)
        self.record_btn.add_css_class("circular")
        self.record_btn.add_css_class("flat")
        self.record_btn.connect("clicked", self._on_record_clicked)
        self._record_timer = 0
        self._record_move = None  # a recording the player is to move over to
        self.controls_wrap_box.insert_child_after(self.record_btn, self.controls_separator)

    def _recordable_stream(self):
        """The live stream playing, or None."""
        from . import api
        item = getattr(self, "_current_playing_item", None) or {}
        stream = self._current_queue_stream()
        if not stream or not live_items.is_live(item) or not api._is_remote_http_url(stream.get("url") or ""):
            return None
        return stream

    def _sync_record_btn(self):
        """Show the button for a live stream, and what it does now."""
        from . import http_downloader, live_recorder
        stream = self._recordable_stream()
        self.record_btn.set_visible(stream is not None)
        if stream is None:
            return
        key = http_downloader.active_recording(stream["url"])
        if key:
            seconds = (http_downloader.get_http_download_stats(key) or {}).get("recordedSeconds") or 0
            self._move_to_recording(key, seconds)
            self.record_btn.add_css_class("recording")
            self.record_btn.set_tooltip_text(
                _("Stop Recording ({time})").format(time=live_recorder.clock(seconds)))
        else:
            self.record_btn.remove_css_class("recording")
            self.record_btn.set_tooltip_text(_("Record"))
        if not self._record_timer:
            # While a live stream is open: a recording ends by itself.
            self._record_timer = GLib.timeout_add_seconds(1, self._record_tick)

    def _record_tick(self):
        self._sync_record_btn()
        if self.record_btn.get_visible():
            return GLib.SOURCE_CONTINUE
        self._record_timer = 0
        return GLib.SOURCE_REMOVE

    def _on_record_clicked(self, _btn):
        from . import api, http_downloader, live_recorder
        stream = self._recordable_stream()
        if stream is None:
            return
        url = stream["url"]
        key = http_downloader.active_recording(url)
        if key:
            http_downloader.finish_recording(key)
            self._show_toast(_("Recording saved in Downloads"))
        else:
            item = self._current_playing_item
            http_downloader.start_http_download(
                url, torrent=stream, headers=api.extract_stream_headers(stream, url=url),
                clean_title=item.get("title") or item.get("stream_title"),
                item_id=item.get("id"), media_type=item.get("type"), window=self,
                record_seconds=live_recorder.DEFAULT_SECONDS)
            self._record_move = {"url": url, "position": self.mpv.time_pos or 0.0}
        self._sync_record_btn()

    def _move_to_recording(self, key, recorded):
        """Play the file being recorded in place of the stream, at the point
        the stream is at."""
        from . import database, http_downloader
        move = self._record_move
        if not move or recorded < MOVE_OVER_SECONDS:
            return
        self._record_move = None
        if (move["url"] != (self._current_queue_stream() or {}).get("url") or self.is_loading_stream
                or self.main_stack.get_visible_child_name() != "player"):
            return
        record = next((d for d in database.get_downloads() if d.get("info_hash") == key), None)
        link = record and http_downloader.playable_url(key, record.get("file_path"))
        if not link:
            return
        # Both began near the live edge: as far on as the stream has played.
        start = (self.mpv.time_pos or 0.0) - move["position"]
        paused = self.mpv.pause
        self._play_stream(link, self._playing_live_title(), preserve_queue=True,
                          start_time=max(0.0, min(start, recorded - MARGIN_SECONDS)))
        self._watching_recording = True
        GLib.timeout_add_seconds(START_SECONDS, self._check_recording_started, link)
        if paused:
            self.mpv.pause = True

    def _check_recording_started(self, link):
        if self._watching_recording and self.is_loading_stream and self.mpv.path == link:
            logger.warning("The recording does not play yet")
            self._back_to_live()
        return GLib.SOURCE_REMOVE

    def _playing_live_title(self):
        item = getattr(self, "_current_playing_item", None) or {}
        return item.get("stream_title") or item.get("title")

    def _back_to_live(self):
        """The recording being watched is over, or goes on in another file
        after an interruption."""
        from . import api
        if not getattr(self, "_watching_recording", False):
            return
        self._watching_recording = False
        stream = self._recordable_stream()
        if stream and self.main_stack.get_visible_child_name() == "player":
            logger.info("Back from the recording to the live stream")
            self._play_stream(stream["url"], self._playing_live_title(),
                              headers=api.extract_stream_headers(stream, url=stream["url"]), preserve_queue=True)
            self._unpause_when_loaded = True
