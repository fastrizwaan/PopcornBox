"""A file added behind a catalog title does not take over its progress."""
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src import database, queued_media as qm


class QueuedMediaTest(unittest.TestCase):
    def setUp(self):
        self.item = {"id": "tt1", "type": "movie", "position": 700.0, "duration": 6000.0, "progress": 0.12}
        self.win = SimpleNamespace(
            _current_playing_item=self.item, stream_queue=[{"url": "u"}], is_loading_stream=False,
            _is_hls_proxy_active=False, mpv=MagicMock(), _reset_skip_segments=MagicMock(),
            _cancel_next_episode_prefetch=MagicMock(), _advance_continue_watching_for_item=MagicMock())
        for name in ("save_continue_watching_async", "remove_continue_watching"):
            p = patch.object(database, name)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)
        self.playing(1, 1)
        qm.note_added(self.win)

    def playing(self, current, *ids):
        self.win.mpv.playlist = [{"id": i, "current": i == current} for i in ids]

    def start(self, current, *ids):
        self.playing(current, *ids)
        qm.sync(self.win, qm.entry_started(self.win))

    def test_added_file_sets_the_title_aside(self):
        self.start(2, 1, 2)
        self.save_continue_watching_async.assert_called_once_with(self.item)
        self.assertEqual(self.item["position"], 700.0)
        self.assertIsNone(self.win._current_playing_item)
        self.assertEqual(self.win.stream_queue, [])

    def test_title_is_taken_back_where_it_was_left(self):
        self.start(2, 1, 2)
        self.start(1, 1, 2)
        self.assertIs(self.win._current_playing_item, self.item)
        self.assertEqual(self.win.stream_queue, [{"url": "u"}])
        self.assertEqual(self.win._seek_after_loaded, 700.0)

    def test_another_stream_of_the_title_keeps_it(self):
        self.start(5, 5)
        self.assertIs(self.win._current_playing_item, self.item)
        self.assertIsNone(qm.entry_started(self.win))

    def test_finished_title(self):
        self.item.update(position=5900.0, progress=0.98)
        self.start(2, 1, 2)
        self.remove_continue_watching.assert_called_once_with("tt1", blacklist=False)
        self.start(1, 1, 2)
        self.assertFalse(hasattr(self.win, "_seek_after_loaded") and self.win._seek_after_loaded)

    def test_finished_episode_advances(self):
        self.item.update(type="series", position=5900.0)
        self.start(2, 1, 2)
        self.win._advance_continue_watching_for_item.assert_called_once_with(self.item)


if __name__ == "__main__":
    unittest.main()
