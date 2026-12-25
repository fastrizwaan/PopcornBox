"""A genre keeps the PopcornBox Catalog (TMDb) rows on Discover.

Regression: with PopcornBox Catalog as the only catalog, picking a genre
dropped its rows and left only locally cached titles, so Family, Fantasy and
most genres showed nothing.
"""
import unittest
import sys
import tempfile
import os
import subprocess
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



POPCORN = {
    "id": "popcornbox.catalog", "name": "PopcornBox Catalog", "manifest_url": "builtin://popcornbox-catalog",
    "enabled": True, "catalogs_enabled": True, "resources": ["catalog"], "types": ["movie", "series"],
}


HINDI = {
    "id": "popcornbox.hindi", "name": "PopcornBox Hindi", "manifest_url": "builtin://popcornbox-hindi",
    "enabled": True, "catalogs_enabled": True, "resources": ["catalog"], "types": ["movie", "series"],
}


class TestGenreKeepsTmdbRows(unittest.TestCase):
    def setUp(self):
        self.win = PopcornBoxWindow.__new__(PopcornBoxWindow)
        self.win._discover_catalog_list_cache = {}
        self.win._discover_views = {}
        self.win.current_sort = "Popular"
        self.win.current_year = None
        self.win.current_genre = None
        self.win.current_language = None
        self.win.current_media_type = "movie"
        self.win._current_discover_type = "all"
        self.win._current_discover_addon = None

        self.win.discover_scrolled = Gtk.ScrolledWindow()
        self.win.discover_box = Gtk.Box()
        self.win.discover_scrolled.set_child(self.win.discover_box)
        self.win.library_stack = Gtk.Stack()
        self.win.library_stack.add_named(self.win.discover_scrolled, "discover")
        self.win.content_flowbox = Gtk.FlowBox()
        content_box = Gtk.Box()
        content_box.append(self.win.content_flowbox)
        self.win.library_stack.add_named(content_box, "content")
        self.win.unique_flowbox = Gtk.FlowBox()
        unique_box = Gtk.Box()
        unique_box.append(self.win.unique_flowbox)
        self.win.library_stack.add_named(unique_box, "unique")
        self.win.library_stack.set_visible_child_name("discover")

        self.win.catalog_dropdown = Gtk.DropDown()
        self.win.catalog_dropdown.set_model(Gtk.StringList.new(["All Catalogs", "Addon A"]))
        self.win.category_btn_stack = Gtk.Stack()
        self.win.category_btn_stack.add_named(Gtk.Box(), "home")
        self.win.category_btn_stack.set_visible_child_name("home")

        import threading
        self.win._unique_lock = threading.Lock()
        self.win._unique_abort_event = None
        self.win.unique_scrolled = MagicMock()
        self.win.unique_seen_ids = set()
        self.win.unique_seen_keys = set()
        self.win.unique_page_per_catalog = {}
        self.win.unique_exhausted_catalogs = set()
        self.win.unique_truly_empty_catalogs = set()
        self.win.unique_productive_catalogs = []
        self.win.unique_empty_streak = {}
        self.win.unique_catalog_idx = 0
        self.win.discover_back_box = Gtk.Box()
        self.win.genre_dropdown = None
        self.win._sync_library_sort_dropdown_selection = MagicMock()
        self.win._sync_library_genre_dropdown_selection = MagicMock()
        self.win._update_continue_watching_section = MagicMock()
        self.win._load_next_discover_batch = MagicMock()
        self.win._apply_sort_to_current_catalog = MagicMock()
        self.win._refresh_content = MagicMock()


    def _rows(self, genre=None, language=None, media="all", addons=(POPCORN,)):
        self.win.current_genre = genre
        self.win.current_language = language
        self.win._discover_catalog_list_cache = {}
        with patch("src.database.get_addons", return_value=list(addons)):
            return PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type=media)

    @staticmethod
    def _tmdb(rows):
        return {(r.get("media_type"), r.get("catalog_id")) for r in rows if r.get("_source") == "tmdb_catalog"}

    def test_genre_keeps_movie_and_series_rows(self):
        rows = self._rows(genre="Family")
        tmdb = self._tmdb(rows)
        self.assertIn(("movie", "popular"), tmdb)
        self.assertIn(("series", "popular"), tmdb)
        # TMDb filters the genre itself: no "Cached Results" stand-in row.
        self.assertFalse(any(r.get("_source") == "genre_cache" for r in rows))

    def test_movie_only_genre_skips_series_rows(self):
        tmdb = self._tmdb(self._rows(genre="Horror"))
        self.assertIn(("movie", "popular"), tmdb)
        self.assertFalse(any(kind == "series" for kind, _cid in tmdb))

    def test_series_only_genre_keeps_series_rows(self):
        tmdb = self._tmdb(self._rows(genre="Fantasy", media="series"))
        self.assertIn(("series", "popular"), tmdb)

    def test_anime_page_lists_the_anime_rows_of_plugins(self):
        def catalog(name, is_anime):
            return {"addon_name": "Site", "scraper_id": "cloudstream.site", "manifest_url": "custom-plugin:cloudstream.site",
                    "catalog_type": "series", "catalog_id": name, "catalog_name": name, "is_custom_plugin": True,
                    "is_cloudstream": True, "is_anime": is_anime}

        with patch("src.custom_plugins.get_catalogs",
                   side_effect=lambda kind="all", *a, **k: [catalog("Popular Anime", True)] if kind == "anime" else
                   [catalog("Popular Anime", True), catalog("Latest", False)]):
            names = [r.get("catalog_name") or r.get("name") for r in self._rows(media="anime", addons=())]
        self.assertIn("Popular Anime", names)
        self.assertNotIn("Latest", names)

    def test_language_still_uses_its_own_tmdb_row(self):
        rows = self._rows(language="Hindi")
        self.assertFalse(self._tmdb(rows))
        self.assertTrue(any(r.get("_source") == "tmdb_country" for r in rows))

    def test_primary_language_is_for_home_only(self):
        with patch("src.database.get_addons", return_value=[POPCORN, HINDI]), \
             patch("src.tmdb_languages.primary_language", return_value="te"):
            lists = [PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type="all", is_home=home)
                     for home in (True, False)]
        for rows, expected in zip(lists, ({"te"}, {None})):
            main = [r for r in rows if r.get("manifest_url") == "builtin://popcornbox-catalog"]
            self.assertEqual(len(main), 8)
            self.assertEqual({r.get("home_language") for r in main}, expected)

    def test_hindi_movie_and_series_rows_are_adjacent_after_main_catalog(self):
        rows = self._rows(addons=(POPCORN, HINDI))
        urls = [r.get("manifest_url") for r in rows if r.get("_source") == "tmdb_catalog"]
        hindi_at = [i for i, u in enumerate(urls) if u == "builtin://popcornbox-hindi"]
        self.assertEqual(hindi_at, list(range(hindi_at[0], hindi_at[0] + 8)))
        self.assertTrue(all(u == "builtin://popcornbox-catalog" for u in urls[:hindi_at[0]]))
        hindi = [r for r in rows if r.get("manifest_url") == "builtin://popcornbox-hindi"]
        self.assertEqual([r["media_type"] for r in hindi], ["movie"] * 4 + ["series"] * 4)

    def test_hindi_rows_absent_when_addon_off(self):
        rows = self._rows(addons=(POPCORN, dict(HINDI, enabled=False)))
        self.assertFalse(any(r.get("manifest_url") == "builtin://popcornbox-hindi" for r in rows))


if __name__ == "__main__":
    unittest.main()
