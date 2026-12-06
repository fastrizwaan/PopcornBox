"""Home hero under the header bar (src/hero_header.py)."""
import sys
import unittest
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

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
        # Frosted as soon as anything (the hero too) scrolls under the bar.
        self.assertFalse(hero_header.is_solid(0))
        self.assertTrue(hero_header.is_solid(1))
        # The hero keeps rotating until it has scrolled away.
        self.assertFalse(hero_header.hero_out_of_view(360, 414, 47))
        self.assertTrue(hero_header.hero_out_of_view(400, 414, 47))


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

    def test_search_row_shown_in_open_toolbar_pushes_the_grid_down(self):
        # Discover search: the toolbar is already revealed, so only the search
        # row's visibility changes; the grid must still move below it.
        win = _Win()
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        win.discover_toolbar = Gtk.Box()
        win.discover_toolbar.set_size_request(-1, 34)
        win.advanced_search_box = Gtk.Box()
        win.advanced_search_box.set_size_request(-1, 34)
        win.advanced_search_box.set_visible(False)
        column.append(win.discover_toolbar)
        column.append(win.advanced_search_box)
        win.discover_options_revealer.set_child(column)
        win.discover_options_revealer.set_transition_duration(0)
        win.discover_options_revealer.set_reveal_child(True)
        grid = Gtk.FlowBox()
        win.content_scrolled = Gtk.ScrolledWindow(child=grid)
        hero_header.install(win)
        hero_header.update_margins(win)
        before = grid.get_margin_top()
        def settle():
            ctx = GLib.MainContext.default()
            while ctx.pending():
                ctx.iteration(False)

        win.advanced_search_box.set_visible(True)
        settle()
        self.assertEqual(grid.get_margin_top(), before + 34)
        win.advanced_search_box.set_visible(False)
        settle()
        self.assertEqual(grid.get_margin_top(), before)

    def test_search_row_revealer_slides_the_grid_with_it(self):
        from src.window_search import SearchMixin

        win = _Win()
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        win.discover_toolbar = Gtk.Box()
        win.discover_toolbar.set_size_request(-1, 34)
        win.advanced_search_box = Gtk.Box()
        win.advanced_search_box.set_size_request(-1, 34)
        win.advanced_search_box.set_margin_top(6)  # the gap slides with the row
        win.advanced_search_revealer = Gtk.Revealer(child=win.advanced_search_box)
        win.advanced_search_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        win.advanced_search_revealer.set_transition_duration(0)
        win.advanced_search_revealer.set_visible(False)
        column.append(win.discover_toolbar)
        column.append(win.advanced_search_revealer)
        win.discover_options_revealer.set_child(column)
        win.discover_options_revealer.set_transition_duration(0)
        win.discover_options_revealer.set_reveal_child(True)
        grid = Gtk.FlowBox()
        win.content_scrolled = Gtk.ScrolledWindow(child=grid)
        hero_header.install(win)
        hero_header.update_margins(win)
        before = grid.get_margin_top()

        def settle():
            ctx = GLib.MainContext.default()
            while ctx.pending():
                ctx.iteration(False)

        SearchMixin._set_discover_search_row_shown(win, True)
        settle()
        self.assertTrue(SearchMixin._discover_search_row_open(win))
        self.assertEqual(grid.get_margin_top(), before + 6 + 34)  # row plus its top gap
        SearchMixin._set_discover_search_row_shown(win, False)
        settle()
        self.assertFalse(SearchMixin._discover_search_row_open(win))
        # Closed: hidden as well, so its spacing leaves no gap under the toolbar.
        self.assertFalse(win.advanced_search_revealer.get_visible())
        self.assertEqual(grid.get_margin_top(), before)


class TestSearchRowWithToolbar(unittest.TestCase):
    """When the dropdown toolbar slides too, it carries the search row: no
    second slide nested inside it."""

    def setUp(self):
        from src.window_search import SearchMixin
        self.mixin = SearchMixin
        win = self.win = type("W", (), {})()
        win.discover_options_revealer = Gtk.Revealer()
        win.advanced_search_box = Gtk.Box()
        win.advanced_search_revealer = Gtk.Revealer(child=win.advanced_search_box)
        win.advanced_search_revealer.set_visible(False)
        win.discover_options_revealer.set_child(win.advanced_search_revealer)
        # Long slides: anything not snapped stays mid-transition (unmapped
        # revealers jump instantly, so map them in a window).
        for r in (win.discover_options_revealer, win.advanced_search_revealer):
            r.set_transition_duration(60000)
        self.window = Gtk.Window(child=win.discover_options_revealer)
        self.window.present()
        self.settle()

    def tearDown(self):
        self.window.destroy()

    def settle(self):
        ctx = GLib.MainContext.default()
        while ctx.pending():
            ctx.iteration(False)

    def test_row_opens_with_the_toolbar_in_one_slide(self):
        win, search = self.win, self.win.advanced_search_revealer
        win.discover_options_revealer.set_reveal_child(True)
        self.mixin._set_discover_search_row_shown(win, True)
        self.assertTrue(search.get_child_revealed())  # already full height
        self.assertEqual(search.get_transition_duration(), 60000)  # restored

    def test_row_closes_after_the_toolbar(self):
        win, search, outer = self.win, self.win.advanced_search_revealer, self.win.discover_options_revealer
        outer.set_transition_duration(0)
        search.set_transition_duration(0)
        outer.set_reveal_child(True)
        self.mixin._set_discover_search_row_shown(win, True)  # fully open
        outer.set_transition_duration(60000)
        search.set_transition_duration(60000)
        self.mixin._set_discover_search_row_shown(win, False)
        outer.set_reveal_child(False)  # search exit restores a closed toolbar
        self.settle()
        self.assertFalse(self.mixin._discover_search_row_open(win))
        self.assertTrue(search.get_child_revealed())  # rides the toolbar's slide
        outer.set_transition_duration(0)
        outer.set_reveal_child(True)
        outer.set_reveal_child(False)
        self.settle()
        self.assertFalse(search.get_reveal_child())
        self.assertFalse(search.get_visible())

    def test_reopening_before_the_toolbar_closes_keeps_the_row(self):
        win, search, outer = self.win, self.win.advanced_search_revealer, self.win.discover_options_revealer
        outer.set_transition_duration(0)
        outer.set_reveal_child(True)
        self.mixin._set_discover_search_row_shown(win, True)
        self.mixin._set_discover_search_row_shown(win, False)
        self.mixin._set_discover_search_row_shown(win, True)
        self.settle()
        self.assertTrue(self.mixin._discover_search_row_open(win))
        self.assertTrue(search.get_reveal_child())
        self.assertTrue(search.get_visible())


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
