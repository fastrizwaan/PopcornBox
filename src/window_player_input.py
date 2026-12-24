# window_player_input.py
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

"""Player controls and input: play/pause, seeking, loop/shuffle, drag and drop, keyboard and mouse, the GL render area and idle inhibit."""

import gi
import mpv
import ctypes
from typing import cast
from gettext import gettext as _
import shlex
from .utils import (
    logger,
    is_local_path,
    format_time,
    get_display_param,
    idle_add_once,
    timeout_add_once,
    PrimaryClick,
    SecondaryClick,
    MBTN_MAP,
    KEY_REMAP,
    SUB_EXTS,
)
from . import window_clip
from .preferences import settings
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, Gio, Gdk, GLib, Gtk, GObject
from .window_common import (
    egl_get_proc_address,
    GL_FRAMEBUFFER_BINDING,
    glGetIntegerv,
    LIBRARY_WIDTH,
    LIBRARY_HEIGHT,
)


def compute_video_window_size(
    video_width,
    video_height,
    ref_width,
    ref_height,
    min_width=332,
    min_height=187,
):
    """Fit ``video_width x video_height`` inside ``ref_width x ref_height`` with no black bars."""
    if not video_width or not video_height or not ref_width or not ref_height:
        return None
    if video_width <= 0 or video_height <= 0 or ref_width <= 0 or ref_height <= 0:
        return None
    aspect_ratio = video_width / video_height
    ref_ratio = ref_width / ref_height
    if aspect_ratio >= ref_ratio:
        new_w = int(ref_width)
        new_h = int(round(ref_width / aspect_ratio))
    else:
        new_h = int(ref_height)
        new_w = int(round(ref_height * aspect_ratio))
    return max(min_width, new_w), max(min_height, new_h)


