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


def _choices(case):
    """The user listens to Hindi, then English, and wants 1080p first."""
    from src import app_prefs, media_languages
    for target, name, value in ((media_languages, "preferred_audio_rank_sets",
                                 media_languages._build_language_rank_sets(["hi", "en"])),
                                (app_prefs, "quality_order", ["1080p", "720p", "More", "4K"])):
        patcher = patch.object(target, name, return_value=value)
        patcher.start()
        case.addCleanup(patcher.stop)


class TextTests(unittest.TestCase):
    def setUp(self):
        _choices(self)

    def test_a_link_is_described(self):
        self.assertEqual(info.describe_stream(LINK), "Original · 1080p · 1.4 GB")
        self.assertEqual(info.describe_stream(LINK, "ta"), "Original (Tamil) · 1080p · 1.4 GB")
        self.assertEqual(info.describe_stream({**OTHER, "title": "Film Tamil Hindi 720p"}), "Hindi · 720p")
        self.assertEqual(info.describe_stream({**OTHER, "title": "Film French 720p"}), "French · 720p")
        self.assertEqual(info.describe_stream({"url": "http://127.0.0.1:80/x", "quality": "Unknown", "size": None}), "Original")

    def test_status(self):
        self.assertEqual(info.status_line("CineSite", 1, position=(2, 14)), "Connecting to CineSite · 2 of 14")
        self.assertEqual(info.status_line("CineSite", 1, started=True, position=(1, 1)), "Connecting to CineSite")
        self.assertEqual(info.status_line("CineSite", 7.9, started=True), "Waiting for CineSite · 7 s")
        self.assertEqual(info.status_line("CineSite", 9, True, True, speed=2.5 * 1048576), "Loading video · 2.5 MB/s")
        self.assertEqual(info.status_line("CineSite", 9, True, True, True), "Starting")

    def test_the_line_below(self):
        self.assertEqual(info.detail_line("About", 1, "Why"), "Why")
        self.assertEqual(info.detail_line("About", 6, "Why"), "About")
        self.assertEqual(info.detail_line("About", 12, None, 7.2, True), "Next stream in 8 s")
        self.assertEqual(info.detail_line("About", 12, None, 30, True), "About")

    def test_what_plays_goes_by_the_chosen_track(self):
        link = {**LINK, "title": "Film Hindi Tamil 1080p"}
        self.assertEqual(info.playing_line(link), "Playing Hindi · 1080p")
        self.assertEqual(info.playing_line(link, "ta", "tam"), "Playing Tamil · 1080p")
        self.assertEqual(info.playing_line(link, "ta", "und"), "Playing Hindi · 1080p")

    def test_the_links_found_count_the_users_languages_and_resolution(self):
        links = [{**LINK, "title": "Film Hindi 1080p"}, {**LINK, "title": "Film Hindi English 720p", "quality": "720p"},
                 {**LINK, "title": "Film French 1080p"}, dict(LINK)]
        self.assertEqual(info.links_summary(links, "en"), "Links found: 4 · Hindi 2 · English 2 · 1080p 3")
        self.assertEqual(info.links_summary(links[2:3]), "Links found: 1 · 1080p 1")
        self.assertEqual(info.links_summary([]), "")

    def test_failures_in_plain_words(self):
        self.assertEqual(info.failure_note(LINK, "timed out"), "CineSite skipped: it took too long to answer")
        self.assertEqual(info.failure_note({}, "loading failed"), "Last stream skipped: it did not open")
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


class _Case(unittest.TestCase):
    def setUp(self):
        _choices(self)

    def _lines(self, player):
        context = GLib.MainContext.default()
        while context.iteration(False):
            pass
        return player.player_buffering_label.get_text(), player._loading_screen.detail.get_text()

    def _play(self, player):
        # The real screen also switches pages; only its text matters here.
        def shown(_text, _title=None):
            player.is_loading_stream = True
            player._start_loading_detail()
        player._show_player_loading_ui = shown
        with patch("src.api.is_provider_in_cooldown", return_value=False), \
             patch("src.api.is_stream_url_expired", return_value=False):
            player._play_current_stream_from_queue(1)
        self.addCleanup(player._cancel_stream_loading_watchdog)
        return self._lines(player)


