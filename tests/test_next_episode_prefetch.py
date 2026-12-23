import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules["mpv"] = MagicMock()

schema_temp_dir = tempfile.TemporaryDirectory()
schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if schema_path.exists():
    dest = Path(schema_temp_dir.name) / "io.github.fastrizwaan.PopcornBox.gschema.xml"
    dest.write_text(schema_path.read_text())
    subprocess.run(["glib-compile-schemas", schema_temp_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = schema_temp_dir.name

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio

res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if res_file.exists():
    try:
        res = Gio.Resource.load(str(res_file))
        Gio.resources_register(res)
    except Exception:
        pass

from src import database
from src.window import PopcornBoxWindow


VIDEOS = [
    {"id": "tt1234567:1:1", "season": 1, "episode": 1, "title": "Pilot"},
    {"id": "tt1234567:1:2", "season": 1, "episode": 2, "title": "Second"},
    {"id": "tt1234567:2:1", "season": 2, "episode": 1, "title": "Premiere"},
]


class FakeBox:
    def __init__(self):
        self.children = []

    def get_first_child(self):
        return self.children[0] if self.children else None

    def append(self, child):
        self.children.append(child)


class FakeStack:
    def __init__(self, initial="player"):
        self.visible_child_name = initial

    def get_visible_child_name(self):
        return self.visible_child_name

    def set_visible_child_name(self, name):
        self.visible_child_name = name


class FakeDropdown:
    def __init__(self, selected=0):
        self.selected = selected

    def get_selected(self):
        return self.selected

    def set_selected(self, idx):
        self.selected = idx


class CallbackDropdown(FakeDropdown):
    """Fake Gtk.DropDown that fires notify::selected like the real widget."""

    def __init__(self, selected=0):
        super().__init__(selected)
        self.callback = None

    def set_selected(self, idx):
        changed = idx != self.selected
        self.selected = idx
        if changed and self.callback:
            self.callback(self)


class FakeSeriesPage:
    """Minimal stand-in for MovieDetailsPage while an episode is playing."""

    def __init__(self, season=1, episode=1, media_type="series"):
        self.is_channel = False
        self.media_type = media_type
        self.selected_season = season
        self.selected_episode = episode
        self.selected_video = None
        self.selected_torrent = None
        self.remembered_working_stream = None
        self._auto_play_next = False
        self.movie_details = {"imdb_id": "tt1234567", "title": "Test Show"}
        self.movie_stub = {"id": "tt1234567", "title": "Test Show"}
        self.current_episodes = [{"episode": 1}, {"episode": 2}]
        self.season_dropdown = FakeDropdown()
        self.episode_dropdown = FakeDropdown()


class RolloverPage(FakeSeriesPage):
    """Season 1 finale where autoplay must roll over to S2E1."""

    def __init__(self):
        super().__init__(season=1, episode=2)
        self.videos = [
            {"id": "tt1234567:1:1", "season": 1, "episode": 1, "title": "Pilot"},
            {"id": "tt1234567:1:2", "season": 1, "episode": 2, "title": "Second"},
            {"id": "tt1234567:2:1", "season": 2, "episode": 1, "title": "Premiere"},
        ]
        self.current_episodes = [v for v in self.videos if v["season"] == 1]
        self.season_dropdown = CallbackDropdown(0)
        self.episode_dropdown = CallbackDropdown(1)
        self.season_callback_state = None
        self.fetch_torrents_async = MagicMock()

        def on_season_changed(dropdown):
            # Mirrors the real callback: it derives the episode from the page
            # selection, rebuilds the list and reloads remembered streams.
            self.season_callback_state = (
                self.selected_season,
                self.selected_episode,
                getattr(self, "_suppress_stream_reload", False),
            )
            self.current_episodes = [v for v in self.videos if v["season"] == 2]
            self.selected_video = self.current_episodes[0]
            self.selected_torrent = None
            if not getattr(self, "_suppress_stream_reload", False):
                self.fetch_torrents_async(force=False)

        self.season_dropdown.callback = on_season_changed


class TestNextEpisodePrefetch(unittest.TestCase):
    def setUp(self):
        self.win = PopcornBoxWindow.__new__(PopcornBoxWindow)
        self.win.details_box = FakeBox()
        self.win.main_stack = FakeStack("player")
        self.win.mpv = MagicMock()
        self.win.mpv.duration = 600.0
        self.win.mpv.time_pos = 500.0
        self.win.mpv.media_title = "Test Show"
        self.win.mpv.path = "/tmp/stream"
        self.win.prev_prog_time = None
        self.win.show_remaining = False
        self.win.video_progress_adj = MagicMock()
        self.win.time_elapsed_label = MagicMock()
        self.win._current_playing_item = None
        self.win._show_toast = MagicMock()
        self.win.show_player_loading = MagicMock()
        self.win.play_stream_with_failover = MagicMock()
        self.win._update_continue_watching_section = MagicMock()
        self.win.stream_queue = []
        self.win.stream_queue_index = 0
        self.win.preferred_direct_provider = None
        self.win.user_selected_quality = None
        self.win._get_videos_for_current_page = lambda page: list(VIDEOS)

        self._db_patches = [
            patch.object(database, "set_setting"),
            patch.object(database, "save_continue_watching"),
            patch.object(database, "get_continue_watching_item", return_value=None),
            patch.object(database, "save_working_stream"),
            patch.object(database, "save_series_pack_torrent"),
        ]
        for patcher in self._db_patches:
            patcher.start()
        self.addCleanup(self._stop_db_patches)

    def _stop_db_patches(self):
        for patcher in self._db_patches:
            patcher.stop()

    def _start_playing(self, season=1, episode=1):
        page = FakeSeriesPage(season=season, episode=episode)
        self.win.details_box = FakeBox()
        self.win.details_box.append(page)
        self.win._current_playing_item = {
            "id": "tt1234567",
            "imdb_id": "tt1234567",
            "title": "Test Show",
            "type": "series",
            "season": season,
            "episode": episode,
            "stream_url": "https://cdn.example/e1.mp4",
        }
        return page

    def _join_prefetch_threads(self, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            workers = [t for t in threading.enumerate() if t.name == "next-episode-prefetch"]
            if not workers:
                return
            for worker in workers:
                worker.join(timeout=max(0.01, deadline - time.time()))

    def _direct_card(self, url="https://cdn.example/e2.mp4", **extra):
        card = {
            "url": url,
            "is_http": True,
            "quality": "1080p",
            "stream_title": "Test Show S01E02 1080p",
            "addon_names": ["ProviderA"],
            "saved_at": time.time(),
        }
        card.update(extra)
        return card

    def test_prefetch_skipped_when_auto_play_next_disabled(self):
        self._start_playing()
        with patch("src.window.settings.get_boolean", return_value=False), \
             patch("src.api.get_torrents_streamed") as mock_fetch:
            self.assertFalse(self.win._prefetch_next_episode_streams())
        mock_fetch.assert_not_called()
        self.assertIsNone(getattr(self.win, "_next_ep_prefetched", None))

    def test_prefetch_fetches_direct_streams_for_next_episode(self):
        self._start_playing(season=1, episode=1)
        direct = self._direct_card()
        torrent = {"hash": "abc123", "infoHash": "abc123", "quality": "1080p", "seeders": 12}
        with patch("src.window.settings.get_boolean", return_value=True), \
             patch("src.api.get_torrents_streamed", return_value=[direct, torrent]) as mock_fetch:
            self.assertTrue(self.win._prefetch_next_episode_streams())
            self._join_prefetch_threads()

        mock_fetch.assert_called_once()
        self.assertEqual(mock_fetch.call_args.args[0], "tt1234567")
        self.assertEqual(mock_fetch.call_args.kwargs.get("season"), 1)
        self.assertEqual(mock_fetch.call_args.kwargs.get("episode"), 2)

        staged = self.win._take_prefetched_next_episode_streams(1, 2)
        self.assertIsNotNone(staged)
        self.assertEqual([s["url"] for s in staged], ["https://cdn.example/e2.mp4"])
        self.assertTrue(all(s.get("is_http") for s in staged))

    def test_prefetch_rolls_over_to_next_season(self):
        self._start_playing(season=1, episode=2)
        with patch("src.window.settings.get_boolean", return_value=True), \
             patch("src.api.get_torrents_streamed", return_value=[]) as mock_fetch:
            self.assertTrue(self.win._prefetch_next_episode_streams())
            self._join_prefetch_threads()
        self.assertEqual(mock_fetch.call_args.kwargs.get("season"), 2)
        self.assertEqual(mock_fetch.call_args.kwargs.get("episode"), 1)

    def test_prefetch_not_repeated_while_current_episode_is_warm(self):
        self._start_playing(season=1, episode=1)
        with patch("src.window.settings.get_boolean", return_value=True), \
             patch("src.api.get_torrents_streamed", return_value=[self._direct_card()]) as mock_fetch:
            self.assertTrue(self.win._prefetch_next_episode_streams())
            self.assertFalse(self.win._prefetch_next_episode_streams())
            self._join_prefetch_threads()
        self.assertEqual(mock_fetch.call_count, 1)

    def test_prefetch_refreshes_when_the_episode_is_about_to_end(self):
        self._start_playing(season=1, episode=1)
        with patch("src.window.settings.get_boolean", return_value=True), \
             patch("src.api.get_torrents_streamed", return_value=[self._direct_card()]):
            self.assertTrue(self.win._prefetch_next_episode_streams())
            self._join_prefetch_threads()
            # Simulate the near-end refresh window: the staged pre-fetch is old
            # enough that the direct links should be resolved again.
            self.win._next_ep_prefetch_at = time.time() - (self.win._NEXT_EPISODE_PREFETCH_MIN_INTERVAL + 5)
            self.assertTrue(self.win._prefetch_next_episode_streams())
            self._join_prefetch_threads()

    def test_cancelled_prefetch_does_not_stage_results(self):
        self._start_playing(season=1, episode=1)

        def cancel_then_return(*args, **kwargs):
            self.win._cancel_next_episode_prefetch()
            return [self._direct_card()]

        with patch("src.window.settings.get_boolean", return_value=True), \
             patch("src.api.get_torrents_streamed", side_effect=cancel_then_return):
            self.assertTrue(self.win._prefetch_next_episode_streams())
            self._join_prefetch_threads()
        self.assertIsNone(self.win._next_ep_prefetched)

    def test_cancel_next_episode_prefetch_sets_abort_and_clears_stage(self):
        abort = threading.Event()
        self.win._next_ep_prefetch_abort = abort
        self.win._next_ep_prefetched = {"key": "tt1234567:S1:E2", "season": 1, "episode": 2, "streams": [self._direct_card()]}
        self.win._cancel_next_episode_prefetch()
        self.assertTrue(abort.is_set())
        self.assertIsNone(self.win._next_ep_prefetched)
        self.assertIsNone(self.win._next_ep_prefetch_abort)

    def test_next_episode_starts_from_prefetched_direct_stream(self):
        page = self._start_playing(season=1, episode=1)
        direct = self._direct_card()
        self.win._next_ep_prefetched = {
            "key": "tt1234567:S1:E2",
            "season": 1,
            "episode": 2,
            "streams": [direct],
        }
        with patch("src.window.settings.get_boolean", return_value=True):
            self.assertTrue(self.win._try_play_next_episode())

        self.win.play_stream_with_failover.assert_called_once()
        queue = self.win.play_stream_with_failover.call_args.args[0]
        self.assertEqual(queue[0]["url"], "https://cdn.example/e2.mp4")
        kwargs = self.win.play_stream_with_failover.call_args.kwargs
        self.assertEqual(kwargs.get("season"), 1)
        self.assertEqual(kwargs.get("episode"), 2)
        self.assertEqual(page.selected_torrent["url"], "https://cdn.example/e2.mp4")
        self.assertFalse(page._auto_play_next)
        # A direct link is not a torrent, so it must not be remembered as a pack.
        database.save_series_pack_torrent.assert_not_called()
        database.save_working_stream.assert_not_called()

    def test_stale_prefetched_direct_stream_is_ignored(self):
        page = self._start_playing(season=1, episode=1)
        stale = self._direct_card(saved_at=time.time() - 6 * 3600)
        self.win._next_ep_prefetched = {
            "key": "tt1234567:S1:E2",
            "season": 1,
            "episode": 2,
            "streams": [stale],
        }
        with patch("src.window.settings.get_boolean", return_value=True):
            self.assertTrue(self.win._try_play_next_episode())

        self.win.play_stream_with_failover.assert_not_called()
        self.assertTrue(page._auto_play_next)
        self.assertIsNone(self.win._next_ep_prefetched)

    def test_prefetch_ignored_for_non_episodic_media(self):
        page = self._start_playing(season=1, episode=1)
        page.media_type = "movie"
        with patch("src.window.settings.get_boolean", return_value=True), \
             patch("src.api.get_torrents_streamed") as mock_fetch:
            self.assertFalse(self.win._prefetch_next_episode_streams())
        mock_fetch.assert_not_called()

    def test_progress_tick_prefetches_within_lead_window_only(self):
        self._start_playing(season=1, episode=1)
        self.win._prefetch_next_episode_streams = MagicMock()
        with patch("src.window.settings.get_boolean", return_value=True):
            self.win._update_progress(500.0)  # 100s remaining -> inside the lead window
        self.win._prefetch_next_episode_streams.assert_called_once()

        self.win._prefetch_next_episode_streams.reset_mock()
        with patch("src.window.settings.get_boolean", return_value=True):
            self.win._update_progress(100.0)  # 500s remaining -> too early
        self.win._prefetch_next_episode_streams.assert_not_called()

    def test_progress_tick_skips_prefetch_when_prompt_dismissed(self):
        self._start_playing(season=1, episode=1)
        self.win.next_ep_dismissed = True
        self.win._prefetch_next_episode_streams = MagicMock()
        with patch("src.window.settings.get_boolean", return_value=True):
            self.win._update_progress(500.0)
        self.win._prefetch_next_episode_streams.assert_not_called()

    def test_play_stream_triggers_next_episode_prefetch(self):
        win = MagicMock()
        win._is_playing_trailer.return_value = False
        PopcornBoxWindow._play_stream(win, url="https://cdn.example/e1.mp4", title="Test Show")
        win._prefetch_next_episode_streams.assert_called_once()

    def test_youtube_format_is_asked_for_each_video_and_only_there(self):
        from src import player

        class Mpv(dict):
            loadfile = MagicMock()
            __getattr__ = MagicMock()
        win = MagicMock()
        win._is_playing_trailer.return_value = True
        win._current_playing_item = {"is_trailer": True}
        win._youtube_safe_mode_active = False
        win.mpv = Mpv({"ytdl-format": player.YTDL_FORMAT})

        def options(url):
            win.mpv.loadfile.reset_mock()
            PopcornBoxWindow._play_stream(win, url=url, title="X (Trailer)")
            return win.mpv.loadfile.call_args.kwargs.get("ytdl-format")
        first, second = (f"https://www.youtube.com/watch?v={i}" for i in ("jq5oCjhQtIc", "QwNWY6z93O4"))
        self.assertEqual(options(first), player.YOUTUBE_SAFE_MODE_FORMAT)
        # mpv reads a file's own options back until that file is unloaded.
        win.mpv["ytdl-format"] = player.YOUTUBE_SAFE_MODE_FORMAT
        self.assertEqual(options(second), player.YOUTUBE_SAFE_MODE_FORMAT)
        self.assertEqual(win.mpv["ytdl-raw-options"], player.youtube_first_ytdl_raw_options())
        win.mpv["ytdl-format"] = "worst"  # the user's own choice
        self.assertIsNone(options(first))
        self.assertIsNone(options("https://www.dailymotion.com/video/x1"))
        self.assertEqual(win.mpv["ytdl-raw-options"], "no-playlist=")

    def test_rank_direct_streams_prioritizes_preferred_provider(self):
        self._start_playing(season=1, episode=1)
        self.win.preferred_direct_provider = "ProviderB"
        stream_a = self._direct_card(url="https://cdn.example/a.mp4", addon_names=["ProviderA"], quality="1080p")
        stream_b = self._direct_card(url="https://cdn.example/b.mp4", addon_names=["ProviderB"], quality="1080p")
        ranked = self.win._rank_direct_streams_for_playback([stream_a, stream_b])
        self.assertEqual(ranked[0]["url"], "https://cdn.example/b.mp4")

    def test_rank_direct_streams_falls_back_to_current_playing_item_provider(self):
        self._start_playing(season=1, episode=1)
        self.win.preferred_direct_provider = None
        self.win._current_playing_item["provider"] = "ProviderB"
        stream_a = self._direct_card(url="https://cdn.example/a.mp4", addon_names=["ProviderA"])
        stream_b = self._direct_card(url="https://cdn.example/b.mp4", addon_names=["ProviderB"])
        ranked = self.win._rank_direct_streams_for_playback([stream_a, stream_b])
        self.assertEqual(ranked[0]["url"], "https://cdn.example/b.mp4")

    def test_try_play_next_episode_carries_over_provider(self):
        page = self._start_playing(season=1, episode=1)
        direct_a = self._direct_card(url="https://cdn.example/e2_a.mp4", addon_names=["ProviderA"])
        direct_b = self._direct_card(url="https://cdn.example/e2_b.mp4", addon_names=["ProviderB"])
        self.win.preferred_direct_provider = "ProviderB"
        self.win._next_ep_prefetched = {
            "key": "tt1234567:S1:E2",
            "season": 1,
            "episode": 2,
            "streams": [direct_b, direct_a],
        }
        with patch("src.window.settings.get_boolean", return_value=True):
            self.assertTrue(self.win._try_play_next_episode())
        self.assertEqual(self.win.preferred_direct_provider, "ProviderB")
        self.assertEqual(getattr(page, "preferred_direct_provider", None), "ProviderB")

    def _failover_window(self):
        win = MagicMock()
        win.stream_request_id = 0
        win.details_box = MagicMock()
        win.details_box.get_first_child.return_value = None
        win.main_stack = MagicMock()
        win.main_stack.get_visible_child_name.return_value = "details"
        win._pending_seek_position = None
        win._play_current_stream_from_queue = MagicMock()
        return win

    def _call_failover(self, win, season, episode, title):
        queue = [{"url": "https://cdn.example/new.mp4", "is_http": True, "quality": "1080p"}]
        with patch.object(database, "get_cached_metadata", return_value={}), \
             patch.object(database, "save_continue_watching"):
            PopcornBoxWindow.play_stream_with_failover(
                win,
                queue=queue,
                title=title,
                season=season,
                episode=episode,
                imdb_id="tt1234567",
                media_type="series",
            )
        return queue

    def test_new_episode_does_not_inherit_previous_episode_resume(self):
        win = self._failover_window()
        saved = {
            "id": "tt1234567",
            "season": 1,
            "episode": 3,
            "position": 1200.0,
            "progress": 0.95,
            "duration": 1260.0,
        }
        with patch.object(database, "get_continue_watching_item", return_value=saved):
            self._call_failover(win, season=1, episode=4, title="Test Show S01E04")

        # Continue Watching is keyed by series, so the previous episode's
        # timestamp must not leak into the newly selected episode.
        self.assertEqual(win._current_playing_item["season"], 1)
        self.assertEqual(win._current_playing_item["episode"], 4)
        self.assertEqual(win._current_playing_item["position"], 0.0)
        self.assertEqual(win._current_playing_item["progress"], 0.01)
        self.assertEqual(win._current_playing_item["duration"], 0.0)
        self.assertIsNone(win._pending_seek_position)

    def test_same_episode_keeps_saved_resume_position(self):
        win = self._failover_window()
        saved = {
            "id": "tt1234567",
            "season": 1,
            "episode": 3,
            "position": 1200.0,
            "progress": 0.95,
            "duration": 1260.0,
        }
        with patch.object(database, "get_continue_watching_item", return_value=saved):
            self._call_failover(win, season=1, episode=3, title="Test Show S01E03")

        self.assertEqual(win._current_playing_item["position"], 1200.0)
        self.assertEqual(win._current_playing_item["progress"], 0.95)
        self.assertEqual(win._current_playing_item["duration"], 1260.0)
        self.assertEqual(win._pending_seek_position, 1200.0)

    def test_play_stream_consumes_pending_seek_with_explicit_start_time(self):
        win = MagicMock()
        win._is_playing_trailer.return_value = False
        win.main_stack.get_visible_child_name.return_value = "player"
        win.details_box.get_first_child.return_value = None
        win._current_playing_item = {
            "id": "tt1234567",
            "type": "series",
            "season": 1,
            "episode": 4,
            "position": 0.0,
            "progress": 0.01,
        }
        win._pending_seek_position = 1200.0
        with patch.object(database, "save_continue_watching"):
            PopcornBoxWindow._play_stream(
                win,
                url="https://cdn.example/e4.mp4",
                title="Test Show S01E04",
                start_time=1200.0,
            )
        # The explicit start_time already carries the resume point; leaving the
        # pending seek set would make the next episode jump to 20:00.
        self.assertIsNone(win._pending_seek_position)
        win.mpv.command.assert_called_once_with(
            "loadfile", "https://cdn.example/e4.mp4", "replace", -1, "start=1200.00"
        )
        self.assertEqual(win._seek_after_loaded, 1200.0)

    def test_tiny_saved_position_starts_from_beginning(self):
        win = self._failover_window()
        win._is_playing_trailer.return_value = False
        saved = {
            "id": "tt1234567",
            "season": 1,
            "episode": 1,
            "position": 7.4,
            "progress": 0.012,
            "duration": 600.0,
        }
        with patch.object(database, "get_continue_watching_item", return_value=saved):
            self._call_failover(win, season=1, episode=1, title="Test Show S01E01")

        # A few seconds is not a real resume point: replaying would skip the
        # intro, and every aborted start would push the resume point further.
        self.assertEqual(win._current_playing_item["position"], 7.4)
        self.assertIsNone(win._pending_seek_position)
        self.assertIsNone(win._request_seek_position)

        with patch.object(database, "save_continue_watching_async"):
            PopcornBoxWindow._play_stream(
                win, url="https://cdn.example/new.mp4", title="Test Show S01E01"
            )
        win.mpv.loadfile.assert_called_once_with("https://cdn.example/new.mp4", "replace")
        win.mpv.command.assert_not_called()

    def test_previous_media_position_does_not_seek_new_request(self):
        from src.window import PopcornBoxWindow
        win = MagicMock()
        win._is_playing_trailer.return_value = False
        win.stream_request_id = 1
        win._pending_seek_position = None
        win._request_seek_position = None
        # `_update_progress` has not yet observed the new media starting, so
        # this 640s position can only belong to the previous playback.
        win._stream_media_started = False
        win._current_playing_item = {
            "id": "tt1234567",
            "type": "movie",
            "title": "Test Movie",
            "position": 640.0,
            "progress": 0.42,
            "is_trailer": False,
        }
        with patch.object(database, "save_continue_watching_async"):
            PopcornBoxWindow._play_stream(
                win, url="https://cdn.example/movie.mp4", preserve_queue=True
            )
        win.mpv.loadfile.assert_called_once_with("https://cdn.example/movie.mp4", "replace")
        win.mpv.command.assert_not_called()

    def test_failover_uses_live_position_after_media_started(self):
        from src.window import PopcornBoxWindow
        win = MagicMock()
        win._is_playing_trailer.return_value = False
        win.stream_request_id = 1
        win._pending_seek_position = None
        win._request_seek_position = 1200.0
        win._stream_media_started = True
        win._current_playing_item = {
            "id": "tt1234567",
            "type": "movie",
            "title": "Test Movie",
            "position": 640.0,
            "progress": 0.42,
            "is_trailer": False,
        }
        with patch.object(database, "save_continue_watching_async"):
            PopcornBoxWindow._play_stream(
                win, url="https://cdn.example/failover.mp4", preserve_queue=True
            )
        # The first stream already played to 640s, so its failover replacement
        # resumes there instead of rewinding to the request's 1200s point.
        win.mpv.command.assert_called_once_with(
            "loadfile", "https://cdn.example/failover.mp4", "replace", -1, "start=640.00"
        )

    def test_request_seek_applies_when_first_stream_never_started(self):
        from src.window import PopcornBoxWindow
        win = MagicMock()
        win._is_playing_trailer.return_value = False
        win.stream_request_id = 1
        win._pending_seek_position = None
        win._request_seek_position = 1200.0
        win._stream_media_started = False
        win._current_playing_item = {
            "id": "tt1234567",
            "type": "movie",
            "title": "Test Movie",
            "position": 0.0,
            "progress": 0.01,
            "is_trailer": False,
        }
        with patch.object(database, "save_continue_watching_async"):
            PopcornBoxWindow._play_stream(
                win, url="https://cdn.example/retry.mp4", preserve_queue=True
            )
        win.mpv.command.assert_called_once_with(
            "loadfile", "https://cdn.example/retry.mp4", "replace", -1, "start=1200.00"
        )

    def test_loading_ticks_from_previous_media_do_not_overwrite_resume(self):
        self._start_playing(season=1, episode=1)
        self.win._current_playing_item.update({
            "position": 1200.0,
            "progress": 0.8,
            "duration": 1500.0,
        })
        self.win.is_loading_stream = True
        self.win._stream_media_started = False
        self.win._prefetch_next_episode_streams = MagicMock()
        self.win._set_next_episode_banner_visible = MagicMock()

        with patch("src.window.settings.get_boolean", return_value=True), \
             patch.object(database, "save_continue_watching_async") as mock_save:
            self.win._update_progress(500.0)
        self.assertEqual(self.win._current_playing_item["position"], 1200.0)
        self.assertEqual(self.win._current_playing_item["progress"], 0.8)
        self.assertEqual(self.win._current_playing_item["duration"], 1500.0)
        mock_save.assert_not_called()

        # Once the replacement media starts, its own clock is authoritative.
        self.win._stream_media_started = True
        with patch("src.window.settings.get_boolean", return_value=True), \
             patch.object(database, "save_continue_watching_async") as mock_save:
            self.win._update_progress(501.0)
        self.assertEqual(self.win._current_playing_item["position"], 501.0)
        mock_save.assert_called_once()

    def test_progress_tick_does_not_advance_during_transition(self):
        self._start_playing(season=1, episode=1)
        self.win._next_episode_transition_in_progress = True
        self.win._try_play_next_episode = MagicMock()
        self.win._prefetch_next_episode_streams = MagicMock()
        with patch("src.window.settings.get_boolean", return_value=True):
            self.win._update_progress(599.5)
        self.win._try_play_next_episode.assert_not_called()
        self.win._prefetch_next_episode_streams.assert_not_called()

    def test_season_rollover_syncs_target_episode_without_refetch(self):
        page = RolloverPage()
        self.win.details_box = FakeBox()
        self.win.details_box.append(page)
        self.win._current_playing_item = {
            "id": "tt1234567",
            "imdb_id": "tt1234567",
            "title": "Test Show",
            "type": "series",
            "season": 1,
            "episode": 2,
            "stream_url": "https://cdn.example/e2.mp4",
        }
        direct = self._direct_card()
        self.win._next_ep_prefetched = {
            "key": "tt1234567:S2:E1",
            "season": 2,
            "episode": 1,
            "streams": [direct],
        }
        with patch("src.window.settings.get_boolean", return_value=True):
            self.assertTrue(self.win._try_play_next_episode())

        # The page selection must already point at S2E1 when the season
        # callback runs, and the warmed stream must suppress a provider fetch.
        self.assertEqual(page.season_callback_state, (2, 1, True))
        page.fetch_torrents_async.assert_not_called()
        self.assertEqual(page.selected_season, 2)
        self.assertEqual(page.selected_episode, 1)
        self.assertEqual(page.selected_torrent["url"], direct["url"])
        self.assertTrue(self.win._next_episode_transition_in_progress)
        kwargs = self.win.play_stream_with_failover.call_args.kwargs
        self.assertEqual(kwargs["season"], 2)
        self.assertEqual(kwargs["episode"], 1)

    def test_prefetch_memoizes_no_next_episode_within_throttle_window(self):
        self._start_playing(season=1, episode=2)
        self.win._get_next_episode_target = MagicMock(return_value=None)
        with patch("src.window.settings.get_boolean", return_value=True), \
             patch("src.api.get_torrents_streamed") as mock_fetch:
            self.assertFalse(self.win._prefetch_next_episode_streams())
            self.assertFalse(self.win._prefetch_next_episode_streams())
        # The final episode has a loaded list, so the "no next episode" answer
        # is stable for the throttle window and must not be recomputed on every
        # progress tick.
        self.assertEqual(self.win._get_next_episode_target.call_count, 1)
        mock_fetch.assert_not_called()

    def test_prefetch_retries_no_next_episode_when_list_not_loaded(self):
        self._start_playing(season=1, episode=2)
        self.win._get_videos_for_current_page = lambda page: []
        self.win._get_next_episode_target = MagicMock(return_value=None)
        with patch("src.window.settings.get_boolean", return_value=True):
            self.assertFalse(self.win._prefetch_next_episode_streams())
            self.assertFalse(self.win._prefetch_next_episode_streams())
        # Without a loaded episode list the answer is not definitive yet, so
        # the next tick must be able to retry once episodes arrive.
        self.assertEqual(self.win._get_next_episode_target.call_count, 2)

    def test_cancel_during_ranking_does_not_stage_results(self):
        self._start_playing(season=1, episode=1)
        direct = self._direct_card()

        def rank_then_cancel(streams):
            self.win._cancel_next_episode_prefetch()
            return [direct]

        with patch("src.window.settings.get_boolean", return_value=True), \
             patch("src.api.get_torrents_streamed", return_value=[direct]), \
             patch.object(self.win, "_rank_direct_streams_for_playback", side_effect=rank_then_cancel):
            self.assertTrue(self.win._prefetch_next_episode_streams())
            self._join_prefetch_threads()
        self.assertIsNone(getattr(self.win, "_next_ep_prefetched", None))

    def test_continue_watching_no_details_page_next_episode_target_and_has_next(self):
        self.win.details_box = FakeBox()
        self.win._current_playing_item = {
            "id": "tt1234567",
            "imdb_id": "tt1234567",
            "title": "Test Show",
            "type": "series",
            "season": 1,
            "episode": 1,
        }
        self.win._get_videos_for_current_page = PopcornBoxWindow._get_videos_for_current_page.__get__(self.win, PopcornBoxWindow)
        with patch.object(database, "get_cached_metadata", return_value={"videos": VIDEOS}), \
             patch("src.window.settings.get_boolean", return_value=True):
            self.assertTrue(self.win._has_next_episode())
            target = self.win._get_next_episode_target()
            self.assertEqual(target, (1, 2, "Second"))

    def test_continue_watching_unrelated_details_page_ignored(self):
        unrelated_page = FakeSeriesPage(season=5, episode=9, media_type="series")
        unrelated_page.movie_details = {"imdb_id": "tt9999999", "title": "Other Show"}
        unrelated_page.movie_stub = {"id": "tt9999999", "title": "Other Show"}
        self.win.details_box = FakeBox()
        self.win.details_box.append(unrelated_page)
        self.win._current_playing_item = {
            "id": "tt1234567",
            "imdb_id": "tt1234567",
            "title": "Test Show",
            "type": "series",
            "season": 1,
            "episode": 1,
        }
        self.win._get_videos_for_current_page = PopcornBoxWindow._get_videos_for_current_page.__get__(self.win, PopcornBoxWindow)
        with patch.object(database, "get_cached_metadata", return_value={"videos": VIDEOS}), \
             patch("src.window.settings.get_boolean", return_value=True):
            self.assertFalse(self.win._is_page_for_current_item(unrelated_page))
            self.assertTrue(self.win._has_next_episode())
            target = self.win._get_next_episode_target()
            self.assertEqual(target, (1, 2, "Second"))

    def test_continue_watching_no_details_page_prefetch(self):
        self.win.details_box = FakeBox()
        self.win._current_playing_item = {
            "id": "tt1234567",
            "imdb_id": "tt1234567",
            "title": "Test Show",
            "type": "series",
            "season": 1,
            "episode": 1,
        }
        self.win._get_videos_for_current_page = PopcornBoxWindow._get_videos_for_current_page.__get__(self.win, PopcornBoxWindow)
        direct = self._direct_card()
        with patch.object(database, "get_cached_metadata", return_value={"videos": VIDEOS}), \
             patch("src.window.settings.get_boolean", return_value=True), \
             patch("src.api.get_torrents_streamed", return_value=[direct]) as mock_fetch:
            self.assertTrue(self.win._prefetch_next_episode_streams())
            self._join_prefetch_threads()
        mock_fetch.assert_called_once()
        self.assertEqual(mock_fetch.call_args.args[0], "tt1234567")
        self.assertEqual(mock_fetch.call_args.kwargs.get("season"), 1)
        self.assertEqual(mock_fetch.call_args.kwargs.get("episode"), 2)
        staged = self.win._take_prefetched_next_episode_streams(1, 2)
        self.assertIsNotNone(staged)

    def test_continue_watching_no_details_page_play_next_episode_with_prefetched_stream(self):
        self.win.details_box = FakeBox()
        self.win._current_playing_item = {
            "id": "tt1234567",
            "imdb_id": "tt1234567",
            "title": "Test Show",
            "type": "series",
            "season": 1,
            "episode": 1,
        }
        self.win._get_videos_for_current_page = PopcornBoxWindow._get_videos_for_current_page.__get__(self.win, PopcornBoxWindow)
        direct = self._direct_card()
        self.win._next_ep_prefetched = {
            "key": "tt1234567:S1:E2",
            "season": 1,
            "episode": 2,
            "streams": [direct],
        }
        with patch.object(database, "get_cached_metadata", return_value={"videos": VIDEOS}), \
             patch("src.window.settings.get_boolean", return_value=True):
            self.assertTrue(self.win._try_play_next_episode())

        self.win.play_stream_with_failover.assert_called_once()
        queue = self.win.play_stream_with_failover.call_args.args[0]
        self.assertEqual(queue[0]["url"], "https://cdn.example/e2.mp4")
        kwargs = self.win.play_stream_with_failover.call_args.kwargs
        self.assertEqual(kwargs.get("season"), 1)
        self.assertEqual(kwargs.get("episode"), 2)
        self.assertEqual(self.win._current_playing_item.get("season"), 1)
        self.assertEqual(self.win._current_playing_item.get("episode"), 2)
        database.save_continue_watching.assert_called()

    def test_handle_eof_triggers_auto_play_next_when_playing_from_continue_watching(self):
        self.win._handle_eof = PopcornBoxWindow._handle_eof.__get__(self.win, PopcornBoxWindow)
        self.win._is_auto_play_next_enabled = MagicMock(return_value=True)
        self.win._is_playing_trailer = MagicMock(return_value=False)
        self.win._try_play_next_episode = MagicMock(return_value=True)
        self.win._close_player = MagicMock()

        self.win._handle_eof()
        self.win._try_play_next_episode.assert_called_once()
        self.win._close_player.assert_not_called()

    def test_external_and_embed_streams_filtered_from_api_process_raw_streams(self):
        from src import api
        raw_streams = [
            {"name": "Valid Direct", "url": "https://cdn.example.com/movie.mp4"},
            {"name": "External URL", "externalUrl": "https://example.com/watch-movie"},
            {"name": "Embed Vidquick", "url": "https://vidquick.pro/embed/movie/123"},
            {"name": "Embed Vidorigin", "url": "https://vidorigin.to/embed/movie/123"},
            {"name": "External Flag", "is_external": True, "url": "https://some-web-page.com/player"},
        ]
        processed = api.process_raw_streams(raw_streams)
        self.assertEqual(len(processed), 1)
        self.assertEqual(processed[0]["url"], "https://cdn.example.com/movie.mp4")

    def test_stream_queue_skips_external_streams_without_opening_browser(self):
        self.win._play_current_stream_from_queue = PopcornBoxWindow._play_current_stream_from_queue.__get__(self.win, PopcornBoxWindow)
        self.win.show_player_loading = MagicMock()
        self.win._start_stream_loading_watchdog = MagicMock()
        self.win._try_next_stream_in_queue = MagicMock()
        self.win.stream_request_id = 1
        self.win.stream_queue_title = "Test Show"

        external_stream = {
            "is_external": True,
            "externalUrl": "https://example.com/watch",
            "url": "https://example.com/watch",
            "stream_title": "External Web Stream"
        }
        self.win.stream_queue = [external_stream]
        self.win.stream_queue_index = 0

        with patch("src.utils.open_uri") as mock_open_uri, \
             patch("src.window.settings.get_boolean", return_value=True):
            self.win._play_current_stream_from_queue(1)

        mock_open_uri.assert_not_called()
        self.win._try_next_stream_in_queue.assert_called_once()


if __name__ == "__main__":
    unittest.main()
