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

    def test_changing_the_source_scrolls_home_to_the_top(self):
        win = _Win()
        adj = Gtk.Adjustment(value=800, lower=0, upper=3000, page_size=600)
        win.discover_scrolled = MagicMock()
        win.discover_scrolled.get_vadjustment.return_value = adj
        win._choose_home_source(CINEMETA)
        self.assertEqual(adj.get_value(), 0)
        adj.set_value(900)
        win._home_source_reset = None
        win._choose_home_source(None)  # "Back to PopcornBox"
        self.assertEqual(adj.get_value(), 0)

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
        self.assertFalse(win._home_source_reset.get_visible())
        self.db.values[home_source.SETTING_KEY] = {"url": "nuvio://kitsu", "name": "Kitsu (Nuvio)"}
        win._sync_home_source_label()
        self.assertIn("Kitsu (Nuvio)", win._home_source_label.get_label())
        # The reset button shows beside it and brings the usual Home back.
        self.assertTrue(win._home_source_reset.get_visible())
        win._home_source_reset.emit("clicked")
        self.assertIsNone(home_source.saved_source())
        self.assertFalse(win._home_source_reset.get_visible())
        self.assertIn("PopcornBox", win._home_source_label.get_label())

    def test_reset_clears_a_source_that_is_gone(self):
        self.db.values[home_source.SETTING_KEY] = {"url": "https://gone/manifest.json", "name": "Gone"}
        _Win()._choose_home_source(None)
        self.assertIsNone(home_source.saved_source())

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

    def test_search_narrows_the_list_and_enter_picks_the_first(self):
        win = _Win()
        popover = Gtk.Popover()
        win._fill_home_source_popover(popover)
        search = popover._home_source_search
        # Nothing matches: Enter picks nothing.
        search.set_text("zzz")
        search.emit("activate")
        self.assertIsNone(home_source.saved_source())
        # Any case, any part of the name.
        search.set_text("KIT")
        search.emit("activate")
        self.assertEqual(home_source.saved_source()["url"], "nuvio://kitsu")


class TestContinueWatchingOnOtherSources(unittest.TestCase):
    def _home_box(self, source_active, other_sources_pref):
        from src.window_continue_watching import ContinueWatchingMixin
        box = Gtk.Box()
        header = Gtk.Label(label="Continue Watching")
        header._is_cw_header = True
        box.append(header)
        stack = MagicMock()
        stack.get_visible_child_name.return_value = "home"
        main = MagicMock()
        main.get_visible_child_name.return_value = "library"
        win = types.SimpleNamespace(main_stack=main, category_btn_stack=stack, discover_box=box,
                                    _home_source_active=source_active)
        from src import app_prefs
        real_get = app_prefs.get
        fake = lambda k: other_sources_pref if k == "home_cw_other_sources" else real_get(k)
        with patch.object(app_prefs, "get", side_effect=fake):
            try:
                ContinueWatchingMixin._update_continue_watching_section(win)
            except Exception:
                pass  # the rest of the rebuild needs a real window
        return box, header

    def test_hidden_when_another_source_fills_home(self):
        box, header = self._home_box(source_active=True, other_sources_pref=False)
        self.assertIsNone(header.get_parent())

    def test_kept_when_preferences_ask_for_it(self):
        box, header = self._home_box(source_active=True, other_sources_pref=True)
        self.assertIs(header.get_parent(), box)

    def test_kept_on_popcornbox(self):
        box, header = self._home_box(source_active=False, other_sources_pref=False)
        self.assertIs(header.get_parent(), box)

    def test_setting_is_off_by_default_and_updates_the_section(self):
        from src import app_prefs
        from src.preferences_defaults import CONTINUE_WATCHING_KEYS
        self.assertIs(app_prefs.PREFS["home_cw_other_sources"].default, False)
        self.assertIn("home_cw_other_sources", CONTINUE_WATCHING_KEYS)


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
