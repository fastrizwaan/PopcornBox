import unittest
import tempfile
import os
import sys
import time
import threading
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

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
from gi.repository import Gtk, Gio, GLib

res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if res_file.exists():
    try:
        res = Gio.Resource.load(str(res_file))
        Gio.resources_register(res)
    except Exception:
        pass


class TestPlayWaitAndStreamRemember(unittest.TestCase):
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
        database.close_cache_db()
        database.reset_json_cache()
        database._json_cache_valid = False
        database._json_cache = None

    def tearDown(self):
        from src import database
        database.reset_json_cache()
        database.close_cache_db()
        self.patcher1.stop()
        self.patcher2.stop()
        self.temp_dir.cleanup()

    def test_database_get_working_stream_across_aliases(self):
        """Verify get_working_stream resolves across IMDb IDs, TMDB IDs, and alias lists."""
        from src import database

        stream = {
            "url": "https://provider.com/video.mp4",
            "is_http": True,
            "quality": "1080p",
            "stream_title": "Test Movie 1080p",
            "addon_names": ["TestAddon"]
        }

        # Save under tmdb:12345
        database.save_working_stream("tmdb:12345", stream_info=stream)

        # Retrieve using exact ID
        res1 = database.get_working_stream("tmdb:12345")
        self.assertIsNotNone(res1)
        self.assertEqual(res1.get("url"), stream["url"])

        # Retrieve passing a list of IDs containing the ID
        res2 = database.get_working_stream(["tt9999999", "tmdb:12345"])
        self.assertIsNotNone(res2)
        self.assertEqual(res2.get("url"), stream["url"])

        # Save with metadata caching alias resolution
        database.save_cached_metadata("tmdb:55555", "movie", {
            "id": "tmdb:55555",
            "imdb_id": "tt5555555",
            "alias_ids": ["tt5555555", "tmdb:55555"]
        })
        database.save_working_stream("tt5555555", stream_info=stream)

        # Retrieve using the TMDB ID when it was saved under IMDb ID
        res3 = database.get_working_stream("tmdb:55555")
        self.assertIsNotNone(res3)
        self.assertEqual(res3.get("url"), stream["url"])

    def test_stream_sort_key_all_remembered_does_not_beat_preferred_resolution(self):
        """A remembered 720p stream must not outrank a 1080p one (the default
        first choice); it still wins against other 720p streams."""
        from src.window import stream_sort_key_all

        remembered = {
            "stream_title": "My Favorite 720p Stream",
            "quality": "720p",
            "url": "https://prov-b.com/stream.mp4",
            "is_http": True,
            "addon_names": ["ProviderB"]
        }
        higher_tier_other = {
            "stream_title": "Generic 1080p Stream",
            "quality": "1080p",
            "url": "https://prov-a.com/stream.mp4",
            "is_http": True,
            "addon_names": ["ProviderA"]
        }
        other_720 = dict(higher_tier_other, quality="720p", stream_title="Generic 720p Stream",
                         url="https://prov-a.com/720.mp4")

        def key(t):
            return stream_sort_key_all(t, pref_prov="ProviderA", rem_st=remembered)

        self.assertGreater(key(higher_tier_other), key(remembered))
        self.assertGreater(key(remembered), key(other_720))

    def test_stream_sort_key_all_pins_remembered_first_choice_stream(self):
        """A remembered stream in the first-choice resolution stays on top."""
        from src.window import stream_sort_key_all
        remembered = {"stream_title": "Mine 1080p", "quality": "1080p", "url": "https://b/1.mp4",
                      "is_http": True, "addon_names": ["ProviderB"], "size_gb": 1.0}
        bigger = {"stream_title": "Big 1080p", "quality": "1080p", "url": "https://a/1.mp4",
                  "is_http": True, "addon_names": ["ProviderA"], "size_gb": 3.0}
        ranked = sorted([bigger, remembered], key=lambda t: stream_sort_key_all(t, rem_st=remembered), reverse=True)
        self.assertIs(ranked[0], remembered)

    def test_provider_priority_ranks_above_resolution(self):
        from src.window import stream_sort_key_all
        from src import app_prefs
        a_1080 = {"stream_title": "A 1080p", "quality": "1080p", "url": "https://a/1.mp4", "is_http": True, "addon_names": ["Alpha"]}
        b_1080 = {"stream_title": "B 1080p", "quality": "1080p", "url": "https://b/1.mp4", "is_http": True, "addon_names": ["🏰 Beta"]}
        b_720 = {"stream_title": "B 720p", "quality": "720p", "url": "https://b/7.mp4", "is_http": True, "addon_names": ["🏰 Beta"]}
        prefs = {"stream_provider_priority": ["🏰 Beta"]}
        app_prefs._effective_cache["key"] = None
        with patch.object(app_prefs, "get", side_effect=lambda k: prefs.get(k, app_prefs.default(k))), \
                patch.object(app_prefs, "known_stream_providers", return_value=[]):
            ranked = sorted([a_1080, b_720, b_1080], key=stream_sort_key_all, reverse=True)
        app_prefs._effective_cache["key"] = None
        self.assertEqual([t["stream_title"] for t in ranked], ["B 1080p", "B 720p", "A 1080p"])

    def test_provider_priority_defaults_to_id_then_catalog_then_title(self):
        from src.window import stream_sort_key_all
        from src import app_prefs
        title_1080 = {"stream_title": "T 1080p", "quality": "1080p", "url": "https://t/1.mp4", "is_http": True,
                      "addon_names": ["TitleScraper"]}
        catalog_1080 = {"stream_title": "C 1080p", "quality": "1080p", "url": "https://c/1.mp4", "is_http": True,
                        "addon_names": ["CatalogAddon"]}
        id_720 = {"stream_title": "I 720p", "quality": "720p", "url": "https://i/7.mp4", "is_http": True,
                  "addon_names": ["IdAddon"]}
        known = [("IdAddon", app_prefs.PROVIDER_ID), ("CatalogAddon", app_prefs.PROVIDER_CATALOG),
                 ("TitleScraper", app_prefs.PROVIDER_TITLE)]
        app_prefs._effective_cache["key"] = None
        with patch.object(app_prefs, "get", side_effect=lambda k: app_prefs.default(k)), \
                patch.object(app_prefs, "known_stream_providers", return_value=known):
            self.assertEqual(app_prefs.effective_provider_priority(), ["IdAddon", "CatalogAddon", "TitleScraper"])
            ranked = sorted([title_1080, catalog_1080, id_720], key=stream_sort_key_all, reverse=True)
        app_prefs._effective_cache["key"] = None
        self.assertEqual([t["stream_title"] for t in ranked], ["I 720p", "C 1080p", "T 1080p"])

    def test_known_stream_providers_classifies_addons_and_plugins(self):
        from src import app_prefs
        addons = [
            {"name": "Torrentflow", "resources": ["stream"], "idPrefixes": ["tt"]},
            {"name": "ChanVerse", "resources": [{"name": "stream", "idPrefixes": ["chan:"]}], "idPrefixes": ["chan:"]},
            {"name": "NoPrefix", "resources": ["stream"]},
            {"name": "MetaOnly", "resources": ["catalog"]},
        ]
        customs = [
            {"name": "IdPlug", "lookup": "id", "capabilities": ["stream"], "stream_enabled": True},
            {"name": "CatPlug", "lookup": "", "capabilities": ["stream", "catalog"],
             "stream_enabled": True, "catalog_enabled": True},
            {"name": "TitlePlug", "lookup": "", "capabilities": ["stream"], "stream_enabled": True},
        ]
        with patch("src.database._is_testing", return_value=False), \
                patch("src.database.get_addons", return_value=addons), \
                patch("src.database.get_plugin_scrapers", return_value=[{"name": "NuvioPlug"}]), \
                patch("src.database.get_all_settings", return_value={}), \
                patch("src.custom_plugins.get_all_custom_scrapers", return_value=customs):
            known = app_prefs.known_stream_providers()
        self.assertEqual(known, [
            ("IdPlug", "id"), ("NoPrefix", "id"), ("Torrentflow", "id"), ("NuvioPlug", "id"),
            ("ChanVerse", "catalog"), ("CatPlug", "catalog"), ("TitlePlug", "title"),
        ])

    def test_play_waits_for_an_id_based_stream(self):
        from src.window_common import (play_should_wait_for_id_stream, stream_search_tier,
                                       SEARCH_TIER_ID, SEARCH_TIER_CATALOG, SEARCH_TIER_TITLE)
        from src import app_prefs
        title = {"url": "https://t/1.mp4", "is_http": True, "is_custom_plugin": True, "addon_names": ["TitlePlug"]}
        catalog = {"url": "https://c/1.mp4", "is_http": True, "own_page": True, "addon_names": ["ChanVerse"]}
        by_id = {"url": "https://i/1.mp4", "is_http": True, "id_source": "imdb", "addon_names": ["Addon"]}
        opened = dict(title, from_opened_catalog=True)
        app_prefs._effective_cache["key"] = None
        with patch.object(app_prefs, "known_stream_providers", return_value=[]):
            self.assertEqual(stream_search_tier(title), SEARCH_TIER_TITLE)
            self.assertEqual(stream_search_tier(catalog), SEARCH_TIER_CATALOG)
            self.assertEqual(stream_search_tier(by_id), SEARCH_TIER_ID)
            # The opened catalog card's own provider never waits.
            self.assertEqual(stream_search_tier(opened), SEARCH_TIER_ID)
            self.assertTrue(play_should_wait_for_id_stream([title, catalog]))
            self.assertFalse(play_should_wait_for_id_stream([title, by_id]))
            self.assertFalse(play_should_wait_for_id_stream([opened]))
            self.assertFalse(play_should_wait_for_id_stream([]))
            # A torrent addon asked by IMDb ID is not an ID-found stream.
            torrent = {"infoHash": "abc", "id_source": "imdb", "addon_names": ["Torrentflow"]}
            self.assertEqual(stream_search_tier(torrent), SEARCH_TIER_TITLE)
            self.assertTrue(play_should_wait_for_id_stream([torrent]))
        app_prefs._effective_cache["key"] = None

    def test_resume_queue_follows_type_resolution_then_remembered(self):
        from src.window_common import order_resume_queue
        rem_720 = {"url": "https://r/720.m3u8", "quality": "720p", "is_http": True, "addon_names": ["SiteCb"]}
        saved_1080 = {"url": "https://s/1080.m3u8", "quality": "1080p", "is_http": True, "addon_names": ["StreamIdx"]}
        torrent_1080 = {"magnet": "magnet:?xt=urn:btih:" + "c" * 40, "quality": "1080p", "seeders": 90, "addon_names": ["Torrentflow"]}
        settings = {"default_source_idx": 1}
        with patch("src.database.get_setting", side_effect=lambda k, d=None: settings.get(k, d)):
            ordered = order_resume_queue([rem_720, torrent_1080, saved_1080], remembered=rem_720)
            self.assertEqual(ordered, [saved_1080, rem_720, torrent_1080])
            rem_1080 = dict(saved_1080, url="https://r/1080.m3u8", addon_names=["SiteCb"])
            ordered = order_resume_queue([saved_1080, rem_1080], remembered=rem_1080)
            self.assertIs(ordered[0], rem_1080)
            # A stream the user picked by hand resumes first, 720p or not.
            picked = dict(rem_720, user_picked=True)
            ordered = order_resume_queue([torrent_1080, saved_1080, picked], remembered=picked)
            self.assertIs(ordered[0], picked)

    def test_continue_watching_resume_keeps_preferred_quality_and_plays_1080p(self):
        """Resuming from Continue Watching starts with the saved 1080p stream
        over the remembered 720p one, and does not rewrite preferred_quality."""
        from src.window import PopcornBoxWindow
        rem_720 = {"url": "https://r/720.m3u8", "quality": "720p", "is_http": True, "addon_names": ["SiteCb"]}
        saved_1080 = {"url": "https://s/1080.m3u8", "quality": "1080p", "is_http": True, "addon_names": ["StreamIdx"]}
        item = {"id": "tt9561862", "type": "movie", "title": "LDR", "position": 600,
                "stream_url": rem_720["url"], "stream_queue": [rem_720, saved_1080], "stream_queue_index": 1}
        win = PopcornBoxWindow.__new__(PopcornBoxWindow)
        win.play_stream_with_failover = MagicMock()
        win._push_current_nav_state = MagicMock()
        win.details_box = MagicMock(get_first_child=MagicMock(return_value=None))
        win.main_stack = MagicMock(get_visible_child_name=MagicMock(return_value="library"))
        settings = {"default_source_idx": 1, "preferred_quality": "1080p"}
        with patch("src.database.get_setting", side_effect=lambda k, d=None: settings.get(k, d)), \
             patch("src.database.set_setting", side_effect=lambda k, v: settings.__setitem__(k, v)):
            PopcornBoxWindow._finish_continue_watching_play(win, item, rem_720, "LDR", "tt9561862", 600)
        queue = win.play_stream_with_failover.call_args[0][0]
        self.assertEqual(queue[0]["url"], saved_1080["url"])
        self.assertEqual(win.play_stream_with_failover.call_args.kwargs["initial_index"], 0)
        self.assertEqual(settings["preferred_quality"], "1080p")
        self.assertNotIn("preferred_quality_tt9561862", settings)
        self.assertEqual(settings["preferred_direct_provider_tt9561862"], "StreamIdx")

    def test_on_watch_clicked_waits_when_streams_not_loaded(self):
        """Verify clicking play before streams load arms auto-play and shows loading without failing."""
        from src.window import MovieDetailsPage

        movie = {
            "id": "tt1234567",
            "title": "Uncached Movie",
            "type": "movie"
        }

        page = MovieDetailsPage(movie, on_back=lambda: None, window=MagicMock())
        page.torrents = []
        page._fetching_streams = True
        page._auto_play_on_streams_loaded = False

        # Simulate user clicking play while streams are still empty
        page.on_watch_clicked(btn=None)

        # Auto-play must be armed
        self.assertTrue(page._auto_play_on_streams_loaded)
        # Window loading indicator must be displayed
        page.window.show_player_loading.assert_called_once()
        # Playback must NOT have proceeded to play_stream_with_failover yet
        page.window.play_stream_with_failover.assert_not_called()

    def _series_page_with_only_torrents(self, fetching):
        from src.window import MovieDetailsPage
        page = MovieDetailsPage({"id": "tt0098904", "title": "Some Series", "type": "series"},
                                on_back=lambda: None, window=MagicMock())
        page.selected_season, page.selected_episode = 1, 1
        page.source_idx = 1  # "Direct" filter
        page.torrents = [{"infoHash": "a" * 40, "magnet": "magnet:?xt=urn:btih:" + "a" * 40,
                          "stream_title": "Some.Series.S01E01.1080p", "is_http": False}]
        page.current_t_list = []  # nothing passes the filter
        page.selected_torrent = None
        page.remembered_working_stream = None
        page._fetching_streams = fetching
        page._auto_play_on_streams_loaded = False
        return page

    def test_play_keeps_waiting_while_no_stream_matches_filter_yet(self):
        """Only torrents are in and the source filter is Direct: Play must keep
        waiting for the search instead of giving up on a blank player."""
        page = self._series_page_with_only_torrents(fetching=True)
        with patch("src.database.get_working_stream", return_value=None):
            page.on_watch_clicked(btn=None)
        self.assertTrue(page._auto_play_on_streams_loaded)
        page.window.show_player_loading.assert_called()
        page.window._return_from_empty_player.assert_not_called()
        page.window._show_toast.assert_not_called()
        page.window.play_stream_with_failover.assert_not_called()

    def test_play_leaves_player_when_search_ends_with_no_matching_stream(self):
        page = self._series_page_with_only_torrents(fetching=False)
        with patch("src.database.get_working_stream", return_value=None):
            page.on_watch_clicked(btn=None)
        self.assertFalse(page._auto_play_on_streams_loaded)
        page.window._return_from_empty_player.assert_called_once()
        page.window._show_toast.assert_called_once()
        page.window.play_stream_with_failover.assert_not_called()

    def _series_page(self, source_idx, streams, fetching):
        from src.window import MovieDetailsPage
        page = MovieDetailsPage({"id": "tt0098904", "title": "Some Series", "type": "series"},
                                on_back=lambda: None, window=MagicMock())
        page.selected_season, page.selected_episode = 1, 1
        page.source_idx = source_idx
        page.torrents = list(streams)
        page.current_t_list = []  # Play must not depend on the rows shown
        page.selected_torrent = None
        page.remembered_working_stream = None
        page._fetching_streams = fetching
        page._auto_play_on_streams_loaded = False
        return page

    _TORRENT = {"infoHash": "b" * 40, "stream_title": "Some.Series.S01E01.1080p.English",
                "title": "Some.Series.S01E01.1080p.English", "quality": "1080p", "seeders": 500}
    _DIRECT_HI = {"url": "https://d.example/hi.m3u8", "is_http": True, "quality": "1080p",
                  "title": "Some Series S01E01 1080p Hindi", "name": "hi"}
    _DIRECT_EN = {"url": "https://d.example/en.m3u8", "is_http": True, "quality": "720p",
                  "title": "Some Series S01E01 720p English", "name": "en"}

    def _played_queue(self, page):
        with patch("src.database.get_working_stream", return_value=None), \
             patch("src.media_languages.get_user_preferred_audio_languages", return_value="en, hi"):
            from src import media_languages
            media_languages._pref_audio_cache[:] = [0.0, None]
            page.on_watch_clicked(btn=None)
            media_languages._pref_audio_cache[:] = [0.0, None]
        call = page.window.play_stream_with_failover.call_args
        return call.args[0] if call else None

    def test_all_chip_waits_for_direct_while_only_torrents_are_in(self):
        page = self._series_page(0, [self._TORRENT], fetching=True)
        self.assertIsNone(self._played_queue(page))
        self.assertTrue(page._auto_play_on_streams_loaded)

    def test_all_chip_falls_back_to_torrent_when_search_ends(self):
        page = self._series_page(0, [self._TORRENT], fetching=False)
        queue = self._played_queue(page)
        self.assertEqual(queue, [self._TORRENT])

    def test_all_chip_stops_waiting_for_direct_after_the_limit(self):
        """A search that stalls must not hold Play forever: once the wait
        limit passes, the torrent found so far plays."""
        from src.window_common import PREFERRED_TYPE_WAIT_SECONDS
        page = self._series_page(0, [self._TORRENT], fetching=True)
        clock = [1000.0]
        timers = []
        with patch("src.details_stream_fetch.time.monotonic", side_effect=lambda: clock[0]), \
             patch("src.details_stream_fetch.GLib.timeout_add_seconds",
                   side_effect=lambda s, fn: timers.append((s, fn)) or 1):
            self.assertIsNone(self._played_queue(page))
            self.assertEqual([s for s, _fn in timers], [PREFERRED_TYPE_WAIT_SECONDS])
            # Still inside the limit: a second click keeps waiting.
            clock[0] += PREFERRED_TYPE_WAIT_SECONDS - 1
            self.assertIsNone(self._played_queue(page))
            clock[0] += 2
            self.assertEqual(self._played_queue(page), [self._TORRENT])
        self.assertEqual(len(timers), 1)

    def test_wait_limit_timer_plays_without_another_click(self):
        from src.window_common import PREFERRED_TYPE_WAIT_SECONDS
        page = self._series_page(0, [self._TORRENT], fetching=True)
        clock = [1000.0]
        timers = []
        with patch("src.details_stream_fetch.time.monotonic", side_effect=lambda: clock[0]), \
             patch("src.details_stream_fetch.GLib.timeout_add_seconds",
                   side_effect=lambda s, fn: timers.append(fn) or 1), \
             patch.object(page, "_is_current_details_page", return_value=True):
            self.assertIsNone(self._played_queue(page))
            self.assertTrue(page._auto_play_on_streams_loaded)
            clock[0] += PREFERRED_TYPE_WAIT_SECONDS
            with patch("src.database.get_working_stream", return_value=None), \
                 patch("src.media_languages.get_user_preferred_audio_languages", return_value="en, hi"):
                timers[0]()
        self.assertFalse(page._auto_play_on_streams_loaded)
        self.assertEqual(page.window.play_stream_with_failover.call_args.args[0], [self._TORRENT])

    def test_all_chip_plays_direct_by_language_then_torrents(self):
        page = self._series_page(0, [self._TORRENT, self._DIRECT_HI, self._DIRECT_EN], fetching=False)
        queue = self._played_queue(page)
        # "en, hi": Hindi 1080p before English 720p (resolution, then the
        # order of the chosen languages), torrents last.
        self.assertEqual([s.get("name") or "torrent" for s in queue], ["hi", "en", "torrent"])
        self.assertEqual(page.window.play_stream_with_failover.call_args.kwargs.get("source_idx"), 0)

    def test_torrents_chip_prefers_torrent_then_direct(self):
        page = self._series_page(2, [self._DIRECT_EN, self._TORRENT], fetching=False)
        queue = self._played_queue(page)
        self.assertEqual([s.get("name") or "torrent" for s in queue], ["torrent", "en"])

    def test_torrents_chip_waits_for_torrent_then_falls_back_to_direct(self):
        page = self._series_page(2, [self._DIRECT_EN], fetching=True)
        self.assertIsNone(self._played_queue(page))
        self.assertTrue(page._auto_play_on_streams_loaded)
        page = self._series_page(2, [self._DIRECT_EN], fetching=False)
        self.assertEqual(self._played_queue(page), [self._DIRECT_EN])

    def test_stream_dropdown_and_selection_keeps_remembered_stream(self):
        """Verify UI stream dropdown keeps remembered stream as selected rather than forcing index 0."""
        from src.window import MovieDetailsPage

        movie = {
            "id": "tt7777777",
            "title": "Stream Selection Movie",
            "type": "movie"
        }

        page = MovieDetailsPage(movie, on_back=lambda: None, window=MagicMock())

        stream1 = {
            "stream_title": "First Result 1080p",
            "quality": "1080p",
            "url": "https://other.com/video.mp4",
            "is_http": True,
            "addon_names": ["AddonA"]
        }
        stream2_remembered = {
            "stream_title": "My Used Stream 720p",
            "quality": "720p",
            "url": "https://remembered.com/video.mp4",
            "is_http": True,
            "addon_names": ["AddonB"]
        }

        page.remembered_working_stream = stream2_remembered
        page.selected_torrent = stream2_remembered

        # In target stream list where stream2 is at index 1
        stream_list = [stream1, stream2_remembered]

        # Call update_file_dropdown_ui logic via process_batch or dropdown
        matched_idx = -1
        for idx, item in enumerate(stream_list):
            from src.window import _streams_match
            if _streams_match(page.remembered_working_stream, item):
                matched_idx = idx
                break

        self.assertEqual(matched_idx, 1)

        # When process_batch applies target_t_list, it must select matched index
        from src.window import _find_stream_index_exact
        found_idx = _find_stream_index_exact(page.remembered_working_stream, stream_list)
        self.assertEqual(found_idx, 1)

        if found_idx >= 0:
            page.selected_torrent = stream_list[found_idx]

        self.assertEqual(page.selected_torrent, stream2_remembered)

    def test_extract_stream_headers_default_browser_user_agent(self):
        """Verify extract_stream_headers sets DEFAULT_BROWSER_USER_AGENT for HTTP streams unless custom, or the host refuses it."""
        from src import api

        # 1. Direct HTTP stream with no headers -> sets default browser User-Agent
        stream = {
            "url": "https://floral-dawn-5cec.workers.dev/video.mp4",
            "is_http": True
        }
        headers = api.extract_stream_headers(stream)
        self.assertIn("User-Agent", headers)
        self.assertEqual(headers["User-Agent"], api.DEFAULT_BROWSER_USER_AGENT)

        # 2. A host seen to refuse it -> no default User-Agent added
        from src import stream_processing
        refusing_stream = {
            "url": "https://cdn.signed.example/stream/file.mp4",
            "is_http": True
        }
        with patch.object(stream_processing, "_player_user_agent_hosts", {"cdn.signed.example"}):
            h_headers = api.extract_stream_headers(refusing_stream)
        self.assertNotIn("User-Agent", h_headers)

        # 3. Custom User-Agent in behaviorHints proxyHeaders -> preserves custom UA
        custom_ua_stream = {
            "url": "https://custom.com/stream.mp4",
            "is_http": True,
            "behaviorHints": {
                "proxyHeaders": {
                    "request": {
                        "User-Agent": "CustomPlayer/1.0",
                        "Referer": "https://custom.com"
                    }
                }
            }
        }
        c_headers = api.extract_stream_headers(custom_ua_stream)
        self.assertEqual(c_headers.get("User-Agent"), "CustomPlayer/1.0")
        self.assertEqual(c_headers.get("Referer"), "https://custom.com")

    def test_continue_watching_alias_resolution_for_working_streams(self):
        """Verify continue_watching entries provide cross-alias lookup for get_working_stream."""
        from src import database

        stream = {
            "url": "https://debrid.worker/file.mp4",
            "is_http": True,
            "stream_title": "Movie 1080p",
            "quality": "1080p",
            "addon_names": ["Torrentflow"]
        }

        # Save continue watching with alias IDs
        database.save_continue_watching({
            "id": "tmdb:99999",
            "imdb_id": "tt9999999",
            "alias_ids": ["tt9999999", "tmdb:99999"],
            "title": "Alias Test Movie",
            "selected_torrent": stream,
            "stream_url": stream["url"]
        })

        # Save working stream under tt9999999
        database.save_working_stream("tt9999999", stream_info=stream)

        # Lookup by tmdb:99999 should find it via continue_watching alias resolution
        found = database.get_working_stream("tmdb:99999")
        self.assertIsNotNone(found)
        self.assertEqual(found.get("url"), stream["url"])

    def test_continue_watching_keeps_the_catalog_the_card_came_from(self):
        """A card from a plugin's catalog (plain IMDb ID) keeps that plugin in
        Continue Watching, so reopening it asks that plugin first again; the
        played stream is still what Continue plays."""
        from src.window import MovieDetailsPage
        from src import database

        movie_data = {
            "id": "tt43986787",
            "imdb_id": "tt43986787",
            "title": "Orijinal",
            "type": "movie",
            "catalog_plugin_id": "custom.einthara",
        }
        page = MovieDetailsPage(movie_data, on_back=lambda: None)
        page.window = MagicMock()
        stream = {
            "url": "https://cdn1.einthara.io/d/movie.mp4",
            "is_http": True,
            "is_custom_plugin": True,
            "addon_name": "Einthara",
            "stream_title": "Einthara 1080p",
        }
        page.selected_torrent = stream
        page._start_streaming(stream["url"], None)

        cw = database.get_continue_watching_item(["tt43986787"])
        self.assertIsNotNone(cw)
        self.assertEqual(cw.get("catalog_plugin_id"), "custom.einthara")
        self.assertEqual((cw.get("selected_torrent") or {}).get("url"), stream["url"])
        self.assertEqual(database.get_working_stream("tt43986787").get("url"), stream["url"])

    def test_play_button_proceeds_when_stream_already_ready(self):
        """Verify MovieDetailsPage.on_watch_clicked plays immediately when a working stream is already loaded."""
        from src.window import MovieDetailsPage

        movie_data = {
            "id": "tt1234567",
            "imdb_id": "tt1234567",
            "title": "Immediate Play Movie",
            "type": "movie"
        }
        page = MovieDetailsPage(movie_data, on_back=lambda: None)

        ready_stream = {
            "url": "https://fast-stream.org/movie.mp4",
            "is_http": True,
            "stream_title": "Fast Stream 1080p"
        }
        page.remembered_working_stream = ready_stream
        page.selected_torrent = ready_stream
        page.torrents = None  # Streams still fetching from network

        # Calling on_watch_clicked should not arm _auto_play_on_streams_loaded since stream is already ready
        with patch.object(page, "_start_streaming") as mock_start:
            page.on_watch_clicked()
            mock_start.assert_called_once()
            self.assertFalse(getattr(page, "_auto_play_on_streams_loaded", False))

    def test_hls_proxy_resolve_relative_url_preserves_query_tokens(self):
        """Verify _resolve_relative_url preserves master playlist tokens on child variants."""
        from src.hls_proxy import _resolve_relative_url

        base = "https://cdn.example.com/master.m3u8?token=jwt123&app=test"
        # Relative variant without query
        rel1 = "video/1080p.m3u8"
        res1 = _resolve_relative_url(base, rel1)
        self.assertEqual(res1, "https://cdn.example.com/video/1080p.m3u8?token=jwt123&app=test")

        # Relative variant with its own query string
        rel2 = "video/720p.m3u8?sig=custom_sig"
        res2 = _resolve_relative_url(base, rel2)
        self.assertEqual(res2, "https://cdn.example.com/video/720p.m3u8?sig=custom_sig")

        # Absolute URL on different domain
        rel3 = "https://other.cdn.com/seg.ts"
        res3 = _resolve_relative_url(base, rel3)
        self.assertEqual(res3, "https://other.cdn.com/seg.ts")

    def test_hls_proxy_error_marks_blocked_and_none_playback_url(self):
        """Verify prepare_hls_stream_async reports is_blocked=True and playback_url=None on HTTP 404/errors."""
        from src import hls_proxy
        import urllib.error

        results = []
        def _cb(is_fmp4, session_id, playback_url, total_dur, actual_offset, is_blocked, extracted_subtitles=None):
            results.append({
                "is_fmp4": is_fmp4,
                "session_id": session_id,
                "playback_url": playback_url,
                "is_blocked": is_blocked
            })

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.side_effect = urllib.error.HTTPError("https://dead.stream/m.m3u8", 404, "Not Found", {}, None)
            hls_proxy.prepare_hls_stream_async("https://dead.stream/m.m3u8", callback=_cb)
            # Give background thread time to execute
            time.sleep(0.1)
            # Process GLib idle loop
            ctx = GLib.MainContext.default()
            while ctx.pending():
                ctx.iteration(False)

        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["is_blocked"])
        self.assertIsNone(results[0]["playback_url"])

    def test_database_clear_working_stream(self):
        """Verify clear_working_stream removes the failed stream from settings."""
        from src import database

        stream = {
            "url": "https://failing-provider.com/stream.mp4",
            "is_http": True,
            "quality": "1080p",
            "addon_names": ["FailingAddon"]
        }
        database.save_working_stream("tt8888888", stream_info=stream)
        self.assertIsNotNone(database.get_working_stream("tt8888888"))

        # Clear with a non-matching stream: should NOT remove
        other_stream = {"url": "https://other.com/video.mp4"}
        database.clear_working_stream("tt8888888", failed_stream=other_stream)
        self.assertIsNotNone(database.get_working_stream("tt8888888"))

        # Clear with matching stream: SHOULD remove
        database.clear_working_stream("tt8888888", failed_stream=stream)
        self.assertIsNone(database.get_working_stream("tt8888888"))

    def test_failover_discovery_extends_queue_with_working_streams(self):
        """Verify _handle_streams_exhausted_or_discover starts discovery and extends queue instead of terminating."""
        from src.window import CineWindow

        win = MagicMock(spec=CineWindow)
        win.stream_request_id = 1
        win.stream_queue = [{
            "url": "https://dead1.com/v.mp4",
            "is_http": True
        }]
        win.stream_queue_index = 1  # Exhausted
        win.stream_queue_item_id = "tt23724682"
        win.stream_queue_media_type = "movie"
        win.stream_queue_season = None
        win.stream_queue_episode = None
        win.stream_queue_title = "Outcome"
        win.details_box = MagicMock()
        win.details_box.get_first_child.return_value = None
        win._waiting_for_more_streams = False
        win._stream_waiting_watchdog_id = None
        win._extend_stream_queue = MagicMock()

        # Call unbound method
        with patch("src.api.get_torrents_streamed") as mock_streamed:
            CineWindow._handle_streams_exhausted_or_discover(win, request_id=1)
            self.assertTrue(win._waiting_for_more_streams)
            win.show_player_loading.assert_called_once()
            win._start_stream_waiting_watchdog.assert_called_once_with(1)
            time.sleep(0.1)
            mock_streamed.assert_called_once()

    def _discovery_window(self):
        """A stand-in window whose fallback search has run out of streams;
        the queue helpers are the real ones."""
        from src.window import CineWindow

        win = MagicMock(spec=CineWindow)
        win.stream_request_id = 1
        win.stream_queue = [{"url": "https://dead1.com/v.m3u8", "is_http": True}]
        win.stream_queue_index = 1  # Exhausted
        win.stream_queue_item_id = "tt8806456"
        win.stream_queue_media_type = "series"
        win.stream_queue_season = 1
        win.stream_queue_episode = 2
        win.stream_queue_title = "Aladdin"
        win.details_box = MagicMock()
        win.details_box.get_first_child.return_value = None
        win._waiting_for_more_streams = False
        win._failed_stream_identities = set()
        win.preferred_direct_provider = None
        win.preferred_provider = None
        win.active_binge_group = None
        win._current_playing_item = None
        win._stream_waiting_watchdog_id = None
        for name in ("_extend_stream_queue", "_stream_queue_priority",
                     "_stream_is_top_quality", "_resume_waiting_queue"):
            setattr(win, name, getattr(CineWindow, name).__get__(win))
        return win

    def _run_discovery(self, win, batches, after_batch=None):
        """Run the fallback search with ``api`` answering ``batches``:
        (streams, is_complete) pairs, sent with api's keyword arguments.
        ``after_batch(i)`` runs after each one."""
        from src.window import CineWindow
        from src import window_failover

        done = threading.Event()

        def fake_streamed(*args, callback=None, **kwargs):
            for i, (streams, complete) in enumerate(batches):
                callback(streams, is_cached=False, is_complete=complete)
                if after_batch:
                    after_batch(i)
            done.set()

        with patch("src.api.get_torrents_streamed", side_effect=fake_streamed), \
             patch("src.database.get_cached_streams", return_value=None), \
             patch("src.api.is_provider_in_cooldown", return_value=False), \
             patch.object(window_failover.GLib, "idle_add", side_effect=lambda fn, *a: fn(*a)), \
             patch.object(window_failover.GLib, "timeout_add_seconds", return_value=7) as timer, \
             patch.object(window_failover.GLib, "source_remove"):
            CineWindow._handle_streams_exhausted_or_discover(win, request_id=1)
            self.assertTrue(done.wait(2))
        return timer

    def test_failover_discovery_accepts_api_keyword_callbacks(self):
        """api calls back with is_cached= / is_complete= keywords; streams
        found that way must reach the queue and play, not crash the search."""
        win = self._discovery_window()
        fresh = {"url": "https://fresh.example/v.m3u8", "is_http": True, "quality": "1080p"}
        self._run_discovery(win, [([fresh], False), ([fresh], True)])

        self.assertEqual(win.stream_queue[1:], [fresh])
        win._play_current_stream_from_queue.assert_called_once()
        win._handle_all_streams_exhausted.assert_not_called()

    def test_failover_discovery_waits_for_the_preferred_resolution(self):
        """A 480p link found first is held, not played; the 1080p one that
        arrives next plays first, then 720p, then 480p (default order)."""
        win = self._discovery_window()
        sd = {"url": "https://a.example/480.m3u8", "is_http": True, "quality": "480p"}
        hd = {"url": "https://b.example/720.m3u8", "is_http": True, "quality": "720p"}
        fhd = {"url": "https://c.example/1080.m3u8", "is_http": True, "quality": "1080p"}

        plays = []
        timer = self._run_discovery(
            win, [([sd], False), ([hd, fhd], False)],
            after_batch=lambda i: plays.append(win._play_current_stream_from_queue.call_count))

        self.assertEqual(plays, [0, 1])  # held after the 480p, played on the 1080p
        timer.assert_called_once()  # the grace wait started by the 480p
        self.assertEqual(win.stream_queue[1:], [fhd, hd, sd])

    def test_failover_discovery_plays_the_best_found_when_search_ends(self):
        """No link in the first-choice resolution: the finished search plays
        the best it has (720p before 480p) without waiting out the grace."""
        win = self._discovery_window()
        sd = {"url": "https://a.example/480.m3u8", "is_http": True, "quality": "480p"}
        hd = {"url": "https://b.example/720.m3u8", "is_http": True, "quality": "720p"}

        self._run_discovery(win, [([sd], False), ([hd], True)])
        win._play_current_stream_from_queue.assert_called_once()
        self.assertEqual(win.stream_queue[1:], [hd, sd])
        win._handle_all_streams_exhausted.assert_not_called()

    def test_sanitize_stream_url(self):
        """Verify sanitize_stream_url encodes spaces and brackets without double-encoding."""
        from src.window import sanitize_stream_url

        url1 = "https://example.com/Resident Evil (2002) [Hindi BD].mkv?id=123&token=abc"
        res1 = sanitize_stream_url(url1)
        self.assertNotIn(" ", res1)
        self.assertIn("Resident%20Evil", res1)
        self.assertIn("%5BHindi%20BD%5D", res1)
        self.assertIn("id=123&token=abc", res1)

        # Non-HTTP/magnet untouched
        mag = "magnet:?xt=urn:btih:12345&dn=Resident+Evil"
        self.assertEqual(sanitize_stream_url(mag), mag)

    def test_stream_identity_unquoting(self):
        """Verify _stream_identity unquotes URLs so %20 and space match the same identity."""
        from src.window import _stream_identity

        s1 = {"url": "https://worker.dev/Resident%20Evil%20(2002).mkv"}
        s2 = {"url": "https://worker.dev/Resident Evil (2002).mkv"}
        self.assertEqual(_stream_identity(s1), _stream_identity(s2))

    def test_continue_watching_duration_shrink_protection(self):
        """Verify save_continue_watching never shrinks the known media duration when a partial stream reports a shorter length."""
        from src import database

        # 1. Save established movie item with 5629s duration
        item = {
            "id": "tt35538033",
            "title": "Resident Evil",
            "type": "movie",
            "position": 2236.4,
            "duration": 5629.7,
            "progress": 0.397
        }
        database.save_continue_watching(item)
        saved = database.get_continue_watching()[0]
        self.assertAlmostEqual(saved["duration"], 5629.7, places=1)

        # 2. Incoming update from partial stream reporting only 2400s duration and inflated 0.98 progress
        item_update = {
            "id": "tt35538033",
            "title": "Resident Evil",
            "type": "movie",
            "position": 2360.8,
            "duration": 2400.0,
            "progress": 0.983
        }
        database.save_continue_watching(item_update)
        updated = database.get_continue_watching()[0]
        # Duration should be preserved as 5629.7, and progress should be ~0.419, NOT 0.983!
        self.assertAlmostEqual(updated["duration"], 5629.7, places=1)
        self.assertAlmostEqual(updated["progress"], 2360.8 / 5629.7, places=2)
        self.assertLess(updated["progress"], 0.50)

    def test_premature_eof_triggers_failover_and_preserves_position(self):
        """Verify _handle_eof treats premature stream completion (< 88% progress) as interruption and triggers failover."""
        from src.window import CineWindow
        from src import database

        win = MagicMock(spec=CineWindow)
        win._is_playing_trailer.return_value = False
        win.next_ep_dismissed = False
        win.mpv = MagicMock()
        win.mpv.time_pos = 2360.8
        win.mpv.duration = 2400.0  # demuxer truncated
        win._is_hls_proxy_active = False
        win._current_playing_item = {
            "id": "tt35538033",
            "title": "Resident Evil",
            "type": "movie",
            "position": 2360.8,
            "duration": 5629.7,
            "progress": 0.419
        }
        win.stream_queue = [{"url": "https://st1.com"}, {"url": "https://st2.com"}]
        win._try_next_stream_in_queue = MagicMock()
        win._show_toast = MagicMock()
        win._close_player = MagicMock()

        CineWindow._handle_eof(win)

        # Should have called _try_next_stream_in_queue, NOT _close_player
        win._try_next_stream_in_queue.assert_called_once()
        win._close_player.assert_not_called()

        # Database should have the item safely saved with position preserved
        cw = database.get_continue_watching()
        self.assertEqual(len(cw), 1)
        self.assertEqual(cw[0]["id"], "tt35538033")
        self.assertAlmostEqual(cw[0]["position"], 2360.8, places=1)


if __name__ == "__main__":
    unittest.main()
