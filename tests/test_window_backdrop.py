"""Blurred backdrop behind plain pages (src/window_backdrop.py)."""
import random
import sys
import unittest
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk

from src import window_backdrop as wb


def _stack(*names, visible):
    st = Gtk.Stack()
    for n in names:
        st.add_named(Gtk.Box(), n)
    st.set_visible_child_name(visible)
    return st


class _Win:
    def __init__(self, page="library", lib="discover", cat="home", hero=True):
        self.main_stack = _stack("library", "continue_watching", "favorites", "details", "player", visible=page)
        self.library_stack = _stack("discover", "unique", "content", visible=lib)
        self.category_btn_stack = _stack("home", "movies", "series", "discover", visible=cat)
        self.discover_box = Gtk.Box()
        self.discover_box._home_hero = object() if hero else None


class TestBackdropKey(unittest.TestCase):
    def test_views(self):
        self.assertEqual(wb.backdrop_key(_Win()), "hero")               # Home feed: hero's current image
        self.assertEqual(wb.backdrop_key(_Win(hero=False)), "home")     # Home feed, hero off
        self.assertEqual(wb.backdrop_key(_Win(lib="unique", cat="movies")), "movies")
        self.assertEqual(wb.backdrop_key(_Win(lib="unique", cat="discover")), "discover")
        self.assertEqual(wb.backdrop_key(_Win(page="continue_watching")), "continue_watching")
        self.assertEqual(wb.backdrop_key(_Win(page="favorites")), "favorites")
        self.assertIsNone(wb.backdrop_key(_Win(page="details")))
        self.assertIsNone(wb.backdrop_key(_Win(page="player")))
        home_search = _Win(lib="unique")
        home_search._search_originated_from_home = True
        self.assertEqual(wb.backdrop_key(home_search), "hero")


class TestPickUrl(unittest.TestCase):
    def test_unique_per_view_and_stable(self):
        rng = random.Random(1)
        assigned = {}
        urls = ["a", "b", "c"]
        movies = wb.pick_url(assigned, "movies", urls, rng)
        series = wb.pick_url(assigned, "series", urls, rng)
        discover = wb.pick_url(assigned, "discover", urls, rng)
        self.assertEqual(len({movies, series, discover}), 3)
        self.assertEqual(wb.pick_url(assigned, "movies", urls, rng), movies)  # kept
        # Out of fresh images: reuse rather than show nothing.
        self.assertIn(wb.pick_url(assigned, "history", urls, rng), urls)
        self.assertIsNone(wb.pick_url({}, "movies", [], rng))


if __name__ == "__main__":
    unittest.main()