class PlayerInputMixin:
    """Player controls and input: play/pause, seeking, loop/shuffle, drag and drop, keyboard and mouse, the GL render area and idle inhibit."""

    def _update_play_pause_icon(self, paused):
        play = "popcornbox-playback-start-symbolic"
        pause = "popcornbox-playback-pause-symbolic"

        btn_icon = play if paused else pause
        self.play_pause_btn.set_icon_name(btn_icon)

        text = _("Play") if paused else _("Pause")
        self.play_pause_btn.update_property([Gtk.AccessibleProperty.LABEL], [text])

        self.icon_indicator.props.icon_name = pause if paused else play
        self._show_icon_indicator()
        self.app_mpris._update_playback_status(paused)

    def _update_duration(self, duration):
        if getattr(self, "_is_hls_proxy_active", False) and getattr(self, "_hls_total_duration", None):
            duration = self._hls_total_duration
        self.time_total_label.set_text(format_time(duration))

        if duration == 0:
            self.video_progress_scale.set_sensitive(False)
            self.time_popover.popdown()
            return

        self.video_progress_scale.set_sensitive(True)

        self.video_progress_adj.set_upper(duration)

        if duration >= 86400:
            chars = 10
        elif duration >= 3600:
            chars = 7
        elif duration >= 600:
            chars = 6
        else:
            chars = 5

        self.time_elapsed_label.set_width_chars(chars)
        if hasattr(self, "_sync_clip_btn"):
            self._sync_clip_btn()

    _HLS_RELATIVE_SEEK_DELTAS = {
        "left": -5.0,
        "right": 5.0,
        "wheel_left": -5.0,
        "wheel_right": 5.0,
        "shift+wheel_down": -5.0,
        "shift+wheel_up": 5.0,
        "j": -10.0,
        "l": 10.0,
    }

    @classmethod
    def _hls_relative_seek_delta(cls, combo: str | None) -> float | None:
        if not combo:
            return None
        return cls._HLS_RELATIVE_SEEK_DELTAS.get(combo.lower())

    def _cancel_hls_seek_debounce(self):
        wid = getattr(self, "_hls_seek_debounce_id", None)
        if wid is not None:
            try:
                GLib.source_remove(wid)
            except Exception:
                pass
            self._hls_seek_debounce_id = None
        self._hls_pending_seek_target = None

    def _seek_hls_proxy(self, target_val: float):
        if not getattr(self, "_is_hls_proxy_active", False) or not getattr(self, "_hls_session_id", None):
            return
        from . import hls_proxy
        self._cancel_hls_seek_debounce()
        actual_offset = hls_proxy.get_actual_offset(self._hls_session_id, target_val)
        self._snapshot_external_subtitles()
        self._hls_loading_target = actual_offset
        self._hls_time_offset = actual_offset
        new_url = hls_proxy.get_sliced_url(self._hls_session_id, offset=actual_offset)
        self._mpv_file_loaded = False
        self._arm_track_plan(new_url)
        try:
            self.mpv.command("loadfile", new_url, "replace")
        except Exception as e:
            logger.warning(f"Error seeking via HLS proxy: {e}")

    def _queue_hls_relative_seek(self, delta: float):
        """Accumulate and debounce relative seeks (LEFT/RIGHT/j/l/wheel) on sliced HLS streams."""
        from . import hls_proxy
        pending = getattr(self, "_hls_pending_seek_target", None)
        if pending is not None:
            base = float(pending)
        elif window_clip.choosing(self) and self._clip["wanted"] is not None:
            base = self._clip["wanted"]
        elif getattr(self, "_mpv_file_loaded", True) is False and getattr(self, "_hls_loading_target", None) is not None:
            base = float(self._hls_loading_target)
        else:
            try:
                raw_pos = float(getattr(self.mpv, "time_pos", 0.0) or 0.0)
            except Exception:
                raw_pos = 0.0
            base = raw_pos + float(getattr(self, "_hls_time_offset", 0.0) or 0.0)

        try:
            mpv_dur = float(getattr(self.mpv, "duration", 0.0) or 0.0)
        except Exception:
            mpv_dur = 0.0
        dur = getattr(self, "_hls_total_duration", None) or mpv_dur or 999999.0
        target_val = max(0.0, min(float(dur), base + float(delta)))
        self._hls_pending_seek_target = target_val
        window_clip.wants(self, target_val)

        wid = getattr(self, "_hls_seek_debounce_id", None)
        if wid is not None:
            try:
                GLib.source_remove(wid)
            except Exception:
                pass
            self._hls_seek_debounce_id = None

        try:
            arrow = "⯈⯈" if delta > 0 else "⯇⯇"
            self.mpv.command_async("show-text", f"{arrow} {format_time(target_val)}")
        except Exception:
            pass

        if hasattr(self, "video_progress_adj") and hasattr(self, "_on_progress_adjusted"):
            try:
                self.video_progress_adj.handler_block_by_func(self._on_progress_adjusted)
                self.video_progress_adj.props.value = target_val
                self.video_progress_adj.handler_unblock_by_func(self._on_progress_adjusted)
            except Exception:
                pass
        if hasattr(self, "time_elapsed_label"):
            try:
                if getattr(self, "show_remaining", False):
                    rem = max(0.0, float(dur) - target_val)
                    self.time_elapsed_label.props.label = f"-{format_time(rem)}"
                else:
                    self.time_elapsed_label.props.label = format_time(target_val)
            except Exception:
                pass

        cur_offset = float(getattr(self, "_hls_time_offset", 0.0) or 0.0)
        sid = getattr(self, "_hls_session_id", None)
        net_forward = delta > 0

        def _do_hls_seek():
            self._hls_seek_debounce_id = None
            seek_target = self._hls_pending_seek_target
            self._hls_pending_seek_target = None
            if seek_target is None:
                return False
            if net_forward and sid and not window_clip.choosing(self) and seek_target > cur_offset:
                snapped = hls_proxy.get_actual_offset(sid, seek_target)
                if snapped <= cur_offset:
                    next_off = hls_proxy.get_next_segment_offset(sid, seek_target)
                    if next_off is not None and next_off < float(dur):
                        seek_target = next_off
            self._seek_hls_proxy(seek_target)
            return False

        self._hls_seek_debounce_id = GLib.timeout_add(150, _do_hls_seek)

    def _on_progress_adjusted(self, adjustment):
        target_val = float(adjustment.props.value)
        window_clip.wants(self, target_val)
        wid = getattr(self, "_seek_debounce_id", None)
        if wid is not None:
            try:
                GLib.source_remove(wid)
            except Exception:
                pass
            self._seek_debounce_id = None

        def _do_seek():
            self._seek_debounce_id = None
            if getattr(self, "_is_hls_proxy_active", False):
                self._seek_hls_proxy(target_val)
            else:
                try:
                    self.mpv.command_async("seek", target_val, "absolute+exact" if window_clip.choosing(self) else "absolute+keyframes")
                except Exception as e:
                    logger.debug(f"Seek failed: {e}")
            return False

        self._seek_debounce_id = GLib.timeout_add(150, _do_seek)

    def _set_loop_state(self, loop, active):
        if loop == "playlist":
            self.mpv.loop_playlist = "inf" if active else "no"
            if active:
                self.mpv.loop_file = "no"
            self._update_playlist_nav_sensitivity()

        elif loop == "file":
            self.mpv.loop_file = "inf" if active else "no"
            if active:
                self.mpv.loop_playlist = "no"
                self.loop_playlist_btn.set_active(False)

    def _update_playlist_nav_sensitivity(self):
        try:
            count: int = cast(int, self.mpv.playlist_count) or 0
            pos: int = cast(int, self.mpv.playlist_pos) or 0
            loop_list_enabled: bool = self.mpv.loop_playlist == "inf"

            has_multiple: bool = count > 1

            # Past the ends of mpv's playlist, previous/next step through the
            # series' episodes or the collection's movies.
            media_prev: bool = self._has_media_neighbor(-1)
            media_next: bool = self._has_media_neighbor(+1)

            self.can_go_prev = (has_multiple and (loop_list_enabled or pos > 0)) or media_prev
            self.can_go_next = (has_multiple and (loop_list_enabled or pos < count - 1)) or media_next

            self.app_mpris._update_can_prev_next(self.can_go_prev, self.can_go_next)

            self.previous_btn.props.sensitive = self.can_go_prev
            self.next_btn.props.sensitive = self.can_go_next

            self.actions["previous"].props.enabled = self.can_go_prev
            self.actions["next"].props.enabled = self.can_go_next

            # A single title has nothing to step to: hide the buttons.
            show_nav: bool = has_multiple or media_prev or media_next
            self.previous_btn.props.visible = show_nav
            self.next_btn.props.visible = show_nav

            self.shuffle_toggle_btn.props.visible = has_multiple
            self.loop_playlist_btn.props.visible = has_multiple

            streams = self._playing_from_streams()
            self.playlist_btn.props.tooltip_text = _("Streams") if streams else _("Playlist")
        except mpv.ShutdownError:
            pass

    def _on_drop_enter(self, target, _x, _y):
        self.revealer_drop_indicator.set_reveal_child(True)
        drop = target.get_current_drop()
        formats = drop.get_formats()
        target_type = (
            Gdk.FileList if formats.contain_gtype(Gdk.FileList) else GObject.TYPE_STRING
        )

        def on_read_done(source, result):
            try:
                value = source.read_value_finish(result)

                if isinstance(value, Gdk.FileList):
                    f_name = value.get_files()[0].get_basename() or ""
                    f_name = f_name.lower()
                    is_playing = not self.mpv.idle_active

                    if is_playing and any(f_name.endswith(ext) for ext in SUB_EXTS):
                        self.drop_icon.props.icon_name = "popcornbox-subtitles-symbolic"
                        self.drop_label.props.label = _("Add Subtitle Track")
                        return

                self.drop_icon.props.icon_name = "popcornbox-playback-start-symbolic"
                self.drop_label.props.label = _("Play")

            except GLib.Error as e:
                logger.warning(f"File error path: {self.loaded_path}")
                idle_add_once(self._show_toast, _("File Error") + f": {e.message}")
                self.spinner.set_visible(False)
                return

        drop.read_value_async(target_type, GLib.PRIORITY_DEFAULT, None, on_read_done)
        return True

    def _on_drop_leave(self, _target):
        self.revealer_drop_indicator.set_reveal_child(False)
        self.drop_icon.set_from_icon_name("")
        self.drop_label.set_text("")

    def _on_drop(self, _target, value, _x, _y):
        first_file = True

        items: list[Gio.File] | list[str] = []

        if isinstance(value, Gdk.FileList):
            items = value.get_files()
        elif isinstance(value, str):
            items = [value]

        if items:
            self._ensure_video_output_ready()

        for item in items:
            mode = "replace" if first_file else "append-play"

            if isinstance(item, Gio.File):
                path = item.get_path() or item.get_uri()

                is_url = not is_local_path(path)  # URL Thumbnail

                if is_url:
                    self._clear_stream_failover()
                    self.mpv.loadfile(path, mode)
                    first_file = False
                    continue
                else:
                    try:
                        info = item.query_info(
                            "standard::content-type,standard::type",
                            Gio.FileQueryInfoFlags.NONE,
                            None,
                        )
                    except Exception as e:
                        logger.error(f"Drop error: {e}", exc_info=True)
                        idle_add_once(self._show_toast, str(e))
                        return

                file_type = info.get_file_type()
                mime_type = info.get_content_type() or ""

                if file_type == Gio.FileType.DIRECTORY:
                    self._clear_stream_failover()
                    self.mpv.loadfile(path, mode)
                    first_file = False
                    continue

                name = cast(str, item.get_basename()).lower()
                if name.endswith(SUB_EXTS):
                    if not self.mpv.core_idle:
                        self._apply_external_subtitle(path, lang="und", title=name, remember=True, copy_to_managed=True)
                    continue

                if mime_type.startswith(("video/", "audio/", "image/")) or is_url:
                    self._clear_stream_failover()
                    self.mpv.loadfile(path, mode)
                    first_file = False

            elif isinstance(item, str):  # URL string
                self._clear_stream_failover()
                self.mpv.loadfile(item, mode)
                first_file = False

            if mode == "replace":
                self.mpv.command_async("set", "pause", "no")

    def _sync_fullscreen(self, mpv_is_fs: bool):
        self.is_fs = mpv_is_fs
        self.fullscreen() if mpv_is_fs else self.unfullscreen()

    def _set_space_holding(self, hold):
        if hold:
            self.space_hold_id = 0
            if self.click_holding:
                return

            # prevent being able to open menus when clicking buttons while holding spacebar
            # because that causes issues with the internal gtk button handling (space activates it)
            # and it becomes impossible to activate anything again in the window with mouse clicks
            # unless a menu popover is opened again (with keyboard enter)
            self.set_can_target(False)

            self.space_holding = True

            try:
                self.mpv.pause = False
                self.prev_speed = cast(float, self.mpv["speed"])
                new_speed = self.prev_speed * 2
                self.mpv["speed"] = new_speed
                self.mpv.show_text(f"{new_speed:g}× ⯈⯈", "100000000")
            except mpv.ShutdownError:
                pass
        else:
            self.set_can_target(True)

            if self.space_hold_id:
                GLib.source_remove(self.space_hold_id)
                self.space_hold_id = 0

            if self.space_pressed:
                self.space_pressed = False
                try:
                    self.mpv["speed"] = self.prev_speed
                    self.mpv.show_text(f"{self.mpv['speed']:g}×")
                except mpv.ShutdownError:
                    pass

    def _on_key_event(self, _controller, keyval, _keycode, state, event_type):
        focused = self.get_focus()
        if isinstance(focused, (Gtk.Editable, Gtk.TextView)):
            return False

        key_name = Gdk.keyval_name(keyval)

        if window_clip.choosing(self) and self._on_clip_key(
                keyval, event_type, bool(state & Gdk.ModifierType.SHIFT_MASK)):
            return True

        if self.space_holding and event_type == "keyup":
            self._set_space_holding(False)

        if key_name in ("Tab", "ISO_Left_Tab", "Return"):
            self.revealer_ui.set_reveal_child(True)
            self._hide_ui_timeout(s=3)
            self._set_space_holding(False)
            return

        self.key_state = state
        clean_state = state & Gtk.accelerator_get_default_mod_mask()
        accel = Gtk.accelerator_name(keyval, clean_state)
        shortcuts_accel = "<Shift><Control>question"
        if self.app.get_actions_for_accel(accel) or accel == shortcuts_accel:
            self._set_space_holding(False)
            return

        mpv_key = chr(Gdk.keyval_to_unicode(keyval))
        mpv_key = KEY_REMAP.get(key_name, mpv_key)

        mods = []
        if state & Gdk.ModifierType.CONTROL_MASK:
            mods.append("Ctrl")
        if state & Gdk.ModifierType.ALT_MASK:
            mods.append("Alt")
        if state & Gdk.ModifierType.SHIFT_MASK:
            mods.append("Shift")

        combo = "+".join(mods + [mpv_key])

        if event_type == "keypress":
            if combo in self.nonrepeat_keys and combo in self.pressed_combos:
                return True
            self.pressed_combos.add(combo)
        elif event_type == "keyup":
            self.pressed_combos.discard(combo)

        if combo == "SPACE":
            if event_type == "keypress":
                if self.space_pressed:
                    return True

                self.space_pressed = True

                self.space_hold_id = timeout_add_once(
                    500, self._set_space_holding, True
                )
            elif event_type == "keyup":
                if self.space_hold_id:
                    GLib.source_remove(self.space_hold_id)
                    self.space_hold_id = 0

                if not self.space_holding:
                    self.mpv.command_async("keypress", "SPACE")
                    if self.space_pressed:
                        self.space_pressed = False

            self.space_holding = False
            return True

        if getattr(self, "_is_hls_proxy_active", False):
            delta = self._hls_relative_seek_delta(combo)
            if delta is not None:
                if event_type == "keypress":
                    self._queue_hls_relative_seek(delta)
                return True

        try:
            self.mpv.command_async(event_type, combo)
            return True
        except mpv.ShutdownError:
            pass

    def _on_click_pressed(self, gesture, _n_press, x, y):
        button = MBTN_MAP.get(gesture.get_button())
        self.left_clk = settings.get_int("left-click")
        self.right_clk = settings.get_int("right-click")

        if not button or self._is_hovering():
            return

        if button == "MBTN_RIGHT" and self.right_clk == SecondaryClick.CONTEXT_MENU:
            if not self.mpv.idle_active:
                rect = Gdk.Rectangle()
                rect.x = x
                rect.y = y
                self.context_popover_menu.set_pointing_to(rect)
                self.context_popover_menu.popup()
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)
                return

        if button != "MBTN_LEFT":
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

        # Back and forward dont trigger _on_click_released when video is playing (??)
        if button in ("MBTN_BACK", "MBTN_FORWARD"):
            self.mpv.command_async("keypress", button)
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            return

        self._show_ui()
        self._hide_ui_timeout()

    def _on_click_hold(self, gesture, *args):
        try:
            if self.space_holding or self._is_hovering():
                return

            self.click_holding = True
            self.mpv.pause = False
            self.prev_speed = cast(float, self.mpv["speed"])
            new_speed = self.prev_speed * 2
            self.mpv["speed"] = new_speed
            self.mpv.show_text(f"{new_speed:g}× ⯈⯈", "100000000")
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        except mpv.ShutdownError:
            pass

    def _on_click_released(self, gesture, n_press, _x, _y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)

        button = MBTN_MAP.get(gesture.get_button())

        ignored_btn = not button or button in ("MBTN_BACK", "MBTN_FORWARD")
        ignore_left = (
            self.is_inactive
            and button == "MBTN_LEFT"
            and self.left_clk == PrimaryClick.FOCUS_PLAY_PAUSE
        )

        if ignored_btn or ignore_left or self._is_hovering():
            return

        if self.click_delay_id:
            GLib.source_remove(self.click_delay_id)
            self.click_delay_id = 0

        def run_command(cmd):
            try:
                for sub_cmd in cmd.split(";"):
                    args = shlex.split(sub_cmd.strip())
                    self.mpv.command_async(*args)
            except Exception:
                pass

        if n_press == 1 and not self.click_holding:
            cmd_str = str(self.mouse_bindings.get(button))

            if button == "MBTN_LEFT" and self.left_clk != PrimaryClick.BYPASS:

                def click():
                    self.mpv.command_async("cycle", "pause")
                    self.click_delay_id = 0

                self.click_delay_id = timeout_add_once(self.click_time, click)

            elif button == "MBTN_RIGHT" and self.right_clk == SecondaryClick.PLAY_PAUSE:
                self.mpv.command_async("cycle", "pause")

            else:
                run_command(cmd_str)

        elif n_press == 2:
            button_dbl = f"{button}_DBL"
            cmd_str = self.mouse_bindings.get(button_dbl)
            run_command(cmd_str)

    def _cancel_click_hold(self, *args):
        if self.click_holding:
            try:
                self.mpv["speed"] = self.prev_speed
                self.mpv.show_text(f"{self.mpv['speed']:g}×")
            except mpv.ShutdownError:
                pass
            self.click_holding = False

    def _on_mouse_scroll(self, controller, dx, dy):
        event: Gdk.ScrollEvent = controller.get_current_event()

        if event.get_unit() == Gdk.ScrollUnit.SURFACE:  # Touchpad
            # Scale it down so it doesn't fire rapidly
            dx *= 0.1
            dy *= 0.1

        self.wheel_accum_x += dx
        self.wheel_accum_y += dy

        rel_dir: Gdk.ScrollRelativeDirection = event.get_relative_direction()  # type: ignore
        is_natural: bool = rel_dir == Gdk.ScrollRelativeDirection.INVERTED  # type: ignore
        UP: str = "WHEEL_DOWN" if is_natural else "WHEEL_UP"
        DOWN: str = "WHEEL_UP" if is_natural else "WHEEL_DOWN"
        LEFT: str = "WHEEL_RIGHT" if is_natural else "WHEEL_LEFT"
        RIGHT: str = "WHEEL_LEFT" if is_natural else "WHEEL_RIGHT"
        wheel: str | None = None

        self.key_state = event.get_modifier_state()

        mods = []
        if self.key_state & Gdk.ModifierType.CONTROL_MASK:
            mods.append("ctrl")
        if self.key_state & Gdk.ModifierType.ALT_MASK:
            mods.append("alt")
        if self.key_state & Gdk.ModifierType.SHIFT_MASK:
            mods.append("shift")

        # Only trigger if scrolled a full 'unit'
        if abs(self.wheel_accum_y) >= 1:
            wheel = UP if self.wheel_accum_y < 0 else DOWN
            self.wheel_accum_y = 0.0
        elif abs(self.wheel_accum_x) >= 1:
            wheel = RIGHT if self.wheel_accum_x > 0 else LEFT
            self.wheel_accum_x = 0.0

        if wheel:
            combo = "+".join(mods + [wheel])
            if getattr(self, "_is_hls_proxy_active", False):
                delta = self._hls_relative_seek_delta(combo)
                if delta is not None:
                    self._queue_hls_relative_seek(delta)
                    return True
            self.mpv.command_async("keypress", combo)

        return True

    def _on_mouse_scroll_volume(self, controller, _dx, dy):
        event: Gdk.ScrollEvent = controller.get_current_event()
        direction: Gdk.ScrollDirection = event.get_direction()
        rel_dir: Gdk.ScrollRelativeDirection = event.get_relative_direction()  # type: ignore
        is_natural: bool = rel_dir == Gdk.ScrollRelativeDirection.INVERTED  # type: ignore
        max_vol = cast(float, self.mpv.volume_max)
        step = dy if direction == Gdk.ScrollDirection.SMOOTH else dy * 5

        if is_natural:
            step = -step

        adj = self.volume_scale.get_adjustment()
        volume = adj.get_value()
        new_vol = int(volume - step)
        new_vol = max(adj.get_lower(), min(new_vol, max_vol))
        adj.set_value(new_vol)

        return True

    def _is_hovering(self):
        controls_motion = getattr(self, "motion_controls", None)
        controls_hover = bool(controls_motion and getattr(controls_motion, "props", None) and controls_motion.props.contains_pointer)
        header_motion = getattr(self, "motion_header", None)
        header_hover = bool(header_motion and getattr(header_motion, "props", None) and header_motion.props.contains_pointer)
        sep_motion = getattr(self, "motion_controls_separator", None)
        separator_hover = bool(sep_motion and getattr(sep_motion, "props", None) and sep_motion.props.contains_pointer)
        hovering = (controls_hover or header_hover) and not separator_hover
        return hovering

    def _ensure_video_output_ready(self):
        """Create mpv's render context before a local load.

        mpv's libmpv video output needs the render context that
        ``_on_realize_area`` creates when the video area is realized. The area
        is hidden while the player is idle, so a file loaded from idle (drop,
        Open Files/Folder/URL, command line) started before the context existed
        and mpv gave up with "No render context set" / "no video". Streams were
        fine because they show the area before loading. Realizing a hidden
        widget is allowed; the context then stays for the window's lifetime.
        Returns True when the context exists.
        """
        if getattr(self, "fbo", None) is not None:
            return True
        area = getattr(self, "gl_area", None)
        if area is None:
            return False
        area.set_visible(True)
        if area.get_root() is None:
            return False
        try:
            area.realize()
        except Exception as e:
            logger.warning(f"Could not prepare the video output: {e}")
        return getattr(self, "fbo", None) is not None

    def _show_video_output_error(self, area, detail):
        """Explain that video can't be shown, instead of GTK's raw GL error.

        This happens when the graphics driver can't be loaded, most often in
        the Flatpak after a host NVIDIA driver update, before the matching
        org.freedesktop.Platform.GL.nvidia-* extension is installed.
        """
        logger.error(f"Video output unavailable: {detail}")
        # GtkGLArea paints its error text ("No EGL configuration available")
        # over the video; the notice below replaces it.
        area.set_error(None)
        if getattr(self, "_video_error_page", None) is not None:
            return
        page = Adw.StatusPage(
            icon_name="dialog-warning-symbolic",
            title=_("Can't Show Video"),
            description=_(
                "Your graphics driver couldn't be loaded. Update your system "
                "(for the Flatpak, run <b>flatpak update</b>), then restart "
                "PopcornBox."
            ),
        )
        page.add_css_class("compact")
        # Let hover and clicks reach the player controls underneath.
        page.set_can_target(False)
        self.video_overlay.add_overlay(page)
        self._video_error_page = page

    def _on_realize_area(self, area):
        if error := area.get_error():
            self._show_video_output_error(area, error.message)
            return
        area.make_current()

        proc_address_fn = mpv.MpvGlGetProcAddressFn(
            lambda _inst, name: egl_get_proc_address(name)
        )

        display_param = get_display_param()

        try:
            self.mpv_ctx = mpv.MpvRenderContext(
                self.mpv,
                "opengl",
                opengl_init_params={
                    "get_proc_address": proc_address_fn,
                },
                **display_param,
            )
        except Exception as e:
            self.mpv_ctx = None
            self._show_video_output_error(area, e)
            return

        self.mpv_ctx.update_cb = lambda: idle_add_once(self.gl_area.queue_render)

        self.fbo = ctypes.c_int()

    def _on_render_area(self, area, _context):
        if getattr(self, "mpv_ctx", None) is None:
            return True
        try:
            glGetIntegerv(GL_FRAMEBUFFER_BINDING, self.fbo)

            new_frame = self.mpv_ctx.update()
            self.mpv_ctx.render(
                flip_y=True,
                opengl_fbo={
                    "w": area.get_width() * area.props.scale_factor,
                    "h": area.get_height() * area.props.scale_factor,
                    "fbo": self.fbo.value,
                },
            )
            if new_frame:
                self._on_frame_drawn()
            return True
        except Exception as e:
            logger.error(f"Render error: {e}", exc_info=True)
            return False

    def _safe_window_call(self, attr, default=None):
        fn = getattr(self, attr, None)
        if not callable(fn):
            return default
        try:
            return fn()
        except (TypeError, AttributeError, RuntimeError):
            return default

    def _is_window_fullscreen_or_maximized(self):
        if self._safe_window_call("is_fullscreen", False):
            return True
        if self._safe_window_call("is_maximized", False):
            return True
        # mpv's own fullscreen flag is mirrored into is_fs (_sync_fullscreen).
        # Asking mpv instead waited for its core on the UI thread: 0.2-0.4 s
        # each time while a file was loading.
        return bool(getattr(self, "is_fs", False))

    def _current_or_default_window_size(self):
        cur_w = self._safe_window_call("get_width", 0) or 0
        cur_h = self._safe_window_call("get_height", 0) or 0
        if cur_w > 0 and cur_h > 0:
            return int(cur_w), int(cur_h)
        default_sz = self._safe_window_call("get_default_size", None)
        if isinstance(default_sz, tuple) and len(default_sz) == 2:
            dw, dh = default_sz
            if dw and dh and dw > 0 and dh > 0:
                return int(dw), int(dh)
        return LIBRARY_WIDTH, LIBRARY_HEIGHT

    def _capture_pre_playback_window_size(self):
        if getattr(self, "_pre_playback_window_size", None) is not None:
            return
        if self._is_window_fullscreen_or_maximized():
            return
        stack = getattr(self, "main_stack", None)
        if stack is not None and hasattr(stack, "get_visible_child_name"):
            if stack.get_visible_child_name() == "player":
                return
        self._pre_playback_window_size = self._current_or_default_window_size()

    def _animate_window_size(self, target_w, target_h, duration_ms=220, on_done=None):
        target_w = max(332, int(target_w))
        target_h = max(187, int(target_h))

        prev_anim = getattr(self, "_window_resize_anim", None)
        if prev_anim is not None:
            self._window_resize_anim = None
            try:
                prev_anim.pause()
            except Exception:
                pass

        if self._is_window_fullscreen_or_maximized():
            self._window_resize_animating = False
            if callable(on_done):
                on_done()
            return

        cur_w, cur_h = self._current_or_default_window_size()
        if abs(cur_w - target_w) <= 1 and abs(cur_h - target_h) <= 1:
            self._window_resize_animating = False
            if (cur_w, cur_h) != (target_w, target_h):
                try:
                    self.set_default_size(target_w, target_h)
                except (TypeError, AttributeError, RuntimeError):
                    pass
            if callable(on_done):
                on_done()
            return

        mapped = bool(self._safe_window_call("get_mapped", False))
        if not mapped:
            self._window_resize_animating = False
            try:
                self.set_default_size(target_w, target_h)
            except (TypeError, AttributeError, RuntimeError):
                pass
            if callable(on_done):
                on_done()
            return

        self._window_resize_animating = True

        def _on_tick(progress):
            if getattr(self, "_window_resize_anim", None) is not anim:
                return
            w = max(332, int(round(cur_w + (target_w - cur_w) * progress)))
            h = max(187, int(round(cur_h + (target_h - cur_h) * progress)))
            try:
                self.set_default_size(w, h)
            except (TypeError, AttributeError, RuntimeError):
                pass

        def _on_finished(_anim):
            if getattr(self, "_window_resize_anim", None) is not anim:
                return
            self._window_resize_anim = None
            self._window_resize_animating = False
            if not self._is_window_fullscreen_or_maximized():
                try:
                    self.set_default_size(target_w, target_h)
                except (TypeError, AttributeError, RuntimeError):
                    pass
            if callable(on_done):
                on_done()

        try:
            target = Adw.CallbackAnimationTarget.new(_on_tick)
            anim = Adw.TimedAnimation.new(self, 0.0, 1.0, duration_ms, target)
            anim.set_easing(Adw.Easing.EASE_OUT_CUBIC)
            anim.connect("done", _on_finished)
            self._window_resize_anim = anim
            anim.play()
        except (TypeError, AttributeError, RuntimeError):
            self._window_resize_animating = False
            try:
                self.set_default_size(target_w, target_h)
            except (TypeError, AttributeError, RuntimeError):
                pass
            if callable(on_done):
                on_done()

    def _set_window_size(self, width, height, animate=True):
        if width <= 0 or height <= 0:
            return
        if self._is_window_fullscreen_or_maximized():
            return
        self._capture_pre_playback_window_size()
        ref_w, ref_h = getattr(self, "_pre_playback_window_size", None) or self._current_or_default_window_size()
        fitted = compute_video_window_size(width, height, ref_w, ref_h)
        if not fitted:
            return
        new_w, new_h = fitted
        if animate:
            self._animate_window_size(new_w, new_h)
        else:
            try:
                self.set_default_size(new_w, new_h)
            except (TypeError, AttributeError, RuntimeError):
                pass

    def _fit_window_to_video(self, force=False):
        if getattr(self, "_mpv_shutting_down", False):
            return
        stack = getattr(self, "main_stack", None)
        if stack is not None and hasattr(stack, "get_visible_child_name"):
            if stack.get_visible_child_name() != "player":
                return
        if getattr(self, "is_loading_stream", False) is True:
            # Resizing would move the loading screen: done when it goes away.
            self._fit_window_after_loading = True
            return
        if self._is_window_fullscreen_or_maximized():
            return
        mpv_inst = getattr(self, "mpv", None)
        if mpv_inst is None:
            return
        try:
            vid = mpv_inst._get_property("vid")
            if not vid or vid == "no":
                return
            dw = mpv_inst._get_property("video-params/dw") or mpv_inst._get_property("video-params/w")
            dh = mpv_inst._get_property("video-params/dh") or mpv_inst._get_property("video-params/h")
        except Exception:
            return
        if not dw or not dh or dw <= 0 or dh <= 0:
            return
        aspect_key = round(float(dw) / float(dh), 4)
        if not force and getattr(self, "_last_fitted_video_aspect", None) == aspect_key:
            return
        self._last_fitted_video_aspect = aspect_key
        self._set_window_size(int(dw), int(dh), animate=True)

    def _restore_pre_playback_window_size(self, animate=True):
        prev = getattr(self, "_pre_playback_window_size", None)
        self._pre_playback_window_size = None
        self._last_fitted_video_aspect = None
        if not prev or self._is_window_fullscreen_or_maximized():
            return

        def _after_restore():
            if hasattr(self, "_on_viewport_width_maybe_changed"):
                self._on_viewport_width_maybe_changed()

        if animate:
            self._animate_window_size(prev[0], prev[1], on_done=_after_restore)
        else:
            try:
                self.set_default_size(prev[0], prev[1])
            except (TypeError, AttributeError, RuntimeError):
                pass
            _after_restore()

    def _sync_inhibit(self):
        try:
            should_inhibit = not self.mpv.pause and not self.mpv.idle_active
        except mpv.ShutdownError:
            should_inhibit = False

        if should_inhibit and self.inhibit_cookie == 0:
            self.inhibit_cookie = self.app.inhibit(
                self,
                Gtk.ApplicationInhibitFlags.IDLE,
                _("Playing Media"),
            )
        elif not should_inhibit and self.inhibit_cookie != 0:
            self.app.uninhibit(self.inhibit_cookie)
            self.inhibit_cookie = 0

    def _show_icon_indicator(self):
        if self.mpv.idle_active or self.click_delay_id:
            return

        if not self.hide_icon_indicator:
            self.revealer_icon_indicator.set_reveal_child(True)
            timeout_add_once(350, self.revealer_icon_indicator.set_reveal_child, False)
