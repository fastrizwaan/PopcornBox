"""The list of an addon's own posts of a title (src/addon_posts.py)."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import addon_posts, api, database

ADDON = {"id": "chan", "name": "ChanVerse", "enabled": True, "manifest_url": "https://cnc.example/manifest.json",
         "idPrefixes": ["chan:", "tt"], "catalogs": [{"type": "other", "id": "a", "name": "Site A (other)"},
                                                     {"type": "other", "id": "b", "name": "Site B (other)"}]}
ITEMS = {"a": [{"id": "chan:a2", "title": "Maple Hall (Season 2 - 3) Hindi 720p & 1080p"},
               {"id": "chan:a1", "title": "Maple Hall: The World Between (2024) Season 1"},
               {"id": "chan:x", "title": "Maple Hallway"}],
         "b": [{"id": "chan:b1", "title": "Maple Hall \u2013 The World Between \u2022 S1"}, {"id": "tt123", "title": "Maple Hall"}]}


class TestAddonPosts(unittest.TestCase):
    def find(self, hidden=False, adult=()):
        with patch.object(database, "get_addons", return_value=[ADDON]), \
             patch.object(database, "is_adult_content_hidden", return_value=hidden), \
             patch.object(api, "is_adult_item", side_effect=lambda i: i["id"] in adult), \
             patch.object(api, "is_content_filtered", return_value=False), \
             patch.object(api, "_get_search_catalogs_for_addon",
                          side_effect=lambda a, kind, cache_only=False: ["a", "b"] if kind == "other" else []), \
             patch.object(api, "fetch_items", side_effect=lambda **k: self.asked.append(k["query"]) or ITEMS[k["catalog_id"]]):
            return addon_posts.find_posts("chan:a2", "Maple Hall: The World Between")

    def setUp(self):
        self.asked = []

    def test_every_post_by_its_own_name(self):
        posts = self.find()
        self.assertEqual([p["id"] for p in posts], ["chan:a2", "chan:a1", "chan:b1"])
        self.assertEqual(posts[0]["title"], "Maple Hall (Season 2 - 3) Hindi 720p & 1080p")
        self.assertEqual([p["catalog_name"] for p in posts], ["Site A", "Site A", "Site B"])
        self.assertEqual(set(self.asked), {"Maple Hall"})

    def test_a_refused_site_is_asked_again(self):
        answers = {"a": [[], ITEMS["a"]], "b": [ITEMS["b"]]}
        with patch.dict(ITEMS), patch.object(api, "_get_search_catalogs_for_addon",
                                             side_effect=lambda a, kind, cache_only=False: ["a", "b"] if kind == "other" else []), \
             patch.object(database, "get_addons", return_value=[ADDON]), \
             patch.object(database, "is_adult_content_hidden", return_value=False), \
             patch.object(api, "fetch_items", side_effect=lambda **k: answers[k["catalog_id"]].pop(0)):
            posts = addon_posts.find_posts("chan:a2", "Maple Hall")
        self.assertEqual([p["id"] for p in posts], ["chan:a2", "chan:a1", "chan:b1"])

    def test_title_ending_in_a_language(self):
        self.assertEqual(addon_posts.plain_title("Johnny English (2003) Hindi 720p"), "Johnny English")
        self.assertEqual(addon_posts.plain_title("Johnny English"), "Johnny English")
        self.assertEqual(addon_posts.plain_title("Maple Hall (Season 2 - 3) Site : Hindi 720p"), "Maple Hall")

    def test_what_names_a_title(self):
        raw = "Maple Hall (Season 2 \u2013 3) StreamCo : Dual-Audio (Hindi-German) 720p & 1080p WEB-DL x264"
        self.assertEqual(addon_posts.short_title(raw), "Maple Hall")  # before its details are in
        self.assertTrue(addon_posts.names_title("Maple Hall: The World Between [Hindi] S1-S3", raw))
        self.assertTrue(addon_posts.names_title(raw, "Maple Hall: The World Between"))
        self.assertTrue(addon_posts.names_title("Heroes: Last Day (2026) Hindi 720p", "Heroes: Last Day"))
        self.assertFalse(addon_posts.names_title("Heroes: First Day (2015) Hindi 720p", "Heroes: Last Day"))

    def test_filtered_posts_stay_hidden(self):
        self.assertEqual([p["id"] for p in self.find(True, {"chan:a1"})], ["chan:a2", "chan:b1"])

    def test_only_an_addons_own_ids_have_posts(self):
        with patch.object(database, "get_addons", return_value=[ADDON]):
            self.assertIsNone(addon_posts.owner_addon("tt123"))
            self.assertEqual(addon_posts.find_posts("tt123", "Maple Hall"), [])


if __name__ == "__main__":
    unittest.main()
