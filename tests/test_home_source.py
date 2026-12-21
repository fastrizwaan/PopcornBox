"""Home's header title picks the one source Home is filled from."""
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from src import home_source, tmdb_helper  # noqa: E402
from src.home_source import HomeSourceMixin  # noqa: E402
from src.window_discover_dropdowns import ALL_ADDON_CATALOGS, ALL_STREAM_PROVIDERS  # noqa: E402
from src.window_home_hero import HomeHeroMixin  # noqa: E402

CINEMETA = {"display_name": "Cinemeta", "manifest_url": "https://cinemeta/manifest.json"}
NUVIO = {"display_name": "Kitsu (Nuvio)", "manifest_url": "nuvio://kitsu", "_source": "nuvio_plugin"}
CATALOG_ITEMS = [
    {"display_name": "PopcornBox", "manifest_url": tmdb_helper.TMDB_BUILTIN_MANIFEST_URL, "_source": "tmdb_catalog"},
    {"display_name": "All Catalogs", "manifest_url": None, "_source": ALL_ADDON_CATALOGS},
    {"display_name": "All Providers", "manifest_url": None, "_source": ALL_STREAM_PROVIDERS},
    CINEMETA,
    dict(CINEMETA),
    NUVIO,
]


class _Win(HomeSourceMixin):
    def __init__(self, on_home=True):
        self.on_home = on_home
        self.refreshed = []

    def _is_home_category(self):
        return self.on_home

    def _cancel_all_background_fetching(self):
        pass

    def _refresh_discover_page(self, **kw):
        self.refreshed.append(kw)

    def _new_app_icon_image(self):
        return Gtk.Image()


class _Settings:
    def __init__(self):
        self.values = {}

    def get_setting(self, key, default=None):
        return self.values.get(key, default)

    def set_setting(self, key, value):
        self.values[key] = value


class TestHomeSource(unittest.TestCase):
    def setUp(self):
        self.db = _Settings()
        for p in (patch.multiple("src.database", get_setting=self.db.get_setting, set_setting=self.db.set_setting),
                  patch("src.window_discover_dropdowns.DiscoverDropdownsMixin._discover_catalog_items_for",
                        return_value=CATALOG_ITEMS)):
            p.start()
            self.addCleanup(p.stop)

    def test_offers_each_single_source_once(self):
        items = home_source.home_source_items(CATALOG_ITEMS)
        self.assertEqual([i["manifest_url"] for i in items], [CINEMETA["manifest_url"], "nuvio://kitsu"])

    def test_choice_is_saved_and_used_while_available(self):
        win = _Win()
        self.assertIsNone(win._home_source_url())
        win._choose_home_source(NUVIO)
        self.assertEqual(home_source.saved_source(), {"url": "nuvio://kitsu", "name": "Kitsu (Nuvio)"})
        self.assertEqual(win._home_source_url(), "nuvio://kitsu")
        self.assertEqual(win.refreshed, [{"filter_media_type": "all"}])
        # Back to the usual Home.
        win._choose_home_source(None)
        self.assertIsNone(home_source.saved_source())
        self.assertEqual(len(win.refreshed), 2)

    def test_a_removed_source_falls_back_to_the_usual_home(self):
        self.db.values[home_source.SETTING_KEY] = {"url": "https://gone/manifest.json", "name": "Gone"}
        self.assertIsNone(_Win()._home_source_url())

    def test_choosing_off_home_only_saves(self):
        win = _Win(on_home=False)
        win._choose_home_source(CINEMETA)
        self.assertEqual(win.refreshed, [])
        self.assertEqual(home_source.saved_source()["url"], CINEMETA["manifest_url"])

    def test_show_all_catalogs_returns_to_the_usual_home(self):
        win = _Win()
        win._choose_home_source(CINEMETA)
        win._home_source_active = True
        win._leave_home_source()
        self.assertIsNone(home_source.saved_source())
        self.assertIsNone(win._home_source_url())

    def test_title_is_a_menu_on_home_only(self):
        win = _Win()
        win.category_btn_stack = None
        title = win._build_library_app_title(Gtk.Image(), Gtk.Label(label="PopcornBox"))
        self.assertEqual(title.get_visible_child_name(), "menu")
        self.assertIn("PopcornBox", win._home_source_label.get_label())
        win.on_home = False
        win._sync_home_source_title()
        self.assertEqual(title.get_visible_child_name(), "plain")
        self.db.values[home_source.SETTING_KEY] = {"url": "nuvio://kitsu", "name": "Kitsu (Nuvio)"}
        win._sync_home_source_label()
        self.assertIn("Kitsu (Nuvio)", win._home_source_label.get_label())

    def test_popover_lists_popcornbox_then_the_sources(self):
        win = _Win()
        popover = Gtk.Popover()
        win._fill_home_source_popover(popover)
        listbox = popover.get_child().get_last_child().get_child()
        if not isinstance(listbox, Gtk.ListBox):
            listbox = listbox.get_child()
        items, row = [], listbox.get_first_child()
        while row is not None:
            if hasattr(row, "_home_source_item"):
                items.append(row._home_source_item)
            row = row.get_next_sibling()
        self.assertEqual(items, [None, CINEMETA, NUVIO])


class _HeroWin(HomeHeroMixin):
    def __init__(self):
        self.built = 0

    def _build_home_hero_from_pool(self, target_box):
        self.built += 1


class TestHeroFromOneSource(unittest.TestCase):
    def test_first_rows_of_the_source_feed_the_banner(self):
        from src.home_hero import HERO_SOURCE_COUNT
        win = _HeroWin()
        box = types.SimpleNamespace(_is_home_feed=True, _home_source="nuvio://kitsu")
        for n in range(HERO_SOURCE_COUNT):
            win._collect_home_hero_row(box, "anime", f"cat{n}", f"Row {n}", [{"id": n}])
        self.assertEqual(len(box._hero_pool), HERO_SOURCE_COUNT)
        self.assertEqual(win.built, 1)

    def test_usual_home_still_uses_only_its_banner_rows(self):
        win = _HeroWin()
        box = types.SimpleNamespace(_is_home_feed=True)
        win._collect_home_hero_row(box, "anime", "cat0", "Row 0", [{"id": 1}])
        self.assertEqual(box._hero_pool, {})
        self.assertEqual(box._hero_fallback, [{"id": 1}])


if __name__ == "__main__":
    unittest.main()
