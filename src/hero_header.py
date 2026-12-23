# hero_header.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""The library page's header bar floats over its content.

The header bar and the search/filter toolbar sit in one top bar laid over
the library views (a Gtk.Overlay), and each view's scrolled content starts
below it (a top inset). Rows and grids scroll *under* the bar, which then
turns to frosted glass: a backdrop blur of what is beneath, heavily tinted
(appearance.build_css). At the top it stays see-through.

On Home with the hero banner the hero itself runs under the bar instead
(no inset), full-bleed, with a dark top fade for legibility.

``install`` moves ``header_stack`` and ``discover_options_revealer`` into
the top bar and floats it once; nothing is reparented afterwards, so focus
in the search entry is never disturbed.
"""

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk

# Pixels per wheel notch when forwarding scrolls from the floating bar.
WHEEL_STEP = 60

# library_stack page -> the window attribute of its scroller.
LIBRARY_SCROLLERS = {
    "discover": "discover_scrolled",
    "content": "content_scrolled",
    "unique": "unique_scrolled",
    "search_results": "search_scrolled",
}


def wants_hero_mode(win):
    """Hero mode: Home's feed is showing in the library page with a hero.

    Deliberately not tied to the hero's visibility: typing in the Home
    search hides the hero, and the layout must not change under the entry.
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


def content_top_margin(base, topbar_height, under_hero=False):
    """Top margin for a view's scrolled content: its own margin plus the
    floating bar's height, so the first row starts below the bar. None under
    the visible Home hero (it runs under the bar on purpose)."""
    if under_hero:
        return 0
    return max(0, int(base)) + max(0, int(topbar_height))


def is_solid(scroll_value):
    """Whether the floating bar turns frosted: as soon as anything scrolls
    under it, the hero included."""
    return scroll_value > 0


def hero_out_of_view(scroll_value, hero_height, topbar_height):
    """Whether the hero has scrolled away under the bar (it stops rotating,
    so the window backdrop keeps the last image seen)."""
    return scroll_value > max(0, hero_height - topbar_height - 1)


def scroll_content(scrolled):
    """The widget a ScrolledWindow scrolls (inside its Viewport, if any)."""
    child = scrolled.get_child() if scrolled is not None else None
    if isinstance(child, Gtk.Viewport):
        child = child.get_child()
    return child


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
    topbar.add_css_class("floating")
    topbar.append(header_stack)
    topbar.append(revealer)
    topbar.set_valign(Gtk.Align.START)
    overlay = Gtk.Overlay()
    overlay.set_child(lib)
    overlay.add_overlay(topbar)
    lib.set_vexpand(True)
    page.append(overlay)

    win._library_page_box = page
    win._library_topbar = topbar
    win._library_overlay = overlay
    win._hero_mode = False
    _move_back_bar_into_grid(win)

    # Wheel/touchpad scrolling over the floating bar still scrolls the view.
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
    for attr in LIBRARY_SCROLLERS.values():
        scrolled = getattr(win, attr, None)
        if scrolled is not None:
            scrolled.get_vadjustment().connect("value-changed", lambda *_a: update_solid(win))
    # The toolbar slides in and out: keep the insets following it.
    revealer.connect("notify::reveal-child", lambda *_a: _follow_reveal(win))
    revealer.connect("notify::child-revealed", queue)
    # The search row slides open inside the already revealed toolbar
    # (window_search): the first row of posters follows it the same way.
    search_revealer = getattr(win, "advanced_search_revealer", None)
    if isinstance(search_revealer, Gtk.Revealer):
        search_revealer.connect("notify::reveal-child", lambda *_a: _follow_reveal(win))
        search_revealer.connect("notify::child-revealed", queue)
    # Rows shown or hidden outright (the dropdown row; the search row in
    # windows without its revealer) change the bar's height too. Measured
    # once GTK has dropped the old size (on hide, notify::visible comes
    # before the cached height is cleared).
    for attr in ("advanced_search_revealer", "advanced_search_box", "discover_toolbar"):
        widget = getattr(win, attr, None)
        if widget is not None:
            widget.connect("notify::visible", queue)
    topbar.connect("map", queue)
    queue_update(win)


