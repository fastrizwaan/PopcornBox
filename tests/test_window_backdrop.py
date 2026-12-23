"""Blurred backdrop behind plain pages (src/window_backdrop.py)."""
import random
import sys
import unittest
from unittest.mock import MagicMock, patch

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
        self.main_stack = _stack("library", "continue_watching", "favorites", "preferences", "details", "player", visible=page)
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
        self.assertEqual(wb.backdrop_key(_Win(page="preferences")), "preferences")
        self.assertIsNone(wb.backdrop_key(_Win(page="details")))
        self.assertIsNone(wb.backdrop_key(_Win(page="player")))
        home_search = _Win(lib="unique")
        home_search._search_originated_from_home = True
        self.assertEqual(wb.backdrop_key(home_search), "hero")


class TestHeroArtworkLinesUp(unittest.TestCase):
    def test_sharp_only_under_the_home_feed(self):
        self.assertTrue(wb.shows_hero_sharp(_Win(), "hero"))
        self.assertFalse(wb.shows_hero_sharp(_Win(lib="unique"), "hero"))  # Home search results
        self.assertFalse(wb.shows_hero_sharp(_Win(hero=False), "home"))

    def test_same_place_from_any_corner(self):
        from src.home_hero import cover_rect
        x, y, w, h = cover_rect(1280, 720, 1136, 710)
        self.assertEqual((round(w), h, y), (1262, 710, 0))
        self.assertAlmostEqual(x, (1136 - w) / 2)
        # A banner scrolled up by 100 draws the image 100 lower in itself.
        self.assertEqual(cover_rect(1280, 720, 1136, 710, 0, -100), (x, y + 100, w, h))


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

    def test_better_hero_image_also_on_the_pages_that_use_it(self):
        win = MagicMock(_backdrop_assigned={"movies": "poster", "series": "other"})
        with patch.object(wb, "queue_update") as update:
            wb.replace_assigned(win, "poster", "art")
            wb.replace_assigned(win, "gone", "art")
        self.assertEqual(win._backdrop_assigned, {"movies": "art", "series": "other"})
        update.assert_called_once_with(win)


class TestHeroFade(unittest.TestCase):
    def test_fade_is_eased_from_clear_to_opaque(self):
        alphas = wb.fade_alphas()
        self.assertEqual(alphas[0], (0.0, 0.0))
        self.assertEqual(alphas[-1], (1.0, 1.0))
        values = [a for _o, a in alphas]
        self.assertEqual(values, sorted(values))
        # Eased: gentle at both ends, so neither edge of the fade shows.
        self.assertLess(values[1], alphas[1][0])
        self.assertGreater(values[-2], alphas[-2][0])
        self.assertEqual(len(wb.fade_stops()), len(alphas))

    def test_hero_slides_get_the_fade_between_scrim_and_text(self):
        from src.home_hero import HomeHero
        win = _Win()
        made = []

        def factory():
            made.append(wb.hero_fade(win))
            return made[-1]

        items = [{"id": f"tt{i}", "name": f"T{i}", "background": f"https://x/{i}.jpg"} for i in range(2)]
        hero = HomeHero(items, lambda *_a, **_k: None, bottom_fade=factory)
        self.assertEqual(len(made), 2)
        slide = hero._stack.get_visible_child()
        kids = []
        c = slide.get_first_child()
        while c is not None:
            kids.append(c)
            c = c.get_next_sibling()
        idx = kids.index(next(k for k in kids if isinstance(k, wb.BackdropSlice)))
        self.assertTrue(kids[idx - 1].has_css_class("home-hero-scrim"))
        self.assertTrue(kids[idx + 1].has_css_class("home-hero-info"))
        hero._stop_timer()


if __name__ == "__main__":
    unittest.main()
