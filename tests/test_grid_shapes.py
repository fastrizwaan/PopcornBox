"""A grid mixing live TV/radio cards with other titles gives the channel
cards the ordinary card shape: a FlowBox makes every column as wide as its
widest card, so wide channel cards left posters in cells twice their width."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from src import app_prefs, appearance, grid_shapes, movie_widget  # noqa: E402
from src.window_card_layout import CardLayoutMixin  # noqa: E402

_real_get = app_prefs.get


def _prefs(key):
    if key == "live_tv_landscape":
        return True
    if key == "poster_landscape":
        return False
    return _real_get(key)


def _card(item_id, kind):
    return movie_widget.MovieWidget({"id": item_id, "title": item_id, "type": kind}, lambda *a, **k: None)


def _spin():
    ctx = GLib.MainContext.default()
    for _ in range(50):
        ctx.iteration(False)


def _landscape(flowbox):
    shapes = []
    child = flowbox.get_first_child()
    while child is not None:
        shapes.append(child.get_child()._landscape)
        child = child.get_next_sibling()
    return shapes


class TestGridShapes(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(app_prefs, "get", side_effect=_prefs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_channels_only_keep_their_wide_shape(self):
        grid = Gtk.FlowBox()
        grid.append(_card("chan:1", "tv"))
        grid.append(_card("chan:2", "tv"))
        _spin()
        self.assertEqual(_landscape(grid), [True, True])

    def test_posters_added_after_channels_turn_them_portrait(self):
        grid = Gtk.FlowBox()
        grid.append(_card("chan:1", "tv"))
        _spin()
        grid.append(_card("tt1", "movie"))
        _spin()
        self.assertEqual(_landscape(grid), [False, False])

    def test_unique_gives_every_card_the_poster_shape_at_once(self):
        grid = Gtk.FlowBox()
        grid_shapes.set_shape(grid)
        cw = movie_widget.ContinueWatchingWidget({"id": "tt2", "title": "b", "type": "movie"}, lambda *a: None)
        cw._is_cw_card = True
        for card in (_card("chan:1", "tv"), _card("tt1", "movie"), cw):
            grid_shapes.adopt(grid, card)
            self.assertFalse(card._landscape)
            self.assertEqual(card._card_size, appearance.card_metrics()[:2])
            grid.append(card)
        _spin()
        self.assertEqual(_landscape(grid), [False] * 3)
        CardLayoutMixin._sync_cards_in_container(MagicMock(), grid, restyle=True)
        self.assertEqual(_landscape(grid), [False] * 3)

    def test_unique_with_only_channels_follows_the_live_tv_shape(self):
        grid = Gtk.FlowBox()
        grid_shapes.set_shape(grid, live=True)
        # Some addons type a channel "movie" in a TV catalog.
        for card in (_card("chan:1", "tv"), _card("chan:2", "movie")):
            grid_shapes.adopt(grid, card)
            self.assertEqual(card._card_size, appearance.live_tv_card_metrics()[:2])
            grid.append(card)
        _spin()
        self.assertEqual(_landscape(grid), [True, True])
        CardLayoutMixin._sync_cards_in_container(MagicMock(), grid, restyle=True)
        self.assertEqual(_landscape(grid), [True, True])

    def test_what_counts_as_only_channels(self):
        live, film = {"media_type": "tv"}, {"media_type": "movie"}
        check = grid_shapes.is_live_selection
        self.assertTrue(check("tv", [live]))
        self.assertTrue(check("radio", []))
        self.assertTrue(check("all", [live, live]))
        self.assertFalse(check("all", [live, film]))
        self.assertFalse(check("all", []))
        self.assertFalse(check("movie", [film]))

    def test_a_picture_never_changes_its_cards_size(self):
        for kind in ("tv", "movie"):
            card = _card("chan:1", kind)
            empty = card.measure(Gtk.Orientation.HORIZONTAL, -1), card.measure(Gtk.Orientation.VERTICAL, -1)
            for size in ((40, 40), (900, 226), (302, 900)):
                card.poster_image.set_paintable(Gdk.Paintable.new_empty(*size))
                self.assertEqual((card.measure(Gtk.Orientation.HORIZONTAL, -1),
                                  card.measure(Gtk.Orientation.VERTICAL, -1)), empty)

    def test_rows_are_not_grids(self):
        row = Gtk.Box()
        card = _card("chan:1", "tv")
        row.append(card)
        row.append(_card("tt1", "movie"))
        _spin()
        self.assertTrue(card._landscape)


class TestChannelLogoFit(unittest.TestCase):
    def test_channel_logo_fits_whole_on_a_dark_card(self):
        card = _card("chan:1", "tv")
        self.assertEqual(card.poster_image.get_content_fit(), Gtk.ContentFit.CONTAIN)
        self.assertTrue(card.overlay.has_css_class("pt-card-logo"))

    def test_posters_and_tv_series_still_fill_the_card(self):
        for item_id, kind in (("tt1", "movie"), ("tt0106179", "tv")):
            card = _card(item_id, kind)
            self.assertEqual(card.poster_image.get_content_fit(), Gtk.ContentFit.COVER)
            self.assertFalse(card.overlay.has_css_class("pt-card-logo"))


if __name__ == "__main__":
    unittest.main()
