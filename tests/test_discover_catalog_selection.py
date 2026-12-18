"""Discover's catalog dropdown keeps the chosen catalog when its list is rebuilt."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import sys

sys.modules.setdefault("mpv", MagicMock())

from src import database
from src.window_addons import AddonsMixin
from src.window_discover_dropdowns import rebuild_catalog_dropdown
from src.window_plugins import PluginsMixin

TMDB = {"manifest_url": "builtin:tmdb", "_source": "tmdb_catalog"}
ALL = {"manifest_url": None, "_source": "all"}
PROVIDERS = {"manifest_url": None, "_source": "providers"}
HOTSTAR = {"manifest_url": "custom://catalog/cloudstream.hotstar", "_source": "custom_plugin"}
NEW = {"manifest_url": "custom://catalog/new", "_source": "custom_plugin"}


class Dropdown:
    def __init__(self, selected):
        self.selected = selected

    def get_selected(self):
        return self.selected

    def set_selected(self, index):
        self.selected = index


def window(selected, after):
    win = SimpleNamespace(catalog_dropdown=Dropdown(selected), _discover_catalog_items=[TMDB, ALL, PROVIDERS, HOTSTAR])

    def populate(_type):
        win._discover_catalog_items = after
        win.catalog_dropdown.set_selected(0)
    win._populate_discover_catalog_dropdown = populate
    return win


class CatalogSelectionTests(unittest.TestCase):
    def chosen(self, win):
        return win._discover_catalog_items[win.catalog_dropdown.get_selected()]

    def test_selection_is_kept(self):
        after = [TMDB, ALL, PROVIDERS, NEW, HOTSTAR]
        for index, item in enumerate([TMDB, ALL, PROVIDERS, HOTSTAR]):
            win = window(index, after)
            rebuild_catalog_dropdown(win, "all")
            self.assertEqual(self.chosen(win), item)

    def test_removed_catalog_falls_back_to_the_first(self):
        win = window(3, [TMDB, ALL, PROVIDERS])
        rebuild_catalog_dropdown(win, "all")
        self.assertEqual(self.chosen(win), TMDB)

    def test_learned_rows_keep_the_selection(self):
        win = window(3, [TMDB, ALL, PROVIDERS, NEW, HOTSTAR])
        PluginsMixin._refresh_nuvio_catalog_views(win)
        self.assertEqual(self.chosen(win), HOTSTAR)

    def test_back_stays_on_a_plugin_catalog(self):
        url = HOTSTAR["manifest_url"]
        for items, expected in (([TMDB, HOTSTAR], url), ([TMDB], None)):
            win = MagicMock(_discover_catalog_items=items, _current_discover_type="all", _current_discover_addon=url,
                            media_type_keys=["all"])
            win.library_stack.get_visible_child_name.return_value = "discover"
            win._is_unique_mode_active.return_value = False
            with patch.object(database, "get_addons", return_value=[]):
                AddonsMixin._refresh_active_library_view(win)
            self.assertEqual(win._refresh_discover_page.call_args.kwargs["filter_addon_url"], expected)


if __name__ == "__main__":
    unittest.main()