def _move_back_bar_into_grid(win):
    """The See All page's back/title bar sits above its grid; move it into
    the grid's scroller so the grid can scroll under the floating bar."""
    back = getattr(win, "discover_back_box", None)
    scrolled = getattr(win, "content_scrolled", None)
    grid = scroll_content(scrolled)
    if back is None or grid is None or back.get_parent() is None:
        return
    back.get_parent().remove(back)
    holder = grid.get_parent()
    if isinstance(holder, Gtk.Viewport):
        holder.set_child(None)
    else:
        scrolled.set_child(None)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    box.append(back)
    box.append(grid)
    scrolled.set_child(box)


def _follow_reveal(win):
    """Update the insets every frame while the toolbar or the search row in
    it slides (both at once when search opens on Home), so the first row
    moves with them instead of jumping at the end."""
    topbar = win._library_topbar
    revealers = [r for r in (win.discover_options_revealer, getattr(win, "advanced_search_revealer", None))
                 if isinstance(r, Gtk.Revealer)]
    if getattr(win, "_hero_header_tick", 0):
        return

    def tick(*_a):
        update_margins(win)
        done = all(r.get_child_revealed() == r.get_reveal_child() for r in revealers)
        if done:
            win._hero_header_tick = 0
            update_solid(win)
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    win._hero_header_tick = topbar.add_tick_callback(tick)


def _visible_scroller(win):
    lib = getattr(win, "library_stack", None)
    name = lib.get_visible_child_name() if lib is not None else None
    return getattr(win, LIBRARY_SCROLLERS.get(name, ""), None)


def _forward_scroll(win, controller, dy):
    scrolled = _visible_scroller(win)
    if scrolled is None:
        return False
    adj = scrolled.get_vadjustment()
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
    """Hero styling on or off (the bar itself always floats)."""
    topbar = getattr(win, "_library_topbar", None)
    if topbar is None:
        return
    hero = getattr(getattr(win, "discover_box", None), "_home_hero", None)
    if on:
        topbar.add_css_class("over-hero")
        win.library_header.add_css_class("details-headerbar")
    else:
        topbar.remove_css_class("over-hero")
        win.library_header.remove_css_class("details-headerbar")
    win._hero_mode = on
    _style_hero(win, hero, on)
    update_margins(win)
    update_solid(win)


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
    """Inset every library view's scrolled content by the bar's height."""
    topbar = getattr(win, "_library_topbar", None)
    if topbar is None:
        return
    width = topbar.get_width()
    height = topbar.measure(Gtk.Orientation.VERTICAL, width if width > 0 else -1)[1]
    hero = getattr(getattr(win, "discover_box", None), "_home_hero", None)
    for attr in LIBRARY_SCROLLERS.values():
        content = scroll_content(getattr(win, attr, None))
        if content is None:
            continue
        if not hasattr(content, "_float_base_top"):
            content._float_base_top = content.get_margin_top()
        base = 0 if getattr(content, "_home_hero", None) is not None else content._float_base_top
        under_hero = (content is getattr(win, "discover_box", None) and hero is not None
                      and getattr(win, "_hero_mode", False) and hero.get_visible())
        margin = content_top_margin(base, height, under_hero)
        if content.get_margin_top() != margin:
            content.set_margin_top(margin)
        inset_scrollbar(getattr(win, attr, None), height)


def inset_scrollbar(scrolled, height):
    """Start the vertical scrollbar below the floating bar, not under it."""
    bar = scrolled.get_vscrollbar() if scrolled is not None else None
    if bar is not None and bar.get_margin_top() != height:
        bar.set_margin_top(max(0, int(height)))


def update_solid(win):
    """Frost the floating bar once anything scrolls under it. On Home the
    hero stops rotating once scrolled away, so the window backdrop keeps the
    last image seen."""
    topbar = getattr(win, "_library_topbar", None)
    if topbar is None:
        return
    scrolled = _visible_scroller(win)
    value = scrolled.get_vadjustment().get_value() if scrolled is not None else 0
    hero = getattr(getattr(win, "discover_box", None), "_home_hero", None)
    hero_mode = getattr(win, "_hero_mode", False)
    hero_visible = bool(hero_mode and hero is not None and hero.get_visible())
    covered = is_solid(value)
    if hero_visible and hasattr(hero, "redraw_backdrop"):
        hero.redraw_backdrop()
    if hero is not None and hasattr(hero, "set_paused"):
        hero.set_paused(hero_visible and hero_out_of_view(value, hero.get_height(), topbar.get_height()))
    if covered:
        topbar.add_css_class("solid")
    else:
        topbar.remove_css_class("solid")
