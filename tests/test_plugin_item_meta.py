"""A plugin's own episode list for a series posted as one card (get_item_meta)."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import api, api_details, api_routes, custom_plugins, custom_plugins_runner

ROUTE = "abc:https://site.example/show-s01/"


class TestPluginItemMeta(unittest.TestCase):
    def setUp(self):
        custom_plugins._ROUTE_ITEM_META.clear()
        self.addCleanup(custom_plugins._ROUTE_ITEM_META.clear)
        self.owner = MagicMock()
        self.owner.get_item_meta.return_value = {
            "type": "series", "year": "2026",
            "videos": [{"season": 1, "episode": 2, "title": "Two"}, {"season": 1, "episode": 1}, {"episode": "x"}]}
        for p in (patch.object(custom_plugins, "_route_owner", return_value=self.owner),
                  patch("src.database.get_cached_metadata", return_value=None)):
            p.start()
            self.addCleanup(p.stop)

    def test_episodes_get_ids_of_their_card_and_are_asked_for_once(self):
        meta = custom_plugins.route_item_meta(ROUTE)
        self.assertEqual([(v["id"], v["title"]) for v in meta["videos"]],
                         [(f"{ROUTE}:1:2", "Two"), (f"{ROUTE}:1:1", "Episode 1")])
        custom_plugins.route_item_meta(ROUTE)
        self.owner.get_item_meta.assert_called_once()

    def test_a_failure_is_not_remembered(self):
        self.owner.get_item_meta.side_effect = [OSError("offline"), {"videos": [{"season": 1, "episode": 1}]}]
        self.assertIsNone(custom_plugins.route_item_meta(ROUTE))
        self.assertEqual(len(custom_plugins.route_item_meta(ROUTE)["videos"]), 1)

    def test_only_series_ask_the_plugin(self):
        with patch("src.database.get_addons", return_value=[]):
            self.assertIsNone(api_routes._route_owner_addon_meta(ROUTE, "movie"))
            self.owner.get_item_meta.assert_not_called()
            self.assertEqual(len(api_routes._route_owner_addon_meta(ROUTE, "series")["videos"]), 2)

    def test_saved_single_made_up_episode_is_replaced(self):
        saved = {"id": ROUTE, "title": "Show", "type": "series", "description": "Show", "match_source": "",
                 "medium_cover_image": "https://site.example/p.jpg", "videos": [{"season": 1, "episode": 1}]}
        with patch("src.database.get_cached_metadata", return_value=saved), \
                patch("src.database.get_addons", return_value=[]), \
                patch.object(api, "_verified_route_imdb", return_value=None), \
                patch.object(custom_plugins, "route_page_tmdb_id", return_value=None), \
                patch("src.title_identity.chosen", return_value=None), \
                patch("src.title_identity.same_name_titles", return_value=[]), \
                patch("src.tmdb_helper.fetch_tmdb_standalone_metadata", return_value=None), \
                patch.object(api, "_save_and_return_meta", side_effect=lambda meta, *a, **k: meta):
            details = api_details.fetch_movie_details(ROUTE, "movie", title="Show S01", poster="https://site.example/p.jpg")
        self.assertEqual(details["type"], "series")
        self.assertEqual({v["episode"] for v in details["videos"]}, {1, 2})

    def test_runner_calls_the_hook(self):
        class Scraper:
            id, name = "custom.abc", "Abc"

            def get_streams(self, imdb_id):
                return []

            def get_item_meta(self, item_id):
                return {"videos": [], "asked": item_id}

        with patch.object(custom_plugins_runner, "_find_scraper_classes", return_value=[Scraper]):
            self.assertEqual(custom_plugins_runner.run_get_item_meta(None, "Scraper", {"item_id": ROUTE})["asked"], ROUTE)


if __name__ == "__main__":
    unittest.main()
