"""Finding a title in an addon's own catalogs by name.

ChanVerse answers nothing for the TMDb id of "Roktofolok", yet its FilmCrateIN
catalog lists "Roktofolok [Hindi]" and its Netflix catalog the same show as
"Bloodlines" (a TMDb alternative title).
"""
import unittest
from unittest.mock import patch

from src import api

ADDON = {
    "id": "com.chanverse.test", "name": "ChanVerse", "enabled": True,
    "manifest_url": "https://cnc.example/u/x/manifest.json",
    "resources": ["catalog", "meta", "stream"], "types": ["movie", "series", "other"],
    "idPrefixes": ["chan:", "tt", "tmdb:"],
}

SEARCH = {
    "Roktofolok": [{"id": "chan:mb-rokto", "name": "Roktofolok [Hindi]"},
                   {"id": "chan:mb-other", "name": "Roktofolok Returns"}],
    "Bloodlines": [{"id": "chan:nf-blood", "name": "Bloodlines"},
                   {"id": "chan:mb-blood", "name": "Bloodlines"}],
}
META = {
    "chan:mb-rokto": {"year": 2026},                      # no episode list
    "chan:nf-blood": {"year": 2026, "videos": [{"id": "chan:nf-blood-1-3", "season": 1, "episode": 3}]},
    "chan:mb-blood": {},                                  # another "Bloodlines", no year
}


def _fetch_items(media_type="movie", query="", **_kw):
    return [dict(i) for i in SEARCH.get(query, [])]


def _own_id(item_id, season=None, episode=None):
    if season is None:
        return item_id
    for v in META.get(item_id, {}).get("videos") or []:
        if v["season"] == season and v["episode"] == episode:
            return v["id"]
    return None


class TestFindAddonTitleIds(unittest.TestCase):
    def setUp(self):
        self.patches = [
            patch.object(api, "_get_search_catalogs_for_addon",
                         side_effect=lambda a, t, cache_only=False: ["chan_FilmCrateIN_other"] if t == "other" else []),
            patch.object(api, "fetch_items", side_effect=_fetch_items),
            patch.object(api, "_route_owner_addon_meta", side_effect=lambda i, t="movie": META.get(i, {})),
            patch.object(api, "route_owner_own_id", side_effect=_own_id),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_exact_cleaned_title_only(self):
        ids = api.find_addon_title_ids(ADDON, "Roktofolok", "movie", year="2026")
        self.assertEqual(ids, ["chan:mb-rokto"])

    def test_entry_without_episodes_serves_s1e1_only(self):
        self.assertEqual(api.find_addon_title_ids(ADDON, "Roktofolok", "series", "2026", 1, 1), ["chan:mb-rokto"])
        self.assertEqual(api.find_addon_title_ids(ADDON, "Roktofolok", "series", "2026", 1, 3), [])

    def test_alternative_title_needs_a_matching_year(self):
        ids = api.find_addon_title_ids(ADDON, "Roktofolok", "series", "2026", 1, 3, alt_titles=["Bloodlines"])
        # Netflix's "Bloodlines" (2026) gives its own S1E3 id; the yearless
        # FilmCrateIN "Bloodlines" is not trusted.
        self.assertEqual(ids, ["chan:nf-blood-1-3"])

    def test_wrong_year_is_skipped(self):
        ids = api.find_addon_title_ids(ADDON, "Roktofolok", "movie", year="2019")
        self.assertEqual(ids, [])

    def test_no_search_catalogs_no_requests(self):
        with patch.object(api, "_get_search_catalogs_for_addon", return_value=[]), \
             patch.object(api, "fetch_items", side_effect=AssertionError("searched")):
            self.assertEqual(api.find_addon_title_ids(ADDON, "Roktofolok", "movie"), [])


if __name__ == "__main__":
    unittest.main()
