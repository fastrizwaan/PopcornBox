"""Live TV and music cards get a hover play button that starts playing
(Preferences → Appearance → Play Button on TV and Music, on by default)."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from pathlib import Path  # noqa: E402

from gi.repository import Gio  # noqa: E402

_RESOURCE = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if _RESOURCE.exists():  # window_player_close's imports load UI templates
    Gio.Resource.load(str(_RESOURCE))._register()

from src import app_prefs  # noqa: E402
from src.movie_widget import MovieWidget  # noqa: E402
from src.window_player_close import PlayerCloseMixin  # noqa: E402


class Card:
    _plays_directly = MovieWidget._plays_directly

    def __init__(self, item):
        self.movie_data = item


class TestLivePlayButton(unittest.TestCase):
    def plays(self, item, enabled=True):
        with patch.object(app_prefs, "get", side_effect=lambda key: enabled if key == "poster_live_play" else None):
            return Card(item)._plays_directly()

    def test_on_by_default(self):
        self.assertIs(app_prefs.default("poster_live_play"), True)

    def test_live_tv_and_music_play_directly(self):
        self.assertTrue(self.plays({"id": "chan:abc", "type": "tv"}))
        self.assertTrue(self.plays({"id": "radio:1", "type": "music"}))
        self.assertTrue(self.plays({"id": "x", "type": "radio"}))

    def test_series_movies_and_other_types_do_not(self):
        self.assertFalse(self.plays({"id": "tt0106179", "type": "tv"}))  # a series typed "tv"
        self.assertFalse(self.plays({"id": "tmdb:1399", "type": "tv"}))
        self.assertFalse(self.plays({"id": "tt1", "type": "movie"}))
        self.assertFalse(self.plays({"id": "tt2", "type": "series"}))

    def test_preference_off(self):
        self.assertFalse(self.plays({"id": "chan:abc", "type": "tv"}, enabled=False))


class Stack:
    def __init__(self, name):
        self.name = name

    def get_visible_child_name(self):
        return self.name

    def set_visible_child_name(self, name):
        self.name = name


class Box:
    def __init__(self, child):
        self.child = child

    def get_first_child(self):
        return self.child


class Window:
    _leave_player_page = PlayerCloseMixin._leave_player_page

    def __init__(self, page):
        self.details_box = Box(page)
        self.main_stack = Stack("player")
        self.nav_stack = [{"main_page": "library"}, {"main_page": "details"}]
        self.previous_page_before_player = None
        self._go_back = MagicMock()

    def _restore_nav_entry(self, entry):
        self.main_stack.set_visible_child_name(entry["main_page"])


class TestBackFromDirectPlay(unittest.TestCase):
    def test_card_button_asks_to_return_to_the_list(self):
        def on_click(data, push_history=True, auto_play=False, resume=False, return_to_list=False):
            calls.append((auto_play, return_to_list))
        calls = []
        card = Card({"id": "chan:abc", "type": "tv"})
        card.click_callback = on_click
        with patch.object(app_prefs, "get", side_effect=lambda key: key == "poster_live_play"):
            MovieWidget._on_hover_play_clicked(card, None)
        self.assertEqual(calls, [(True, True)])

    def test_leaving_the_player_skips_the_details_page(self):
        page = MagicMock(_return_past_details=True, _destroyed=False)
        win = Window(page)
        win._leave_player_page()
        win._go_back.assert_called_once()

    def test_details_opened_by_the_user_stay(self):
        page = MagicMock(_return_past_details=False, _destroyed=False)
        win = Window(page)
        win._leave_player_page()
        self.assertEqual(win.main_stack.get_visible_child_name(), "details")
        win._go_back.assert_not_called()


if __name__ == "__main__":
    unittest.main()
