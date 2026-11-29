# floating_header.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Header bars of the local pages float over their content.

Favorites, History, Watched, Continue Watching and Downloads are each a
header bar above a scrolled list. ``install`` lays the header over the
scroller instead (once, never moved again) and insets the scrolled content
by the header's height, so the list scrolls *under* the header, which then
turns to frosted glass (appearance.build_css: backdrop blur, heavy tint).
At the top it stays see-through over the window backdrop.

The library page's own bar does the same in hero_header.py.
"""

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gtk

from .hero_header import content_top_margin, inset_scrollbar, scroll_content

# main_stack pages laid out as a header bar above a scrolled list.
LOCAL_PAGES = ("favorites", "history", "watched", "continue_watching", "downloads")


def page_parts(page):
    """(header bar, scrolled window) among a page box's children."""
    header = scrolled = None
    child = page.get_first_child() if page is not None else None
    while child is not None:
        if header is None and isinstance(child, Adw.HeaderBar):
            header = child
        elif scrolled is None and isinstance(child, Gtk.ScrolledWindow):
            scrolled = child
        child = child.get_next_sibling()
    return header, scrolled


def scroller_of(win, name):
    """The floated scroller of local page ``name`` (after install)."""
    return getattr(win, "_floating_scrollers", {}).get(name)


def float_header(header, scrolled):
    """Lay ``header`` over ``scrolled`` (its sibling in a vertical box)."""
    page = scrolled.get_parent()
    if page is None or header.get_parent() is not page or not isinstance(page, Gtk.Box):
        return None
    before = scrolled.get_prev_sibling()
    if before is header:
        before = header.get_prev_sibling()
    page.remove(header)
    page.remove(scrolled)
    overlay = Gtk.Overlay()
    overlay.set_vexpand(True)
    overlay.set_child(scrolled)
    header.set_valign(Gtk.Align.START)
    header.add_css_class("floating-header")
    overlay.add_overlay(header)
    page.insert_child_after(overlay, before)

    def inset(*_a):
        content = scroll_content(scrolled)
        if content is None:
            return
        if not hasattr(content, "_float_base_top"):
            content._float_base_top = content.get_margin_top()
        width = header.get_width()
        height = header.measure(Gtk.Orientation.VERTICAL, width if width > 0 else -1)[1]
        margin = content_top_margin(content._float_base_top, height)
        if content.get_margin_top() != margin:
            content.set_margin_top(margin)
        inset_scrollbar(scrolled, height)

    def frost(adj):
        if adj.get_value() > 0:
            header.add_css_class("solid")
        else:
            header.remove_css_class("solid")

    adj = scrolled.get_vadjustment()
    adj.connect("value-changed", frost)
    overlay.connect("map", inset)
    scrolled.connect("notify::child", inset)
    inset()
    frost(adj)
    return overlay


def install(win):
    if getattr(win, "_floating_headers_installed", False):
        return
    win._floating_headers_installed = True
    win._floating_scrollers = {}
    stack = getattr(win, "main_stack", None)
    for name in LOCAL_PAGES:
        page = stack.get_child_by_name(name) if stack is not None else None
        header, scrolled = page_parts(page)
        if header is not None and scrolled is not None and float_header(header, scrolled):
            win._floating_scrollers[name] = scrolled
