# filter_overflow.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""A row of filter widgets that moves the ones that do not fit into a menu.

The Discover dropdowns sit in the library header bar, between the category
buttons and the navigation buttons. When the window is too narrow for all of
them, the trailing ones move into the popover of a "More Filters" button at
the end of the row; when the window grows again they come back, in order.

Every item is measured wherever it currently lives, so the row's own size
never depends on where the items are: moving them cannot make the row
resize back and forth. Items are only reparented from an idle callback,
never during allocation.
"""

from gettext import gettext as _

import gi

gi.require_version("Gsk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Graphene, Gsk, Gtk


def _at(x):
    return Gsk.Transform().translate(Graphene.Point().init(x, 0))


def fitting_count(widths, available, spacing, reserved):
    """How many leading items fit in ``available`` pixels.

    ``widths`` are the natural widths of the collapsible items in order.
    ``reserved`` is the width the pinned widgets need (leading and trailing,
    spacing included) and is always taken. When not every item fits, room for
    the overflow button (its width counted in the second element of
    ``reserved`` when given as a pair) is kept too.
    """
    pinned, more = reserved if isinstance(reserved, tuple) else (reserved, 0)
    total = sum(widths) + spacing * len(widths) + pinned
    if total <= available:
        return len(widths)
    room = available - pinned - more - spacing
    used = 0
    for count, width in enumerate(widths):
        used += width + spacing
        if used > room:
            return count
    return len(widths)


class FilterOverflowBox(Gtk.Widget):
    """Horizontal row: leading pinned widgets, the collapsible items packed
    together as one linked group, the overflow button, trailing pinned
    widgets."""

    __gtype_name__ = "PopcornFilterOverflowBox"

    def __init__(self, spacing=6):
        super().__init__()
        self._spacing = spacing
        self._leading = []
        self._items = []
        self._trailing = []
        self._cut = 0  # items[:cut] are in the row, the rest in the popover
        self._relayout_source = 0
        self.set_overflow(Gtk.Overflow.HIDDEN)

        self._menu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for side in ("top", "bottom", "start", "end"):
            getattr(self._menu_box, f"set_margin_{side}")(6)
        popover = Gtk.Popover()
        popover.set_child(self._menu_box)
        self._more_btn = Gtk.MenuButton(
            icon_name="view-more-symbolic",
            tooltip_text=_("More Filters"),
            valign=Gtk.Align.CENTER,
        )
        # Kept visible so it always measures; shown or hidden as a child.
        self._more_btn.set_child_visible(False)
        self._more_btn.add_css_class("flat")
        self._more_btn.set_popover(popover)
        self._more_btn.set_parent(self)

        # The items in the row share one linked box: no gaps, joined corners.
        # Its explicit hexpand keeps the items' own from reaching the header.
        self._group = Gtk.Box(spacing=0, hexpand=False, valign=Gtk.Align.CENTER)
        self._group.add_css_class("linked")
        self._group.add_css_class("filter-group")
        self._group.insert_before(self, self._more_btn)

    # -- building ---------------------------------------------------------

    def _watch(self, widget):
        # An item in the popover is not our child: its changes would not
        # reach our size by themselves.
        widget.connect("notify::visible", self._on_item_changed)
        if isinstance(widget, Gtk.DropDown):
            widget.connect("notify::selected", self._on_item_changed)
            widget.connect("notify::model", self._on_item_changed)

    def _on_item_changed(self, *_args):
        self.queue_resize()

    def add_leading(self, widget):
        widget.insert_before(self, self._group)
        self._leading.append(widget)
        self._watch(widget)

    def add_item(self, widget):
        # Expands inside the group, so the group can share leftover room.
        widget.set_hexpand(True)
        if self._cut == len(self._items):
            self._group.append(widget)
            self._cut += 1
        else:
            self._menu_box.append(widget)
        self._items.append(widget)
        self._watch(widget)

    def add_trailing(self, widget):
        widget.set_parent(self)
        self._trailing.append(widget)
        self._watch(widget)

    @property
    def items(self):
        return list(self._items)

    @property
    def overflow_items(self):
        return self._items[self._cut:]

    @property
    def more_button(self):
        return self._more_btn

    @property
    def group(self):
        return self._group

    def do_dispose(self):
        if self._relayout_source:
            GLib.source_remove(self._relayout_source)
            self._relayout_source = 0
        child = self.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            child.unparent()
            child = following
        Gtk.Widget.do_dispose(self)

    # -- layout -----------------------------------------------------------

    @staticmethod
    def _natural_width(widget):
        if not widget.get_visible():
            return 0
        return widget.measure(Gtk.Orientation.HORIZONTAL, -1)[1]

    def _pinned_width(self):
        """Leading and trailing widgets, with a gap after each: before the
        group, between them, and after the group."""
        widths = [self._natural_width(w) for w in self._leading + self._trailing if w.get_visible()]
        return sum(widths) + self._spacing * len(widths)

    def _more_width(self):
        return self._more_btn.measure(Gtk.Orientation.HORIZONTAL, -1)[1] + self._spacing

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_measure(self, orientation, _for_size):
        everything = self._leading + self._items + self._trailing + [self._more_btn]
        if orientation == Gtk.Orientation.VERTICAL:
            minimum = natural = 0
            for widget in everything:
                if widget is self._more_btn or widget.get_visible():
                    m, n, _mb, _nb = widget.measure(orientation, -1)
                    minimum, natural = max(minimum, m), max(natural, n)
            return minimum, natural, -1, -1
        pinned = self._pinned_width()
        minimum = pinned + self._more_width()
        natural = pinned + sum(self._natural_width(w) for w in self._items)
        return minimum, max(minimum, natural), -1, -1

    def _wanted_cut(self, width):
        visible = [(i, w) for i, w in enumerate(self._items) if w.get_visible()]
        widths = [self._natural_width(w) for _i, w in visible]
        fit = fitting_count(widths, width, 0, (self._pinned_width(), self._more_width()))
        return visible[fit][0] if fit < len(visible) else len(self._items)

    def do_size_allocate(self, width, height, _baseline):
        cut = self._wanted_cut(width)
        wants_more = any(w.get_visible() for w in self._items[cut:])
        if (cut != self._cut or wants_more != self._more_btn.get_child_visible()) and not self._relayout_source:
            # Reparenting during allocation is not allowed: do it next.
            self._relayout_source = GLib.idle_add(self._relayout)
        # The overflow button and the trailing widgets keep to the right
        # edge; until the idle move runs, extra items are clipped under them.
        more = [self._more_btn] if self._more_btn.get_child_visible() else []
        tail = [w for w in more + self._trailing if w.get_visible()]
        tail_width = sum(self._natural_width(w) + self._spacing for w in tail)
        lead = [w for w in self._leading if w.get_visible()]
        x = 0
        for widget in lead:
            child_width = self._natural_width(widget)
            widget.allocate(child_width, height, -1, _at(x))
            x += child_width + self._spacing
        group_width = sum(self._natural_width(w) for w in self._items[:self._cut])
        if group_width and self._more_btn.get_child_visible():
            # The next item did not fit: the group's items widen into the
            # leftover room instead of leaving a gap before the menu button.
            group_width = max(group_width, width - x - tail_width)
        group_width = max(0, min(group_width, width - x))
        self._group.allocate(group_width, height, -1, _at(x))
        if group_width:
            x += group_width + self._spacing
        x = max(0, min(x, width - tail_width + self._spacing))
        for widget in tail:
            child_width = self._natural_width(widget)
            widget.allocate(child_width, height, -1, _at(x))
            x += child_width + self._spacing

    def _relayout(self):
        self._relayout_source = 0
        width = self.get_width()
        if width > 0:
            self.apply_cut(self._wanted_cut(width))
        return GLib.SOURCE_REMOVE

    def apply_cut(self, cut):
        """Put items[:cut] in the row and the rest in the popover, moving only
        the items that cross over so focus and open popups elsewhere stay."""
        cut = max(0, min(cut, len(self._items)))
        if cut < self._cut:
            for widget in reversed(self._items[cut:self._cut]):
                self._group.remove(widget)
                self._menu_box.prepend(widget)
        elif cut > self._cut:
            for widget in self._items[self._cut:cut]:
                self._menu_box.remove(widget)
                self._group.append(widget)
        self._cut = cut
        has_overflow = any(w.get_visible() for w in self._items[cut:])
        if not has_overflow:
            popover = self._more_btn.get_popover()
            if popover is not None:
                popover.popdown()
        self._more_btn.set_child_visible(has_overflow)
        self.queue_allocate()
