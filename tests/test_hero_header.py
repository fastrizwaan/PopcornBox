"""Home hero under the header bar (src/hero_header.py)."""
import sys
import unittest
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

Adw.init()

from src import hero_header


def _stack(*names, visible=None):
    st = Gtk.Stack()
    for n in names:
        st.add_named(Gtk.Box(), n)
    if visible:
        st.set_visible_child_name(visible)
    return st


class _Win:
    def __init__(self):
        self.main_stack = _stack("library", "player", visible="library")
        self.library_stack = _stack("discover", "unique", visible="discover")
        self.category_btn_stack = _stack("home", "movies", visible="home")
        self.header_stack = _stack("library_header", "search_header", visible="library_header")
        self.library_header = Adw.HeaderBar()
        self.discover_options_revealer = Gtk.Revealer(child=Gtk.Entry())
        self.discover_scrolled = Gtk.ScrolledWindow()
        self.discover_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.hero = Gtk.Box()
        self.discover_box.append(self.hero)
        self.discover_box._home_hero = self.hero
        self.page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for w in (self.header_stack, self.discover_options_revealer, self.library_stack):
            self.page.append(w)

    def get_focus(self):
        return None


class TestDecisions(unittest.TestCase):
    def test_hero_mode_only_on_home_feed_with_hero(self):
        win = _Win()
        self.assertTrue(hero_header.wants_hero_mode(win))
        win.category_btn_stack.set_visible_child_name("movies")
        self.assertFalse(hero_header.wants_hero_mode(win))
        win.category_btn_stack.set_visible_child_name("home")
        win.header_stack.set_visible_child_name("search_header")
        self.assertFalse(hero_header.wants_hero_mode(win))
        win.header_stack.set_visible_child_name("library_header")
        win.library_stack.set_visible_child_name("unique")
        self.assertFalse(hero_header.wants_hero_mode(win))
        win.library_stack.set_visible_child_name("discover")
        win.discover_box._home_hero = None
        self.assertFalse(hero_header.wants_hero_mode(win))

    def test_hidden_hero_does_not_leave_hero_mode(self):
        # Typing in the Home search hides the hero; the layout must not flip
        # (that would move the search entry and drop its focus).
        win = _Win()
        win.hero.set_visible(False)
        self.assertTrue(hero_header.wants_hero_mode(win))

    def test_margin_and_solid(self):
        self.assertEqual(hero_header.content_top_margin(0, 91, under_hero=True), 0)
        self.assertEqual(hero_header.content_top_margin(0, 91), 91)
        self.assertEqual(hero_header.content_top_margin(8, 47), 55)
        # Under the hero: frosted only once rows reach the bar.
        self.assertFalse(hero_header.is_solid(0, True, 414, 47))
        self.assertFalse(hero_header.is_solid(360, True, 414, 47))
        self.assertTrue(hero_header.is_solid(400, True, 414, 47))
        # Elsewhere: see-through at the top, frosted once anything scrolls under.
        self.assertFalse(hero_header.is_solid(0, False, 414, 47))
        self.assertTrue(hero_header.is_solid(1, False, 414, 47))


class TestLayout(unittest.TestCase):
    def test_bar_floats_once_and_hero_styling_toggles(self):
        win = _Win()
        hero_header.install(win)
        topbar = win._library_topbar
        self.assertIs(win.header_stack.get_parent(), topbar)
        self.assertIs(win.discover_options_revealer.get_parent(), topbar)
        self.assertIs(win.library_stack.get_parent(), win._library_overlay)
        self.assertIs(topbar.get_parent(), win._library_overlay)
        self.assertTrue(topbar.has_css_class("floating"))

        hero_header._apply(win, True)
        self.assertIs(topbar.get_parent(), win._library_overlay)
        self.assertTrue(topbar.has_css_class("over-hero"))
        self.assertTrue(win.library_header.has_css_class("details-headerbar"))
        self.assertTrue(win.hero.has_css_class("full-bleed"))
        self.assertEqual(win.hero.get_margin_start(), 0)

        hero_header._apply(win, False)
        self.assertIs(topbar.get_parent(), win._library_overlay)  # never moved
        self.assertFalse(topbar.has_css_class("over-hero"))
        self.assertFalse(win.library_header.has_css_class("details-headerbar"))
        self.assertFalse(win.hero.has_css_class("full-bleed"))
        self.assertGreater(win.hero.get_margin_start(), 0)

    def test_views_are_inset_below_the_bar(self):
        win = _Win()
        grid = Gtk.FlowBox()
        grid.set_margin_top(8)
        win.unique_scrolled = Gtk.ScrolledWindow(child=grid)
        win.discover_scrolled.set_child(win.discover_box)
        win.header_stack.get_visible_child().set_size_request(-1, 47)
        hero_header.install(win)
        height = win._library_topbar.measure(Gtk.Orientation.VERTICAL, -1)[1]
        self.assertGreaterEqual(height, 47)
        hero_header._apply(win, True)
        self.assertEqual(win.discover_box.get_margin_top(), 0)  # hero runs under the bar
        self.assertEqual(grid.get_margin_top(), 8 + height)
        win.hero.set_visible(False)
        hero_header.update_margins(win)
        self.assertEqual(win.discover_box.get_margin_top(), height)
        hero_header.update_margins(win)  # idempotent: no growing margins
        self.assertEqual(grid.get_margin_top(), 8 + height)


class TestFloatingLocalHeader(unittest.TestCase):
    def test_local_page_header_floats_over_its_list(self):
        from src import floating_header
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        header = Adw.HeaderBar()
        listbox = Gtk.Box()
        listbox.set_margin_top(12)
        scrolled = Gtk.ScrolledWindow(child=listbox)
        page.append(header)
        page.append(scrolled)
        overlay = floating_header.float_header(header, scrolled)
        self.assertIs(overlay.get_parent(), page)
        self.assertIs(header.get_parent(), overlay)
        self.assertIs(scrolled.get_parent(), overlay)
        self.assertTrue(header.has_css_class("floating-header"))
        height = header.measure(Gtk.Orientation.VERTICAL, -1)[1]
        self.assertEqual(listbox.get_margin_top(), 12 + height)


if __name__ == "__main__":
    unittest.main()
