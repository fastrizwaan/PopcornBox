"""Live TV and music cards get a hover play button that starts playing
(Preferences → Appearance → Play Button on TV and Music, on by default)."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from src import app_prefs  # noqa: E402
from src.movie_widget import MovieWidget  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
