"""A stream that is slow to start is not swapped out from under the user:
it opened after 2 s, buffered past the 20 s limit, began to play, and was
then replaced by the fresh link the app had meanwhile looked up."""
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import window_failover, window_player_loading
from src.window_common import _stream_identity


def mixin(module, name):
    return next(c for c in vars(module).values()
                if isinstance(c, type) and c.__module__ == module.__name__ and name in vars(c))


Loading = mixin(window_player_loading, "_on_stream_loading_timeout")
Failover = mixin(window_failover, "_keep_stream_that_started")


class Player(Loading, Failover):
    def __init__(self, stream):
        self.stream_queue, self.stream_queue_index, self.stream_request_id = [stream], 0, 7
        self.is_loading_stream, self._mpv_file_loaded, self._cache_speed = True, True, 900_000
        self._failed_stream_identities = set()
        self.advanced = 0

    def _current_queue_stream(self):
        return self.stream_queue[self.stream_queue_index]

    def _try_next_stream_in_queue(self):
        self.advanced += 1


class TestSlowStart(unittest.TestCase):
    def setUp(self):
        self.stream = {"url": "https://cdn.example/a.mkv", "is_http": True, "title": "Show 1080p"}
        self.player = Player(self.stream)
        self.steps = []
        glib = types.SimpleNamespace(SOURCE_REMOVE=False, source_remove=lambda _i: None,
                                     timeout_add_seconds=lambda s, *a: self.steps.append((s, a)) or len(self.steps))
        for p in (patch.object(window_player_loading, "GLib", glib),
                  patch.object(window_player_loading, "stream_loading_timeout_seconds", return_value=20)):
            p.start()
            self.addCleanup(p.stop)

    def time_out(self):
        _seconds, (callback, *args) = self.steps[-1]
        callback(*args)

    def test_an_open_file_that_receives_data_gets_more_time_up_to_a_limit(self):
        self.player._start_stream_loading_watchdog(7)
        for _ in range(12):
            self.time_out()
            self.assertEqual(self.player.advanced, 0)
        self.time_out()
        self.assertEqual(self.player.advanced, 1)
        self.assertEqual([s for s, _a in self.steps], [20] + [5] * 12)

    def test_no_more_time_without_data_or_an_open_file(self):
        for loaded, speed in ((True, 0), (True, None), (False, 900_000)):
            self.player._mpv_file_loaded, self.player._cache_speed, self.player.advanced = loaded, speed, 0
            self.player._start_stream_loading_watchdog(7)
            self.time_out()
            self.assertEqual(self.player.advanced, 1, (loaded, speed))

    def test_a_playlist_that_came_gets_more_time_once(self):
        self.player._mpv_file_loaded, self.player._stream_answered = False, True
        self.player._start_stream_loading_watchdog(7)
        self.time_out()
        self.assertEqual((self.player.advanced, self.steps[-1][0]), (0, self.player.OPENING_EXTRA_SECONDS))
        self.time_out()
        self.assertEqual(self.player.advanced, 1)

    def test_opening_with_others_left(self):
        self.assertFalse(self.player._is_opening_with_others_left())  # the only one: search on
        self.player.stream_queue.append({"url": "https://cdn.example/b.mkv"})
        self.assertTrue(self.player._is_opening_with_others_left())
        self.player.is_loading_stream = False
        self.assertFalse(self.player._is_opening_with_others_left())

    def test_a_stream_that_starts_after_all_is_kept(self):
        self.player._cache_speed = 0
        self.player._start_stream_loading_watchdog(7)
        self.time_out()
        self.player._failed_stream_identities.add(_stream_identity(self.stream))
        self.assertFalse(self.player._keep_stream_that_started(self.stream))  # still loading
        self.player.is_loading_stream = False
        self.assertFalse(self.player._keep_stream_that_started(dict(self.stream)))  # another one
        self.assertTrue(self.player._keep_stream_that_started(self.stream))
        self.assertEqual(self.player._failed_stream_identities, set())

    def test_a_stream_that_failed_otherwise_is_replaced(self):
        self.player._start_stream_loading_watchdog(7)
        self.player.is_loading_stream = False
        self.assertFalse(self.player._keep_stream_that_started(self.stream))


if __name__ == "__main__":
    unittest.main()
