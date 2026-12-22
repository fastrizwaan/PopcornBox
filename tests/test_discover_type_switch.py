"""Discover's Type dropdown: keeps the chosen catalog and section, and "TV
Channels" lists live channels only."""

import sys
import time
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

    def test_an_addon_section_and_its_genre_are_left(self):
        win = Window()
        win.pick("Films (Plugin)")
        win.section_dropdown.selected = win.section_dropdown.names.index("Top")
        win.genre_dropdown = SimpleNamespace(
            get_selected_item=lambda: SimpleNamespace(get_string=lambda: "India"))
        restored = []
        win._restore_dropdown_selection = lambda _dd, _items, value: restored.append(value)
        self.assertEqual(win.switch("movie"), "Films (Plugin)")
        self.assertEqual(win.section_dropdown.selected, 0)
        self.assertNotIn("India", restored)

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


class MixedGenreListTests(unittest.TestCase):
    """The Genre list while no type is picked: film genres, not channel categories."""

    ADDON = {"name": "Mixed", "manifest_url": "https://a.example/manifest.json", "catalogs": [
        {"id": "l", "type": "tv", "name": "Live", "extra": [{"name": "genre", "options": ["India", "Cricket"]}]},
        {"id": "f", "type": "other", "name": "Films", "extra": [{"name": "genre", "options": ["Top 10", "Drama"]}]}]}

    def _genres(self, catalog, builtin_on=True, kind="all"):
        with patch("src.database.get_addons", return_value=[self.ADDON]), \
             patch("src.api.get_addon_catalogs", side_effect=lambda a, **_k: a["catalogs"]), \
             patch("src.tmdb_helper.builtin_catalog_turned_off", return_value=not builtin_on), \
             patch("src.tmdb_helper.builtin_catalogs_enabled", return_value=builtin_on), \
             patch.object(plugins, "get_all_scrapers", return_value=[]), \
             patch.object(custom_plugins, "_registry_scrapers", return_value=[]):
            win = Window()
            win.genre_dropdown = Dropdown()
            win.switch(kind)
            win.pick(catalog)
            addon = win._discover_catalog_items[win.catalog_dropdown.selected]["addon"]
            DiscoverDropdownsMixin._populate_discover_genre_dropdown(win, addon, kind)
        return win._discover_genre_items

    def test_all_catalogs_offers_film_genres(self):
        from src import database
        self.assertEqual(self._genres("All Catalogs"), ["Genre"] + database.get_available_genres("all"))

    def test_channel_categories_stay_out_beside_films(self):
        self.assertEqual(self._genres("All Catalogs", builtin_on=False), ["Genre", "Top 10", "Drama"])
        self.assertEqual(self._genres("Mixed"), ["Genre", "Top 10", "Drama"])

    def test_tv_channels_keeps_its_categories(self):
        self.assertEqual(self._genres("All Catalogs", kind="tv")[1:], ["India", "Cricket"])


class ChannelGenreRowTests(unittest.TestCase):
    def test_a_declared_category_loads_and_others_are_skipped(self):
        import threading
        import time
        from gi.repository import GLib, Gtk
        from src.window_discover_batches import DiscoverBatchesMixin

        class Loader(DiscoverBatchesMixin):
            def __getattr__(self, name):
                if name.startswith(("_discover", "current_", "main_", "library_", "category_")):
                    raise AttributeError(name)
                return lambda *a, **k: None

        def shown(genre):
            win = Loader()
            win.discover_request_id, win._discover_next_row_index = 1, 0
            win._discover_abort_event, win._discover_views = threading.Event(), {}
            win._discover_catalog_list = [{
                "title": "Live", "media_type": "tv", "catalog_id": "c", "manifest_url": "https://a.example/manifest.json",
                "extra": [{"name": "genre", "options": ["India", "Cricket"]}]}]
            win.current_genre, win.discover_box = genre, Gtk.Box()
            rows = []
            win._populate_discover_row_slot = lambda _s, _r, items, _b, partial=False: rows.append(len(items))
            win._load_next_discover_batch(1)
            deadline = time.monotonic() + 5
            while win._discover_is_loading_rows and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.005)
            return rows

        # The channel's own genre is not the category it was asked by.
        channel = {"id": "x:1", "title": "Channel", "type": "tv", "genres": ["News"]}
        with patch("src.api.fetch_items", side_effect=lambda **k: [dict(channel)]) as fetch, \
             patch("src.api.hydrate_missing_catalog_items"), \
             patch("src.database.hydrate_items_from_metadata"), \
             patch("src.database.get_cached_catalog", return_value=None), \
             patch("src.database.save_cached_catalog"), \
             patch("src.database.is_adult_content_hidden", return_value=False), \
             patch("src.database.is_kids_safe_mode", return_value=False):
            self.assertEqual(shown("India"), [1])
            self.assertEqual(fetch.call_args.kwargs["genre"], "India")
            fetch.reset_mock()
            self.assertEqual(shown("Drama"), [])
            fetch.assert_not_called()



