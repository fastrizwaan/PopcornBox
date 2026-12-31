import sys
import unittest
import tempfile
import time
from pathlib import Path
from unittest.mock import patch, MagicMock

import os
import subprocess

sys.modules["mpv"] = MagicMock()

class TestStaleStreamRefresh(unittest.TestCase):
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
                Gio.resources_register(res)
            except Exception:
                pass

    @classmethod
    def tearDownClass(cls):
        cls.schema_temp_dir.cleanup()

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_dir = Path(self.temp_dir.name) / "popcorn-box" / "config"
        self.db_dir.mkdir(parents=True, exist_ok=True)
        self.db_file = self.db_dir / "data.json"

        self.patcher1 = patch("src.database.DB_FILE", self.db_file)
        self.patcher2 = patch("src.database.CONFIG_DIR", self.db_dir)
        self.patcher1.start()
        self.patcher2.start()

        from src import database
        database._json_cache_valid = False
        database._json_cache = None

    def tearDown(self):
        from src import database
        database.reset_json_cache()
        self.patcher1.stop()
        self.patcher2.stop()
        self.temp_dir.cleanup()

    def test_is_stream_stale(self):
        from src.database import is_stream_stale

        now = time.time()

        # 1. Magnet stream is never stale by time
        magnet_st = {
            "magnet": "magnet:?xt=urn:btih:abcdef123456",
            "is_http": False,
            "last_watched": now - (3 * 86400)  # 3 days old
        }
        self.assertFalse(is_stream_stale(magnet_st))

        # 2. A link without credentials lasts 4 hours
        self.assertFalse(is_stream_stale({
            "stream_url": "https://cdn.provider.com/movie.mp4", "is_http": True,
            "last_watched": now - 2 * 3600}))

        # A link with a token lasts 1 hour
        fresh_http = {
            "stream_url": "https://debrid.provider.com/stream/xyz123?token=fresh",
            "is_http": True,
            "last_watched": now - 1800  # 30 minutes ago
        }
        self.assertFalse(is_stream_stale(fresh_http))
        self.assertTrue(is_stream_stale({**fresh_http, "last_watched": now - 2 * 3600}))

        # 3. HTTP stream older than 4 hours is stale
        stale_http = {
            "stream_url": "https://debrid.provider.com/stream/xyz123?token=old",
            "is_http": True,
            "last_watched": now - (2 * 86400)  # 2 days ago
        }
        self.assertTrue(is_stream_stale(stale_http))

        # 4. HTTP stream recently refreshed is not stale even if watched 2 days ago
        refreshed_http = {
            "stream_url": "https://debrid.provider.com/stream/xyz123?token=new",
            "is_http": True,
            "last_watched": now - (2 * 86400),
            "last_refreshed": now - 300  # refreshed 5 mins ago
        }
        self.assertFalse(is_stream_stale(refreshed_http))

    def test_streams_match_with_refreshed_token(self):
        from src.api import streams_match

        # Stream saved 2 days ago with old token
        s1 = {
            "url": "https://torrentflow.strem.fun/truedebrid/token_day_1/playback/Show.S01E03.1080p.mkv?expires=1726000000",
            "is_http": True,
            "addon_names": ["Torrentflow [RD+]"],
            "filename": "Show.S01E03.1080p.mkv",
            "stream_title": "Show (S01E03) 1080p BluRay",
            "quality": "1080p",
            "size_gb": 1.5
        }

        # Fresh stream fetched from Torrentflow with new token
        s2 = {
            "url": "https://torrentflow.strem.fun/truedebrid/token_day_3/playback/Show.S01E03.1080p.mkv?expires=1726172800",
            "is_http": True,
            "addon_names": ["Torrentflow [RD+]"],
            "filename": "Show.S01E03.1080p.mkv",
            "stream_title": "Show (S01E03) 1080p BluRay",
            "quality": "1080p",
            "size_gb": 1.5
        }

        # Another stream from a different provider or different quality
        s_other = {
            "url": "https://other.provider.com/stream/file720.mp4",
            "is_http": True,
            "addon_names": ["OtherProvider"],
            "filename": "Other.Release.720p.mp4",
            "stream_title": "Other Release 720p",
            "quality": "720p",
            "size_gb": 0.8
        }

        # s1 and s2 should MATCH even though URLs differ!
        self.assertTrue(streams_match(s1, s2))
        self.assertTrue(streams_match(s2, s1))

        # s1 and s_other should NOT match
        self.assertFalse(streams_match(s1, s_other))

    def test_find_best_matching_stream(self):
        from src.api import find_best_matching_stream

        target = {
            "url": "https://old.provider.com/stream_old.mkv",
            "is_http": True,
            "addon_names": ["SuperDebrid"],
            "filename": "Breaking.Bad.S01E01.1080p.mkv",
            "stream_title": "Breaking Bad S01E01 1080p",
            "quality": "1080p",
            "size_gb": 2.1
        }

        candidates = [
            {
                "url": "https://other.com/s1.mkv",
                "is_http": True,
                "addon_names": ["OtherProvider"],
                "filename": "Breaking.Bad.S01E01.720p.mkv",
                "stream_title": "Breaking Bad 720p",
                "quality": "720p",
                "size_gb": 1.0
            },
            {
                "url": "https://new.provider.com/stream_refreshed.mkv",
                "is_http": True,
                "addon_names": ["SuperDebrid"],
                "filename": "Breaking.Bad.S01E01.1080p.mkv",
                "stream_title": "Breaking Bad S01E01 1080p",
                "quality": "1080p",
                "size_gb": 2.1
            },
            {
                "url": "https://third.com/s3.mkv",
                "is_http": True,
                "addon_names": ["ThirdAddon"],
                "filename": "Breaking.Bad.S01E01.1080p.mkv",
                "stream_title": "Breaking Bad 1080p",
                "quality": "1080p",
                "size_gb": 2.1
            }
        ]

        matched = find_best_matching_stream(target, candidates, preferred_provider="SuperDebrid")
        self.assertIsNotNone(matched)
        self.assertEqual(matched["url"], "https://new.provider.com/stream_refreshed.mkv")
        self.assertEqual(matched["addon_names"], ["SuperDebrid"])

    def test_refresh_stream_integration(self):
        from src import api

        target = {
            "url": "https://old-link.com/stale.mp4",
            "is_http": True,
            "addon_names": ["Torrentflow"],
            "filename": "Movie.2024.1080p.mkv",
            "stream_title": "Movie 2024 1080p",
            "quality": "1080p"
        }

        fresh_results = [
            {
                "url": "https://fresh-link.com/new_token.mp4",
                "is_http": True,
                "addon_names": ["Torrentflow"],
                "filename": "Movie.2024.1080p.mkv",
                "stream_title": "Movie 2024 1080p",
                "quality": "1080p"
            },
            {
                "url": "https://other-provider.com/720p.mp4",
                "is_http": True,
                "addon_names": ["Other"],
                "filename": "Movie.2024.720p.mkv",
                "stream_title": "Movie 2024 720p",
                "quality": "720p"
            }
        ]

        with patch("src.api.get_torrents", return_value=fresh_results):
            refreshed, queue = api.refresh_stream(
                "tt9999999",
                media_type="movie",
                old_stream=target,
                provider="Torrentflow"
            )

            self.assertIsNotNone(refreshed)
            self.assertEqual(refreshed["url"], "https://fresh-link.com/new_token.mp4")
            self.assertTrue(refreshed.get("_refreshed"))

    def test_provider_saved_in_continue_watching(self):
        from src import database

        item = {
            "id": "tt1122334",
            "title": "Sample Movie",
            "type": "movie",
            "selected_torrent": {
                "url": "https://debrid.com/stream.mp4",
                "is_http": True,
                "addon_names": ["Torcrate"]
            }
        }
        database.save_continue_watching(item)

        cw = database.get_continue_watching()
        self.assertEqual(len(cw), 1)
        self.assertEqual(cw[0].get("provider"), "Torcrate")

    def test_queue_prioritizes_same_provider_on_failover(self):
        # Setup a mock window with stream queue containing streams from multiple providers
        win = MagicMock()
        win.stream_request_id = 1
        win.stream_queue_index = 0
        s0_torcrate = {"url": "http://torcrate.com/s0", "addon_names": ["Torcrate"]}
        s1_other = {"url": "http://other.com/s1", "addon_names": ["OtherProvider"]}
        s2_torcrate = {"url": "http://torcrate.com/s2", "addon_names": ["Torcrate"]}
        s3_third = {"url": "http://third.com/s3", "addon_names": ["ThirdProvider"]}

        win.stream_queue = [s0_torcrate, s1_other, s2_torcrate, s3_third]

        # Import the method and call it on mock window
        from src.window import PopcornBoxWindow
        PopcornBoxWindow._advance_to_next_stream_in_queue(win, request_id=1, failed_st=s0_torcrate)

        # After s0 failed, s2 (also from Torcrate) should be moved before s1 and s3!
        self.assertEqual(win.stream_queue_index, 1)
        self.assertEqual(win.stream_queue[1], s2_torcrate)
        self.assertEqual(win.stream_queue[2], s1_other)
        self.assertEqual(win.stream_queue[3], s3_third)

    def test_play_stream_with_failover_defines_cur_q(self):
        win = MagicMock()
        win.stream_request_id = 1
        win.details_box = MagicMock()
        win.details_box.get_first_child.return_value = None
        win.main_stack = MagicMock()
        win.main_stack.get_visible_child_name.return_value = "discover"

        queue = [{
            "url": "http://stream.com/video.mp4",
            "quality": "1080p",
            "addon_names": ["Torcrate"]
        }]

        from src.window import PopcornBoxWindow
        # Call play_stream_with_failover directly; verify no NameError occurs
        PopcornBoxWindow.play_stream_with_failover(
            win,
            queue=queue,
            initial_index=0,
            title="Sample Title",
            imdb_id="tt1234567",
            media_type="movie"
        )
        self.assertIsNotNone(win._current_playing_item)
        self.assertEqual(win._current_playing_item["quality"], "1080p")
        self.assertEqual(win._current_playing_item["provider"], "Torcrate")

    def test_too_many_requests_goes_to_the_next_stream(self):
        from src.window import PopcornBoxWindow
        failed_st = {"url": "https://busy.example/a.mkv", "is_http": True, "addon_names": ["Torcrate"],
                     "headers": {"Referer": "https://site.example/", "User-Agent": "UA"}}

        def fail(status, loaded):
            win = MagicMock()
            win.stream_request_id = 1
            win.stream_queue_index = 0
            win.stream_queue = [dict(failed_st), {"url": "https://other.example/b.mkv", "is_http": True}]
            win._current_playing_item = {"id": "tt1234567"}
            win._last_stream_error = "loading failed"
            win._stream_http_status = status
            win._mpv_file_loaded = loaded
            with patch("src.api.refresh_stream") as refresh, patch("threading.Thread"):
                PopcornBoxWindow._try_next_stream_in_queue(win)
            refresh.assert_not_called()
            return win

        win = fail(429, False)
        win._play_stream.assert_not_called()
        win._advance_to_next_stream_in_queue.assert_called_once()
        # Another error, or one after it played, is still retried first.
        fail(403, False)._play_stream.assert_called_once()
        fail(429, True)._play_stream.assert_called_once()

    def test_a_missing_file_is_not_asked_for_with_another_user_agent(self):
        from src.window import PopcornBoxWindow

        def fail(status, loaded=False):
            win = MagicMock()
            win.stream_request_id = 1
            win.stream_queue_index = 0
            win.stream_queue = [{"url": "https://gone.example/a.mkv", "is_http": True, "addon_names": ["Torcrate"]}]
            win._current_playing_item = {"id": "tt1234567"}
            win._last_stream_error = "loading failed"  # all that mpv's end-file says
            win._stream_http_status = status
            win._mpv_file_loaded = loaded
            with patch("src.api.refresh_stream"), patch("threading.Thread") as thread:
                PopcornBoxWindow._try_next_stream_in_queue(win)
            return win, thread

        for status in (404, 410, 503):
            win, thread = fail(status)
            win._play_stream.assert_not_called()
            thread.assert_called_once()  # straight to a fresh link
        for args in ((403,), (None,), (404, True)):
            fail(*args)[0]._play_stream.assert_called_once()

    def test_auto_heal_apply_refreshed_sets_last_refreshed(self):
        win = MagicMock()
        win.stream_request_id = 1
        win.stream_queue_index = 0
        # An error no other User-Agent can fix goes straight to a fresh link.
        win._last_stream_error = "HTTP error 404 Not Found"
        failed_st = {
            "url": "http://provider.com/stale.mp4",
            "is_http": True,
            "addon_names": ["Torcrate"],
            "_refreshed": False
        }
        win.stream_queue = [failed_st]
        win._current_playing_item = {
            "id": "tt1234567",
            "selected_torrent": failed_st,
            "stream_url": failed_st["url"]
        }
        refreshed_st = {
            "url": "http://provider.com/fresh.mp4",
            "is_http": True,
            "addon_names": ["Torcrate"]
        }

        from src.window import PopcornBoxWindow
        with patch("src.api.refresh_stream", return_value=(refreshed_st, [refreshed_st])), \
             patch("gi.repository.GLib.idle_add", side_effect=lambda cb, *a: cb(*a) if callable(cb) else None), \
             patch("threading.Thread") as mock_thread:
            
            def fake_start():
                mock_thread.call_args[1]["target"]()
            mock_thread.return_value.start = fake_start

            PopcornBoxWindow._try_next_stream_in_queue(win)

        self.assertEqual(win.stream_queue[0], refreshed_st)
        self.assertEqual(win._current_playing_item["stream_url"], "http://provider.com/fresh.mp4")
        self.assertIn("last_refreshed", win._current_playing_item)
        self.assertIsInstance(win._current_playing_item["last_refreshed"], float)
        self.assertAlmostEqual(win._current_playing_item["last_refreshed"], time.time(), delta=5)

    def test_get_torrents_streamed_handles_interpreter_shutdown(self):
        from src import api
        addon = {
            "name": "Mock Streams",
            "manifest_url": "https://mock.addon/manifest.json",
            "resources": [{"name": "stream", "types": ["movie"], "idPrefixes": ["tt"]}]
        }
        with patch("src.api.get_stream_addons", return_value=[addon]), \
             patch("src.database.get_cached_streams", return_value=None), \
             patch("concurrent.futures.ThreadPoolExecutor") as mock_exec:
            mock_instance = MagicMock()
            mock_exec.return_value = mock_instance
            mock_instance.submit.side_effect = RuntimeError("cannot schedule new futures after interpreter shutdown")
            
            # Should not raise RuntimeError, returns [] cleanly
            res = api.get_torrents_streamed("tt1234567", "movie")
            self.assertEqual(res, [])

    def test_get_torrents_streamed_respects_initial_abort_event(self):
        import threading
        from src import api
        abort = threading.Event()
        abort.set()
        res = api.get_torrents_streamed("tt1234567", "movie", abort_event=abort)
        self.assertEqual(res, [])

    def test_get_torrents_streamed_custom_episode_id_not_mangled(self):
        from src import api
        addon = {
            "name": "Custom Stream Addon",
            "manifest_url": "https://custom.addon/manifest.json",
            "types": ["series"],
            "resources": [{"name": "stream", "types": ["series"], "idPrefixes": ["custom-"]}],
            "enabled": True,
            "streams_enabled": True
        }
        requested_urls = []
        def fake_request(addon_dict, url, timeout=8, abort_event=None, **kwargs):
            requested_urls.append(url)
            return []

        with patch("src.database.get_addons", return_value=[addon]), \
             patch("src.database.get_cached_streams", return_value=None), \
             patch("src.api._request_addon_streams", side_effect=fake_request), \
             patch("src.api.is_addon_online", return_value=True):
            api.get_torrents_streamed("custom-episode-123", "series", season=1, episode=1)

        self.assertEqual(len(requested_urls), 1)
        self.assertEqual(requested_urls[0], "https://custom.addon/stream/series/custom-episode-123.json")

    def test_get_cached_streams_return_age(self):
        from src import database
        cache_key = "test_key_age_123"
        streams = [{"hash": "abc", "title": "Test"}]
        database.save_cached_streams(cache_key, streams)
        
        # Test without return_age (default False)
        res_plain = database.get_cached_streams(cache_key)
        self.assertIsInstance(res_plain, list)
        self.assertEqual(len(res_plain), 1)
        
        # Test with return_age=True
        res_age = database.get_cached_streams(cache_key, return_age=True)
        self.assertIsInstance(res_age, tuple)
        self.assertEqual(len(res_age), 2)
        cached_items, age = res_age
        self.assertIsInstance(cached_items, list)
        self.assertIsInstance(age, float)
        self.assertLess(age, 5.0)

    def test_get_torrents_streamed_fresh_cache_returns_without_revalidation(self):
        from src import api
        cached_data = [{
            "hash": "1111111111111111111111111111111111111111",
            "title": "Fresh Movie Stream",
            "addon_names": ["Torrentflow"]
        }]
        cb_calls = []
        def callback(torrents, is_cached=False, is_complete=False):
            cb_calls.append((torrents, is_cached, is_complete))

        with patch("src.database.get_cached_streams", return_value=(cached_data, 60.0)), \
             patch("src.api._request_addon_streams") as mock_req:
            res = api.get_torrents_streamed("tt1234567", "movie", callback=callback, force_refresh=False)
            self.assertEqual(res, cached_data)
            mock_req.assert_not_called()
            self.assertEqual(len(cb_calls), 1)
            self.assertEqual(cb_calls[0], (cached_data, True, True))

    def test_get_torrents_streamed_stale_cache_auto_refreshes(self):
        from src import api
        stale_data = [{
            "hash": "oldoldoldoldoldoldoldoldoldoldoldoldoldold",
            "title": "Old Movie Stream",
            "addon_names": ["Torrentflow"]
        }]
        fresh_raw = [{
            "infoHash": "newnewnewnewnewnewnewnewnewnewnewnewnewnew",
            "title": "New 4K Stream",
            "name": "Torrentflow"
        }]
        addon = {
            "name": "Torrentflow",
            "manifest_url": "https://torrentflow.strem.fun/manifest.json",
            "types": ["movie"],
            "resources": [{"name": "stream", "types": ["movie"], "idPrefixes": ["tt"]}],
            "enabled": True,
            "streams_enabled": True
        }

        cb_calls = []
        def callback(torrents, is_cached=False, is_complete=False):
            cb_calls.append((torrents, is_cached, is_complete))

        with patch("src.database.get_addons", return_value=[addon]), \
             patch("src.database.get_cached_streams", return_value=(stale_data, 23 * 3600.0)), \
             patch("src.database.save_cached_streams_full", return_value=None) as mock_save, \
             patch("src.api._request_addon_streams", return_value=fresh_raw), \
             patch("src.api.is_addon_online", return_value=True):
            res = api.get_torrents_streamed("tt1234567", "movie", callback=callback, force_refresh=False)

            # First callback must be the cached data with is_cached=True, is_complete=False
            self.assertTrue(len(cb_calls) >= 2)
            first_call = cb_calls[0]
            self.assertEqual(first_call[0], stale_data)
            self.assertTrue(first_call[1])   # is_cached
            self.assertFalse(first_call[2])  # is_complete is False (revalidation in progress)

            # Final callback must be fresh data with is_complete=True
            final_call = cb_calls[-1]
            self.assertFalse(final_call[1])  # is_cached
            self.assertTrue(final_call[2])   # is_complete
            mock_save.assert_called()

    def test_get_torrents_streamed_stale_http_link_forces_revalidation(self):
        from src import api
        # Cache age is only 30s, but stream link is expired (e.g. debrid link 5 hours old)
        stale_http_data = [{
            "url": "https://debrid.io/stream/oldtoken",
            "is_http": True,
            "saved_at": time.time() - 20000,
            "title": "Debrid Stream",
            "addon_names": ["Torcrate"]
        }]
        addon = {
            "name": "Torcrate",
            "manifest_url": "https://torcrate.addon/manifest.json",
            "types": ["movie"],
            "resources": [{"name": "stream", "types": ["movie"], "idPrefixes": ["tt"]}],
            "enabled": True,
            "streams_enabled": True
        }

        cb_calls = []
        def callback(torrents, is_cached=False, is_complete=False):
            cb_calls.append((torrents, is_cached, is_complete))

        with patch("src.database.get_addons", return_value=[addon]), \
             patch("src.database.get_cached_streams", return_value=(stale_http_data, 30.0)), \
             patch("src.database.save_cached_streams"), \
             patch("src.api._request_addon_streams", return_value=[]) as mock_request, \
             patch("src.api.is_addon_online", return_value=True):
            api.get_torrents_streamed("tt1234567", "movie", callback=callback, force_refresh=False)

            # The expired link is never offered, and the provider is asked again.
            mock_request.assert_called()
            self.assertTrue(cb_calls)
            self.assertFalse([c for c in cb_calls if c[0]])
            self.assertTrue(cb_calls[-1][2])


if __name__ == "__main__":
    unittest.main()

