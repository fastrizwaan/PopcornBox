"""What the player's loading screen says while a link is being opened."""
import sys
import time
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from src import loading_info as info
from src.window_player_loading import PlayerLoadingMixin
from src.window_play_queue import PlayQueueMixin

LINK = {"addon_names": ["CineSite"], "quality": "1080p", "size": "1.4 GB", "url": "https://www.cdn.example.com/a.mkv"}
OTHER = {"addon_names": ["OtherSite"], "quality": "720", "url": "https://x.example.org/b.mp4"}


class TextTests(unittest.TestCase):
    def test_a_link_is_described(self):
        self.assertEqual(info.describe_stream(LINK), "CineSite · 1080p · 1.4 GB · cdn.example.com")
        self.assertEqual(info.describe_stream(OTHER), "OtherSite · 720p · x.example.org")
        self.assertEqual(info.describe_stream({"url": "http://127.0.0.1:80/x", "quality": "Unknown", "size": None}), "")
        self.assertEqual(info.describe_stream({"url": f"https://{'a' * 40}.r2.storage.example/x"}), "r2.storage.example")

    def test_progress(self):
        self.assertEqual(info.progress_line(2.7), "Preparing the link · 2 s")
        self.assertEqual(info.progress_line(3, started=True, remaining=17), "Waiting for the server to answer · 3 s")
        self.assertEqual(info.progress_line(12, started=True, remaining=7.2, has_next=True),
                         "Waiting for the server to answer · 12 s\nTrying the next stream in 8 s")
        self.assertEqual(info.progress_line(4, True, True, speed=2.5 * 1048576),
                         "Connected. Loading the video · 2.5 MB/s · 4 s")

    def test_failures_in_plain_words(self):
        self.assertEqual(info.failure_note(LINK, "timed out"), "CineSite did not play: it took too long to answer.")
        self.assertEqual(info.failure_note({}, "loading failed"), "The last stream did not play: it did not open.")
        self.assertIn("refused", info.failure_reason("HTTP error 403 Forbidden"))


class _Player(PlayerLoadingMixin, PlayQueueMixin):
    def __init__(self, queue):
        self.stream_queue, self.stream_queue_index, self.stream_queue_title = queue, 0, "Film"
        self.stream_request_id = 1
        self.player_loading_box, self.player_buffering_label = Gtk.Box(), Gtk.Label()
        self.played = []

    def __getattr__(self, name):
        if name in ("_player_display_title",):
            return lambda text: text
        if name == "_play_stream":
            return lambda url, *_a, **_k: self.played.append(url)
        if name in ("_cancel_all_background_fetching", "_show_toast"):
            return lambda *_a, **_k: None
        raise AttributeError(name)


class ScreenTests(unittest.TestCase):
    def _lines(self, player):
        context = GLib.MainContext.default()
        while context.iteration(False):
            pass
        return player._loading_detail_label.get_text().split("\n")

    def _play(self, player):
        # The real screen also switches pages; only its text matters here.
        def shown(text, _title=None):
            player.player_buffering_label.set_text(text)
            player._start_loading_detail()
        player._show_player_loading_ui = shown
        with patch("src.api.is_provider_in_cooldown", return_value=False), \
             patch("src.api.is_stream_url_expired", return_value=False):
            player._play_current_stream_from_queue(1)
        self.addCleanup(player._cancel_stream_loading_watchdog)
        return self._lines(player)

    def test_the_link_its_progress_and_the_failed_one_are_named(self):
        player = _Player([dict(LINK), dict(OTHER)])
        self.assertEqual(self._play(player),
                         ["CineSite · 1080p · 1.4 GB · cdn.example.com", "Preparing the link · 0 s"])
        self.assertEqual(player.player_buffering_label.get_text(), "Connecting to CineSite (1 of 2)...")

        player._file_load_seq, player._mpv_file_loaded, player._cache_speed = 1, True, 900 * 1024
        player._refresh_loading_detail()
        self.assertEqual(self._lines(player)[1], "Connected. Loading the video · 900 KB/s · 0 s")

        player._last_stream_cause = "timed out"
        player.stream_queue_index = 1
        lines = self._play(player)
        self.assertEqual(lines[1:], ["Preparing the link · 0 s", "CineSite did not play: it took too long to answer."])
        self.assertEqual(player.player_buffering_label.get_text(), "Connecting to OtherSite (2 of 2)...")

    def test_a_single_link_has_no_count(self):
        player = _Player([dict(LINK)])
        self._play(player)
        self.assertEqual(player.player_buffering_label.get_text(), "Connecting to CineSite...")

    def test_a_new_request_forgets_the_old_failure(self):
        player = _Player([dict(LINK)])
        player._loading_attempt = (0, dict(OTHER))
        player._last_stream_error = "timed out"
        self.assertEqual(len(self._play(player)), 2)

    def test_the_search_for_links_counts_them(self):
        player = _Player([])
        page = MagicMock(_fetching_streams=True, torrents=[1, 2, 3])
        player.details_box = MagicMock()
        player.details_box.get_first_child.return_value = page
        player.is_loading_stream = True
        player._loading_info = {"stream": None, "since": time.monotonic() - 6}
        self.assertEqual(player._loading_detail_text(), "Asking your providers for links · 3 found so far · 6 s")

    def test_a_trailer_says_what_it_waits_for(self):
        player = _Player([])
        player.is_loading_stream = True
        player._loading_info = {"stream": None, "since": time.monotonic() - 6, "load_seq": 3, "note": "First try failed."}
        self.assertEqual(player._loading_detail_text(), "Still working on it · 6 s\nFirst try failed.")
        player._file_load_seq = 4
        self.assertEqual(player._loading_detail_text(), "Waiting for the server to answer · 6 s\nFirst try failed.")


if __name__ == "__main__":
    unittest.main()
