"""Preferences registry (src/app_prefs.py) and the behaviour it controls.

Every default must reproduce the behaviour from before the value became a
preference; changed values must reach the code that used to hard-code them.
"""
import json
import os
import shutil
import time
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

_schema_dir = tempfile.TemporaryDirectory()
_schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if _schema_path.exists():
    _dest = Path(_schema_dir.name) / _schema_path.name
    _dest.write_text(_schema_path.read_text())
    subprocess.run(["glib-compile-schemas", _schema_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = _schema_dir.name

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio

_res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if _res_file.exists():
    try:
        Gio.resources_register(Gio.Resource.load(str(_res_file)))
    except Exception:
        pass

from src import app_prefs, database, player, window
from src.window import PopcornBoxWindow


class _TempDbCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.patch_db = patch.object(database, "DB_FILE", Path(self.temp_dir) / "data.json")
        self.patch_db.start()
        database._json_cache = None
        database._json_cache_valid = False
        database._ensure_db()

    def tearDown(self):
        self.patch_db.stop()
        database.reset_json_cache()
        shutil.rmtree(self.temp_dir, ignore_errors=True)


class TestSearchPeopleToggle(_TempDbCase):
    def _host(self):
        from gi.repository import Gtk
        from src.window_discover_filters import DiscoverFiltersMixin
        from src.window_discover_search import DiscoverResultsSearchMixin
        from src.window_unique import UniqueViewMixin
        from src.window_unique_batches import UniqueBatchesMixin

        class Host(DiscoverFiltersMixin, DiscoverResultsSearchMixin, UniqueViewMixin, UniqueBatchesMixin):
            pass

        host = Host()
        host.unique_request_id = 1
        host.unique_flowbox = Gtk.FlowBox()
        host._update_flowbox_empty_state = MagicMock()
        box = Gtk.Box()
        holder = Gtk.Overlay()
        host.discover_search_entry = Gtk.SearchEntry()
        holder.set_child(host.discover_search_entry)
        box.append(holder)
        host._add_search_people_toggle()
        self.assertIs(holder.get_next_sibling(), host.search_people_btn)
        return host

    def test_people_search_can_be_turned_off(self):
        from src.movie_widget import MovieWidget
        host = self._host()
        self.assertTrue(app_prefs.get("search_people"))
        self.assertTrue(host.search_people_btn.get_active())
        person = MovieWidget({"id": "person:1", "person_id": 1, "type": "person",
                              "name": "Keanu Reeves", "title": "Keanu Reeves"}, MagicMock())
        person._is_person_search_card = True
        title = MovieWidget({"id": "tt1", "type": "movie", "title": "John Wick"}, MagicMock())
        host.unique_flowbox.append(person)
        host.unique_flowbox.append(title)

        with patch("src.window_unique._extract_active_discover_query", return_value="keanu"), \
                patch("src.window_unique_batches._extract_active_discover_query", return_value="keanu"), \
                patch("src.window_discover_search._extract_active_discover_query", return_value="keanu"), \
                patch("threading.Thread") as thread:
            host.search_people_btn.set_active(False)
            self.assertFalse(app_prefs.get("search_people"))
            cards = []
            child = host.unique_flowbox.get_first_child()
            while child is not None:
                cards.append(child.get_child())
                child = child.get_next_sibling()
            self.assertEqual(cards, [title])
            # Off: a search starts no person lookup, and late answers are dropped.
            host._start_person_card_search("keanu")
            thread.assert_not_called()
            self.assertFalse(host._add_person_search_cards(
                [{"id": "person:2", "type": "person", "title": "Keanu"}], 1, "keanu"))
            self.assertIs(host.unique_flowbox.get_first_child().get_child(), title)
            # On again: the current search looks the people up.
            host.search_people_btn.set_active(True)
            self.assertTrue(app_prefs.get("search_people"))
            thread.assert_called_once()


class TestRegistry(_TempDbCase):
    def test_defaults_match_historic_constants(self):
        self.assertEqual(app_prefs.quality_order(), ["1080p", "720p", "More", "4K"])
        self.assertEqual(app_prefs.get("stream_healthy_seed_threshold"), 50)
        self.assertEqual(app_prefs.get("stream_preferred_max_size_gb"), 4.0)
        # Finished torrents and stream downloads are kept for a week.
        self.assertEqual(app_prefs.get("torrent_exit_cleanup"), app_prefs.EXIT_CLEANUP_KEEP_ALL)
        self.assertEqual(app_prefs.get("torrent_keep_days"), 7)
        # Kept downloads may use up to 10% of the drive, and 5 GB of it stays free.
        self.assertEqual(app_prefs.get("torrent_storage_limit"), app_prefs.STORAGE_LIMIT_PERCENT)
        self.assertEqual(app_prefs.get("torrent_storage_limit_gb"), 10)
        self.assertEqual(app_prefs.get("torrent_storage_limit_percent"), 10)
        self.assertEqual(app_prefs.get("torrent_keep_free_gb"), 5)
        self.assertTrue(app_prefs.get("subtitles_enabled"))
        self.assertEqual(app_prefs.get("torrent_background_limit_kbps") * 1024, 2 * 1024 * 1024)
        self.assertEqual(app_prefs.get("stream_loading_timeout_seconds"), window.STREAM_LOADING_TIMEOUT_SECONDS)
        self.assertEqual(app_prefs.get("torrent_loading_timeout_seconds"), window.TORRENT_LOADING_TIMEOUT_SECONDS)
        self.assertEqual(app_prefs.get("resume_min_position_seconds"), window.RESUME_MIN_POSITION_SECONDS)
        self.assertEqual(app_prefs.get("torrent_metadata_timeout_seconds"), player.TORRENT_METADATA_TIMEOUT_SECONDS)
        self.assertEqual(app_prefs.get("torrent_buffer_stall_timeout_seconds"), player.TORRENT_BUFFER_STALL_TIMEOUT_SECONDS)
        self.assertEqual(app_prefs.get("history_limit"), database.HISTORY_LIMIT)
        self.assertEqual(app_prefs.get("disk_cache_max_mb") * 1024 * 1024, 1024 * 1024 * 1024)
        self.assertEqual(app_prefs.get("tmdb_watch_region"), "IN")
        self.assertTrue(app_prefs.get("subtitles_auto_download"))
        self.assertEqual(app_prefs.get("subtitles_download_count"), 3)

    def test_bad_stored_values_fall_back_or_clamp(self):
        database.set_setting("stream_prefer_direct", "yes")
        database.set_setting("torrent_exit_cleanup", "bogus")
        database.set_setting("stream_healthy_seed_threshold", 10**9)
        database.set_setting("stream_quality_order", ["4K", "4K", "junk"])
        self.assertTrue(app_prefs.get("stream_prefer_direct"))
        self.assertEqual(app_prefs.get("torrent_exit_cleanup"), app_prefs.EXIT_CLEANUP_KEEP_ALL)
        self.assertEqual(app_prefs.get("stream_healthy_seed_threshold"), 1000)
        self.assertEqual(app_prefs.quality_order(), ["4K", "1080p", "720p", "More"])

    def test_reset_restores_defaults(self):
        app_prefs.set("history_limit", 500)
        app_prefs.set("stream_quality_order", ["4K", "720p"])
        app_prefs.reset(["history_limit", "stream_quality_order"])
        self.assertTrue(app_prefs.is_default("history_limit"))
        self.assertEqual(app_prefs.quality_order(), list(app_prefs.QUALITY_TIERS))

    def test_every_page_key_has_a_ui_title(self):
        for key, pref in app_prefs.PREFS.items():
            if pref.kind != "list":
                self.assertTrue(pref.title, key)


class TestStreamRanking(_TempDbCase):
    def test_custom_quality_order_moves_tiers(self):
        app_prefs.set("stream_quality_order", ["4K", "1080p", "720p", "More"])
        self.assertEqual(window.get_stream_priority_tier({"quality": "4K", "url": "https://a/b.mkv"}), 120)
        self.assertEqual(window.get_stream_priority_tier({"quality": "1080p", "url": "https://a/b.mkv"}), 100)
        self.assertEqual(window.get_stream_priority_tier({"quality": "4K", "seeders": 100, "magnet": "magnet:?xt=urn:btih:1"}), 110)

    def test_prefer_direct_off_puts_direct_with_healthy_torrents(self):
        app_prefs.set("stream_prefer_direct", False)
        direct = {"quality": "1080p", "url": "https://a/b.mkv"}
        torrent = {"quality": "1080p", "seeders": 100, "magnet": "magnet:?xt=urn:btih:1"}
        self.assertEqual(window.get_stream_priority_tier(direct), window.get_stream_priority_tier(torrent))

    def test_seed_threshold(self):
        torrent = {"quality": "1080p", "seeders": 30, "magnet": "magnet:?xt=urn:btih:1"}
        self.assertEqual(window.get_stream_priority_tier(torrent), 40)
        app_prefs.set("stream_healthy_seed_threshold", 20)
        self.assertEqual(window.get_stream_priority_tier(torrent), 110)

    def test_preferred_max_size(self):
        small = {"quality": "1080p", "url": "https://a/s.mkv", "size_gb": 2.0}
        big = {"quality": "1080p", "url": "https://a/b.mkv", "size_gb": 6.0}
        ranked = sorted([big, small], key=window.stream_sort_key_all, reverse=True)
        self.assertIs(ranked[0], small)
        app_prefs.set("stream_preferred_max_size_gb", 0)
        ranked = sorted([small, big], key=window.stream_sort_key_all, reverse=True)
        self.assertIs(ranked[0], big)  # no size preference: larger file wins the size tiebreak

    def test_addon_priority_only_when_enabled(self):
        addons = [
            {"name": "Alpha", "manifest_url": "https://alpha/manifest.json"},
            {"name": "Beta", "manifest_url": "https://beta/manifest.json"},
        ]
        # Same resolution: Beta's larger file wins until addon priority is on.
        a = {"quality": "1080p", "url": "https://a/x.mkv", "addon_name": "Alpha", "size_gb": 1.0}
        b = {"quality": "1080p", "url": "https://b/x.mkv", "addon_name": "Beta", "size_gb": 2.0}
        a_720 = dict(a, quality="720p", url="https://a/720.mkv")
        app_prefs.set("addon_priority_order", ["https://alpha/manifest.json", "https://beta/manifest.json"])
        with patch("src.database.get_addons", return_value=addons):
            self.assertIs(sorted([a, b], key=window.stream_sort_key_all, reverse=True)[0], b)
            app_prefs.set("stream_sort_by_addon_priority", True)
            self.assertIs(sorted([b, a], key=window.stream_sort_key_all, reverse=True)[0], a)
            # Addon priority never beats the preferred resolution.
            self.assertIs(sorted([a_720, b], key=window.stream_sort_key_all, reverse=True)[0], b)


class TestExitCleanupPolicy(_TempDbCase):
    def setUp(self):
        super().setUp()
        self.orig_base = player.DOWNLOAD_BASE
        player.DOWNLOAD_BASE = os.path.join(self.temp_dir, "torrents")
        for h in ("donehash", "partialhash"):
            os.makedirs(os.path.join(player.DOWNLOAD_BASE, h))
        database.add_download("donehash", "Done", "magnet:?xt=urn:btih:donehash")
        database.set_download_finished("donehash", True)
        database.add_download("partialhash", "Partial", "magnet:?xt=urn:btih:partialhash")
        player._cleanup_performed = False
        # The storage limit depends on the test machine's disk; off here
        # (tests/test_torrent_pruning.py covers it).
        app_prefs.set("torrent_storage_limit", app_prefs.STORAGE_LIMIT_OFF)
        app_prefs.set("torrent_keep_free_gb", 0)

    def tearDown(self):
        player.DOWNLOAD_BASE = self.orig_base
        player._cleanup_performed = False
        super().tearDown()

    def _run_cleanup(self):
        # Only the DOWNLOAD_BASE override: never touch the real torrent dirs.
        with patch("src.player.database._is_testing", return_value=False), \
             patch("src.player.os.path.expanduser", return_value=player.DOWNLOAD_BASE), \
             patch.dict(os.environ, {"XDG_DATA_HOME": self.temp_dir}), \
             patch("src.database.clear_all_cached_streams_async"):
            player.cleanup_torrents_and_cache_on_exit()

    def test_stream_downloads_stay_listed_under_every_policy(self):
        for policy in (app_prefs.EXIT_CLEANUP_DELETE_ALL, app_prefs.EXIT_CLEANUP_KEEP_COMPLETED):
            database.add_download("http_abc", "Stream", is_http=True, url="https://x/v.mkv",
                                  file_path=os.path.join(self.temp_dir, "v.mkv"), status="paused")
            app_prefs.set("torrent_exit_cleanup", policy)
            player._cleanup_performed = False
            self._run_cleanup()
            hashes = [d["info_hash"] for d in database.get_downloads()]
            self.assertIn("http_abc", hashes, policy)

    def test_keep_completed_expires_old_downloads(self):
        app_prefs.set("torrent_exit_cleanup", app_prefs.EXIT_CLEANUP_KEEP_COMPLETED)
        app_prefs.set("torrent_keep_days", 7)
        db = database._read_db()
        for d in db["downloads"]:
            if d["info_hash"] == "donehash":
                d["finished_at"] = time.time() - 8 * 86400
        database._write_db(db)
        self._run_cleanup()
        self.assertEqual(os.listdir(player.DOWNLOAD_BASE), [])
        self.assertEqual(database.get_downloads(), [])

    def test_keep_all_keeps_data_and_records(self):
        app_prefs.set("torrent_exit_cleanup", app_prefs.EXIT_CLEANUP_KEEP_ALL)
        self._run_cleanup()
        self.assertEqual(sorted(os.listdir(player.DOWNLOAD_BASE)), ["donehash", "partialhash"])
        self.assertEqual(len(database.get_downloads()), 2)

    def test_keep_completed_drops_only_partial(self):
        app_prefs.set("torrent_exit_cleanup", app_prefs.EXIT_CLEANUP_KEEP_COMPLETED)
        self._run_cleanup()
        self.assertEqual(os.listdir(player.DOWNLOAD_BASE), ["donehash"])
        self.assertEqual([d["info_hash"] for d in database.get_downloads()], ["donehash"])

    def test_default_keeps_downloads_for_expiry_limits(self):
        # Default: both completed and in-progress downloads survive exit so
        # startup resumes them and preferences expiry limits manage cleanup.
        self._run_cleanup()
        self.assertEqual(sorted(os.listdir(player.DOWNLOAD_BASE)), ["donehash", "partialhash"])
        self.assertEqual({d["info_hash"] for d in database.get_downloads()}, {"donehash", "partialhash"})

    def test_keep_completed_marks_finished_live_engine_before_stopping(self):
        app_prefs.set("torrent_exit_cleanup", app_prefs.EXIT_CLEANUP_KEEP_COMPLETED)
        mock_engine = MagicMock()
        mock_engine.is_alive.return_value = True
        mock_engine.stats.return_value = {
            "progress": 1.0,
            "filePath": "Movie.mkv",
            "totalLength": 1024,
            "downloaded": 1024,
        }
        mock_engine.target = {"index": 0, "path": "Movie.mkv", "size": 1024}
        mock_engine._target_downloaded.return_value = 1024
        with player._engines_lock:
            player._engines["partialhash"] = mock_engine
        try:
            self._run_cleanup()
        finally:
            with player._engines_lock:
                player._engines.clear()
        self.assertEqual(sorted(os.listdir(player.DOWNLOAD_BASE)), ["donehash", "partialhash"])
        self.assertEqual({d["info_hash"] for d in database.get_downloads()}, {"donehash", "partialhash"})

    def test_delete_all_drops_every_torrent(self):
        app_prefs.set("torrent_exit_cleanup", app_prefs.EXIT_CLEANUP_DELETE_ALL)
        self._run_cleanup()
        self.assertEqual(os.listdir(player.DOWNLOAD_BASE), [])
        self.assertEqual(database.get_downloads(), [])


class TestHistoryLimit(_TempDbCase):
    def test_history_cap_follows_preference(self):
        app_prefs.set("history_limit", 10)
        for i in range(15):
            database.add_history({"id": f"tt{i:07d}", "name": str(i)}, sync_to_remote=False)
        self.assertEqual(len(database.get_history()), 10)


class TestCatalogOrder(_TempDbCase):
    ADDONS = [
        {"name": "Alpha", "manifest_url": "https://alpha/manifest.json", "enabled": True,
         "catalogs_enabled": True, "resources": ["catalog"],
         "catalogs": [{"id": "top", "name": "Top", "type": "movie"}]},
        {"name": "Beta", "manifest_url": "https://beta/manifest.json", "enabled": True,
         "catalogs_enabled": True, "resources": ["catalog"],
         "catalogs": [{"id": "top", "name": "Top", "type": "movie"}]},
    ]

    def _rows(self, media_type="all", is_home=False):
        win = PopcornBoxWindow.__new__(PopcornBoxWindow)
        win._discover_catalog_list_cache = {}
        win.current_sort = "Popular"
        win.current_year = win.current_genre = win.current_language = None
        with patch("src.database.get_addons", return_value=self.ADDONS), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.get_addon_catalogs", side_effect=lambda a, **_k: a["catalogs"]), \
             patch("src.api.is_catalog_browsable", return_value=True):
            rows = PopcornBoxWindow._get_discover_catalog_list(
                win, filter_media_type=media_type, is_home=is_home)
        return [r["manifest_url"] for r in rows if r.get("catalog_id") == "top"]

    def test_default_then_addon_priority_then_hidden(self):
        self.assertEqual(self._rows(), ["https://alpha/manifest.json", "https://beta/manifest.json"])
        app_prefs.set("addon_priority_order", ["https://beta/manifest.json"])
        self.assertEqual(self._rows(), ["https://beta/manifest.json", "https://alpha/manifest.json"])
        app_prefs.set("hidden_catalogs", [app_prefs.catalog_row_key("https://beta/manifest.json", "top", "movie")])
        self.assertEqual(self._rows(), ["https://alpha/manifest.json"])

    def test_a_picked_type_with_only_hidden_catalogs_lists_them(self):
        """"TV Channels" was empty with every channel catalog hidden."""
        beta, alpha = "https://beta/manifest.json", "https://alpha/manifest.json"
        app_prefs.set("hidden_catalogs", [app_prefs.catalog_row_key(beta, "top", "movie")])
        self.assertEqual(self._rows("movie"), [alpha])
        app_prefs.set("hidden_catalogs", [app_prefs.catalog_row_key(u, "top", "movie") for u in (alpha, beta)])
        self.assertEqual(self._rows(), [])
        self.assertEqual(self._rows("movie", is_home=True), [])
        self.assertEqual(self._rows("movie"), [alpha, beta])

    def test_explicit_catalog_order_wins(self):
        app_prefs.set("addon_priority_order", ["https://alpha/manifest.json"])
        app_prefs.set("catalog_order", [
            app_prefs.catalog_row_key("https://beta/manifest.json", "top", "movie"),
            app_prefs.catalog_row_key("https://alpha/manifest.json", "top", "movie"),
        ])
        self.assertEqual(self._rows(), ["https://beta/manifest.json", "https://alpha/manifest.json"])

    def test_special_rows_keep_leading_under_user_order(self):
        from src.window_discover import user_catalog_rankers
        alpha = {"manifest_url": "https://alpha/manifest.json", "catalog_id": "top", "raw_type": "movie"}
        beta = {"manifest_url": "https://beta/manifest.json", "catalog_id": "top", "raw_type": "movie"}
        genre_cache = {"_source": "genre_cache", "manifest_url": "local://genre", "catalog_id": "g"}
        country = {"_source": "tmdb_country", "manifest_url": "builtin://x", "catalog_id": "c"}

        def ordered():
            hidden, cat_rank, addon_rank = user_catalog_rankers()
            rows = [r for r in (alpha, beta, genre_cache, country) if not hidden(r)]
            return [r["catalog_id"] if r.get("_source") else r["manifest_url"]
                    for r in sorted(rows, key=lambda r: (cat_rank(r), addon_rank(r)))]

        # Defaults: every user term is constant, so the incoming order is kept.
        self.assertEqual(ordered(), ["https://alpha/manifest.json", "https://beta/manifest.json", "g", "c"])
        app_prefs.set("addon_priority_order", ["https://beta/manifest.json"])
        self.assertEqual(ordered()[:2], ["g", "c"])
        app_prefs.set("catalog_order", [app_prefs.catalog_row_key("https://beta/manifest.json", "top", "movie")])
        self.assertEqual(ordered(), ["g", "c", "https://beta/manifest.json", "https://alpha/manifest.json"])
        # Special rows can never be hidden by a catalog key.
        app_prefs.set("hidden_catalogs", [app_prefs.catalog_row_key("local://genre", "g", None)])
        self.assertIn("g", ordered())


class TestRealProfileIsolation(unittest.TestCase):
    def test_reads_ignore_real_profile_in_tests(self):
        real = Path.home() / ".var/app/io.github.fastrizwaan.PopcornBox/data/popcorn-box/config/data.json"
        with patch.object(database, "DB_FILE", real), \
             patch("src.database.get_setting", return_value=["4K"]) as get_setting:
            self.assertEqual(app_prefs.quality_order(), list(app_prefs.QUALITY_TIERS))
            get_setting.assert_not_called()


class TestSubtitlePreferences(_TempDbCase):
    EMBEDDED = [
        {"type": "video", "id": 1, "external": False},
        {"type": "sub", "id": 3, "lang": "eng", "title": "English", "external": False},
    ]

    def _win(self, tracks):
        win = MagicMock()
        win._is_playing_trailer.return_value = False
        win._user_selected_subtitle = False
        win._subtitles_configured_for_file = False
        win._mpv_file_loaded = True
        win._extracted_hls_subtitles = None
        win._hls_prep_url = None
        win._get_saved_subtitle_preference.return_value = None
        win._get_saved_external_subtitle.return_value = None
        win._pending_subtitle_request = {"imdb_id": "tt1234567", "media_type": "movie",
                                         "season": None, "episode": None,
                                         "stream_subtitles": None, "stream_title": "Test"}
        win.mpv.idle_active = False
        win.mpv.track_list = tracks
        return win

    def _run(self, win):
        with patch("src.api.find_best_subtitle_track",
                   side_effect=lambda tracks, **_k: next((t for t in tracks if t.get("type") == "sub"), None)):
            PopcornBoxWindow._check_and_configure_subtitles(win)

    def test_default_uses_embedded_track(self):
        win = self._win(self.EMBEDDED)
        self._run(win)
        self.assertEqual(win.mpv.sid, 3)
        win.fetch_and_add_subtitles.assert_not_called()

    def test_auto_download_off_skips_fetch(self):
        app_prefs.set("subtitles_auto_download", False)
        win = self._win([{"type": "video", "id": 1, "external": False}])
        self._run(win)
        win.fetch_and_add_subtitles.assert_not_called()
        self.assertIsNone(win._pending_subtitle_request)

    def test_auto_download_off_still_uses_embedded(self):
        app_prefs.set("subtitles_auto_download", False)
        app_prefs.set("subtitles_prefer_embedded", False)
        win = self._win(self.EMBEDDED)
        self._run(win)
        self.assertEqual(win.mpv.sid, 3)
        win.fetch_and_add_subtitles.assert_not_called()

    def test_prefer_embedded_off_downloads(self):
        app_prefs.set("subtitles_prefer_embedded", False)
        win = self._win(self.EMBEDDED)
        self._run(win)
        win.fetch_and_add_subtitles.assert_called_once()


class TestAppearancePreferences(_TempDbCase):
    def test_default_home_layout(self):
        from src import appearance
        # Large portrait posters with labels hidden; Continue Watching wide.
        self.assertEqual(appearance.card_metrics(), (150, 225, 225, False, False))
        self.assertEqual(appearance.cw_card_metrics()[:4], (245, 138, 138, True))
        self.assertIsNone(appearance.accent())
        css = appearance.build_css()
        self.assertIn(".pt-card-poster, .pt-card-sheen { border-radius: 8px; }", css)
        self.assertNotIn("--accent-bg-color", css)
        self.assertTrue(app_prefs.get("home_show_catalog_type"))
        self.assertFalse(app_prefs.get("poster_title_only"))
        self.assertEqual(app_prefs.get("poster_depth_effect"), "none")
        self.assertEqual(app_prefs.get("poster_hover_effect"), "zoom")
        self.assertTrue(app_prefs.get("home_show_hero"))
        self.assertTrue(app_prefs.get("home_hide_unreleased"))
        self.assertTrue(app_prefs.get("poster_title_image"))
        self.assertTrue(app_prefs.get("poster_text_title"))
        self.assertFalse(app_prefs.get("poster_landscape"))
        self.assertFalse(app_prefs.get("poster_hover_play"))
        self.assertFalse(app_prefs.get("poster_card_tooltips"))
        self.assertTrue(app_prefs.get("poster_card_auto"))

    def test_theme_and_custom_color(self):
        from src import appearance
        app_prefs.set("appearance_theme", "amber")
        self.assertEqual(appearance.accent(), ("#FB8C00", "#FFFFFF"))
        self.assertIn("--accent-bg-color: #FB8C00", appearance.build_css())
        app_prefs.set("appearance_custom_color", "fafafa")
        app_prefs.set("appearance_theme", "custom")
        self.assertEqual(appearance.accent(), ("#FAFAFA", "#111111"))
        app_prefs.set("appearance_custom_color", "not a colour")
        self.assertEqual(appearance.accent()[0], appearance.DEFAULT_ACCENT)

    def test_card_metrics_follow_style(self):
        from src import appearance
        app_prefs.set("poster_card_width", 104)
        app_prefs.set("poster_labels_movie", "artwork")
        self.assertEqual(appearance.card_metrics(), (104, 156, 156, False, False))
        app_prefs.set("poster_landscape", True)
        width, height, _card_h, landscape, _labels = appearance.card_metrics()
        self.assertTrue(landscape)
        self.assertEqual((width, height), (170, 96))
        # Continue Watching keeps portrait posters.
        self.assertEqual(appearance.card_metrics(landscape_ok=False)[:2], (104, 156))
        app_prefs.set("poster_card_radius", 16)
        self.assertIn("border-radius: 16px", appearance.build_css())

    def test_huge_width_preset(self):
        from src import appearance
        self.assertIn(200, [px for _n, px in appearance.WIDTH_PRESETS])
        app_prefs.set("poster_card_auto", False)
        app_prefs.set("poster_card_width", 200)
        app_prefs.set("poster_labels_movie", "artwork")
        self.assertEqual(appearance.card_metrics(), (200, 300, 300, False, False))

    def test_auto_width_presets_stay_apart(self):
        from src import appearance
        presets = [px for _n, px in appearance.WIDTH_PRESETS]
        for vp_w in (900, 1280, 1440, 1920, 2560):
            widths = [appearance.auto_card_metrics(vp_w, px)[0] for px in presets]
            # Bigger presets never get smaller cards ...
            self.assertEqual(widths, sorted(widths))
            # ... and Huge no longer rounds to the same size as Extra Large.
            self.assertGreater(widths[-1], widths[-2])
        # Wide enough windows tell every preset apart.
        for vp_w in (1600, 1920):
            widths = [appearance.auto_card_metrics(vp_w, px)[0] for px in presets]
            self.assertEqual(len(set(widths)), len(widths))

    def test_card_effects(self):
        from src import appearance, database
        prefs = app_prefs.PREFS
        for value, _label in prefs["poster_depth_effect"].choices:
            self.assertIn(value, appearance.DEPTH_EFFECTS)
        for value, _label in prefs["poster_hover_effect"].choices:
            self.assertIn(value, appearance.HOVER_EFFECTS)
        app_prefs.set("poster_depth_effect", "cinematic")
        app_prefs.set("poster_hover_effect", "tilt")
        css = appearance.build_css()
        self.assertIn(appearance.DEPTH_EFFECTS["cinematic"], css)
        self.assertIn("rotateY", css)
        # The old on/off switch maps onto the styles.
        database.set_setting("poster_depth_effect", True)
        self.assertEqual(app_prefs.get("poster_depth_effect"), "lifted")
        database.set_setting("poster_depth_effect", False)
        self.assertEqual(app_prefs.get("poster_depth_effect"), "none")

    def test_extra_large_width_preset(self):
        from src import appearance
        self.assertIn(180, [px for _n, px in appearance.WIDTH_PRESETS])
        app_prefs.set("poster_card_width", 180)
        app_prefs.set("poster_labels_movie", "full_below")
        self.assertEqual(appearance.card_metrics(), (180, 270, 315, False, True))

    def test_hidden_labels_show_on_hover(self):
        from unittest.mock import MagicMock
        from src.movie_widget import MovieWidget
        app_prefs.set("poster_labels_movie", "artwork")
        item = {"id": "tt1234567", "title": "Guarding Stars", "type": "movie",
                "year": "2026", "rating": 6.8}
        cb = MagicMock()
        card = MovieWidget(item, cb)
        # The hover layer is built on first hover; until then title and meta
        # are off the card instead of showing under it.
        self.assertIsNone(getattr(card, "_hover_layer", None))
        self.assertIsNone(card.title_label.get_parent())
        self.assertIsNone(card.meta_box.get_parent())
        self.assertIsNone(card.fav_btn)
        card._ensure_hover_layer()
        # Title and meta live in the hover layer over the poster, hidden until hover.
        self.assertIs(card.title_label.get_parent(), card._hover_layer)
        self.assertIs(card.meta_box.get_parent(), card._hover_layer)
        self.assertFalse(card._hover_layer.get_visible())
        self.assertEqual(card.rating_label.get_label(), "★ 6.8")
        self.assertTrue(card.rating_label.has_css_class("pt-card-hover-rating"))
        card._set_hover_layer(True)
        self.assertTrue(card._hover_layer.get_visible())
        self.assertEqual(card.fav_btn.get_icon_name(), "non-starred-symbolic")
        card._on_fav_clicked(card.fav_btn)
        self.assertTrue(database.is_favorite(item))
        self.assertEqual(card.fav_btn.get_icon_name(), "starred-symbolic")
        card._on_fav_clicked(card.fav_btn)
        self.assertFalse(database.is_favorite(item))
        card._on_hover_play_clicked(None)
        cb.assert_called_once_with(card.movie_data, auto_play=True)

    def test_hover_play_and_tooltips_are_opt_in(self):
        from src.movie_widget import MovieWidget
        app_prefs.set("poster_labels_movie", "artwork")
        item = {"id": "tt1234567", "title": "Guarding Stars", "type": "movie", "year": "2026"}
        card = MovieWidget(dict(item), lambda *_a, **_k: None)
        self.assertIsNone(card.hover_play_btn)
        self.assertIsNone(card.get_tooltip_text())
        app_prefs.set("poster_hover_play", True)
        app_prefs.set("poster_card_tooltips", True)
        card = MovieWidget(dict(item), lambda *_a, **_k: None)
        card._ensure_hover_layer()
        self.assertIsNotNone(card.hover_play_btn)
        self.assertIn("Guarding Stars", card.get_tooltip_text())

    def test_landscape_card_has_title_logo(self):
        from src.movie_widget import MovieWidget
        from src import title_logos
        app_prefs.set("poster_landscape", True)
        app_prefs.set("poster_labels_movie", "artwork")
        card = MovieWidget({"id": "tt1234567", "title": "Steps", "type": "movie",
                            "background": "https://x/b.jpg"}, lambda *_a, **_k: None)
        self.assertIsNotNone(card._landscape_logo)
        card._ensure_hover_layer()
        # The artwork names the title; the text title stays hidden on hover.
        self.assertFalse(card.title_label.get_visible())
        self.assertEqual(title_logos.direct_logo_urls({"id": "tt1234567", "logo": "//l/x.png"}),
                         ["https://l/x.png", "https://images.metahub.space/logo/medium/tt1234567/img"])
        self.assertEqual(title_logos.direct_logo_urls({"id": "tmdb:5"}), [])

    def test_wide_card_text_title_options(self):
        from src.movie_widget import MovieWidget
        app_prefs.set("poster_landscape", True)
        app_prefs.set("poster_labels_movie", "artwork")
        item = {"id": "tmdb:1", "title": "Chaar Yaar", "type": "movie", "background": "https://x/b.jpg"}
        cb = lambda *_a, **_k: None
        # Default: artwork first, text label waiting for "no artwork".
        card = MovieWidget(dict(item), cb)
        self.assertIsNotNone(card._landscape_logo)
        self.assertEqual(card._overlay_title_label.get_label(), "Chaar Yaar")
        self.assertFalse(card._overlay_title_label.get_visible())
        # Image titles off: the text shows straight away.
        app_prefs.set("poster_title_image", False)
        card = MovieWidget(dict(item), cb)
        self.assertIsNone(card._landscape_logo)
        self.assertTrue(card._overlay_title_label.get_visible())
        # Both off: nothing over the backdrop.
        app_prefs.set("poster_text_title", False)
        card = MovieWidget(dict(item), cb)
        self.assertIsNone(getattr(card, "_overlay_title_label", None))
        # Labels shown under the card: no duplicate text over it.
        app_prefs.set("poster_text_title", True)
        app_prefs.set("poster_title_image", True)
        app_prefs.set("poster_labels_movie", "full_below")
        card = MovieWidget(dict(item), cb)
        self.assertIsNotNone(card._landscape_logo)
        self.assertFalse(card._overlay_title_label.get_visible())

    def test_continue_watching_landscape_is_separate(self):
        from src import appearance
        from src.movie_widget import ContinueWatchingWidget
        app_prefs.set("poster_card_width", 130)
        app_prefs.set("continue_watching_landscape", False)
        app_prefs.set("poster_landscape", True)
        self.assertFalse(appearance.cw_card_metrics()[3])
        app_prefs.set("poster_landscape", False)
        app_prefs.set("continue_watching_landscape", True)
        width, height, _h, landscape, _l = appearance.cw_card_metrics()
        self.assertTrue(landscape)
        self.assertEqual((width, height), (213, 120))
        self.assertFalse(appearance.card_metrics()[3])
        card = ContinueWatchingWidget({"id": "tt1234567", "title": "X", "type": "movie",
                                       "background": "https://x/b.jpg"}, lambda *_a: None)
        self.assertTrue(card.has_css_class("landscape"))
        self.assertEqual(card._card_size, (213, 120))

    def test_title_logo_cache(self):
        from src import title_logos
        with patch.object(title_logos, "_STORE_PATH", str(Path(self.temp_dir) / "logos.json")), \
             patch.object(title_logos, "_store", None):
            key = title_logos.item_key({"id": "tmdb:5", "type": "series"})
            self.assertEqual(key, "series:tmdb:5")
            self.assertIsNone(title_logos.cached_logo(key))
            title_logos.remember_logo(key, "https://img/l.png")
            self.assertEqual(title_logos.cached_logo(key), "https://img/l.png")
            title_logos.remember_logo(key, "")
            self.assertEqual(title_logos.cached_logo(key), "")
            # "No artwork" expires so new artwork is picked up later.
            title_logos._store[key][1] -= title_logos.NEGATIVE_TTL + 1
            self.assertIsNone(title_logos.cached_logo(key))
            title_logos._save_store()
            for _ in range(50):
                if Path(title_logos._STORE_PATH).exists():
                    break
                time.sleep(0.02)
            self.assertIn(key, json.loads(Path(title_logos._STORE_PATH).read_text()))

    def test_section_spacing_follows_card_size(self):
        from src import appearance
        app_prefs.set("poster_card_width", 130)
        app_prefs.set("poster_labels_movie", "full_below")
        app_prefs.set("continue_watching_landscape", False)
        css = appearance.section_spacing_css()
        # Default reproduces style.css.
        self.assertIn(".discover-row-scroll { min-height: 250px; }", css)
        self.assertIn("margin-top: 16px", css)
        self.assertIn("font-size: 18px", css)
        app_prefs.set("poster_card_width", 104)
        app_prefs.set("continue_watching_landscape", True)
        css = appearance.section_spacing_css()
        self.assertIn(".discover-row-scroll { min-height: 211px; }", css)
        # Wide Continue Watching cards get a shorter row of their own (170x96 + labels).
        self.assertIn(".continue-watching-scroll.discover-row-scroll { min-height: 151px; }", css)
        self.assertIn("margin-top: 13px", css)
        self.assertIn("font-size: 14px", css)

    def test_visible_labels_show_two_line_title_and_hover_meta(self):
        from src.movie_widget import MovieWidget
        app_prefs.set("poster_labels_movie", "title_below")
        item = {"id": "tt1234567", "title": "The Hunger Games: The Ballad", "type": "movie",
                "year": "2023", "rating": 7.1}
        card = MovieWidget(dict(item), lambda *_a, **_k: None)
        # Under the card: the title only, centred on up to two lines.
        self.assertIs(card.title_label.get_parent(), card)
        self.assertEqual(card.title_label.get_lines(), 2)
        self.assertTrue(card.title_label.get_wrap())
        self.assertEqual(card.title_label.get_xalign(), 0.5)
        # Year and rating moved to the hover overlay, as with hidden labels.
        card._ensure_hover_layer()
        self.assertIs(card.meta_box.get_parent(), card._hover_layer)
        self.assertFalse(card._hover_layer.get_visible())
        self.assertEqual(card.rating_label.get_label(), "★ 7.1")
        card._set_hover_layer(True)
        self.assertTrue(card._hover_layer.get_visible())
        card._apply_resolved_meta(None, "2024", None, rating=8.0)
        self.assertEqual(card.year_label.get_label(), "2024")

    def test_title_only_labels_off_restores_classic_row(self):
        from src.movie_widget import MovieWidget
        self.assertEqual(app_prefs.get("poster_labels_movie"), "artwork")  # the default
        app_prefs.set("poster_labels_movie", "full_below")
        card = MovieWidget({"id": "tt1234567", "title": "X", "type": "movie",
                            "year": "2023", "rating": 7.1}, lambda *_a, **_k: None)
        # One-line title with the year/rating row under the card, no hover layer.
        self.assertIs(card.title_label.get_parent(), card)
        self.assertIs(card.meta_box.get_parent(), card)
        self.assertTrue(card.meta_box.get_visible())
        self.assertEqual(card.title_label.get_lines(), 1)
        self.assertFalse(hasattr(card, "_hover_layer"))

    def test_card_labels_per_kind(self):
        from src import appearance
        from src.movie_widget import MovieWidget
        # Defaults: anime names its title on the card, the rest show artwork only.
        self.assertEqual(appearance.card_label_kind({"type": "movie"}), "movie")
        self.assertEqual(appearance.card_label_kind({"type": "series"}), "series")
        self.assertEqual(appearance.card_label_kind({"type": "anime"}), "anime")
        self.assertEqual(appearance.card_label_kind({"id": "kitsu:7442", "type": "series"}), "anime")
        self.assertEqual(appearance.card_label_kind({"type": "radio"}), "live")
        # Kitsu items reach the cards with IMDb ids and type "series".
        self.assertEqual(appearance.card_label_kind(
            {"id": "tt2560140", "type": "series", "catalog_id": "kitsu-anime-trending",
             "manifest_url": "https://anime-kitsu.strem.fun/manifest.json"}), "anime")
        self.assertEqual(appearance.card_label_kind(
            {"id": "tmdb:37854", "type": "series", "genres": ["Animation"], "original_language": "ja"}), "anime")
        self.assertEqual(appearance.card_label_kind(
            {"id": "tmdb:862", "type": "movie", "genres": ["Animation"], "original_language": "en"}), "movie")
        self.assertEqual(appearance.card_label_style("movie"), "artwork")
        self.assertEqual(appearance.card_label_style("series"), "artwork")
        self.assertEqual(appearance.card_label_style("anime"), "overlay")
        self.assertEqual(appearance.card_label_style("live"), "artwork")

        anime = MovieWidget({"id": "kitsu:7442", "title": "Attack on Titan", "type": "series",
                             "year": "2013", "rating": 8.5}, lambda *_a, **_k: None)
        self.assertEqual(anime._poster_title_overlay_label.get_label(), "Attack on Titan")
        self.assertTrue(anime._poster_title_overlay.get_visible())
        # Hovering swaps the on-card title for the hover layer (title, year, rating).
        anime._set_hover_layer(True)
        self.assertFalse(anime._poster_title_overlay.get_visible())
        self.assertIs(anime.title_label.get_parent(), anime._hover_layer)
        anime._set_hover_layer(False)
        self.assertTrue(anime._poster_title_overlay.get_visible())

        movie = MovieWidget({"id": "tt1234567", "title": "X", "type": "movie"}, lambda *_a, **_k: None)
        self.assertIsNone(getattr(movie, "_poster_title_overlay", None))

        # Each kind is set on its own.
        app_prefs.set("poster_labels_series", "title_below")
        series = MovieWidget({"id": "tt7654321", "title": "Y", "type": "series"}, lambda *_a, **_k: None)
        self.assertIs(series.title_label.get_parent(), series)
        self.assertEqual(series.title_label.get_lines(), 2)
        self.assertFalse(appearance.item_card_metrics({"type": "movie"})[4])
        self.assertTrue(appearance.item_card_metrics({"type": "series"})[4])

    def test_card_labels_follow_old_switches(self):
        from src import appearance
        # Someone who turned the old "Hide Labels" off keeps labels under
        # movie, series and TV cards; anime still names its title on the card.
        database.set_setting("poster_hide_labels", False)
        self.assertEqual(appearance.card_label_style("movie"), "full_below")
        self.assertEqual(appearance.card_label_style("live"), "full_below")
        self.assertEqual(appearance.card_label_style("anime"), "overlay")
        database.set_setting("poster_title_only", True)
        self.assertEqual(appearance.card_label_style("series"), "title_below")
        app_prefs.set("poster_labels_series", "artwork")
        self.assertEqual(appearance.card_label_style("series"), "artwork")

    def test_hide_unreleased_toggle(self):
        from src import api
        future = {"release_date": "2999-01-01"}
        self.assertTrue(api.is_hidden_unreleased(future))
        app_prefs.set("home_hide_unreleased", False)
        self.assertFalse(api.is_hidden_unreleased(future))
        self.assertTrue(api.is_future_item(future))

    def test_catalog_type_suffix_strip(self):
        from src.window_discover import _strip_catalog_type_suffix
        self.assertEqual(_strip_catalog_type_suffix("Popular - Movies", "Movies"), "Popular")
        self.assertEqual(_strip_catalog_type_suffix("Addon - Top (Series)", "Series"), "Addon - Top")
        self.assertEqual(_strip_catalog_type_suffix("Movies", "Movies"), "Movies")

    def test_auto_card_size_fits_window_fully(self):
        from src import appearance
        self.addCleanup(appearance.set_viewport_width, 0)
        self.assertTrue(app_prefs.get("poster_card_auto"))

        # Fixed mode ignores viewport width.
        app_prefs.set("poster_card_auto", False)
        appearance.set_viewport_width(800)
        self.assertEqual(appearance.card_metrics()[0], 150)

        # Auto mode fits an integer number of full cards for every window width.
        app_prefs.set("poster_card_auto", True)
        for vp_w in (332, 400, 800, 1136, 1280, 1920):
            appearance.set_viewport_width(vp_w)
            for landscape in (False, True):
                app_prefs.set("poster_landscape", landscape)
                card_w, cols = appearance.auto_card_metrics(landscape=landscape)
                m_w, m_ph, m_ch, m_land, _lbl = appearance.card_metrics()
                self.assertEqual(m_w, card_w)
                self.assertEqual(m_land, landscape)
                usable = vp_w - 2 * appearance.EDGE_INSET
                row_used = cols * card_w + (cols - 1) * appearance.CARD_GAP
                self.assertLessEqual(row_used, usable)
                # Leftover space is strictly smaller than adding another card + gap.
                self.assertLess(usable - row_used, card_w + appearance.CARD_GAP)
                if landscape:
                    self.assertEqual(m_ph, int(round(card_w * 9 / 16)))
                else:
                    self.assertEqual(m_ph, int(round(card_w * 3 / 2)))
                self.assertEqual(m_ch, m_ph)

        # Unset viewport falls back cleanly to target width.
        app_prefs.set("poster_landscape", False)
        appearance.set_viewport_width(0)
        self.assertEqual(appearance.card_metrics()[0], 150)

    def test_auto_card_resizes_existing_cards_in_place(self):
        import gi
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk
        from src import appearance
        from src.movie_widget import ContinueWatchingWidget, MovieWidget
        from src.window_card_layout import CardLayoutMixin

        self.addCleanup(appearance.set_viewport_width, 0)
        app_prefs.set("poster_card_auto", True)
        app_prefs.set("poster_labels_movie", "artwork")
        appearance.set_viewport_width(800)

        card = MovieWidget({"id": "tt1234567", "title": "A", "type": "movie"}, lambda *_a: None)
        cw_card = ContinueWatchingWidget(
            {"id": "tt7654321", "title": "B", "type": "movie", "background": "https://x/b.jpg"},
            lambda *_a: None,
        )
        cw_card._is_cw_card = True
        w_800 = appearance.card_metrics()[0]
        cw_800 = appearance.cw_card_metrics()[0]
        self.assertEqual(card._card_size[0], w_800)
        self.assertEqual(cw_card._card_size[0], cw_800)

        flowbox = Gtk.FlowBox()
        flowbox.append(card)
        row_box = Gtk.Box()
        row_box.append(cw_card)

        host = CardLayoutMixin.__new__(CardLayoutMixin)
        host.discover_box = row_box
        host.content_flowbox = flowbox

        appearance.set_viewport_width(1100)
        host._sync_visible_cards_to_appearance()
        w_1100 = appearance.card_metrics()[0]
        cw_1100 = appearance.cw_card_metrics()[0]
        self.assertNotEqual(w_800, w_1100)
        self.assertEqual(card._card_size[0], w_1100)
        self.assertEqual(card.poster_image.get_size_request()[0], w_1100)
        self.assertEqual(cw_card._card_size[0], cw_1100)
        self.assertEqual(cw_card.poster_image.get_size_request()[0], cw_1100)

    def test_live_tv_landscape_is_separate_and_applies_to_tv_radio_cards(self):
        from src import appearance
        from src.movie_widget import MovieWidget

        app_prefs.set("poster_card_auto", False)
        app_prefs.set("poster_card_width", 130)
        app_prefs.set("poster_landscape", False)
        self.assertTrue(app_prefs.default("live_tv_landscape"))
        self.assertTrue(app_prefs.get("live_tv_landscape"))

        movie_card = MovieWidget({"id": "tt1234567", "title": "Film", "type": "movie"}, lambda *_a: None)
        tv_card = MovieWidget({"id": "ch1", "title": "News TV", "type": "tv"}, lambda *_a: None)
        radio_card = MovieWidget({"id": "rad1", "title": "Jazz FM", "type": "radio"}, lambda *_a: None)

        self.assertFalse(movie_card._landscape)
        self.assertFalse(movie_card.has_css_class("landscape"))
        self.assertEqual(movie_card._card_size, (130, 195))

        for live_card in (tv_card, radio_card):
            self.assertTrue(live_card._landscape)
            self.assertTrue(live_card.has_css_class("landscape"))
            self.assertEqual(live_card._card_size, (213, 120))

        self.assertIn(".live-tv-scroll.discover-row-scroll { min-height: 130px; }", appearance.section_spacing_css())

        # Toggling poster_landscape on while live_tv_landscape is off keeps TV/Radio portrait.
        app_prefs.set("live_tv_landscape", False)
        app_prefs.set("poster_landscape", True)
        movie_card.apply_card_appearance()
        tv_card.apply_card_appearance()
        radio_card.apply_card_appearance()
        self.assertTrue(movie_card._landscape)
        self.assertTrue(movie_card.has_css_class("landscape"))
        self.assertFalse(tv_card._landscape)
        self.assertFalse(tv_card.has_css_class("landscape"))
        self.assertFalse(radio_card._landscape)
        self.assertFalse(radio_card.has_css_class("landscape"))

    def test_sync_visible_cards_restyles_existing_cards_in_place(self):
        import gi
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk
        from src.movie_widget import ContinueWatchingWidget, MovieWidget
        from src.window_card_layout import CardLayoutMixin

        app_prefs.set("poster_card_auto", False)
        app_prefs.set("poster_card_width", 130)
        app_prefs.set("poster_landscape", False)
        app_prefs.set("live_tv_landscape", False)
        app_prefs.set("continue_watching_landscape", False)
        app_prefs.set("poster_labels_movie", "full_below")
        app_prefs.set("poster_hover_play", False)
        app_prefs.set("poster_card_tooltips", False)

        movie_card = MovieWidget(
            {"id": "tt1234567", "title": "Sample Film", "type": "movie", "year": "2024", "rating": 8.2,
             "background": "https://x/b.jpg"},
            lambda *_a: None,
        )
        tv_card = MovieWidget(
            {"id": "ch2", "title": "Radio One", "type": "radio"},
            lambda *_a: None,
        )
        cw_card = ContinueWatchingWidget(
            {"id": "tt7654321", "title": "CW Show", "type": "series", "background": "https://x/c.jpg"},
            lambda *_a: None,
        )
        cw_card._is_cw_card = True

        self.assertFalse(hasattr(movie_card, "_hover_layer"))
        self.assertIsNone(movie_card.get_tooltip_text())

        flowbox = Gtk.FlowBox()
        flowbox.append(movie_card)
        cached_box = Gtk.Box()
        cached_box.append(tv_card)
        cw_box = Gtk.Box()
        cw_box.append(cw_card)

        host = CardLayoutMixin.__new__(CardLayoutMixin)
        host.discover_box = cw_box
        host._discover_views = {"tv|all|...": {"box": cached_box}}
        host.content_flowbox = flowbox

        # Flip card appearance preferences and restyle in place.
        app_prefs.set("poster_landscape", True)
        app_prefs.set("live_tv_landscape", True)
        app_prefs.set("continue_watching_landscape", True)
        app_prefs.set("poster_labels_movie", "artwork")
        app_prefs.set("poster_hover_play", True)
        app_prefs.set("poster_card_tooltips", True)

        host._sync_visible_cards_to_appearance(restyle=True)

        self.assertTrue(movie_card._landscape)
        self.assertTrue(movie_card.has_css_class("landscape"))
        self.assertIsNotNone(movie_card._ensure_hover_layer())
        self.assertIsNotNone(movie_card.hover_play_btn)
        self.assertIn("Sample Film", movie_card.get_tooltip_text())
        self.assertIs(movie_card.title_label.get_parent(), movie_card._hover_layer)
        self.assertTrue(tv_card._landscape)
        self.assertTrue(tv_card.has_css_class("landscape"))
        self.assertTrue(cw_card._landscape)
        self.assertTrue(cw_card.has_css_class("landscape"))
        self.assertFalse(cw_card.title_label.get_visible())

        # Restyle back to classic labels without hover overlay or tooltips.
        app_prefs.set("poster_landscape", False)
        app_prefs.set("poster_labels_movie", "full_below")
        app_prefs.set("poster_hover_play", False)
        app_prefs.set("poster_card_tooltips", False)

        host._sync_visible_cards_to_appearance(restyle=True)

        self.assertFalse(movie_card._landscape)
        self.assertFalse(movie_card.has_css_class("landscape"))
        self.assertFalse(hasattr(movie_card, "_hover_layer"))
        self.assertIsNone(movie_card.hover_play_btn)
        self.assertIsNone(movie_card.get_tooltip_text())
        self.assertIs(movie_card.title_label.get_parent(), movie_card)
        self.assertIs(movie_card.meta_box.get_parent(), movie_card)
        self.assertTrue(movie_card.meta_box.get_visible())


if __name__ == "__main__":
    unittest.main()
