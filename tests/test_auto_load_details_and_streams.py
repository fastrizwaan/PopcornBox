import unittest
import sys
from unittest.mock import MagicMock, patch
import time
import threading

# Mock mpv before importing GTK / window
sys.modules["mpv"] = MagicMock()

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk

import tempfile
import os
import subprocess
from pathlib import Path

class TestAutoLoadDetailsAndStreams(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema_temp_dir = tempfile.TemporaryDirectory()
        schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
        if schema_path.exists():
            dest = Path(cls.schema_temp_dir.name) / "io.github.fastrizwaan.PopcornBox.gschema.xml"
            dest.write_text(schema_path.read_text())
            subprocess.run(["glib-compile-schemas", cls.schema_temp_dir.name], check=True)
            os.environ["GSETTINGS_SCHEMA_DIR"] = cls.schema_temp_dir.name

        from gi.repository import Gio
        res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
        if res_file.exists():
            try:
                res = Gio.Resource.load(str(res_file))
                res._register()
            except Exception:
                pass

    @classmethod
    def tearDownClass(cls):
        cls.schema_temp_dir.cleanup()
    def test_get_cached_request_uncollapsed_none_max_age_hours(self):
        """Verify _get_cached_request_uncollapsed does not raise TypeError when max_age_hours is None."""
        from src import api
        with api._MEM_CACHE_LOCK:
            api._MEM_CACHE["https://test-url-none-age.strem.io"] = ({"meta": {"name": "Test"}}, time.time())
        try:
            res = api._get_cached_request_uncollapsed("https://test-url-none-age.strem.io", max_age_hours=None)
            self.assertIsNotNone(res)
            self.assertEqual(res.get("meta", {}).get("name"), "Test")
        finally:
            with api._MEM_CACHE_LOCK:
                api._MEM_CACHE.pop("https://test-url-none-age.strem.io", None)

    def test_get_torrents_streamed_preserves_cache_on_empty_addons(self):
        """Verify that when stream addons return empty or fail, existing cached streams are preserved."""
        from src import api, database
        cache_key = api.get_stream_cache_key("tt1234567", "series", 1, 1)
        cached_streams = [{"name": "Working Stream", "title": "720p", "infoHash": "abc12345"}]
        database.save_cached_streams(cache_key, cached_streams)

        try:
            mock_addon = {
                "name": "TestAddon",
                "manifest_url": "https://test.addon/manifest.json",
                "resources": ["stream"],
                "types": ["series"],
                "idPrefixes": ["tt"]
            }
            with patch("src.database.get_addons", return_value=[mock_addon]), \
                 patch("src.api._get_cached_request", return_value={"streams": []}):
                delivered = []
                res = api.get_torrents_streamed(
                    "tt1234567",
                    "series",
                    1,
                    1,
                    callback=lambda t, is_cached=False, is_complete=False: delivered.append((t, is_cached, is_complete)),
                    force_refresh=True
                )
                self.assertTrue(len(res) > 0)
                self.assertEqual(res[0]["name"], "Working Stream")
                re_read = database.get_cached_streams(cache_key)
                self.assertIsNotNone(re_read)
                self.assertEqual(len(re_read), 1)
        finally:
            database.delete_cached_streams(cache_key)

    def test_movie_details_page_auto_refreshes_metadata_and_streams(self):
        """Verify MovieDetailsPage always starts background force_refresh."""
        from src.window import MovieDetailsPage

        movie_stub = {
            "id": "tt0106179",
            "title": "The X-Files",
            "type": "series"
        }

        with patch("src.window.MovieDetailsPage.load_details_async") as mock_load, \
             patch("src.window.MovieDetailsPage.fetch_torrents_async") as mock_fetch:
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
            mock_load.assert_called_with(force_refresh=True)

    def test_series_without_videos_does_not_fetch_invalid_streams(self):
        """Verify that a series without videos does not invoke stream addons with None, None."""
        from src.window import MovieDetailsPage
        movie_stub = {
            "id": "tt0106179",
            "title": "The X-Files",
            "type": "series"
        }
        with patch("src.api.get_torrents_streamed") as mock_get_streams, \
             patch("src.window.MovieDetailsPage.load_details_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
            page.fetch_torrents_async(force=False)
            mock_get_streams.assert_not_called()

    def test_series_with_videos_fetches_active_episode_streams(self):
        """Verify that when videos are present, active episode streams are fetched."""
        from src.window import MovieDetailsPage
        movie_stub = {
            "id": "tt0106179",
            "title": "The X-Files",
            "type": "series",
            "videos": [
                {"id": "tt0106179:1:1", "season": 1, "episode": 1, "title": "Pilot"},
                {"id": "tt0106179:1:2", "season": 1, "episode": 2, "title": "Deep Throat"},
            ]
        }
        called = threading.Event()
        with patch("src.api.get_torrents_streamed", side_effect=lambda *a, **k: (called.set(), [])[1]) as mock_get_streams, \
             patch("src.window.MovieDetailsPage.load_details_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
            self.assertEqual(page.selected_season, 1)
            self.assertEqual(page.selected_episode, 1)
            self.assertTrue(called.wait(timeout=2))
            mock_get_streams.assert_called()
            args, kwargs = mock_get_streams.call_args
            self.assertEqual(args[1], "series")
            self.assertEqual(args[2], 1)
            self.assertEqual(args[3], 1)

    def test_series_streams_wait_for_the_episode_list(self):
        """Opening a series shows its episode list before the picked
        episode's stream search starts; the list is added in slices."""
        from gi.repository import GLib
        from src.window import MovieDetailsPage
        videos = [{"id": f"tt0106179:1:{n}", "season": 1, "episode": n, "title": f"Episode {n}",
                   "overview": "x" * 200} for n in range(1, 401)]
        stub = {"id": "tt0106179", "title": "The X-Files", "type": "series", "videos": videos}
        with patch("src.window.MovieDetailsPage.load_details_async"), \
                patch("src.window.MovieDetailsPage.fetch_torrents_async") as fetch:
            page = MovieDetailsPage(stub, on_back=lambda: None)
            shown = []
            child = page.episodes_list_box.get_first_child()
            while child is not None:
                shown.append(child)
                child = child.get_next_sibling()
            self.assertLess(len(shown), 400, "the list should still be loading in slices")
            fetch.assert_not_called()
            ctx = GLib.MainContext.default()
            for _ in range(5000):
                if fetch.called:
                    break
                ctx.iteration(False)
            fetch.assert_called_once_with(force=False)
            count = 0
            child = page.episodes_list_box.get_first_child()
            while child is not None:
                count += 1
                child = child.get_next_sibling()
            self.assertEqual(count, 400)

    def _page_loading_details(self, stub):
        """A page whose details load is still running (not stubbed away)."""
        from src.window import MovieDetailsPage

        def loading(page, force_refresh=False):
            page._details_load_started = True

        with patch("src.window.MovieDetailsPage.load_details_async", autospec=True, side_effect=loading):
            return MovieDetailsPage(stub, on_back=lambda: None)

    def test_stream_search_waits_for_details_and_artwork(self):
        """Clicking a card loads its details, artwork and cast first; the
        stream search they would compete with starts a little after them."""
        from gi.repository import Gdk, GLib
        from src import details_layout, details_streams_panel
        with patch("src.api.get_torrents_streamed") as mock_get_streams, \
                patch.object(details_layout, "_stream_gate_settle_ms", return_value=50), \
                patch.object(details_streams_panel, "_stream_gate_settle_ms", return_value=50):
            page = self._page_loading_details({"id": "tt0111161", "title": "Gate Movie", "type": "series",
                 "videos": [{"id": "tt0111161:1:1", "season": 1, "episode": 1, "title": "Pilot"}]})
            self.assertFalse(page._stream_gate_open)
            self.assertTrue(page._stream_gate_pending)
            mock_get_streams.assert_not_called()

            with patch.object(page, "fetch_torrents_async") as fetch:
                page._wanted_backdrop_url = "https://example.invalid/backdrop.jpg"
                page._stream_gate_details_ready = True
                page._maybe_open_stream_gate()
                self.assertFalse(page._stream_gate_open)  # backdrop not showing yet
                page.backdrop_pic.set_paintable(Gdk.Paintable.new_empty(16, 9))
                self.assertFalse(page._stream_gate_open)  # cast not in yet
                page._on_stream_gate_credits_done(page._details_fetch_id)
                self.assertFalse(page._stream_gate_open)  # the page settles first
                fetch.assert_not_called()
                ctx = GLib.MainContext.default()
                deadline = time.monotonic() + 2
                while not page._stream_gate_open and time.monotonic() < deadline:
                    ctx.iteration(False)
                    time.sleep(0.005)
                self.assertTrue(page._stream_gate_open)
                fetch.assert_called_once_with(force=False)
            page.destroy_page()

    def test_search_waits_until_a_film_card_is_known_to_be_one(self):
        """A CloudStream list calls its series films: searched as one, "No Streams" showed first."""
        from src import cloudstream
        with patch("src.api.get_torrents_streamed"):
            page = self._page_loading_details({"id": "cloudstream.site:https://x.example/show", "title": "Gate Kind",
                                               "type": "movie"})
            page._stream_gate_details_ready = False
            with patch.object(page, "_open_stream_gate") as opened:
                for kind in (None, "series"):
                    with patch.object(cloudstream, "page_kind", return_value=kind):
                        page._on_stream_gate_timeout()
                        opened.assert_not_called()
                        self.assertTrue(page._stream_gate_timer)  # looks again
                        page._cancel_stream_gate_timers()
                with patch.object(cloudstream, "page_kind", return_value="movie"):
                    page._on_stream_gate_timeout()
                opened.assert_called_once()
                with patch.object(cloudstream, "page_kind", return_value=None):
                    page._stream_gate_opened_wait_started -= 60  # never held back for good
                    page._on_stream_gate_timeout()
                self.assertEqual(opened.call_count, 2)
            page.destroy_page()

    def test_auto_play_does_not_wait_for_artwork(self):
        with patch("src.api.get_torrents_streamed"):
            page = self._page_loading_details({"id": "tt0111162", "title": "Gate Play", "type": "series",
                 "videos": [{"id": "tt0111162:1:1", "season": 1, "episode": 1, "title": "Pilot"}]})
            with patch.object(page, "fetch_torrents_async") as fetch:
                page._open_stream_gate("auto-play")
                fetch.assert_called_once_with(force=False)
            page.destroy_page()

    def test_live_channel_placeholder_video_searches_the_channel_id(self):
        """A live channel's stand-in S1E1 (<id>:1:1) is not an ID its addon
        knows: the search asks for the channel itself (an IPTV channel's
        streams used to appear and then be replaced by that empty search)."""
        from src.window import MovieDetailsPage
        channel = "chan:Q2xvd25JUFRWOjp7Im5hbWUiOiJVS3wgQkJDIDIifQ=="
        movie_stub = {"id": channel, "title": "UK| BBC 2", "type": "tv",
                      "description": "IPTV channel"}
        with patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
        self.assertTrue(page.is_channel)
        page.selected_video = {"id": f"{channel}:1:1", "season": 1, "episode": 1, "title": "UK| BBC 2"}
        called = threading.Event()
        with patch("src.api.get_torrents_streamed", side_effect=lambda *a, **k: (called.set(), [])[1]) as mock_get_streams:
            page.fetch_torrents_async(force=False)
            self.assertTrue(called.wait(timeout=2))
        args, _kwargs = mock_get_streams.call_args
        self.assertEqual(args[0], channel)
        self.assertEqual(page._stream_item_key, f"{channel}_None_None")

    def test_empty_stream_fetch_can_retry_and_active_duplicate_is_coalesced(self):
        """A completed empty result is retryable, while duplicate active work is not restarted."""
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tt9988776", "title": "Retryable Movie", "type": "movie"}
        with patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)

        page._last_fetch_key = "tt9988776_None_None"
        page._fetching_streams = False
        page.torrents = []
        called = threading.Event()

        def empty_fetch(*args, **kwargs):
            called.set()
            return []

        with patch("src.api.get_torrents_streamed", side_effect=empty_fetch) as get_streams:
            page.fetch_torrents_async(force=False)
            self.assertTrue(called.wait(timeout=2))
            self.assertEqual(get_streams.call_count, 1)

            # The same key is still active, so a second UI trigger shares it.
            page.fetch_torrents_async(force=False)
            self.assertEqual(get_streams.call_count, 1)

    def test_resolved_imdb_id_joins_running_tmdb_lookup(self):
        """A TMDb card's lookup is not restarted when details resolve the IMDb ID.

        Restarting aborted the running lookup while its provider request kept
        the host slot, so the replacement request was skipped and the page
        ended with no streams.
        """
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tmdb:1817736", "title": "Dasher", "type": "movie"}
        with patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)

        release = threading.Event()
        started = threading.Event()

        def slow_fetch(*args, **kwargs):
            started.set()
            release.wait(timeout=5)
            return []

        try:
            with patch("src.api.get_torrents_streamed", side_effect=slow_fetch) as get_streams:
                page.fetch_torrents_async(force=False)
                self.assertTrue(started.wait(timeout=2))
                first_abort = page.stream_abort_event

                # Details resolved: same title, now known by its IMDb ID.
                page.movie_details = {
                    "id": "tt37232950", "imdb_id": "tt37232950", "tmdb_id": 1817736,
                    "metadata_source": "tmdb", "title": "Dasher",
                }
                page.fetch_torrents_async(force=False)

                self.assertEqual(get_streams.call_count, 1)
                self.assertIs(page.stream_abort_event, first_abort)
                self.assertFalse(first_abort.is_set())
        finally:
            release.set()

    def test_play_before_episode_list_waits_and_then_plays(self):
        """Play on a series before its episodes load must not abort the page.

        Aborting stopped the episode list from loading, so nothing could be
        played and the player sat on an empty loading screen.
        """
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tt0903747", "title": "Breaking Bad", "type": "series"}
        with patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
        self.assertIsNone(page.selected_season)
        abort_event = page.page_abort_event

        with patch("src.window.MovieDetailsPage.fetch_torrents_async") as fetch_streams:
            page.on_watch_clicked(None)
            fetch_streams.assert_not_called()
        self.assertTrue(page._play_when_episode_ready)
        self.assertFalse(abort_event.is_set())
        self.assertFalse(page.continue_btn.get_sensitive())

        # The episode list arrives and selects S1E1.
        page.selected_season, page.selected_episode = 1, 1
        with patch.object(page, "_is_current_details_page", return_value=True), \
             patch("src.details_streams.GLib.idle_add") as idle_add:
            page._play_pending_episode()
        idle_add.assert_called_once_with(page.on_watch_clicked, None)
        self.assertFalse(page._play_when_episode_ready)
        self.assertTrue(page.continue_btn.get_sensitive())

    def test_other_title_id_still_starts_a_new_lookup(self):
        """Only aliases of the page's own title share the running lookup."""
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tmdb:1817736", "title": "Dasher", "type": "movie"}
        with patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
        page._stream_key_item_id = "tmdb:1817736"
        ids = page._stream_title_ids({"imdb_id": "tt37232950", "tmdb_id": 1817736})
        self.assertIn("tmdb:1817736", ids)
        self.assertIn("tt37232950", ids)
        self.assertNotIn("tt0000001", ids)

if __name__ == "__main__":
    unittest.main()
