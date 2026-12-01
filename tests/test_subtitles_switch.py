"""Preferences > Subtitles > Show Subtitles (src/window_tracks.py)."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import window_tracks  # noqa: E402
from src.window_tracks import TracksMixin  # noqa: E402


class Host(TracksMixin):
    def __init__(self, sid):
        self._current_playing_item = {"id": "tt0111161", "sub_track_lang": "en", "sub_visibility": "yes"}
        self.mpv = MagicMock(idle_active=False, sid=sid, sub_visibility="yes", aid=False,
                             track_list=[{"type": "sub", "id": 1, "lang": "en"}])
        self._remember_subtitle_preference = MagicMock()
        self._remember_audio_preference = MagicMock()


class TestSubtitlesSwitch(unittest.TestCase):
    def _enabled(self, on):
        return patch.object(window_tracks, "_subtitles_enabled", lambda: on)

    def test_off_overrides_a_title_with_saved_subtitles(self):
        host = Host(sid=1)
        with self._enabled(False):
            pref = host._get_saved_subtitle_preference()
        self.assertTrue(pref["disabled"])
        self.assertEqual(pref["sub_visibility"], "no")

    def test_on_keeps_the_saved_choice(self):
        host = Host(sid=1)
        with self._enabled(True):
            pref = host._get_saved_subtitle_preference()
        self.assertEqual(pref["lang"], "en")
        self.assertFalse(pref["disabled"])

    def test_off_is_not_remembered_per_title(self):
        # Turning the switch back on must bring subtitles back.
        host = Host(sid="no")
        with self._enabled(False):
            host._capture_current_track_preferences(host._current_playing_item)
        host._remember_subtitle_preference.assert_not_called()

    def test_user_turning_subtitles_off_is_still_remembered(self):
        host = Host(sid="no")
        with self._enabled(True):
            host._capture_current_track_preferences(host._current_playing_item)
        host._remember_subtitle_preference.assert_called_once()
        self.assertTrue(host._remember_subtitle_preference.call_args[0][0]["disabled"])


if __name__ == "__main__":
    unittest.main()
