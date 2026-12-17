# window_seek_preview.py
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

"""The seek bar's thumbnail preview: a second muted player that renders the frame under the pointer."""

import mpv
from typing import cast
from gettext import gettext as _
import time
from .utils import (
    logger,
    format_time,
    idle_add_once,
    timeout_add_once,
)
from .preferences import settings
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Gdk, GLib


class SeekPreviewMixin:
    """The seek bar's thumbnail preview: a second muted player that renders the frame under the pointer."""

    def setup_preview_player(self):
        if not self.is_local_path:
            self.thumb_preview.props.visible = False
            return

        try:
            params = cast(dict, self.mpv.video_params)
            v_width = params.get("w") or 1920
            v_height = params.get("h") or 1080
        except Exception:
            v_width, v_height = 1920, 1080

        if v_width >= v_height:
            # Horizontal or square
            width = 180
            height = int((v_height / v_width) * width)
        else:
            # Vertical
            height = 180
            width = int((v_width / v_height) * height)

        if self.preview_player is None:
            self.preview_player = mpv.MPV(
                vo="null",
                ao="null",
                hwdec=self.mpv.hwdec,
                ytdl=False,
                config=False,
                osc=False,
                terminal=False,
                load_scripts=False,
                msg_level="all=no",
                vd_lavc_threads=2,
                vd_lavc_fast=True,
                vd_lavc_skiploopfilter="all",
                vd_lavc_software_fallback=1,
                sws_scaler="fast-bilinear",
                demuxer_readahead_secs=0,
                demuxer_max_bytes="128KiB",
                hr_seek=False,
                gpu_dumb_mode=True,
                pause=True,
                ovc="rawvideo",
                of="image2",
                ofopts="update=1",
            )

            self.preview_player["load-osd-console"] = "no"
            self.preview_player["load-stats-overlay"] = "no"
            self.preview_player["load-auto-profiles"] = "no"
            self.preview_player["really-quiet"] = "yes"

            @self.preview_player.property_observer("time-pos")
            def pos_observer(_name, pos):
                if pos and pos >= 0:

                    def on_screenshot_ready(_, result):
                        if result is None:
                            self.thumb_preview.props.visible = False
                            return

                        self._apply_preview_texture(result)

                    if self.preview_player:
                        self.preview_player.command_async(
                            "screenshot-raw",
                            callback=on_screenshot_ready,
                        )

        self.preview_player.loadfile(self.mpv.path, "replace")
        self.preview_player["vf"] = (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,format=bgra"
        )

    def _update_video_preview(self):
        if (
            self.preview_player is None
            or not self.preview_player.path
            or self.last_preview_seek == int(self.hover_time)
        ):
            return

        self.last_preview_seek = int(self.hover_time)

        try:
            self.preview_player.command_async(
                "seek", self.hover_time, "absolute+keyframes"
            )
        except Exception:
            pass

    def _apply_preview_texture(self, res):
        try:
            self.thumb_preview.props.paintable = Gdk.MemoryTexture.new(
                res["w"],
                res["h"],
                Gdk.MemoryFormat.B8G8R8X8,
                GLib.Bytes.new(res["data"]),
                res["stride"],
            )
        except Exception as e:
            self.thumb_preview.props.visible = False
            logger.error(f"Preview texture error: {e}")

    def _on_progress_motion(self, _controller, x, y):
        if (x, y) == self.prev_prog_motion_xy:
            return

        self.prev_prog_motion_xy = (x, y)

        if self.late_preview_id > 0:
            GLib.source_remove(self.late_preview_id)

        self.late_preview_id = timeout_add_once(120, self._late_update_preview)

        width = self.video_progress_scale.get_width()
        duration = self.video_progress_adj.props.upper
        if width <= 0 or duration <= 0:
            return

        percentage = max(0, min(1, x / width))
        self.hover_time = percentage * duration

        self.curr_chapter_time = None
        curr_chapter = None

        for chapter in self.chapters:
            c_time = chapter.get("time", 0)
            if c_time <= self.hover_time:
                curr_chapter = chapter
                self.curr_chapter_time = c_time
            else:
                break

        time_str = format_time(self.hover_time)
        if curr_chapter:
            title = curr_chapter.get("title", _("Chapter"))
            title = GLib.markup_escape_text(title)
            markup = f"<b>{title}</b>\n{time_str}"
        else:
            markup = f"{time_str}"

        self.time_popover_label.set_markup(markup)

        clamped_x = max(2, min(x, width - 2))
        self.time_popover_rect.x = clamped_x
        self.time_popover_rect.y = 0
        self.time_popover_rect.width = 41
        self.time_popover.set_pointing_to(self.time_popover_rect)
        self.time_popover.popup()

        if not settings.get_boolean("thumbnail-preview") or not self.is_local_path:
            return

        curr_time = time.time()

        if curr_time - self.last_preview_update > 0.3:
            self.last_preview_update = curr_time
            idle_add_once(self._update_video_preview)

    def _late_update_preview(self):
        """Update preview when the cursor is stopped"""
        self.late_preview_id = 0
        idle_add_once(self._update_video_preview)
