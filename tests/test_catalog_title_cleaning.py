"""Catalog titles from custom plugins are shown without the release tail, and
a saved plugin card whose post now holds another title is found again."""

import unittest
import unittest.mock
from unittest.mock import patch

from src import custom_plugins
from src.stream_matching import clean_media_title, display_title


class TestCleanMediaTitle(unittest.TestCase):
    def test_release_tails_are_cut(self):
        cases = [
            ("Single Papa (Season 01) Hindi NF WEBSeries", "series", ("Single Papa", None)),
            ("Download Bombay Stories (Season 1) Hindi WEB-DL 1080p", "series", ("Bombay Stories", None)),
            ("Panchayat S04 Complete AMZN WEB-DL", "series", ("Panchayat", None)),
            ("Stranger Things – Season 5 [Hindi-English]", "series", ("Stranger Things", None)),
            ("Mirzapur S03 (2024) Hindi Complete", "series", ("Mirzapur", None)),  # season 3's year
            ("Kota Factory (Season 1 – 3) Hindi", "series", ("Kota Factory", None)),
            ("Gullak (Season 1 – 4) Hindi", "series", ("Gullak", None)),
            ("Gullak Season 1-5", "series", ("Gullak", None)),
            ("Mirzapur Seasons 1 to 3", "series", ("Mirzapur", None)),
            ("Kota Factory (Season 1 & 2)", "series", ("Kota Factory", None)),
            ("Panchayat S01-S03 Hindi WEB-DL 720p", "series", ("Panchayat", None)),
            ("Some Show (Season 21) Hindi TV-Show 1080p | 720p WEB-DL [E19 Added]", "series", ("Some Show", None)),
            ("Some Show (Season 21) Hindi TV-Show 1080p | 720p WEB-DL [E19 Added]", "movie", ("Some Show", None)),
            ("Johnny English (2003) Hindi 720p", "movie", ("Johnny English", "2003")),
            ("Johnny English (2003)", "movie", ("Johnny English", "2003")),
            ("Some Film Hindi Dubbed (2022) 720p", "movie", ("Some Film", "2022")),
            ("Some Film Hindi English (2022) 720p", "movie", ("Some Film", "2022")),
            ("Some Name: The Series (Season 1) Hindi 720p", "series", ("Some Name: The Series", None)),
            ("The Truman Show (1998) Hindi 720p", "movie", ("The Truman Show", "1998")),
            ("Kalki 2898 AD (2024) Hindi HDTS 720p", "movie", ("Kalki 2898 AD", "2024")),
            ("Oh My Ghost (2022) Dual Audio [Hindi + Tamil]", "movie", ("Oh My Ghost", "2022")),
        ]
        for raw, kind, expected in cases:
            self.assertEqual(clean_media_title(raw, kind), expected, raw)

    def test_titles_made_of_release_words_stay(self):
        cases = [
            ("Open Season 2 (2008) Hindi Dubbed", "movie", ("Open Season 2", "2008")),
            ("Hindi Medium (2017)", "movie", ("Hindi Medium", "2017")),
            ("The English Patient", "movie", ("The English Patient", None)),
            ("English Vinglish", "movie", ("English Vinglish", None)),
            ("Movie 43", "movie", ("Movie 43", None)),
            ("BOMBAY STORIES", "series", ("BOMBAY STORIES", None)),
            ("Ocean's 11", "series", ("Ocean's 11", None)),
            ("Season of the Witch", "series", ("Season of the Witch", None)),
        ]
        for raw, kind, expected in cases:
            self.assertEqual(clean_media_title(raw, kind), expected, raw)


class TestDisplayTitle(unittest.TestCase):
    def test_release_names_are_shortened(self):
        for raw, kind, expected in (
                ("Some Show (Season 21) Hindi TV-Show 1080p | 720p WEB-DL [E19 Added]", "series", "Some Show"),
                ("Some Show (Season 4) Hindi", "series", "Some Show"),
                ("Some Film (2022) Dual Audio [Hindi + Tamil]", "movie", "Some Film"),
                ("Some Film [Hindi]", "movie", "Some Film")):
            self.assertEqual(display_title({"title": raw, "type": kind}), expected, raw)
        self.assertEqual(display_title({"id": "tt1", "name": "Some Show S02 Hindi 720p", "type": "tv"}), "Some Show")

    def test_real_names_stay(self):
        for title, kind in (("Johnny English", "movie"), ("Johnny English (2003)", "movie"),
                            ("2gether: The Series", "series"), ("Blade Runner 2049", "movie"), ("", "movie"),
                            ("Sports 1 Hindi", "tv"), ("Sports 4K English", "tv"), ("Sports 1 [Hindi]", "channel")):
            self.assertEqual(display_title({"id": "x:1", "title": title, "type": kind}), title)


