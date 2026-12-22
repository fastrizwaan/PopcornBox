"""A film that reaches its end as soon as it opens has lost its connection."""
import sys
import time
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import window_failover

Mixin = next(c for c in vars(window_failover).values()
             if isinstance(c, type) and "_on_early_end" in vars(c))

LINK = {"url": "https://cdn.example/a.mkv", "is_http": True, "addon_name": "CineSite"}


class Host(Mixin):
    def __init__(self, stream=LINK):
        self.stream_queue, self.stream_queue_index = [dict(stream)], 0
        self.stream_queue_title, self.stream_request_id = "Film", 1
        self._file_load_seq, self._file_loaded_at, self._load_start = 3, time.monotonic(), 0.0
        self._picture_drawn = False
        self.show_player_loading = MagicMock()
        self._start_stream_loading_watchdog = MagicMock()
        self._play_stream = MagicMock()
        self._try_next_stream_in_queue = MagicMock()


class EarlyEndTests(unittest.TestCase):
    def test_the_end_right_after_opening(self):
        host = Host()
        self.assertTrue(host._is_early_end(7410.9))
        host._picture_drawn = True
        self.assertTrue(host._is_early_end(7410.9))

    def test_a_real_end(self):
        host = Host()
        host._picture_drawn, host._file_loaded_at = True, time.monotonic() - 600
        self.assertFalse(host._is_early_end(7410.9))

    def test_a_resume_near_the_end_and_short_or_live_streams(self):
        host = Host()
        host._load_start = 7400.0
        self.assertFalse(host._is_early_end(7410.9))
        host._load_start = 0.0
        self.assertFalse(host._is_early_end(20))
        self.assertFalse(host._is_early_end(None))

    def test_other_playback_is_left_alone(self):
        host = Host()
        host.stream_queue = []
        self.assertFalse(host._is_early_end(7410.9))
        self.assertFalse(Host({"magnet": "magnet:?xt=urn:btih:abc", "infoHash": "abc"})._is_early_end(7410.9))

    def test_noted_once_per_file(self):
        host = Host()
        with patch.object(window_failover, "idle_add_once") as idle:
            self.assertTrue(host._note_end_reached(7410.9))
            self.assertTrue(host._note_end_reached(7410.9))
        idle.assert_called_once_with(host._on_early_end, 3)
        self.assertTrue(host._ended_early)

    def test_once_more_then_the_next_stream(self):
        host = Host()
        host._on_early_end(3)
        self.assertEqual(host._play_stream.call_args.args[0], LINK["url"])
        host._try_next_stream_in_queue.assert_not_called()
        host._on_early_end(3)
        host._play_stream.assert_called_once()
        host._try_next_stream_in_queue.assert_called_once()

    def test_an_older_file_is_ignored(self):
        host = Host()
        host._on_early_end(2)
        host._play_stream.assert_not_called()
        host._try_next_stream_in_queue.assert_not_called()


if __name__ == "__main__":
    unittest.main()
