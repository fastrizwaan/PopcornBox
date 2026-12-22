"""Discover's Type dropdown: keeps the chosen catalog and section, and "TV
Channels" lists live channels only."""

import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import content_filters, custom_plugins, plugins, tmdb_catalogs
from src.cloudstream_titles import _section_type
from src.window_addons import AddonsMixin
from src.window_discover_dropdowns import ALL_ADDON_CATALOGS, DiscoverDropdownsMixin, select_catalog_source
from src.window_discover_filters import DiscoverFiltersMixin

LIVE = SimpleNamespace(id="live", name="Live", catalog_sections=[{"id": "0", "name": "Sports", "type": "tv"}])
FILMS = SimpleNamespace(id="films", name="Films", catalog_sections=[
    {"id": "m", "name": "Latest", "type": "movie"}, {"id": "s", "name": "Shows", "type": "series"},
    {"id": "x", "name": "Top", "type": "movie_series"}])
TYPES = [("Type", "all"), ("Movies", "movie"), ("Series", "series"), ("TV Channels", "tv")]


class Dropdown:
    def __init__(self):
        self.selected, self.names = 0, []

    def get_selected(self):
        return self.selected

    def set_selected(self, index):
        self.selected = index

    def set_model(self, model):
        self.names = [model.get_string(i) for i in range(model.get_n_items())]
        self.selected = 0

    def get_selected_item(self):
        return None

    def set_sensitive(self, _on):
        pass

    set_visible = set_sensitive


class Window(DiscoverFiltersMixin, DiscoverDropdownsMixin):
    def __init__(self):
        self._discover_type_items = TYPES
        self.type_dropdown, self.catalog_dropdown, self.section_dropdown = Dropdown(), Dropdown(), Dropdown()
        self.reloads = 0
        for name in ("genre", "year", "language", "country", "network"):
            setattr(self, f"_populate_discover_{name}_dropdown", lambda *a: None)
        self._restore_dropdown_selection = lambda *a: None
        self._populate_discover_catalog_dropdown("all")

    def _on_discover_filter_changed(self):
        self.reloads += 1

    def pick(self, name):
        self.catalog_dropdown.selected = self.catalog_dropdown.names.index(name)
        self._populate_discover_section_dropdown(None, self._get_current_discover_type())

    def switch(self, kind):
        self.type_dropdown.selected = [k for _n, k in TYPES].index(kind)
        self._on_discover_type_changed(self.type_dropdown, None)
        return self.catalog_dropdown.names[self.catalog_dropdown.selected]


class TypeSwitchTests(unittest.TestCase):
    def setUp(self):
        for p in (patch("src.database.get_addons", return_value=[]),
                  patch.object(plugins, "get_all_scrapers", return_value=[]),
                  patch.object(custom_plugins, "_registry_scrapers", return_value=[LIVE, FILMS]),
                  patch.object(custom_plugins, "_scraper_serves", return_value=True)):
            p.start()
            self.addCleanup(p.stop)

    def test_the_catalog_stays_when_it_has_the_type(self):
        win = Window()
        for name in ("All Catalogs", "All Providers", "PopcornBox", "Films (Plugin)"):
            win.switch("all")
            win.pick(name)
            for kind in ("movie", "series", "all"):
                self.assertEqual(win.switch(kind), name)
        self.assertGreater(win.reloads, 0)

    def test_a_catalog_without_the_type_gives_way_to_all_catalogs(self):
        for name in ("PopcornBox", "Films (Plugin)"):
            win = Window()
            win.pick(name)
            self.assertEqual(win.switch("tv"), "All Catalogs")
            self.assertEqual(win.switch("series"), "All Catalogs")

    def test_the_section_stays(self):
        win = Window()
        win.pick("PopcornBox")
        win.section_dropdown.selected = win.section_dropdown.names.index("Trending")
        win.switch("series")
        self.assertEqual(win.section_dropdown.names[win.section_dropdown.selected], "Trending")
        win.switch("tv")
        self.assertEqual(win.section_dropdown.selected, 0)

    def test_tv_channels_lists_live_catalogs_only(self):
        win = Window()
        win.switch("tv")
        self.assertEqual(win.catalog_dropdown.names, ["All Catalogs", "All Providers", "Live (Plugin)"])
        self.assertEqual([c["addon_name"] for c in custom_plugins.get_catalogs("tv")], ["Live"])
        for kind in ("series", "movie", "movie_series"):
            self.assertEqual({c["addon_name"] for c in custom_plugins.get_catalogs(kind)}, {"Films"})
        self.assertEqual(tmdb_catalogs.get_default_tmdb_catalogs("tv"), [])
        self.assertEqual(tmdb_catalogs.get_hindi_tmdb_catalogs("tv"), [])

    def test_all_catalogs_is_selected_by_source(self):
        win = Window()
        select_catalog_source(win, ALL_ADDON_CATALOGS)
        self.assertEqual(win.catalog_dropdown.names[win.catalog_dropdown.selected], "All Catalogs")

    def test_plugins_add_their_types_to_the_dropdown(self):
        win = SimpleNamespace(type_dropdown=Dropdown())
        AddonsMixin._update_supported_media_types(win)
        self.assertIn("TV Channels", win.type_dropdown.names)

    def test_a_series_catalog_named_tv_is_not_a_channel_list(self):
        match = content_filters.is_catalog_type_match
        self.assertFalse(match({"type": "series", "name": "Popular TV Shows"}, "tv"))
        self.assertTrue(match({"type": "channel", "name": "News"}, "tv"))
        self.assertTrue(match({"type": "Custom", "name": "Indian TV"}, "tv"))

    def test_cloudstream_live_rows_are_channels(self):
        for name in ("Sports TV", "Hindi Movies", "Section 1"):
            self.assertEqual(_section_type(name, {"Live"}), "tv")
        mixed = {"Movie", "TvSeries", "Live"}
        self.assertEqual(_section_type("Live Channels", mixed), "tv")
        self.assertEqual(_section_type("TV Shows", mixed), "series")
        self.assertEqual(_section_type("Live Action", {"Movie", "TvSeries"}), "movie_series")


if __name__ == "__main__":
    unittest.main()
