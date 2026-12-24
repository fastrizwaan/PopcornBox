import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())


VIDEOS = [
    {"id": "tt0106179:1:1", "season": 1, "episode": 1, "title": "Pilot"},
    {"id": "tt0106179:1:2", "season": 1, "episode": 2, "title": "Deep Throat"},
    {"id": "tt0106179:1:3", "season": 1, "episode": 3, "title": "Squeeze"},
]

SERIES_DETAILS = {
    "id": "tt0106179",
    "title": "The X-Files",
    "type": "series",
    "videos": VIDEOS,
    "medium_cover_image": "https://example.com/poster.jpg",
}


class TestStreamReloadLifecycle(unittest.TestCase):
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
        database.close_cache_db()
        database._json_cache_valid = False
        database._json_cache = None

    def tearDown(self):
        from src import database, api
        api.clear_stream_url_cache()
        api.clear_provider_cooldown()
        api.reset_addon_health_cache()
        database.reset_json_cache()
        database.close_cache_db()
        self.patcher1.stop()
        self.patcher2.stop()
        self.temp_dir.cleanup()

    def _make_page(self, stub=None):
        from src.window import MovieDetailsPage
        stub = stub or {"id": "tt0106179", "title": "The X-Files", "type": "series"}
        with patch.object(MovieDetailsPage, "load_details_async"), \
             patch.object(MovieDetailsPage, "fetch_torrents_async"):
            return MovieDetailsPage(stub, lambda: None, window=None)

    def test_reload_rearms_aborted_state_and_retries_providers(self):
        from src import api
        from src.window import MovieDetailsPage

        page = self._make_page()
        page.page_abort_event.set()
        page.stream_abort_event = threading.Event()
        page.stream_abort_event.set()
        page._fetching_streams = True
        page._last_fetch_key = "tt0106179_None_None"
        old_page_event = page.page_abort_event
        old_stream_event = page.stream_abort_event

        with patch("src.api.reset_addon_session_status") as reset_session, \
             patch("src.api.clear_provider_cooldown") as clear_cooldown, \
             patch("src.api.clear_stream_url_cache") as clear_urls, \
             patch.object(MovieDetailsPage, "load_details_async") as load_details, \
             patch.object(MovieDetailsPage, "fetch_torrents_async") as fetch_streams:
            page.reload_btn.emit("clicked")

        reset_session.assert_called_once()
        clear_cooldown.assert_called_once()
        clear_urls.assert_called_once()
        load_details.assert_called_once_with(force_refresh=True)
        fetch_streams.assert_called_once_with(force=True)

        self.assertIsNot(page.page_abort_event, old_page_event)
        self.assertFalse(page.page_abort_event.is_set())
        self.assertIsNot(page.stream_abort_event, old_stream_event)
        self.assertFalse(page.stream_abort_event.is_set())
        self.assertFalse(page._fetching_streams)
        self.assertIsNone(page._last_fetch_key)

    def _leave_page_while_details_load(self, shown):
        """A film page left for the player while its details are fetched. Returns
        the page, its stack and window, with the details in and held."""
        from types import SimpleNamespace
        from gi.repository import Gtk
        from src.window import MovieDetailsPage

        stub = {"id": "cinesite:the-gallerist", "title": "The Gallerist", "type": "movie", "year": "2026"}
        details = {"id": "tt31227572", "imdb_id": "tt31227572", "title": "The Gallerist (full)", "type": "movie",
                   "year": "2026", "description": "A gallerist passes off a corpse as art at Art Basel Miami."}
        credits_ = {"cast": [{"id": 1, "name": "Somebody"}], "tmdb_rating": "6.2"}
        page = self._make_page(stub)
        stack, box = Gtk.Stack(), Gtk.Box()
        box.append(page)
        stack.add_named(box, "details")
        stack.add_named(Gtk.Box(), "player")
        page.window = SimpleNamespace(main_stack=stack, details_box=box)
        top = Gtk.Window(child=stack)
        self.addCleanup(top.destroy)
        self.addCleanup(page.destroy_page)
        if shown:
            top.present()
            self._run_loop(page.get_mapped)
            self.assertTrue(page.get_mapped())

        release = threading.Event()

        def slow_details(*_a, **_k):
            release.wait(5)
            return dict(details)

        for patcher in (patch("src.api.fetch_movie_details", side_effect=slow_details),
                        patch("src.tmdb_helper.fetch_credits_and_companies", return_value=credits_),
                        patch("src.api._get_cached_request", return_value=None),
                        patch("src.api.fetch_trailer_link_fast", return_value=None),
                        patch("src.details_page.load_image_into_picture"),
                        patch("src.movie_widget.load_image_into_picture"),
                        patch("src.movie_widget.fetch_fallback_poster")):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("fetch_torrents_async", "render_cast_and_production"):
            patcher = patch.object(MovieDetailsPage, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

        page.load_details_async()
        # What Play does to the page.
        page.page_abort_event.set()
        page._trailer_fast_abort.set()
        stack.set_visible_child_name("player")
        release.set()
        self._run_loop(lambda: len(page._held_page_updates) == 2)
        return page, stack

    def _run_loop(self, done, seconds=5):
        import time
        from gi.repository import GLib
        ctx = GLib.MainContext.default()
        end = time.monotonic() + seconds
        while not done() and time.monotonic() < end:
            ctx.iteration(False)
            time.sleep(0.002)

    def test_details_arriving_during_playback_show_on_return(self):
        page, stack = self._leave_page_while_details_load(shown=True)
        # Behind the player nothing changes, and no search starts.
        self.assertEqual(len(page._held_page_updates), 2)
        self.assertNotEqual(page.title_label.get_text(), "The Gallerist (full)")
        self.fetch_torrents_async.assert_not_called()

        self._run_loop(lambda: not page.get_mapped())
        stack.set_visible_child_name("details")
        self._run_loop(lambda: not page._held_page_updates)

        self.assertEqual(page.title_label.get_text(), "The Gallerist (full)")
        self.assertIn("Art Basel", page.desc_label.get_text())
        self.render_cast_and_production.assert_called()
        self.fetch_torrents_async.assert_called_once_with(force=False)
        self.assertFalse(page._trailer_fast_abort.is_set())

    def test_held_details_are_dropped_after_a_newer_load(self):
        page, stack = self._leave_page_while_details_load(shown=False)
        self.assertEqual(len(page._held_page_updates), 2)
        page._details_fetch_id += 1
        stack.set_visible_child_name("details")
        page._apply_held_page_updates()
        self.assertEqual(page._held_page_updates, [])
        self.assertNotEqual(page.title_label.get_text(), "The Gallerist (full)")
        self.fetch_torrents_async.assert_not_called()

    def test_stream_search_cut_off_by_playing_runs_again_on_return(self):
        from src.window import MovieDetailsPage, PopcornBoxWindow
        page = self._make_page({"id": "tt31227572", "title": "The Gallerist", "type": "movie"})
        self.addCleanup(page.destroy_page)
        page.torrents = [{"title": "The Gallerist 1080p", "url": "https://x/a.mp4", "is_http": True}]
        win = MagicMock()
        win.details_box.get_first_child.return_value = page
        entry = {"main_page": "details"}
        with patch.object(MovieDetailsPage, "fetch_torrents_async") as fetch:
            page._note_stream_search_cut_off()  # nothing was running
            PopcornBoxWindow._restore_nav_entry(win, entry)
            fetch.assert_not_called()

            page._fetching_streams = True
            page._start_streaming("https://x/a.mp4", None)
            self.assertFalse(page._fetching_streams)
            PopcornBoxWindow._restore_nav_entry(win, entry)
            fetch.assert_called_once_with(force=False)

    def test_trailer_lookup_stopped_by_play_runs_again_on_return(self):
        page = self._make_page({"id": "tt31227572", "title": "The Gallerist", "type": "movie"})
        self.addCleanup(page.destroy_page)
        page._trailer_fast_abort = stopped = threading.Event()
        stopped.set()
        with patch("src.api.fetch_trailer_link_fast", side_effect=lambda *a, abort_event=None, **k:
                   None if abort_event.is_set() else "abcdefghijk") as lookup:
            page._start_fast_trailer_fetch("tt31227572", page._details_fetch_id, stopped)
            self._run_loop(lambda: page._held_page_updates)
            self.assertEqual(lookup.call_count, 1)  # waits, no busy retry
            page._apply_held_page_updates()
            self._run_loop(lambda: getattr(page, "trailer_url", None))
        self.assertEqual(page.trailer_url, "abcdefghijk")
        self.assertTrue(page.trailer_btn.get_sensitive())

    def test_reload_drops_cached_streams_but_keeps_last_working(self):
        from src import database
        from src.window import MovieDetailsPage

        stale = {"title": "Gajab Raat 1080p | Hindi", "url": "https://x/a.mp4", "is_http": True}
        other = {"title": "Other 1080p", "url": "https://x/b.mp4", "is_http": True}
        database.save_cached_streams("tt39631280:movie", [stale])
        database.save_cached_streams("tt39631280:movie:provider:netglass", [stale])
        database.save_cached_streams("tt396312800:movie", [other])
        database.save_working_stream("tt39631280", None, None, stale)

        page = self._make_page({"id": "tt39631280", "title": "Gajab Raat", "type": "movie"})
        with patch.object(MovieDetailsPage, "load_details_async"), \
             patch.object(MovieDetailsPage, "fetch_torrents_async"):
            page.reload_btn.emit("clicked")

        self.assertIsNone(database.get_cached_streams("tt39631280:movie"))
        self.assertIsNone(database.get_cached_streams("tt39631280:movie:provider:netglass"))
        # Another title whose id starts the same keeps its cache.
        self.assertTrue(database.get_cached_streams("tt396312800:movie"))
        # The last working stream stays.
        self.assertEqual(database.get_working_stream("tt39631280")["url"], stale["url"])
        self.assertEqual(page.remembered_working_stream["url"], stale["url"])

    def test_handle_addons_changed_drops_stale_streams_and_rearms(self):
        page = self._make_page()
        page.torrents = [{
            "title": "The.X-Files.S01E01.1080p",
            "stream_title": "1080p",
            "is_http": True,
            "addon_names": ["OldProvider"],
            "url": "https://old.example/stream",
        }]
        page.current_t_list = list(page.torrents)
        page.page_abort_event.set()

        page.handle_addons_changed()

        self.assertEqual(page.torrents, [])
        self.assertEqual(page.current_t_list, [])
        self.assertFalse(page.page_abort_event.is_set())

    def test_a_search_play_waits_for_starts_again_when_the_sources_change(self):
        from src.details_page import MovieDetailsPage
        for waiting, fetching, again in ((True, True, 1), (False, True, 0), (True, False, 0)):
            with self.subTest(waiting=waiting, fetching=fetching):
                page = self._make_page()
                page._auto_play_on_streams_loaded = waiting
                page._fetching_streams = fetching
                with patch.object(MovieDetailsPage, "fetch_torrents_async") as fetch:
                    page.handle_addons_changed()
                self.assertEqual(fetch.call_count, again)
                self.assertEqual(page._auto_play_on_streams_loaded, waiting)

    def test_play_starts_although_the_sources_change_during_its_search(self):
        """Play pressed right after the app started: the first search is
        cancelled half way, and never answers."""
        import threading
        import time
        from gi.repository import GLib
        from src import api
        from src.details_page import MovieDetailsPage

        page = self._make_page(stub={"id": "tt0111161", "title": "Some Film", "type": "movie"})
        page.media_type = "movie"
        page._stream_gate_open = True
        page._auto_play_on_streams_loaded = True
        asked = threading.Event()
        calls = []

        def search(*_args, callback=None, abort_event=None, **_kwargs):
            calls.append(abort_event)
            if len(calls) == 1:
                asked.set()
                abort_event.wait(5)
                return []
            callback([{"title": "Some Film 1080p", "stream_title": "Some Film 1080p", "quality": "1080p",
                       "is_http": True, "addon_names": ["SiteOne"], "url": "https://one.example/film.mkv"}],
                     is_complete=True)
            return []

        with patch.object(api, "get_torrents_streamed", side_effect=search), \
                patch.object(MovieDetailsPage, "_is_current_details_page", return_value=True), \
                patch.object(MovieDetailsPage, "on_watch_clicked") as play:
            page.fetch_torrents_async(force=False)
            self.assertTrue(asked.wait(5))
            page.handle_addons_changed()
            until = time.monotonic() + 4
            while not play.called and time.monotonic() < until:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.005)
        self.assertTrue(play.called)
        self.assertEqual(len(calls), 2)

    def test_play_before_the_details_are_in_knows_the_film_by_its_post_name(self):
        page = self._make_page(stub={
            "id": "site:post-1", "type": "movie",
            "title": "Some Film (2011) Dual Audio {Hindi-English} WEB-DL 480p [400MB] | 720p [1.2GB] | 1080p [2.4GB]"})
        page.media_type = "movie"
        page.window = MagicMock()
        page.source_idx = 0
        page._fetching_streams = False
        page.torrents = [
            {"title": name, "stream_title": name, "quality": "1080p", "is_http": True,
             "addon_names": ["SiteOne"], "url": f"https://one.example/{i}.mkv"}
            for i, name in enumerate(("Some Film 2011 1080p BluRay x264", "Some.Film.2011.Hindi.English.1080p.mkv",
                                      "Another Story 2015 1080p WEB-DL"))]
        page.on_watch_clicked()
        play = page.window.play_stream_with_failover
        play.assert_called_once()
        self.assertEqual({s["url"][-5:] for s in play.call_args.args[0]}, {"0.mkv", "1.mkv"})
        self.assertEqual(play.call_args.kwargs["title"], "Some Film")

    def test_play_gives_other_providers_time_when_the_catalog_has_no_1080p(self):
        from src import app_prefs, media_languages
        for target, name, value in (
                (media_languages, "preferred_audio_rank_sets", media_languages._build_language_rank_sets(["en", "hi"])),
                (app_prefs, "quality_order", ["1080p", "720p", "More", "4K"])):
            patcher = patch.object(target, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        page = self._make_page(stub={"id": "tt0111161", "title": "Some Film", "type": "movie", "language": "en"})
        page.media_type = "movie"
        page.window = MagicMock()
        page.source_idx = 0
        page._fetching_streams = True

        def link(site, quality, **more):
            return {"title": f"Some Film English {quality}", "stream_title": f"Some Film English {quality}",
                    "quality": quality, "is_http": True, "addon_names": [site],
                    "url": f"https://{site}.example/{quality}.mkv", **more}
        page.torrents = [link("opened", "720p", from_opened_catalog=True)]
        play = page.window.play_stream_with_failover
        page.on_watch_clicked()
        play.assert_not_called()
        self.assertTrue(page._auto_play_on_streams_loaded)
        page.torrents.append(link("other", "1080p", id_lookup=True))
        page.on_watch_clicked()
        play.assert_called_once()
        self.assertEqual([s["quality"] for s in play.call_args.args[0]], ["1080p", "720p"])

        # The search ended without one: the best there is plays.
        play.reset_mock()
        page.torrents = [link("opened", "720p", from_opened_catalog=True)]
        page.selected_torrent = page.remembered_working_stream = None
        page._fetching_streams = False
        page.on_watch_clicked()
        play.assert_called_once()

    def test_provider_filter_without_streams_resets_to_all(self):
        from gi.repository import Gtk

        page = self._make_page(stub={"id": "tt0106179", "title": "The X-Files", "type": "movie"})
        page.update_provider_dropdown_model = lambda: None
        page.provider_dropdown.set_model(Gtk.StringList.new(["All Providers", "GGplay"]))
        page.provider_dropdown.set_selected(1)
        page.source_idx = 0
        page._fetching_streams = False
        page.torrents = [{
            "title": "The.X-Files.1080p",
            "stream_title": "1080p",
            "is_http": True,
            "addon_names": ["OtherProvider"],
            "url": "https://other.example/stream",
        }]

        page.update_quality_dropdown()

        self.assertEqual(page.provider_dropdown.get_selected(), 0)
        self.assertTrue(page.current_t_list, "available streams must remain visible")

    def test_sort_keys_are_computed_once_per_stream(self):
        """Every batch of a search re-sorts the list; a stream's sort key is
        worked out once, until what it depends on changes."""
        from unittest.mock import patch
        from src import details_stream_list, window_common

        page = self._make_page(stub={"id": "tt0106179", "title": "The X-Files", "type": "movie"})
        page.source_idx = 0
        page._fetching_streams = False
        streams = [{"title": f"The.X-Files.{q}", "stream_title": q, "is_http": True,
                    "addon_names": ["Prov"], "url": f"https://p.example/{i}"}
                   for i, q in enumerate(["1080p", "720p", "2160p", "1080p"])]
        real = window_common.stream_sort_key_all
        with patch.object(details_stream_list, "stream_sort_key_all", side_effect=real) as key:
            page.torrents = list(streams)
            page.update_quality_dropdown()
            self.assertEqual(key.call_count, len(streams))
            # The next batch adds one stream: only that one is new.
            page.torrents = list(streams) + [{"title": "The.X-Files.720p.B", "stream_title": "720p",
                                              "is_http": True, "addon_names": ["Prov"],
                                              "url": "https://p.example/new"}]
            page.update_quality_dropdown()
            self.assertEqual(key.call_count, len(streams) + 1)
            # Another preferred provider changes every key.
            page.preferred_direct_provider = "Other"
            page.update_quality_dropdown()
            self.assertEqual(key.call_count, 2 * len(streams) + 2)

    def test_provider_filter_kept_when_only_source_filter_hides_streams(self):
        from gi.repository import Gtk

        page = self._make_page(stub={"id": "tt0106179", "title": "The X-Files", "type": "movie"})
        page.update_provider_dropdown_model = lambda: None
        page.provider_dropdown.set_model(Gtk.StringList.new(["All Providers", "GGplay"]))
        page.provider_dropdown.set_selected(1)
        page.source_idx = 1  # Direct filter, provider only has torrent streams
        page._fetching_streams = False
        page.torrents = [{
            "title": "The.X-Files.1080p",
            "is_http": False,
            "magnet": "magnet:?xt=urn:btih:abcdef123456",
            "addon_names": ["GGplay"],
        }]

        page.update_quality_dropdown()

        self.assertEqual(page.provider_dropdown.get_selected(), 1)
        self.assertEqual(page.current_t_list, [])
        self.assertEqual(
            page.file_dropdown.get_model().get_string(0),
            "No streams available for selected source filter",
        )

    def test_empty_provider_result_falls_back_to_all_providers(self):
        from gi.repository import Gtk
        from src.window import MovieDetailsPage

        page = self._make_page(stub={"id": "tt0106179", "title": "The X-Files", "type": "movie"})
        page.update_provider_dropdown_model = lambda: None
        page.provider_dropdown.set_model(Gtk.StringList.new(["All Providers", "GGplay"]))
        page.provider_dropdown.set_selected(1)
        page._fetching_streams = False

        with patch.object(page, "update_quality_dropdown"), \
             patch("src.window.GLib.idle_add") as idle_add:
            page._fallback_to_all_providers()

        self.assertEqual(page.provider_dropdown.get_selected(), 0)
        idle_add.assert_called_once_with(page._refetch_after_provider_fallback)

        with patch.object(MovieDetailsPage, "fetch_torrents_async") as fetch_streams:
            page._refetch_after_provider_fallback()
        fetch_streams.assert_called_once_with(force=True)

    def test_metadata_refresh_keeps_user_selected_episode(self):
        from src import database
        from src.window import MovieDetailsPage

        page = self._make_page()
        database.save_continue_watching({
            "id": "tt0106179",
            "title": "The X-Files",
            "type": "series",
            "season": 1,
            "episode": 3,
            "position": 600.0,
            "duration": 2700.0,
        })
        page._user_selected_episode = True
        page.selected_season = 1
        page.selected_episode = 1
        page.selected_video = VIDEOS[0]
        page._preferred_series_season = 1
        page._preferred_series_episode = 1
        page._suppress_stream_reload = True

        page.build_ui(dict(SERIES_DETAILS), is_refresh=True)

        self.assertEqual(page.selected_episode, 1)
        self.assertEqual(page.episode_dropdown.get_selected(), 0)

    def test_metadata_refresh_restores_resume_without_user_selection(self):
        from src import database
        from src.window import MovieDetailsPage

        page = self._make_page()
        database.save_continue_watching({
            "id": "tt0106179",
            "title": "The X-Files",
            "type": "series",
            "season": 1,
            "episode": 3,
            "position": 600.0,
            "duration": 2700.0,
        })
        page.selected_season = 1
        page.selected_episode = 1
        page.selected_video = VIDEOS[0]
        page._preferred_series_season = 1
        page._preferred_series_episode = 1
        page._suppress_stream_reload = True

        with patch.object(MovieDetailsPage, "fetch_torrents_async"):
            page.build_ui(dict(SERIES_DETAILS), is_refresh=True)

        self.assertEqual(page.selected_episode, 3)

    def test_episode_mismatch_schedules_refetch_for_active_episode(self):
        from src.window import MovieDetailsPage

        page = self._make_page()
        page.update_provider_dropdown_model = lambda: None
        page.source_idx = 0
        page._fetching_streams = False
        page.selected_season = 1
        page.selected_episode = 1
        page.selected_video = VIDEOS[0]
        page._stream_item_key = "tt0106179:1:3_1_3"
        page.torrents = [{
            "title": "The.X-Files.S01E03.Squeeze.1080p",
            "stream_title": "1080p",
            "is_http": True,
            "addon_names": ["Provider"],
            "url": "https://provider.example/stream",
        }]

        with patch("src.window.GLib.idle_add") as idle_add:
            page.update_quality_dropdown()

        idle_add.assert_any_call(page._refetch_for_selected_episode)
        self.assertEqual(page.current_t_list, [])
        self.assertEqual(
            page.file_dropdown.get_model().get_string(0),
            "No streams available for selected episode",
        )

        with patch.object(MovieDetailsPage, "fetch_torrents_async") as fetch_streams:
            page._refetch_for_selected_episode()
        fetch_streams.assert_called_once_with(force=False)

        page._stream_item_key = "tt0106179:1:1_1_1"
        with patch.object(MovieDetailsPage, "fetch_torrents_async") as fetch_streams:
            page._refetch_for_selected_episode()
        fetch_streams.assert_not_called()

    def test_clear_stream_url_cache_drops_negative_entries(self):
        from src import api

        url = "https://providers.test/stream/series/tt0106179:1:1.json"
        api._save_cached_stream_url(url, [], 600)
        self.assertEqual(api._get_cached_stream_url(url), [])

        api.clear_stream_url_cache()

        self.assertIsNone(api._get_cached_stream_url(url))

    def test_clear_provider_cooldown_releases_host(self):
        from src import api

        manifest = "https://provider.test/manifest.json"
        api.set_provider_cooldown(manifest, 300, reason="test")
        self.assertTrue(api.is_provider_in_cooldown(manifest))

        api.clear_provider_cooldown()

        self.assertFalse(api.is_provider_in_cooldown(manifest))

    def test_provider_dropdown_lists_results_and_omits_empty_providers(self):
        from src import api, database

        addons = [
            {
                "id": "test.online",
                "name": "OnlineProvider",
                "manifest_url": "https://online.provider/manifest.json",
                "resources": ["stream"],
                "types": ["movie"],
                "catalogs": [],
            },
            {
                "id": "test.offline",
                "name": "OfflineProvider",
                "manifest_url": "https://offline.provider/manifest.json",
                "resources": ["stream"],
                "types": ["movie"],
                "catalogs": [],
            },
            {
                "id": "test.cooldown",
                "name": "CooldownProvider",
                "manifest_url": "https://cooldown.provider/manifest.json",
                "resources": ["stream"],
                "types": ["movie"],
                "catalogs": [],
            },
        ]
        for addon in addons:
            database.add_addon(dict(addon))
        api.set_addon_online_status(addons[1]["manifest_url"], False)
        api.set_provider_cooldown(addons[2]["manifest_url"], 300, reason="test")

        page = self._make_page(stub={"id": "tt0106179", "title": "The X-Files", "type": "movie"})
        page.torrents = [{
            "title": "The.X-Files.1080p",
            "is_http": True,
            "addon_names": ["OnlineProvider", "OfflineProvider", "CachedOnlyProvider"],
            "url": "https://online.provider/stream",
        }]

        page.update_provider_dropdown_model()

        model = page.provider_dropdown.get_model()
        strings = [model.get_string(i) for i in range(model.get_n_items())]
        self.assertEqual(strings, ["All Providers", "CachedOnlyProvider", "OfflineProvider", "OnlineProvider"])

    def test_source_toggle_fetches_torrents_when_none_loaded(self):
        page = self._make_page(stub={"id": "tt0106179", "title": "The X-Files", "type": "movie"})
        page.torrents = [{
            "title": "Direct stream",
            "is_http": True,
            "addon_names": ["DirectOnly"],
            "url": "https://direct.example/stream.m3u8",
        }]
        page._fetching_streams = False
        page.source_idx = 0

        with patch.object(page, "fetch_torrents_async") as fetch_streams:
            page.source_torrent_btn.set_active(True)

        self.assertEqual(page.source_idx, 2)
        fetch_streams.assert_any_call(force=False, source_scope_override="torrent")

    def test_source_toggle_fetches_direct_when_none_loaded(self):
        page = self._make_page(stub={"id": "tt0106179", "title": "The X-Files", "type": "movie"})
        page.torrents = [{
            "title": "Torrent stream",
            "is_http": False,
            "infoHash": "a" * 40,
            "addon_names": ["TorrentOnly"],
        }]
        page._fetching_streams = False
        page.source_idx = 0

        with patch.object(page, "fetch_torrents_async") as fetch_streams:
            page.source_direct_btn.set_active(True)

        self.assertEqual(page.source_idx, 1)
        fetch_streams.assert_any_call(force=False, source_scope_override="direct")

    def test_source_toggle_does_not_fetch_when_source_loaded(self):
        page = self._make_page(stub={"id": "tt0106179", "title": "The X-Files", "type": "movie"})
        page.torrents = [{
            "title": "Torrent stream",
            "is_http": False,
            "infoHash": "b" * 40,
            "addon_names": ["TorrentOnly"],
        }]
        page._fetching_streams = False
        page.source_idx = 0

        with patch.object(page, "fetch_torrents_async") as fetch_streams:
            page.source_torrent_btn.set_active(True)

        self.assertEqual(page.source_idx, 2)
        fetch_streams.assert_not_called()

    def test_background_refresh_fetches_missing_other_source(self):
        page = self._make_page(stub={"id": "tt0106179", "title": "The X-Files", "type": "movie"})
        page.source_idx = 1
        page.torrents = [{
            "title": "Direct stream",
            "is_http": True,
            "addon_names": ["DirectOnly"],
            "url": "https://direct.example/stream.m3u8",
        }]
        page._stream_item_key = "tt0106179_None_None"
        page._fetching_streams = False

        with patch("src.window.GLib.timeout_add") as timeout_add:
            page._refresh_other_source_in_background("tt0106179_None_None")

        timeout_add.assert_called_once()
        _, run_refresh = timeout_add.call_args.args
        with patch.object(page, "fetch_torrents_async") as fetch_streams:
            run_refresh()
        fetch_streams.assert_called_once_with(
            force=False, source_scope_override="torrent", background=True
        )

    def test_background_refresh_skips_when_other_source_loaded(self):
        page = self._make_page(stub={"id": "tt0106179", "title": "The X-Files", "type": "movie"})
        page.source_idx = 1
        page.torrents = [
            {"title": "Direct", "is_http": True, "url": "https://direct.example/stream.m3u8"},
            {"title": "Torrent", "is_http": False, "infoHash": "c" * 40},
        ]
        page._stream_item_key = "tt0106179_None_None"
        page._fetching_streams = False

        with patch("src.window.GLib.timeout_add") as timeout_add:
            page._refresh_other_source_in_background("tt0106179_None_None")

        timeout_add.assert_not_called()

    def test_scoped_fetch_caches_and_returns_both_source_categories(self):
        from src import api

        addon = {
            "name": "Mixed Provider",
            "manifest_url": "https://mixed.test/manifest.json",
            "types": ["movie"],
            "resources": [{"name": "stream", "types": ["movie"], "idPrefixes": ["tt"]}],
            "idPrefixes": ["tt"],
            "enabled": True,
            "streams_enabled": True,
        }
        raw_streams = [
            {"name": "Mixed", "title": "Movie 1080p", "url": "https://cdn.example/movie.m3u8"},
            {"name": "Mixed", "title": "Movie 720p", "infoHash": "d" * 40},
        ]
        saved_full = {}

        def fake_get_cached(cache_key, max_age_hours=24, return_age=False):
            return (None, None) if return_age else None

        def fake_save_full(cache_key, direct_key, torrent_key, streams, started_at=None, abort_event=None):
            saved_full[cache_key] = (direct_key, torrent_key, list(streams))
            return list(streams)

        with patch("src.database.get_addons", return_value=[addon]), \
             patch("src.database.get_cached_streams", side_effect=fake_get_cached), \
             patch("src.database.save_cached_streams_full", side_effect=fake_save_full), \
             patch("src.database.save_cached_streams_partial") as save_partial, \
             patch("src.api._request_addon_streams", return_value=raw_streams), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.tmdb_helper.resolve_all_provider_ids", return_value=[]):
            streams = api.get_torrents_streamed(
                "tt4242424", "movie", force_refresh=True, source_scope="direct"
            )

        self.assertTrue(any(s.get("is_http") for s in streams), "direct streams must be kept")
        self.assertTrue(any(not s.get("is_http") for s in streams), "torrent streams must not be dropped")
        save_partial.assert_not_called()
        self.assertEqual(len(saved_full), 1)
        cache_key, (direct_key, torrent_key, cached_streams) = next(iter(saved_full.items()))
        self.assertTrue(direct_key.endswith(":source:direct"))
        self.assertTrue(torrent_key.endswith(":source:torrent"))
        self.assertEqual(len(cached_streams), 2)


if __name__ == "__main__":
    unittest.main()
