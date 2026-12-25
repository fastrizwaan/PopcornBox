"""A card from a custom plugin catalog asks only that plugin first; "More"
searches every source."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk  # noqa: E402

ROUTE = "samplefilms:https://films.example/vajood-2026-punjabi-movie/"
STUB = {"id": ROUTE, "title": "Vajood", "type": "movie", "catalog_plugin_id": "custom.samplefilms"}


class _SampleFilms:
    id = "custom.samplefilms"
    name = "SampleFilms"


def _stream(name, scoped=False, **extra):
    s = {"title": name, "stream_title": name, "url": f"https://cdn.example/{name}.mkv", "is_http": True,
         "quality": "1080p", "addon_name": "SampleFilms", "addon_names": ["SampleFilms"]}
    if scoped:
        s["catalog_scoped"] = True
    s.update(extra)
    return s


class TestCatalogOnlyPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema_temp_dir = tempfile.TemporaryDirectory()
        schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
        if schema_path.exists():
            dest = Path(cls.schema_temp_dir.name) / schema_path.name
            dest.write_text(schema_path.read_text())
            subprocess.run(["glib-compile-schemas", cls.schema_temp_dir.name], check=True)
            os.environ["GSETTINGS_SCHEMA_DIR"] = cls.schema_temp_dir.name
        from gi.repository import Gio
        res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
        if res_file.exists():
            try:
                Gio.resources_register(Gio.Resource.load(str(res_file)))
            except Exception:
                pass

    @classmethod
    def tearDownClass(cls):
        cls.schema_temp_dir.cleanup()

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_dir = Path(self.temp_dir.name) / "popcorn-box" / "config"
        db_dir.mkdir(parents=True, exist_ok=True)
        self.patchers = [
            patch("src.database.DB_FILE", db_dir / "data.json"),
            patch("src.database.CONFIG_DIR", db_dir),
        ]
        for p in self.patchers:
            p.start()
        from src import database
        database.close_cache_db()
        database._json_cache_valid = False
        database._json_cache = None

    def tearDown(self):
        from src import database
        database.reset_json_cache()
        database.close_cache_db()
        for p in self.patchers:
            p.stop()
        self.temp_dir.cleanup()

    def _make_page(self, stub=STUB):
        from src.window import MovieDetailsPage
        with patch.object(MovieDetailsPage, "load_details_async"), \
             patch.object(MovieDetailsPage, "fetch_torrents_async"):
            page = MovieDetailsPage(dict(stub), lambda: None, window=None)
        page._is_current_details_page = lambda: True
        return page

    def _fetch(self, page, plugin=_SampleFilms, **kwargs):
        """Run one fetch with the API mocked; return the kwargs it was called with."""
        def fake_plugin(media_type, route_id=None, catalog_plugin_id=None):
            if plugin and (catalog_plugin_id == plugin.id or str(route_id or "").startswith("samplefilms:")):
                return plugin(), plugin.name
            return None, None

        with patch("src.api.get_torrents_streamed") as api_call, \
             patch("src.api.catalog_stream_plugin", side_effect=fake_plugin), \
             patch("src.api.is_content_filtered", return_value=False), \
             patch("src.api.is_adult_item", return_value=False):
            page.fetch_torrents_async(**kwargs)
            deadline = time.monotonic() + 5
            while not api_call.called and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertTrue(api_call.called)
        return api_call.call_args.kwargs

    def _labels(self, page):
        out = []
        child = page.streams_list_box.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.Button):
                out.append(child.get_label())
            child = child.get_next_sibling()
        return out

    def test_panel_content_fits_its_fixed_width(self):
        """Wider content pushed the panel's right edge out of the window."""
        from gi.repository import Adw, Gdk
        Adw.init()
        css = Gtk.CssProvider()
        css.load_from_path("src/style.css")
        display = Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.addCleanup(Gtk.StyleContext.remove_provider_for_display, display, css)
        page = self._make_page({"id": "x:1", "title": "Show", "type": "series"})
        page._more_tiers_left = lambda: 5
        page.stream_full_revealer.set_visible(True)
        page.season_download_btn.set_visible(True)
        page.selected_season = page.selected_episode = 1
        page.current_episodes = [{"season": 1, "episode": 1, "id": "v", "title": "Unbroken" * 20}]
        page.render_episodes_list()
        page.torrents = [_stream("Show S01E01 " + "Unbroken" * 20)]
        page.update_quality_dropdown()
        page.progress_label.set_text("Downloading " + "a long file name " * 10)
        self.assertIsNotNone(page.streams_list_box.get_last_child())
        # Realized: until then a dropdown has no label and a hidden panel no width.
        window = Gtk.Window(child=page)
        self.addCleanup(window.destroy)
        page.sidebar_box.set_visible(True)
        window.realize()

        def needed():
            return page.sidebar_box.measure(Gtk.Orientation.HORIZONTAL, -1)[0]

        for name in ("episodes", "streams"):
            page.sidebar_stack.set_visible_child_name(name)
            self.assertGreater(needed(), 100, name)
            self.assertLessEqual(needed(), page.SIDEBAR_WIDTH, name)
        # While a search runs the filters show their longest labels.
        page.stream_asking_label.set_text("Asking " + "Some Provider, " * 8)
        page.stream_asking_label.set_visible(True)
        long_names = Gtk.StringList.new(["A very long provider name"])
        for dropdown in (page.audio_dropdown, page.quality_dropdown, page.provider_dropdown):
            dropdown.set_model(long_names)
        self.assertLessEqual(needed(), page.SIDEBAR_WIDTH)

    def test_first_fetch_is_catalog_only_and_more_searches_all(self):
        page = self._make_page()
        kwargs = self._fetch(page)
        self.assertTrue(kwargs["catalog_only"])
        self.assertTrue(page._last_fetch_key.endswith("_catalog"))
        # Not offered while the catalog's own search is still running.
        page.render_streams_list()
        self.assertNotIn("More streams from all providers", self._labels(page))

        # Scoped results on screen: no background search of the other source.
        page._fetching_streams = False
        page.torrents = [_stream("a", scoped=True)]
        with patch("src.details_streams.GLib.timeout_add") as timer:
            page._refresh_other_source_in_background(page._stream_item_key)
        timer.assert_not_called()

        with patch("src.api.get_torrents_streamed") as api_call, \
             patch("src.api.catalog_stream_plugin", return_value=(_SampleFilms(), "SampleFilms")):
            page._search_all_stream_sources()
            deadline = time.monotonic() + 5
            while not api_call.called and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertFalse(api_call.call_args.kwargs["catalog_only"])
        self.assertFalse(page._last_fetch_key.endswith("_catalog"))

    def test_player_out_of_the_catalogs_streams_searches_all(self):
        """Every stream of the opened provider failed: the others are asked."""
        from src.window import PopcornBoxWindow
        page = self._make_page()
        self._fetch(page)  # leaves a tier state without planned sets
        self.assertIsNotNone(page._tier_state)
        page._fetching_streams = False
        page.torrents = [_stream("a", scoped=True)]
        win = MagicMock(stream_request_id=7)
        win.details_box.get_first_child.return_value = page
        with patch("src.api.get_torrents_streamed") as api_call, \
             patch("src.api.catalog_stream_plugin", return_value=(_SampleFilms(), "SampleFilms")):
            PopcornBoxWindow._handle_streams_exhausted_or_discover(win, 7)
            deadline = time.monotonic() + 5
            while not api_call.called and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertFalse(api_call.call_args.kwargs["catalog_only"])
        self.assertTrue(win._waiting_for_more_streams)
        win._handle_all_streams_exhausted.assert_not_called()
        # That search is over and found no more: the end, not a loop.
        page._fetching_streams = False
        PopcornBoxWindow._handle_streams_exhausted_or_discover(win, 7)
        win._handle_all_streams_exhausted.assert_called_once()

    def test_more_button_under_scoped_results(self):
        page = self._make_page()
        page._fetching_streams = False
        page.torrents = [_stream("a", scoped=True)]
        page.current_t_list = list(page.torrents)
        page.render_streams_list()
        self.assertIn("More streams from all providers", self._labels(page))
        page.torrents = page.current_t_list = [_stream("a")]
        page.render_streams_list()
        self.assertNotIn("More streams from all providers", self._labels(page))

    def test_remembered_link_of_another_provider_searches_all(self):
        page = self._make_page()
        page.remembered_working_stream = _stream("x", is_custom_plugin=True, custom_plugin_id="custom.netglass",
                                                 addon_name="NetGlass", addon_names=["NetGlass"])
        self.assertFalse(self._fetch(page)["catalog_only"])

    def test_remembered_link_of_the_catalog_plugin_stays_scoped(self):
        page = self._make_page()
        page.remembered_working_stream = _stream("x", is_custom_plugin=True, custom_plugin_id="custom.samplefilms")
        self.assertTrue(self._fetch(page)["catalog_only"])

    def test_addon_or_catalog_only_plugin_card_is_not_scoped(self):
        # An addon's own ID (dsx:...) looks like a route, but no stream plugin owns it.
        page = self._make_page({"id": "dsx:abc123", "title": "Heart", "type": "movie"})
        self.assertFalse(self._fetch(page)["catalog_only"])
        page.render_streams_list()
        self.assertNotIn("More streams from all providers", self._labels(page))

    def test_catalog_without_stream_plugin_is_not_scoped(self):
        page = self._make_page()
        self.assertFalse(self._fetch(page, plugin=None)["catalog_only"])

    def test_plain_card_is_not_scoped(self):
        page = self._make_page({"id": "tt7654321", "title": "Heart", "type": "movie"})
        self.assertFalse(self._fetch(page)["catalog_only"])



