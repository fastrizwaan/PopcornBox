"""The remove button on History, Favorites and Watched cards stays above the
hover layer, which is built on the first hover and would swallow its clicks."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Gtk  # noqa: E402

from src.movie_widget import MovieWidget  # noqa: E402


@unittest.skipUnless(Gtk.init_check(), "needs a display")
class TestCardRemoveButton(unittest.TestCase):
    def test_remove_button_is_on_top_after_hover(self):
        with patch.object(MovieWidget, "_load_artwork"), \
                patch("src.appearance.card_label_style", return_value="title_below"):
            card = MovieWidget({"id": "tt0111161", "type": "movie", "title": "Film"},
                               lambda *_a: None, on_remove_clicked=lambda *_a: None)
        self.assertIs(card.overlay.get_last_child(), card.remove_btn_ref)
        card._set_hover_layer(True)
        self.assertIs(card._hover_layer.get_parent(), card.overlay)
        self.assertIs(card.overlay.get_last_child(), card.remove_btn_ref)


if __name__ == "__main__":
    unittest.main()
