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
from gi.repository import GLib, Gtk  # noqa: E402

from src import app_prefs, movie_widget  # noqa: E402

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

    def test_rows_are_not_grids(self):
        row = Gtk.Box()
        card = _card("chan:1", "tv")
        row.append(card)
        row.append(_card("tt1", "movie"))
        _spin()
        self.assertTrue(card._landscape)


if __name__ == "__main__":
    unittest.main()