class TestFindRouteByTitle(unittest.TestCase):
    def test_exact_title_on_another_post(self):
        scraper = type("S", (), {"id": "custom.site", "catalog_sections": [{"id": "latest", "type": "movie"}]})()
        found = [
            {"id": "site:old", "title": "Bombay Stories", "catalog_title": "BOMBAY STORIES (2026) WEB-DL", "type": "movie"},
            {"id": "site:other", "title": "Bombay Stories Returns", "type": "movie", "year": "2026"},
            {"id": "site:year", "title": "Bombay Stories", "type": "movie", "year": "2019"},
            {"id": "site:new", "title": "Bombay Stories", "catalog_title": "BOMBAY STORIES (2026) Full Movie",
             "type": "movie", "year": "2026"},
        ]
        with patch.object(custom_plugins, "load_all_custom_scrapers", return_value=[scraper]), \
                patch.object(custom_plugins, "fetch_catalog_items", return_value=found):
            self.assertEqual(custom_plugins.find_route_by_title(
                "custom.site", "BOMBAY STORIES", "series", year="2026", exclude_id="site:old"), "site:new")
            self.assertIsNone(custom_plugins.find_route_by_title(
                "custom.site", "Unrelated Title", "movie", exclude_id="site:old"))


class TestRoutePageImdb(unittest.TestCase):
    def page(self, html):
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.read.return_value = html.encode()
        return response

    def lookup(self, html, route):
        custom_plugins._ROUTE_PAGE_IMDB.clear()
        with patch("src.database._is_testing", return_value=False), \
                patch("urllib.request.urlopen", return_value=self.page(html)):
            return custom_plugins.route_page_imdb_id(route)

    def test_one_imdb_link_is_the_title(self):
        html = '<a href="https://www.imdb.com/title/tt42481138/">IMDb</a>'
        self.assertEqual(self.lookup(html, "hdvault4u:https://site/bombay-stories/"), "tt42481138")

    def test_several_or_none_say_nothing(self):
        two = 'imdb.com/title/tt0000001/ imdb.com/title/tt0000002/'
        self.assertIsNone(self.lookup(two, "hdvault4u:https://site/a/"))
        self.assertIsNone(self.lookup("no links", "hdvault4u:https://site/b/"))
        self.assertIsNone(self.lookup(two, "chan:12345"))  # not a page

    def test_plugin_hook_names_the_ids(self):
        # A plugin with get_item_ids answers for its own cards (its site may be
        # blocked for the system DNS); a TMDB-only answer goes through TMDB.
        owner = type("S", (), {"get_item_ids": lambda self, item_id: {}})()
        from src import tmdb_helper
        for ids, expected in (({"imdb_id": "tt46076619", "tmdb_id": "1773286", "type": "movie"}, "tt46076619"),
                              ({"tmdb_id": "259909", "type": "series"}, "tt33043892"),
                              ({}, None)):
            custom_plugins._ROUTE_PAGE_IMDB.clear()
            with patch("src.database._is_testing", return_value=False), \
                    patch.object(custom_plugins, "_route_owner", return_value=owner), \
                    patch.object(custom_plugins, "_plugin_item_ids", return_value=ids), \
                    patch.object(tmdb_helper, "_tmdb_id_to_imdb",
                                 side_effect=lambda i, k: "tt33043892" if (i, k) == ("259909", "tv") else None), \
                    patch("urllib.request.urlopen", side_effect=AssertionError("page fetched")):
                self.assertEqual(custom_plugins.route_page_imdb_id("streamidx:https://site/x"), expected, ids)
        custom_plugins._ROUTE_PAGE_IMDB.clear()
        with patch("src.database._is_testing", return_value=False), \
                patch.object(custom_plugins, "_route_owner", return_value=owner), \
                patch.object(custom_plugins, "_plugin_item_ids", return_value=None):
            self.assertIsNone(custom_plugins.route_page_imdb_id("streamidx:https://site/x"))
        self.assertNotIn("https://site/x", custom_plugins._ROUTE_PAGE_IMDB)  # a failure is not remembered

    def test_page_imdb_must_agree_with_the_card_title(self):
        from src import api
        tmdb = {"title": "BOMBAY STORIES", "original_title": "BOMBAY STORIES"}
        with patch.object(custom_plugins, "route_page_imdb_id", return_value="tt42481138"), \
                patch.object(api.tmdb_helper, "resolve_tmdb_ref", return_value=("1727033", "movie")), \
                patch.object(api.tmdb_helper, "get_tmdb_api_key", return_value="key"), \
                patch.object(api, "_get_cached_request", return_value=tmdb):
            self.assertEqual(api._verified_route_imdb("hdvault4u:https://site/x/", "BOMBAY STORIES", "series"),
                             "tt42481138")
            self.assertIsNone(api._verified_route_imdb("hdvault4u:https://site/x/", "Friends Sex and Games", "series"))


if __name__ == "__main__":
    unittest.main()
