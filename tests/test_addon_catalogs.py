import unittest
import sys
import tempfile
import os
import json
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules["mpv"] = MagicMock()

schema_temp_dir = tempfile.TemporaryDirectory()
schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if schema_path.exists():
    import subprocess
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

from src import database, api
from src.window import PopcornBoxWindow


class TestAddonCatalogs(unittest.TestCase):

    def test_stremio_addons_manifest_not_in_media_types(self):
        """stremio-addons.net only has addon_catalog resource and must NOT leak into media types (movies/series/discover)."""
        stremio_addons_manifest = {
            "id": "community.stremio.stremio-addons-dot-net",
            "name": "stremio-addons.net",
            "description": "Provides the Community Stremio Addons catalog from stremio-addons.net.",
            "types": ["movie", "series", "channel", "tv"],
            "resources": ["addon_catalog"],
            "catalogs": [],
            "addonCatalogs": [
                {
                    "type": "all",
                    "id": "stremio-addons.net",
                    "name": "stremio-addons.net"
                }
            ],
            "enabled": True
        }

        # has_catalog_resource must be False because its only resource is addon_catalog
        self.assertFalse(api.has_catalog_resource(stremio_addons_manifest))
        self.assertFalse(api.has_stream_resource(stremio_addons_manifest))
        self.assertFalse(api.has_meta_resource(stremio_addons_manifest))

        # Test _update_supported_media_types ignores this addon
        win = PopcornBoxWindow.__new__(PopcornBoxWindow)
        win.media_type_keys = []
        win.media_type_labels = []

        with patch("src.database.get_addons", return_value=[stremio_addons_manifest]):
            win._update_supported_media_types()
            # Since no media addons exist, tv channels / custom types must NOT be added
            self.assertFalse(getattr(win, "tv_supported", False))
            self.assertFalse(getattr(win, "anime_supported", False))

    def test_get_addon_directory_catalogs_excludes_third_party_directory_by_default(self):
        """get_addon_directory_catalogs returns Official and Installed without bundling third-party catalogs."""
        with patch("src.database.get_addons", return_value=[]):
            catalogs = api.get_addon_directory_catalogs()
        cat_ids = [c["id"] for c in catalogs]
        self.assertIn("official", cat_ids)
        self.assertIn("installed", cat_ids)
        self.assertNotIn("community", cat_ids)
        self.assertNotIn("stremio-addons.net", cat_ids)

    def test_fetch_addon_directory_catalog_parsing(self):
        """fetch_addon_directory_catalog properly parses normalized addon entries."""
        sample_catalog_data = {
            "addons": [
                {
                    "transportUrl": "https://example.com/kkphim/manifest.json",
                    "manifest": {
                        "id": "org.kkphim.stremio",
                        "name": "KKPhim",
                        "version": "1.0.0",
                        "description": "Xem phim tu KKPhim tren Stremio",
                        "types": ["movie", "series"],
                        "resources": ["catalog", "meta", "stream"]
                    }
                },
                {
                    "transportUrl": "https://example.com/subsync/manifest.json",
                    "manifest": {
                        "id": "community.subsync",
                        "name": "SubSync",
                        "version": "0.2.0",
                        "description": "Fixes subtitles that drift out of sync",
                        "types": ["movie", "series"],
                        "resources": ["subtitles"]
                    }
                }
            ]
        }

        with patch("src.api._get_cached_request", return_value=sample_catalog_data):
            results = api.fetch_addon_directory_catalog("https://example.com/addon_catalog.json")
            self.assertEqual(len(results), 2)
            self.assertEqual(results[0]["name"], "KKPhim")
            self.assertEqual(results[0]["transport_url"], "https://example.com/kkphim/manifest.json")
            self.assertEqual(results[0]["types"], ["movie", "series"])
            self.assertEqual(results[1]["name"], "SubSync")

    def test_addon_filter_func_matching(self):
        """_addon_filter_func correctly filters catalog rows by search text and media type."""
        win = PopcornBoxWindow.__new__(PopcornBoxWindow)
        win._addon_types_list = [
            ("all", "All"),
            ("movie", "Movies"),
            ("series", "Series"),
            ("anime", "Anime"),
            ("subtitles", "Subtitles"),
            ("other", "Other"),
        ]

        mock_search = MagicMock()
        mock_search.get_text.return_value = ""
        win.addon_search_entry = mock_search

        mock_type_dropdown = MagicMock()
        mock_type_dropdown.get_selected.return_value = 0  # "all"
        win.addon_type_dropdown = mock_type_dropdown

        # Create mock catalog row
        row = MagicMock()
        row._is_catalog_row = True
        row._addon_name = "heroes"
        row._addon_desc = "tokusatsu universe kamen rider"
        row._addon_types = ["heroes"]
        row._addon_id = "community.heroes.tokusatsu"
        row._addon_data = {"resources": ["catalog", "meta", "stream"]}

        # All matches
        self.assertTrue(win._addon_filter_func(row))

        # Search match
        mock_search.get_text.return_value = "kamen"
        self.assertTrue(win._addon_filter_func(row))

        # Search non-match
        mock_search.get_text.return_value = "nonexistent"
        self.assertFalse(win._addon_filter_func(row))

        # Type filter test
        mock_search.get_text.return_value = ""
        mock_type_dropdown.get_selected.return_value = 1  # "movie"
        self.assertFalse(win._addon_filter_func(row))  # "heroes" type is not movie

        mock_type_dropdown.get_selected.return_value = 5  # "other"
        self.assertTrue(win._addon_filter_func(row))  # "heroes" is other

    def test_load_remote_image_import_and_signature(self):
        """load_remote_image can be imported from movie_widget and supports both argument orders."""
        from src.movie_widget import load_remote_image, load_image_into_picture
        self.assertTrue(callable(load_remote_image))
        self.assertTrue(callable(load_image_into_picture))

        # Test load_remote_image handles both argument orders
        mock_pic = MagicMock()
        with patch("src.movie_widget.load_image_into_picture") as mock_load:
            load_remote_image(mock_pic, "https://example.com/logo.png", width=56, height=56)
            mock_load.assert_called_with(
                url="https://example.com/logo.png",
                picture_widget=mock_pic,
                width=56,
                height=56,
                on_error=None,
                is_priority=False,
                crop=True
            )

        with patch("src.movie_widget.load_image_into_picture") as mock_load:
            load_remote_image("https://example.com/logo.png", mock_pic, width=56, height=56)
            mock_load.assert_called_with(
                url="https://example.com/logo.png",
                picture_widget=mock_pic,
                width=56,
                height=56,
                on_error=None,
                is_priority=False,
                crop=True
            )


    def test_catalog_item_with_missing_title_hydrated_from_cache(self):
        """When an item in a catalog has no name/title, it is hydrated from metadata_cache."""
        # Pre-seed metadata_cache
        database.save_cached_metadata("tt27165187", "movie", {
            "id": "tt27165187",
            "title": "The End of Oak Street",
            "year": "2026",
            "medium_cover_image": "https://example.com/poster.jpg"
        })

        # Test fetch_items hydration
        raw_addon_data = {
            "metas": [
                {"id": "tt27165187", "type": "movie"}  # No name, title, or poster
            ]
        }
        with patch("src.api._get_cached_request", return_value=raw_addon_data):
            items = api.fetch_items(catalog_url="https://example.com/manifest.json", catalog_id="top")
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["title"], "The End of Oak Street")
            self.assertEqual(items[0]["year"], "2026")
            self.assertEqual(items[0]["medium_cover_image"], "https://example.com/poster.jpg")

    def test_movie_widget_resolves_missing_title_dynamically(self):
        """MovieWidget initializes with cached title if available, or updates dynamically via _apply_resolved_meta."""
        from src.movie_widget import MovieWidget
        from unittest.mock import patch
        with patch.object(database, "METADATA_HYDRATION_ENABLED", True):
            database.save_cached_metadata("tt27165187", "movie", {
                "id": "tt27165187",
                "title": "The End of Oak Street",
                "year": "2026",
                "medium_cover_image": "https://example.com/poster.jpg"
            })

            # Item initially without title
            item_data = {"id": "tt27165187", "type": "movie"}
            widget = MovieWidget(item_data, lambda *a: None)
            # Should be hydrated immediately on init
            self.assertEqual(item_data.get("title"), "The End of Oak Street")
            self.assertEqual(widget.title_label.get_label(), "The End of Oak Street")
            self.assertIsNotNone(widget.year_label)
            self.assertEqual(widget.year_label.get_label(), "2026")

            # Test _apply_resolved_meta dynamic update
            database.delete_cached_metadata("tt99999999")
            fresh_item = {"id": "tt99999999", "type": "movie"}
            fresh_widget = MovieWidget(fresh_item, lambda *a: None)
            self.assertEqual(fresh_widget.title_label.get_label(), "Unknown")
            fresh_widget._apply_resolved_meta("Dynamic Movie", "2027", "https://example.com/dyn.jpg", rating=8.4)
            self.assertEqual(fresh_widget.title_label.get_label(), "Dynamic Movie")
            self.assertEqual(fresh_item.get("title"), "Dynamic Movie")
            self.assertEqual(fresh_item.get("year"), "2027")
            self.assertEqual(fresh_widget.year_label.get_label(), "2027")
            self.assertEqual(fresh_widget.rating_label.get_label(), "★ 8.4")
            self.assertTrue(fresh_widget.rating_label.get_visible())

    def test_movie_widget_year_and_rating_card_layout(self):
        """MovieWidget renders year left-aligned and TMDB rating right-aligned in a meta row."""
        from src.movie_widget import MovieWidget
        from src.movie_card_parts import format_card_rating

        # Card with both year and rating
        item_both = {"id": "tt11111111", "title": "Both Meta", "year": "2025", "rating": 7.9}
        w_both = MovieWidget(item_both, lambda *a: None)
        self.assertEqual(w_both.year_label.get_label(), "2025")
        self.assertTrue(w_both.year_label.get_visible())
        self.assertEqual(w_both.rating_label.get_label(), "★ 7.9")
        self.assertTrue(w_both.rating_label.get_visible())
        self.assertTrue(w_both.meta_box.get_visible())
        # Alignment check: year left-aligned, rating right-aligned
        import gi
        gi.require_version('Gtk', '4.0')
        from gi.repository import Gtk
        self.assertEqual(w_both.year_label.get_halign(), Gtk.Align.START)
        self.assertEqual(w_both.rating_label.get_halign(), Gtk.Align.END)

        # Card with only rating (e.g. from imdbRating)
        item_rating = {"id": "tt22222222", "title": "Rating Only", "imdbRating": "8.1"}
        w_rating = MovieWidget(item_rating, lambda *a: None)
        self.assertFalse(w_rating.year_label.get_visible())
        self.assertEqual(w_rating.rating_label.get_label(), "★ 8.1")
        self.assertTrue(w_rating.rating_label.get_visible())
        self.assertTrue(w_rating.meta_box.get_visible())

        # Card with only year
        item_year = {"id": "tt33333333", "title": "Year Only", "year": "1999"}
        w_year = MovieWidget(item_year, lambda *a: None)
        self.assertTrue(w_year.year_label.get_visible())
        self.assertEqual(w_year.year_label.get_label(), "1999")
        self.assertFalse(w_year.rating_label.get_visible())
        self.assertTrue(w_year.meta_box.get_visible())

        # Formatting helper checks
        self.assertEqual(format_card_rating({"vote_average": 6.8}), "★ 6.8")
        self.assertEqual(format_card_rating({"rating": 0}), "")
        self.assertEqual(format_card_rating({"rating": "N/A"}), "")

    def test_fallback_poster_generation_cancellation(self):
        """fetch_fallback_poster respects task_gen and aborts immediately if generation is stale."""
        from src.movie_widget import fetch_fallback_poster, cancel_pending_image_downloads, _IMAGE_GENERATION_ID
        callback_called = []
        def on_resolved(title, year, poster):
            callback_called.append((title, year, poster))

        # Save an inactive gen_id
        stale_gen = _IMAGE_GENERATION_ID
        cancel_pending_image_downloads()  # increments _IMAGE_GENERATION_ID

        # Call with stale_gen
        fetch_fallback_poster("tt88888888", "movie", None, on_meta_resolved=on_resolved, task_gen=stale_gen)
        # Should not resolve or call callbacks
        self.assertEqual(len(callback_called), 0)

    def test_hydrate_missing_catalog_items_fast_cache_pass(self):
        """hydrate_missing_catalog_items updates items in-place instantly from metadata_cache."""
        from unittest.mock import patch
        with patch.object(database, "METADATA_HYDRATION_ENABLED", True):
            database.save_cached_metadata("tt77777777", "movie", {
                "id": "tt77777777",
                "title": "Instant Movie",
                "year": "2028",
                "medium_cover_image": "https://example.com/instant.jpg"
            })
            items = [{"id": "tt77777777", "type": "movie", "title": ""}]
            updated = api.hydrate_missing_catalog_items(items, media_type="movie")
            self.assertTrue(updated)
            self.assertEqual(items[0]["title"], "Instant Movie")
            self.assertEqual(items[0]["year"], "2028")
            self.assertEqual(items[0]["medium_cover_image"], "https://example.com/instant.jpg")

    def test_catalog_cache_never_stores_or_returns_empty(self):
        """Empty lists must not be persisted to catalog_cache, and existing empty entries return None."""
        # Unique key per run: catalog_cache persists in SQLite, so a fixed key would make
        # this test fail on every subsequent run once the non-empty entry below is stored.
        key = f"test_empty_catalog_key_{os.getpid()}_{time.time_ns()}"
        database.save_cached_catalog(key, [])
        self.assertIsNone(database.get_cached_catalog(key))

        # Test valid list is saved and retrieved
        database.save_cached_catalog(key, [{"id": "tt123", "title": "Test"}])
        cached = database.get_cached_catalog(key)
        self.assertIsNotNone(cached)
        self.assertEqual(len(cached), 1)

    def test_fetch_items_resolves_case_insensitive_catalog_type(self):
        """fetch_items matches catalog types regardless of casing (e.g. 101genres vs 101Genres)."""
        mock_addon = {
            "manifest_url": "https://example.com/101/manifest.json",
            "catalogs": [
                {"id": "top_genres", "name": "Top", "type": "101Genres"},
                {"id": "top_genres", "name": "Top", "type": "movie"}
            ]
        }
        with patch("src.database.get_addons", return_value=[mock_addon]):
            with patch("src.api._get_cached_request") as mock_req:
                mock_req.return_value = {"metas": [{"id": "tt999", "name": "Catalog Item"}]}
                items = api.fetch_items(
                    media_type="101genres",
                    catalog_id="top_genres",
                    catalog_url="https://example.com/101/manifest.json"
                )
                self.assertIsNotNone(items)
                self.assertEqual(len(items), 1)
                # Verify the URL was constructed with the manifest's casing "101Genres"
                called_url = mock_req.call_args[0][0]
                self.assertIn("/catalog/101Genres/top_genres.json", called_url)

    def test_fetch_items_fetches_manifest_when_stored_catalogs_missing(self):
        """fetch_items must fetch the manifest to resolve the catalog type when the
        stored addon has no catalogs (e.g. 101catalogs installed without its catalog list).
        A cache_only lookup returns nothing here, so this locks in the cache_only=False fix."""
        mock_addon = {
            "manifest_url": "https://example.com/101/manifest.json",
            "catalogs": [],
        }
        manifest = {"catalogs": [{"id": "top_genres", "name": "Top", "type": "101Genres"}]}
        catalog_resp = {"metas": [{"id": "tt999", "name": "Catalog Item"}]}

        def fake_get(url, max_age_hours=2, headers=None, cache_only=False, timeout=3.0):
            if cache_only:
                return None
            if url.endswith("manifest.json"):
                return manifest
            return catalog_resp

        with patch("src.database.get_addons", return_value=[mock_addon]):
            with patch("src.database.update_addon_catalogs", return_value=False):
                with patch("src.api._get_cached_request", side_effect=fake_get) as mock_req:
                    items = api.fetch_items(
                        media_type="101genres",
                        catalog_id="top_genres",
                        catalog_url="https://example.com/101/manifest.json"
                    )
        self.assertIsNotNone(items)
        self.assertEqual(len(items), 1)
        called_urls = [call.args[0] for call in mock_req.call_args_list]
        self.assertIn("https://example.com/101/manifest.json", called_urls)
        self.assertIn("https://example.com/101/catalog/101Genres/top_genres.json", called_urls)

    @staticmethod
    def _fetch_from_worker(url, **kwargs):
        """Fetch the way the app does, off the GTK thread. The polite per-host
        fetch window queues there; on the main thread it would answer from cache
        instead of blocking the UI, which is not what these tests are about."""
        out = []
        worker = threading.Thread(target=lambda: out.append(api._get_cached_request(url, **kwargs)))
        worker.start()
        worker.join(timeout=15)
        return out[0] if out else None

    def test_get_cached_request_urlerror_needs_two_consecutive_failures(self):
        """A single non-timeout URLError (e.g. No route to host / refused) must not
        trip the host circuit breaker; a second consecutive failure must."""
        import errno
        import urllib.error
        host = "urlerror-test.invalid"
        url = f"http://{host}/catalog.json"
        api._OFFLINE_HOSTS.pop(host, None)
        api._OFFLINE_HOST_FAIL_COUNT.pop(host, None)
        try:
            err = urllib.error.URLError(OSError(errno.EHOSTUNREACH, "No route to host"))
            with patch("src.api.urllib.request.urlopen", side_effect=err):
                self.assertIsNone(self._fetch_from_worker(url, timeout=0.2))
                self.assertNotIn(host, api._OFFLINE_HOSTS)
                self.assertEqual(api._OFFLINE_HOST_FAIL_COUNT.get(host), 1)
                self.assertIsNone(self._fetch_from_worker(url, timeout=0.2))
                self.assertIn(host, api._OFFLINE_HOSTS)
        finally:
            api._OFFLINE_HOSTS.pop(host, None)
            api._OFFLINE_HOST_FAIL_COUNT.pop(host, None)

    def test_get_cached_request_success_resets_offline_fail_count(self):
        """A successful request after one transient URLError clears the failure count."""
        import errno
        import io
        import urllib.error
        host = "urlerror-recover.invalid"
        url = f"http://{host}/catalog.json"
        api._OFFLINE_HOSTS.pop(host, None)
        api._OFFLINE_HOST_FAIL_COUNT.pop(host, None)
        api._MEM_CACHE.pop(url, None)

        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.close()

        try:
            err = urllib.error.URLError(OSError(errno.EHOSTUNREACH, "No route to host"))
            with patch(
                "src.api.urllib.request.urlopen",
                side_effect=[err, _FakeResp(b'{"metas": [{"id": "tt1"}]}')],
            ):
                self.assertIsNone(self._fetch_from_worker(url, timeout=0.2))
                self.assertNotIn(host, api._OFFLINE_HOSTS)
                self.assertEqual(api._OFFLINE_HOST_FAIL_COUNT.get(host), 1)
                data = self._fetch_from_worker(url, timeout=0.2)
                self.assertEqual(data, {"metas": [{"id": "tt1"}]})
                self.assertNotIn(host, api._OFFLINE_HOSTS)
                self.assertNotIn(host, api._OFFLINE_HOST_FAIL_COUNT)
        finally:
            api._OFFLINE_HOSTS.pop(host, None)
            api._OFFLINE_HOST_FAIL_COUNT.pop(host, None)
            api._MEM_CACHE.pop(url, None)

    def test_get_cached_request_timeout_needs_two_consecutive_failures(self):
        """A single timeout must not trip the host circuit breaker; a second consecutive
        timeout for the same host must."""
        import socket
        import urllib.error
        host = "timeout-test.invalid"
        url = f"http://{host}/catalog.json"
        api._OFFLINE_HOSTS.pop(host, None)
        api._OFFLINE_HOST_FAIL_COUNT.pop(host, None)
        try:
            with patch("src.api.urllib.request.urlopen", side_effect=urllib.error.URLError(socket.timeout("timed out"))):
                self.assertIsNone(self._fetch_from_worker(url, timeout=0.2))
                self.assertNotIn(host, api._OFFLINE_HOSTS)
                self.assertIsNone(self._fetch_from_worker(url, timeout=0.2))
                self.assertIn(host, api._OFFLINE_HOSTS)
        finally:
            api._OFFLINE_HOSTS.pop(host, None)
            api._OFFLINE_HOST_FAIL_COUNT.pop(host, None)


if __name__ == "__main__":
    unittest.main()