class TestCatalogAddonFirst(unittest.TestCase):
    """A card from a Stremio addon's catalog (the addon also has its streams)
    asks that addon alone first, like a catalog plugin."""

    def _page(self, stub_id, remembered=None):
        from src.details_stream_fetch import DetailsStreamFetchMixin
        page = DetailsStreamFetchMixin.__new__(DetailsStreamFetchMixin)
        page.movie_stub = {"id": stub_id}
        page.movie_details = {}
        page.remembered_working_stream = remembered
        return page

    def test_owner_addon_found_only_for_its_own_ids(self):
        addons = [
            {"name": "Cinemeta", "resources": ["catalog", "meta"], "idPrefixes": ["tt"]},
            {"name": "ChanVerse", "resources": ["catalog", "stream"], "idPrefixes": ["chan:"]},
        ]
        with patch("src.database.get_addons", return_value=addons):
            self.assertEqual(self._page("chan:abc")._catalog_stream_addon(), "ChanVerse")
            self.assertIsNone(self._page("tt0111161")._catalog_stream_addon())

    def test_catalog_only_until_more_or_another_providers_link(self):
        page = self._page("chan:abc")
        self.assertTrue(page._wants_catalog_only_streams(None, None, None, "ChanVerse"))
        self.assertFalse(page._wants_catalog_only_streams(None, None, None, None))
        page._catalog_streams_expanded = True
        self.assertFalse(page._wants_catalog_only_streams(None, None, None, "ChanVerse"))
        other = self._page("chan:abc", remembered={"url": "https://x", "addon_names": ["Other"]})
        self.assertFalse(other._wants_catalog_only_streams(None, None, None, "ChanVerse"))
        own = self._page("chan:abc", remembered={"url": "https://x", "addon_names": ["ChanVerse"]})
        self.assertTrue(own._wants_catalog_only_streams(None, None, None, "ChanVerse"))

if __name__ == "__main__":
    unittest.main()
