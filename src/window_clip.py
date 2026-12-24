# window_clip.py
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


"""The player's scissors button: choose a start and an end on the time bar,
each set with Enter, and the part between is saved as a clip (clips.py)."""

import logging
import os
import re

from gettext import gettext as _

from gi.repository import Gdk, GLib, Gtk

from . import growing_file, live_items, live_recorder

logger = logging.getLogger(__name__)

# The picture is where the time bar was dragged to.
CLOSE = 0.3
SETTLED_TICKS = 3
# Seconds the keys move the time by; a fifth with Shift.
STEPS = {"Left": -5, "Right": 5, "j": -10, "l": 10}
# From there the picture is loaded up to a time that a seek skipped.
BACK_SECONDS = 12.0


def exact_clock(seconds):
    """Hours, minutes, seconds and tenths."""
    tenths = max(0, round(float(seconds) * 10))
    return f"{live_recorder.clock(tenths // 10)}.{tenths % 10}"


def parse_time(text):
    """Seconds of a time typed as 1:02:33.5, 2:33 or 153; None for others."""
    parts = text.strip().replace(",", ".").split(":")
    if not 1 <= len(parts) <= 3 or not all(re.fullmatch(r"\d+", p) for p in parts[:-1]):
        return None
    if not re.fullmatch(r"\d+(\.\d*)?", parts[-1]):
        return None
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60 + float(part)
    return seconds


