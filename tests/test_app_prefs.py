"""Preferences registry (src/app_prefs.py) and the behaviour it controls.

Every default must reproduce the behaviour from before the value became a
preference; changed values must reach the code that used to hard-code them.
"""
import os
import shutil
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


class TestRegistry(_TempDbCase):
    def test_defaults_match_historic_constants(self):
        self.assertEqual(app_prefs.quality_order(), ["1080p", "720p", "More", "4K"])
        self.assertEqual(app_prefs.get("stream_healthy_seed_threshold"), 50)
        self.assertEqual(app_prefs.get("stream_preferred_max_size_gb"), 4.0)
        self.assertEqual(app_prefs.get("torrent_exit_cleanup"), app_prefs.EXIT_CLEANUP_DELETE_ALL)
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
        self.assertEqual(app_prefs.get("torrent_exit_cleanup"), app_prefs.EXIT_CLEANUP_DELETE_ALL)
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
        a = {"quality": "720p", "url": "https://a/x.mkv", "addon_name": "Alpha"}
        b = {"quality": "1080p", "url": "https://b/x.mkv", "addon_name": "Beta"}
        app_prefs.set("addon_priority_order", ["https://alpha/manifest.json", "https://beta/manifest.json"])
        with patch("src.database.get_addons", return_value=addons):
            self.assertIs(sorted([a, b], key=window.stream_sort_key_all, reverse=True)[0], b)
            app_prefs.set("stream_sort_by_addon_priority", True)
            self.assertIs(sorted([b, a], key=window.stream_sort_key_all, reverse=True)[0], a)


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

    def test_delete_all_is_default(self):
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

    def _rows(self):
        win = PopcornBoxWindow.__new__(PopcornBoxWindow)
        win._discover_catalog_list_cache = {}
        win.current_sort = "Popular"
        win.current_year = win.current_genre = win.current_language = None
        with patch("src.database.get_addons", return_value=self.ADDONS), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.get_addon_catalogs", side_effect=lambda a, **_k: a["catalogs"]), \
             patch("src.api.is_catalog_browsable", return_value=True):
            rows = PopcornBoxWindow._get_discover_catalog_list(win, filter_media_type="all")
        return [r["manifest_url"] for r in rows if r.get("catalog_id") == "top"]

    def test_default_then_addon_priority_then_hidden(self):
        self.assertEqual(self._rows(), ["https://alpha/manifest.json", "https://beta/manifest.json"])
        app_prefs.set("addon_priority_order", ["https://beta/manifest.json"])
        self.assertEqual(self._rows(), ["https://beta/manifest.json", "https://alpha/manifest.json"])
        app_prefs.set("hidden_catalogs", [app_prefs.catalog_row_key("https://beta/manifest.json", "top", "movie")])
        self.assertEqual(self._rows(), ["https://alpha/manifest.json"])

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


if __name__ == "__main__":
    unittest.main()
