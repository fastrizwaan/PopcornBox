"""A torrent in the background does not take the line from the video being watched."""
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import libtorrent_stream, player, window_playback

Playback = next(c for c in vars(window_playback).values()
                if isinstance(c, type) and c.__module__ == window_playback.__name__ and "_watch_line" in vars(c))


class TestEngines(unittest.TestCase):
    def test_all_but_the_watched_one_are_held(self):
        engines = {"watched": MagicMock(), "other": MagicMock()}
        with patch.object(player, "_engines", engines), patch.object(player, "_streaming_hash", "watched"):
            player.torrents_yield(True)
            engines["other"].yield_line.assert_called_with(True)
            engines["watched"].yield_line.assert_called_with(False)
            player.torrents_yield(False)
            engines["other"].yield_line.assert_called_with(False)

    def test_limits_are_set_once_and_the_users_own_come_back(self):
        engine = libtorrent_stream.TorrentStreamEngine.__new__(libtorrent_stream.TorrentStreamEngine)
        engine.session = MagicMock()
        limits = {"torrent_download_limit_kbps": 500, "torrent_upload_limit_kbps": 40}
        with patch.object(libtorrent_stream, "_pref", side_effect=lambda k, d: limits[k]):
            for on in (False, True, True, False, False):
                engine.yield_line(on)
        sent = [c.args[0] for c in engine.session.apply_settings.call_args_list]
        trickle = libtorrent_stream.YIELD_BYTES
        self.assertEqual(sent, [{"download_rate_limit": trickle, "upload_rate_limit": trickle},
                                {"download_rate_limit": 500 * 1024, "upload_rate_limit": 40 * 1024}])


class TestWatch(unittest.TestCase):
    def setUp(self):
        self.win = Playback.__new__(Playback)
        self.win.__dict__.update(is_loading_stream=True, is_local_path=False, mpv=types.SimpleNamespace(
            idle_active=False, demuxer_cache_idle=False, demuxer_cache_duration=0.0))
        self.glib = MagicMock(SOURCE_REMOVE=False, SOURCE_CONTINUE=True)
        for p in (patch.object(window_playback, "GLib", self.glib),
                  patch.object(player, "torrents_yield")):
            self.held = p.start()
            self.addCleanup(p.stop)

    def step(self, **mpv):
        self.win.mpv.__dict__.update(mpv)
        again = self.win._watch_line()
        return self.held.call_args.args[0], again

    def test_held_until_enough_is_read_ahead(self):
        self.win._start_line_watch()
        self.win._start_line_watch()
        self.glib.timeout_add_seconds.assert_called_once()  # one watch, however many streams are tried
        self.assertEqual(self.step(), (True, True))
        self.win.is_loading_stream = False
        for ahead, held in ((5, True), (40, True), (61, False), (40, False), (19, True), (40, True)):
            self.assertEqual(self.step(demuxer_cache_duration=ahead), (held, True), ahead)
        self.assertEqual(self.step(demuxer_cache_idle=True), (False, True))  # the buffer is full

    def test_ends_with_the_video(self):
        self.win._start_line_watch()
        self.win.is_loading_stream = False
        self.assertEqual(self.step(idle_active=True), (False, False))
        self.assertIsNone(self.win._line_watch_id)

    def test_a_local_file_needs_no_line(self):
        self.win._start_line_watch()
        self.win.is_loading_stream, self.win.is_local_path = False, True
        self.assertEqual(self.step(), (False, True))


if __name__ == "__main__":
    unittest.main()
