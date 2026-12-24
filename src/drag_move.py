# drag_move.py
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


"""Move the window by dragging a dialog anywhere, as Gtk.WindowHandle does for
the main window's content. Dialogs lie outside that handle, and only their
header bars moved the window."""

import gi
gi.require_version("Gdk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Graphene, Gtk


def _on_drag_update(gesture, dx, dy):
    widget = gesture.get_widget()
    _ok, x, y = gesture.get_start_point()
    if not widget.drag_check_threshold(int(x), int(y), int(x + dx), int(y + dy)):
        return
    native, device = widget.get_native(), gesture.get_device()
    surface = native.get_surface() if native else None
    if device is None or not isinstance(surface, Gdk.Toplevel):
        return
    ok, point = widget.compute_point(native, Graphene.Point().init(x, y))
    if not ok:
        return
    # Entries and sliders never get here: they claim the drag themselves. A
    # button or row dragged this far is no longer clicked.
    gesture.set_state(Gtk.EventSequenceState.CLAIMED)
    offset_x, offset_y = native.get_surface_transform()
    surface.begin_move(device, gesture.get_current_button(), point.x + offset_x, point.y + offset_y,
                       gesture.get_current_event_time())
    gesture.reset()


def allow(widget):
    """Let a drag anywhere on ``widget`` (a dialog or window) move its window."""
    if getattr(widget, "_drag_moves_window", False) is True:
        return
    widget._drag_moves_window = True
    drag = Gtk.GestureDrag(button=Gdk.BUTTON_PRIMARY)
    drag.connect("drag-update", _on_drag_update)
    widget.add_controller(drag)
