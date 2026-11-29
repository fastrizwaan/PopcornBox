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
        self.assertEqual(hero_header.content_top_margin(True, 91), 0)
        self.assertEqual(hero_header.content_top_margin(False, 91), 91)
        self.assertFalse(hero_header.is_solid(0, True, 414, 47))
        self.assertFalse(hero_header.is_solid(360, True, 414, 47))
        self.assertTrue(hero_header.is_solid(400, True, 414, 47))
        self.assertTrue(hero_header.is_solid(0, False, 414, 47))


class TestLayoutSwitch(unittest.TestCase):
    def test_top_bar_moves_over_content_and_back(self):
        win = _Win()
        hero_header.install(win)
        topbar = win._library_topbar
        self.assertIs(win.header_stack.get_parent(), topbar)
        self.assertIs(win.discover_options_revealer.get_parent(), topbar)
        self.assertIs(win.library_stack.get_parent(), win._library_overlay)
        self.assertIs(topbar.get_parent(), win.page)

        hero_header._apply(win, True)
        self.assertIs(topbar.get_parent(), win._library_overlay)
        self.assertTrue(topbar.has_css_class("over-hero"))
        self.assertTrue(win.library_header.has_css_class("details-headerbar"))
        self.assertTrue(win.hero.has_css_class("full-bleed"))
        self.assertEqual(win.hero.get_margin_start(), 0)

        hero_header._apply(win, False)
        self.assertIs(topbar.get_parent(), win.page)
        self.assertIs(win.page.get_first_child(), topbar)
        self.assertFalse(topbar.has_css_class("over-hero"))
        self.assertFalse(win.library_header.has_css_class("details-headerbar"))
        self.assertFalse(win.hero.has_css_class("full-bleed"))
        self.assertGreater(win.hero.get_margin_start(), 0)


if __name__ == "__main__":
    unittest.main()