class GenreRowCacheTests(unittest.TestCase):
    """A genre row asks the catalog; the cached unfiltered row is no answer."""

    ROW = {"title": "Films", "media_type": "movie", "catalog_id": "c", "manifest_url": "https://a.example/manifest.json",
           "extra": [{"name": "genre", "options": ["Animation"]}]}
    # Most catalogs name no genres.
    UNFILTERED = [{"id": "x:1", "title": "Unknown", "type": "movie", "genres": []},
                  {"id": "x:2", "title": "Cartoon", "type": "movie", "genres": ["Animation"]},
                  {"id": "x:3", "title": "War Film", "type": "movie", "genres": ["War"]}]

    def _shown(self, *answers):
        import threading
        import time
        from gi.repository import GLib, Gtk
        from src.window_discover_batches import DiscoverBatchesMixin

        class Loader(DiscoverBatchesMixin):
            def __getattr__(self, name):
                if name.startswith(("_discover", "current_", "main_", "library_", "category_")):
                    raise AttributeError(name)
                return lambda *a, **k: None

        win = Loader()
        win.discover_request_id, win._discover_next_row_index = 1, 0
        win._discover_abort_event, win._discover_views = threading.Event(), {}
        win._discover_catalog_list = [dict(self.ROW)]
        win.current_genre, win.discover_box = "Animation", Gtk.Box()
        shown = []
        win._populate_discover_row_slot = lambda _s, _r, items, _b, partial=False: shown.extend(i["title"] for i in items)
        with patch("src.api.fetch_items", side_effect=answers) as fetch, \
             patch("src.api.hydrate_missing_catalog_items"), \
             patch("src.database.hydrate_items_from_metadata"), \
             patch("src.database.get_cached_metadata", return_value=None), \
             patch("src.database.get_cached_catalog", side_effect=lambda key, **_k: (
                 None if ":Animation" in key else [dict(i) for i in self.UNFILTERED])), \
             patch("src.database.save_cached_catalog"), \
             patch("src.database.is_adult_content_hidden", return_value=False), \
             patch("src.database.is_kids_safe_mode", return_value=False):
            win._load_next_discover_batch(1)
            deadline = time.monotonic() + 5
            while win._discover_is_loading_rows and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.005)
        self.assertEqual(fetch.call_args.kwargs["genre"], "Animation")
        return shown

    def test_the_catalog_answers_the_genre(self):
        self.assertEqual(self._shown([{"id": "x:9", "title": "Toon", "type": "movie", "genres": []}]), ["Toon"])
        self.assertEqual(self._shown([]), [])

    def test_unreachable_catalog_shows_known_matches_only(self):
        self.assertEqual(self._shown(None, None), ["Cartoon"])

    def test_a_failed_request_is_made_again(self):
        toon = [{"id": "x:9", "title": "Toon", "type": "movie", "genres": []}]
        self.assertEqual(self._shown(None, toon), ["Toon"])

    def test_a_resting_host_is_waited_for(self):
        from src import api_requests
        toon = [{"id": "x:9", "title": "Toon", "type": "movie", "genres": []}]
        with patch.object(api_requests, "_OFFLINE_HOST_COOLDOWN", 0.3), \
             patch.dict(api_requests._OFFLINE_HOSTS, {"a.example": time.time()}):
            self.assertEqual(self._shown(toon), ["Toon"])
            self.assertFalse(api_requests._is_host_marked_offline("a.example"))


if __name__ == "__main__":
    unittest.main()