class ScreenTests(_Case):
    def test_the_link_its_progress_and_the_failed_one_are_named(self):
        player = _Player([dict(LINK), dict(OTHER)])
        self.assertEqual(self._play(player), ("Connecting to CineSite · 1 of 2", "Original · 1080p · 1.4 GB"))

        player._file_load_seq, player._mpv_file_loaded, player._cache_speed = 1, True, 900 * 1024
        player._refresh_loading_detail()
        self.assertEqual(self._lines(player), ("Playing Original · 1080p", "Loading video · 900 KB/s"))

        player._last_stream_cause = "timed out"
        player.stream_queue_index = 1
        self.assertEqual(self._play(player), ("Connecting to OtherSite · 2 of 2",
                                              "CineSite skipped: it took too long to answer"))

    def test_a_new_request_forgets_the_old_failure(self):
        player = _Player([dict(LINK)])
        player._loading_attempt = (0, dict(OTHER))
        player._last_stream_error = "timed out"
        self.assertEqual(self._play(player), ("Connecting to CineSite", "Original · 1080p · 1.4 GB"))

    def test_the_search_for_links_counts_them(self):
        player = _Player([])
        player.details_box = MagicMock()
        player.details_box.get_first_child.return_value = MagicMock(
            _fetching_streams=True, torrents=[dict(LINK), dict(OTHER)], _title_audio_language=lambda: "en")
        player.is_loading_stream = True
        player._loading_info = {"text": "Searching", "stream": None, "since": time.monotonic() - 6}
        self.assertEqual(player._loading_texts(), ("Searching", "Links found: 2 · English 2 · 1080p 1"))

    def test_no_text_moves_the_spinner(self):
        from src.loading_screen import LoadingScreen
        box, spinner, label = Gtk.Box(orientation=Gtk.Orientation.VERTICAL), Gtk.Image(), Gtk.Label()
        box.append(spinner)
        box.append(label)
        screen = LoadingScreen(box, spinner, label)
        heights = set()
        for texts in (("", ""), ("One", ""), ("One", "Two"), ("1\n2\n3", "Two")):
            for visible in (True, False):
                spinner.set_visible(visible)
                screen.set_texts(*texts)
                heights.add(box.measure(Gtk.Orientation.VERTICAL, -1)[1])
        screen.set_title("Film")
        heights.add(box.measure(Gtk.Orientation.VERTICAL, -1)[1])
        self.assertEqual(len(heights), 1, heights)


class PictureTests(_Case):
    """The loading screen and the silence end with the first drawn frame."""

    def _loading(self, tracks):
        player = _Player([dict(LINK)])
        self._play(player)
        player.mpv = MagicMock(track_list=tracks)
        options = {"volume-gain": 0.0}
        player.mpv.__getitem__.side_effect = options.__getitem__
        player.mpv.__setitem__.side_effect = options.__setitem__
        player._file_load_seq = 1
        player._hold_sound_for_picture()
        player._frame_expected = True
        self.assertEqual(options["volume-gain"], -96)
        return player, options

    def test_sound_waits_for_the_picture(self):
        player, options = self._loading([{"type": "video", "selected": True}])
        player._on_playback_ready(1)
        self._lines(player)
        self.assertTrue(player.is_loading_stream)
        self.assertEqual(options["volume-gain"], -96)
        player._on_frame_drawn()
        self._lines(player)
        self.assertFalse(player.is_loading_stream)
        self.assertEqual(options["volume-gain"], 0.0)

    def test_audio_without_a_picture_starts_at_once(self):
        player, options = self._loading([{"type": "audio", "selected": True},
                                         {"type": "video", "selected": True, "albumart": True}])
        player._on_playback_ready(1)
        self._lines(player)
        self.assertFalse(player.is_loading_stream)
        self.assertEqual(options["volume-gain"], 0.0)

    def test_a_second_hold_keeps_the_users_gain(self):
        player, options = self._loading([])
        player._hold_sound_for_picture()
        player._release_sound()
        self.assertEqual(options["volume-gain"], 0.0)


class PostNameTests(unittest.TestCase):
    def test_a_card_named_after_its_release_still_finds_its_artwork(self):
        from src.window_player_loading import PlayerLoadingMixin
        stub = {"id": "site:1", "type": "movie", "title": "Some Film (2011) Dual Audio WEB-DL 480p [400MB] | 720p"}
        player = PlayerLoadingMixin()
        player._loading_info = {"title": "Some Film"}
        player._current_playing_item = None
        player.details_box = MagicMock()
        player.details_box.get_first_child.return_value = MagicMock(movie_details={}, movie_stub=stub)
        self.assertEqual(player._loading_title(), ("Some Film", stub))


if __name__ == "__main__":
    unittest.main()
