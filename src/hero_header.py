# hero_header.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Home hero under the header bar.

On Home with the hero banner, the header bar and the Home search toolbar
float over the content (a Gtk.Overlay), transparent with a dark top
gradient, so the hero artwork runs from the top of the window. The hero is
full-bleed there and fades into the window background. Once content scrolls
under the bar it turns solid again. Every other library view keeps the
normal stacked layout (bar above content).

The library page's top-level box holds ``header_stack``,
``discover_options_revealer`` and ``library_stack``. ``install`` moves the
first two into one top-bar box and puts ``library_stack`` in an overlay;
``_apply`` moves the top bar between "above the overlay" and "over it".
Mode changes run on idle: they are often triggered by clicks on the header's
own buttons, which must not be reparented mid-click.
"""

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk

# Pixels per wheel notch when forwarding scrolls from the floating bar.
WHEEL_STEP = 60


def wants_hero_mode(win):
    """Hero mode: Home's feed is showing in the library page with a hero.

    Deliberately not tied to the hero's visibility: typing in the Home
    search hides the hero, and flipping the layout then would move the
    search entry and drop its focus after the first keystroke.
    """
    main = getattr(win, "main_stack", None)
    if main is not None and main.get_visible_child_name() not in (None, "library"):
        return False
    lib = getattr(win, "library_stack", None)
    if lib is None or lib.get_visible_child_name() != "discover":
        return False
    cats = getattr(win, "category_btn_stack", None)
    if cats is None or cats.get_visible_child_name() != "home":
        return False
    headers = getattr(win, "header_stack", None)
    if headers is not None and headers.get_visible_child_name() not in (None, "library_header"):
        return False
    box = getattr(win, "discover_box", None)
    return getattr(box, "_home_hero", None) is not None


def content_top_margin(hero_visible, topbar_height):
    """Top margin for the Home feed in hero mode: none under the visible hero
    (it runs under the bar on purpose), the bar's height when the hero is
    hidden so the first row is not covered."""
    return 0 if hero_visible else max(0, int(topbar_height))


def is_solid(scroll_value, hero_visible, hero_height, topbar_height):
    """Whether the floating bar needs its solid background: as soon as
    content other than the hero would show under it."""
    if not hero_visible:
        return True
    return scroll_value > max(0, hero_height - topbar_height - 1)


def install(win):
    header_stack = getattr(win, "header_stack", None)
    revealer = getattr(win, "discover_options_revealer", None)
    lib = getattr(win, "library_stack", None)
    if header_stack is None or revealer is None or lib is None:
        return
    page = header_stack.get_parent()
    if page is None or revealer.get_parent() is not page or lib.get_parent() is not page:
        return
    if getattr(win, "_hero_header_installed", False):
        return
    win._hero_header_installed = True

    for widget in (header_stack, revealer, lib):
        page.remove(widget)
    topbar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    topbar.add_css_class("library-topbar")
    topbar.append(header_stack)
    topbar.append(revealer)
    overlay = Gtk.Overlay()
    overlay.set_child(lib)
    lib.set_vexpand(True)
    page.append(topbar)
    page.append(overlay)

    win._library_page_box = page
    win._library_topbar = topbar
    win._library_overlay = overlay
    win._hero_mode = False
    # Behind the floating bar once rows scroll under it: the window's blurred
    # backdrop, so the bar keeps looking see-through (window_backdrop.py).
    from .window_backdrop import BackdropSlice
    slice_ = BackdropSlice(win)
    slice_.set_valign(Gtk.Align.START)
    slice_.set_visible(False)
    overlay.add_overlay(slice_)
    win._library_topbar_slice = slice_
    if hasattr(win, "_backdrop_slices"):
        win._backdrop_slices.append(slice_)

    # Wheel/touchpad scrolling over the floating bar still scrolls the feed.
    scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
    scroll.connect("scroll", lambda c, dx, dy: _forward_scroll(win, c, dy))
    topbar.add_controller(scroll)

    def queue(*_a):
        queue_update(win)
        from . import window_backdrop
        window_backdrop.queue_update(win)

    for attr, signal in (
        ("library_stack", "notify::visible-child-name"),
        ("category_btn_stack", "notify::visible-child-name"),
        ("header_stack", "notify::visible-child-name"),
        ("main_stack", "notify::visible-child-name"),
        ("discover_scrolled", "notify::child"),
    ):
        obj = getattr(win, attr, None)
        if obj is not None:
            obj.connect(signal, queue)
    adj = win.discover_scrolled.get_vadjustment() if getattr(win, "discover_scrolled", None) else None
    if adj is not None:
        adj.connect("value-changed", lambda *_a: update_solid(win))
    revealer.connect("notify::child-revealed", queue)
    queue_update(win)


def _forward_scroll(win, controller, dy):
    if not getattr(win, "_hero_mode", False):
        return False
    adj = win.discover_scrolled.get_vadjustment()
    step = dy if controller.get_unit() == Gdk.ScrollUnit.SURFACE else dy * WHEEL_STEP
    adj.set_value(adj.get_value() + step)
    return True


def queue_update(win):
    if getattr(win, "_hero_header_pending", False):
        return
    win._hero_header_pending = True

    def run():
        win._hero_header_pending = False
        _apply(win, wants_hero_mode(win))
        return False

    GLib.idle_add(run)


def _apply(win, on):
    topbar = getattr(win, "_library_topbar", None)
    if topbar is None:
        return
    hero = getattr(getattr(win, "discover_box", None), "_home_hero", None)
    if on != getattr(win, "_hero_mode", False):
        # Keep keyboard focus (e.g. the search entry) across the move.
        focus = win.get_focus() if hasattr(win, "get_focus") else None
        keep_focus = focus is not None and focus.is_ancestor(topbar)
        cursor = focus.get_position() if keep_focus and isinstance(focus, Gtk.Editable) else None
        page, overlay = win._library_page_box, win._library_overlay
        if on:
            page.remove(topbar)
            topbar.set_valign(Gtk.Align.START)
            overlay.add_overlay(topbar)
            topbar.add_css_class("over-hero")
            win.library_header.add_css_class("details-headerbar")
        else:
            overlay.remove_overlay(topbar)
            topbar.set_valign(Gtk.Align.FILL)
            page.prepend(topbar)
            topbar.remove_css_class("over-hero")
            topbar.remove_css_class("solid")
            win.library_header.remove_css_class("details-headerbar")
        win._hero_mode = on
        if keep_focus:
            _restore_focus(focus, cursor)
    _style_hero(win, hero, on)
    update_margins(win)
    update_solid(win)


def _restore_focus(widget, cursor):
    """Give focus back after a move, as if it never left.

    Plain ``grab_focus()`` on an entry selects all of its text, so the next
    keystroke replaced what had been typed ("app" + "le" -> "le" when the
    search kicked in after three letters). Done right away rather than on
    idle, so no keystroke lands while nothing has focus.
    """
    if hasattr(widget, "grab_focus_without_selecting"):
        widget.grab_focus_without_selecting()
    else:
        widget.grab_focus()
    if cursor is not None and isinstance(widget, Gtk.Editable):
        widget.set_position(cursor)


def _style_hero(win, hero, on):
    if hero is None:
        return
    from . import appearance
    if on:
        hero.add_css_class("full-bleed")
        hero.set_margin_start(0)
        hero.set_margin_end(0)
    else:
        hero.remove_css_class("full-bleed")
        hero.set_margin_start(appearance.EDGE_INSET)
        hero.set_margin_end(appearance.EDGE_INSET)
    if not getattr(hero, "_hero_header_watch", False):
        hero._hero_header_watch = True
        hero.connect("notify::visible", lambda *_a: (update_margins(win), update_solid(win)))


def update_margins(win):
    box = getattr(win, "discover_box", None)
    hero = getattr(box, "_home_hero", None)
    if box is None or hero is None:
        return
    if getattr(win, "_hero_mode", False):
        topbar = win._library_topbar
        width = topbar.get_width()
        height = topbar.measure(Gtk.Orientation.VERTICAL, width if width > 0 else -1)[1]
        box.set_margin_top(content_top_margin(hero.get_visible(), height))
    else:
        box.set_margin_top(0)


def update_solid(win):
    """Once rows scroll under the floating bar, cover them: with the blurred
    backdrop slice when there is a backdrop, else a solid fill. The hero
    stops rotating meanwhile, so the backdrop keeps the last image seen."""
    topbar = getattr(win, "_library_topbar", None)
    slice_ = getattr(win, "_library_topbar_slice", None)
    if topbar is None:
        return
    if not getattr(win, "_hero_mode", False):
        topbar.remove_css_class("solid")
        if slice_ is not None:
            slice_.set_visible(False)
        return
    hero = getattr(getattr(win, "discover_box", None), "_home_hero", None)
    adj = win.discover_scrolled.get_vadjustment()
    covered = is_solid(adj.get_value(), bool(hero and hero.get_visible()),
                       hero.get_height() if hero else 0, topbar.get_height())
    if hero is not None and hasattr(hero, "set_paused"):
        hero.set_paused(covered)
    layer = getattr(win, "_backdrop_layer", None)
    use_slice = covered and slice_ is not None and layer is not None and layer.get_visible()
    if slice_ is not None:
        if use_slice:
            slice_.set_size_request(-1, topbar.get_height())
            slice_.queue_draw()
        slice_.set_visible(use_slice)
    if covered and not use_slice:
        topbar.add_css_class("solid")
    else:
        topbar.remove_css_class("solid")