class ClipMixin:
    """The Clip button in the player's controls and the bar it opens."""

    def _add_clip_btn(self):
        # While choosing: start, end (None until set), wanted (the time dragged
        # to), seeks, still and at (bringing the picture there), resume (was it
        # playing).
        self._clip = None
        self._clip_timer = 0
        self.clip_btn = Gtk.Button(icon_name="edit-cut-symbolic", visible=False, focus_on_click=False,
                                   valign=Gtk.Align.END, halign=Gtk.Align.CENTER,
                                   tooltip_text=_("Save a Clip"))
        self.clip_btn.add_css_class("circular")
        self.clip_btn.add_css_class("flat")
        self.clip_btn.connect("clicked", self._on_clip_clicked)
        self.controls_wrap_box.insert_child_after(self.clip_btn, self.controls_separator)

        self.clip_bar = Gtk.Box(spacing=12, visible=False, halign=Gtk.Align.CENTER, margin_top=6)
        self.clip_bar.add_css_class("clip-bar")
        self.clip_label = Gtk.Label(use_markup=False)
        self.clip_label.add_css_class("heading")
        self.clip_label.add_css_class("numeric")
        # The time of the picture; another one can be typed.
        self.clip_entry = Gtk.Entry(width_chars=10, max_width_chars=10, xalign=0.5,
                                    tooltip_text=_("Drag the time bar, or type a time such as 1:02:33.5"))
        self.clip_entry.add_css_class("numeric")
        self.clip_entry.connect("activate", self._on_clip_time_typed)
        escape = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        escape.connect("key-pressed", self._on_clip_entry_key)
        self.clip_entry.add_controller(escape)
        self._clip_shown = ""  # what the entry was last given, not typed
        self.clip_length = Gtk.Label()
        self.clip_length.add_css_class("numeric")
        self.clip_set_btn = Gtk.Button(focus_on_click=False)
        self.clip_set_btn.add_css_class("pill")
        self.clip_set_btn.add_css_class("suggested-action")
        self.clip_set_btn.connect("clicked", lambda *_a: self._set_clip_time())
        cancel = Gtk.Button(label=_("Cancel"), tooltip_text=_("Cancel (Esc)"), focus_on_click=False)
        cancel.add_css_class("pill")
        cancel.connect("clicked", lambda *_a: self._end_clip())
        for child in (self.clip_label, self.clip_entry, self.clip_length, self.clip_set_btn, cancel):
            self.clip_bar.append(child)
        self.controls_wrap_box.get_parent().insert_child_after(self.clip_bar, self.controls_wrap_box)

    # What can be cut

    def _clip_source(self):
        """What plays, as clips.start() wants it, or None: live streams have
        no end, and a web page's video no link of its own."""
        from . import hls_proxy, seek_proxy
        try:
            path = self.mpv.path
            tracks = list(self.mpv.track_list or [])
        except Exception:
            return None
        path = growing_file.path_of(path) or path
        if not path or float(self.video_progress_adj.props.upper or 0) <= 0 or not self._clip_film_length():
            return None
        if live_items.is_live(getattr(self, "_current_playing_item", None) or {}) and not os.path.isfile(path):
            return None
        videos = [t for t in tracks if t.get("type") == "video" and not t.get("image") and not t.get("albumart")]
        video = next((t for t in videos if t.get("selected")), None)
        if video is None:
            return None
        # of: the same for as long as one video plays, whatever link it has.
        source = {"url": path, "headers": {}, "hls": False, "of": None}
        if path.startswith(("http://", "https://")):
            if self.mpv["ytdl"]:
                return None
            known = getattr(self, "_stream_source_url", None)
            ours = seek_proxy.is_proxy_url(path) or "/hls/" in path or path == known
            if seek_proxy.is_proxy_url(path):
                # The host itself cannot start in the middle of the file.
                source["of"] = known
            elif ours and known:
                source.update(url=known, headers=dict(self._stream_http_headers or {}),
                              pin=getattr(self, "_hls_variant_pin", None))
            source["hls"] = ("hls" in str(self.mpv.file_format or "") or hls_proxy.is_hls_stream(source["url"]))
        elif not os.path.isfile(path):
            return None
        own = [t for t in videos if not t.get("external")]
        source["of"] = source["of"] or source["url"]
        source["video"] = {"index": own.index(video) if video in own else 0, "codec": video.get("codec"),
                           "width": video.get("demux-w"), "height": video.get("demux-h")}
        source["audio"] = None
        audios = [t for t in tracks if t.get("type") == "audio"]
        audio = next((t for t in audios if t.get("id") == self._current_audio_track_id()), None)
        if audio is not None:
            own = [t for t in audios if not t.get("external")]
            source["audio"] = {"index": own.index(audio) if audio in own else 0, "lang": audio.get("lang")}
            if audio.get("external"):
                source["audio_url"] = audio.get("external-filename")
        return source

    def _clip_film_length(self):
        try:
            return float(getattr(self, "_hls_total_duration", None) or self.mpv.duration or 0)
        except Exception:
            return 0.0

    def _sync_clip_btn(self):
        if getattr(self, "clip_btn", None) is not None:
            self.clip_btn.set_visible(self._clip_source() is not None)

    # Choosing

    def _on_clip_clicked(self, _btn):
        if self._clip is not None:
            self._end_clip()
            return
        if self._clip_source() is None:
            return
        paused = bool(self.mpv.pause)
        self._clip = {"start": None, "wanted": None, "seeks": 0, "still": 0, "at": None,
                      "resume": not paused}
        self.mpv.pause = True
        self.clip_bar.set_visible(True)
        self._show_ui()
        self._clip_timer = GLib.timeout_add(150, self._clip_tick)
        self._show_clip()

    def _clip_position(self):
        if self._clip["wanted"] is not None:
            return self._clip["wanted"]
        try:
            return float(self.mpv.time_pos) + float(getattr(self, "_hls_time_offset", 0.0) or 0.0)
        except (TypeError, ValueError):
            return float(self.video_progress_adj.props.value)

    def _clip_at_end(self):
        """Played to the end of the video: that is the time meant."""
        if self._clip is not None and self._clip_film_length():
            self._clip.update(wanted=self._clip_film_length(), seeks=2, still=0, at=None)

    def _clip_tick(self):
        clip = self._clip
        if clip is None or self.main_stack.get_visible_child_name() != "player":
            self._clip_timer = 0
            self._end_clip()
            return GLib.SOURCE_REMOVE
        try:
            self._follow_clip(clip)
        except Exception as e:
            logger.debug("Clip position: %s", e)
        self._show_clip()
        return GLib.SOURCE_CONTINUE

    def _follow_clip(self, clip):
        """Bring the picture to the time dragged to. Seeking in HLS ends at
        the beginning of a segment or at the keyframe after that time."""
        wanted, raw = clip["wanted"], self.mpv.time_pos
        if wanted is None or raw is None:
            return
        if not self.mpv.pause:
            clip["wanted"] = None  # playing on from there
            return
        if (self._mpv_file_loaded is False or self.mpv.seeking or getattr(self, "_seek_debounce_id", None)
                or getattr(self, "_hls_seek_debounce_id", None)):
            clip["still"] = 0
            return
        # mpv tells the time it is asked for before the picture is there.
        clip["still"] += 1
        if clip["still"] < SETTLED_TICKS:
            return
        offset = float(getattr(self, "_hls_time_offset", 0.0) or 0.0)
        target = wanted - offset
        if clip["at"] is not None and abs(raw - clip["at"]) > 0.02:
            clip["wanted"] = None  # moved in another way, by a frame or a wheel
        elif abs(raw - target) < CLOSE or clip["seeks"] == 2:
            clip["at"] = raw
        elif raw < target:
            # Only to what is loaded: a seek beyond it would skip ahead.
            if (self.mpv.demuxer_cache_time or 0) >= target:
                self._clip_seek(target, 2)
        elif clip["seeks"] == 0:
            self._clip_seek(max(0.0, target - BACK_SECONDS), 1)

    def _clip_seek(self, position, seeks):
        self._clip.update(seeks=seeks, still=0)
        self.mpv.command_async("seek", position, "absolute+exact")

    def _show_clip(self):
        clip, now = self._clip, self._clip_position()
        if not self._clip_typing():
            self._clip_shown = exact_clock(now)
            if self.clip_entry.get_text() != self._clip_shown:
                self.clip_entry.set_text(self._clip_shown)
            self.clip_entry.remove_css_class("error")
        self.clip_length.set_visible(clip["start"] is not None)
        if clip["start"] is None:
            self.clip_label.set_text(_("Clip starts at"))
            self.clip_set_btn.set_label(_("Set Start"))
            self.clip_set_btn.set_tooltip_text(_("Set Start (Enter)"))
            return
        self.clip_label.set_text(_("Clip from {start} to").format(start=exact_clock(clip["start"])))
        self.clip_length.set_text(f"({exact_clock(now - clip['start'])})")
        self.clip_set_btn.set_label(_("Save Clip"))
        self.clip_set_btn.set_tooltip_text(_("Set End and Save (Enter)"))

    # Typing a time

    def _clip_typing(self):
        """The entry has the keyboard: what is in it is left alone."""
        focus = self.get_focus()
        return focus is not None and (focus is self.clip_entry or focus.is_ancestor(self.clip_entry))

    def _take_typed_time(self):
        """Go to the time in the entry. False when it is none of the video."""
        text = self.clip_entry.get_text()
        if text != self._clip_shown:
            seconds = parse_time(text)
            if seconds is None or seconds > self._clip_film_length() + 0.1:
                self.clip_entry.add_css_class("error")
                self._show_toast(_("Type a time within the video, such as 1:02:33.5"))
                return False
            seconds = min(seconds, self._clip_film_length())
            wants(self, seconds)  # also when the bar is there already
            self.video_progress_adj.set_value(seconds)
        self.set_focus(None)
        self._show_clip()
        return True

    def _on_clip_time_typed(self, _entry):
        """Enter shows the picture of that time; Enter again sets it."""
        if self._clip is not None:
            self._take_typed_time()

    def _on_clip_entry_key(self, _controller, keyval, _code, _state):
        if keyval != Gdk.KEY_Escape:
            return False
        self.set_focus(None)  # back to the time of the picture
        return True

    def _set_clip_time(self):
        from . import clips
        if self._clip_typing() and not self._take_typed_time():
            return
        clip, now = self._clip, self._clip_position()
        source = self._clip_source()
        if clip["start"] is None and source is not None:
            clip.update(start=now, of=source["of"])
            self._show_clip()
            return
        if source is None or source.pop("of") != clip["of"]:
            self._show_toast(_("This video cannot be cut"))
            self._end_clip()  # or another one plays by now
            return
        if now - clip["start"] < clips.SHORTEST:
            self._show_toast(_("The end has to be after the start"))
            return
        item = getattr(self, "_current_playing_item", None) or {}
        title = self.title_widget.get_title() or item.get("title") or _("Clip")
        source.update(start=round(clip["start"], 3), end=round(now, 3),
                      to_end=now >= self._clip_film_length() - 1,
                      item_id=item.get("id"), media_type=item.get("type"))
        self._end_clip(saved=True)
        clips.start(source, title, self)
        if source["url"].startswith(("http://127.0.0.1", "http://localhost")):
            # A torrent, or a host read through the seek proxy: closed with the player.
            self._show_toast(_("Saving the clip in Downloads. Keep the video open until it is done."))
        else:
            self._show_toast(_("Saving the clip in Downloads..."))

    def _end_clip(self, saved=False):
        """Stop choosing. A saved clip leaves the video paused, giving up
        goes on as before."""
        clip, self._clip = getattr(self, "_clip", None), None
        if getattr(self, "_clip_timer", 0):
            GLib.source_remove(self._clip_timer)
            self._clip_timer = 0
        if clip is None:
            return
        if self._clip_typing():
            self.set_focus(None)
        self.clip_bar.set_visible(False)
        self._hide_ui_timeout()
        if self.main_stack.get_visible_child_name() == "player":
            try:
                if saved:
                    self.mpv.pause = True
                elif clip["resume"] and not self.mpv.eof_reached:
                    self.mpv.pause = False
            except Exception:
                pass

    def _on_clip_key(self, keyval, event_type, shift=False):
        """True when the key was for the clip."""
        name = Gdk.keyval_name(keyval)
        if name in ("Return", "KP_Enter", "ISO_Enter", "Escape"):
            if event_type == "keypress":
                if name == "Escape":
                    self._end_clip()
                else:
                    self._set_clip_time()
            return True
        if name in STEPS:
            if event_type == "keypress":
                step = STEPS[name] / (5 if shift else 1)
                # As if dragged there.
                self.video_progress_adj.set_value(max(0.0, self._clip_position() + step))
            return True
        if name in ("comma", "period") and event_type == "keypress":
            self._clip["wanted"] = None  # a frame on or back: mpv tells where
        return False


def wants(win, position):
    """The time bar was moved: while choosing, that is the time meant."""
    clip = getattr(win, "_clip", None)
    if isinstance(clip, dict):
        clip.update(wanted=float(position), seeks=0, still=0, at=None)


def choosing(win):
    return isinstance(getattr(win, "_clip", None), dict)
