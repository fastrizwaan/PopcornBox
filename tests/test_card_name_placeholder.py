"""A card shows its title's name while its artwork is missing."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from src.movie_widget import ContinueWatchingWidget, MovieWidget  # noqa: E402


def texture():
    return Gdk.MemoryTexture.new(1, 1, Gdk.MemoryFormat.R8G8B8A8, GLib.Bytes.new(b"\0\0\0\xff"), 4)


@unittest.skipUnless(Gtk.init_check(), "needs a display")
class TestNamePlaceholder(unittest.TestCase):
    def movie_card(self, style="artwork", **item):
        data = dict({"id": "tt0099785", "type": "movie", "title": "Home Alone"}, **item)
        metrics = (150, 225, 225, False, style in ("title_below", "full_below"))
        with patch.object(MovieWidget, "_load_artwork"), \
                patch("src.appearance.item_card_metrics", return_value=metrics), \
                patch("src.appearance.card_label_style", return_value=style):
            return MovieWidget(data, lambda *_a: None)

    def shown(self, card):
        label = getattr(card, "_name_placeholder", None)
        return label.get_label() if label is not None and label.get_visible() else None

    def test_name_until_the_artwork_is_painted(self):
        card = self.movie_card()
        self.assertEqual(self.shown(card), "Home Alone")
        # Under every other layer of the card.
        self.assertIs(card.poster_image.get_next_sibling(), card._name_placeholder)
        label = card._name_placeholder
        card.poster_image.set_paintable(texture())
        self.assertIsNone(self.shown(card))
        self.assertIsNone(label.get_parent())

    def test_release_words_are_not_shown(self):
        post = "Some Show (Season 2) Hindi 1080p WEB-DL"
        card = self.movie_card(title=post, type="series")
        self.assertEqual(self.shown(card), "Some Show")
        self.assertEqual(card.title_label.get_label(), "Some Show")
        self.assertEqual(card.movie_data["title"], post)  # lookups keep the full name

    def test_hover_layer_takes_over(self):
        card = self.movie_card()
        card._set_hover_layer(True)
        self.assertIsNone(self.shown(card))
        card._set_hover_layer(False)
        self.assertEqual(self.shown(card), "Home Alone")

    def test_not_when_the_card_names_itself(self):
        for style in ("title_below", "full_below", "overlay"):
            with self.subTest(style=style):
                self.assertIsNone(self.shown(self.movie_card(style)))

    def test_name_learned_later(self):
        card = self.movie_card(title="")
        self.assertIsNone(self.shown(card))
        with patch("src.movie_widget.load_image_into_picture"):
            card._apply_resolved_meta("Home Alone", "1990", "")
        self.assertEqual(self.shown(card), "Home Alone")

    def test_continue_watching_card(self):
        with patch.object(ContinueWatchingWidget, "_load_artwork"), \
                patch("src.appearance.cw_card_metrics", return_value=(150, 225, 225, False, False)):
            card = ContinueWatchingWidget({"id": "tt0099785", "type": "movie", "title": "Home Alone",
                                           "poster": "http://x/p.jpg", "year": "1990"}, lambda *_a: None)
        self.assertEqual(self.shown(card), "Home Alone")
        card.poster_image.set_paintable(texture())
        self.assertIsNone(self.shown(card))


if __name__ == "__main__":
    unittest.main()
