"""Home hero fact lines (src/hero_details.py, home_hero.hero_meta)."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from src import hero_details, home_hero

TMDB_MOVIE = {
    "runtime": 109, "status": "Released", "original_language": "en",
    "external_ids": {"imdb_id": "tt1234567"},
    "release_dates": {"results": [
        {"iso_3166_1": "IN", "release_dates": [{"certification": "A"}]},
        {"iso_3166_1": "US", "release_dates": [{"certification": ""}, {"certification": "R"}]},
    ]},
}
TMDB_TV = {
    "episode_run_time": [45], "status": "Returning Series", "original_language": "ko",
    "number_of_seasons": 2,
    "content_ratings": {"results": [{"iso_3166_1": "GB", "rating": "15"}, {"iso_3166_1": "KR", "rating": "19"}]},
}


class TestDetails(unittest.TestCase):
    def test_runtime(self):
        self.assertEqual(hero_details.format_runtime(109), "1h 49m")
        self.assertEqual(hero_details.format_runtime(120), "2h")
        self.assertEqual(hero_details.format_runtime(45), "45m")
        self.assertEqual(hero_details.format_runtime(None), "")

    def test_movie_details(self):
        facts = hero_details.parse_tmdb_details(TMDB_MOVIE, "movie")
        self.assertEqual(facts, {"runtime": "1h 49m", "runtime_min": 109, "certification": "R",
                                 "status": "Released", "imdb_id": "tt1234567", "language": "en"})

    def test_tv_details_prefer_us_then_gb(self):
        facts = hero_details.parse_tmdb_details(TMDB_TV, "tv")
        self.assertEqual(facts["certification"], "15")
        self.assertEqual(facts["seasons"], "2 Seasons")
        self.assertEqual(facts["runtime"], "45m")

    def test_tmdb_ref(self):
        self.assertEqual(hero_details._tmdb_ref({"id": "tmdb:1726", "type": "movie"}), ("1726", "movie"))
        self.assertEqual(hero_details._tmdb_ref({"id": "tt0371746", "type": "series"}), (None, "tv"))

    def test_tmdb_id_beats_a_numeric_catalog_id(self):
        # A plugin card's id may be the source site's own number.
        self.assertEqual(hero_details._tmdb_ref({"id": "12345", "tmdb_id": 278, "type": "movie"}), ("278", "movie"))

    def test_memo_tells_a_movie_from_a_series(self):
        self.assertNotEqual(hero_details._memo_key({"id": "tmdb:1399", "type": "movie"}),
                            hero_details._memo_key({"id": "tmdb:1399", "type": "series"}))

    def test_nothing_found_is_asked_again(self):
        item = {"id": "tmdb:999001", "type": "movie", "title": "Nothing Yet"}
        try:
            with patch("src.tmdb_helper.get_tmdb_api_key", return_value="key"), \
                 patch("src.api._get_cached_request", return_value=None):
                self.assertEqual(hero_details.fetch(item), {})
            with patch("src.tmdb_helper.get_tmdb_api_key", return_value="key"), \
                 patch("src.api._get_cached_request", side_effect=[TMDB_MOVIE, {"meta": {"imdbRating": "7.1"}}]):
                facts = hero_details.fetch(item)
            self.assertEqual(facts["runtime"], "1h 49m")
            self.assertEqual(facts["imdb_rating"], "7.1")
        finally:
            hero_details._memo.clear()


class TestProviderCards(unittest.TestCase):
    card = {"id": "abc:https://site/post", "type": "other", "title": "Some Film", "imdbRating": "6.1"}
    saved = {"imdb_id": "tt0000123", "tmdb_id": "48340", "tmdb_type": "movie", "metadata_source": "tmdb"}

    def test_saved_match_gives_the_ids(self):
        with patch("src.database.get_cached_metadata", return_value=self.saved):
            item = hero_details.identified(self.card)
        self.assertEqual((item["id"], item["tmdb_id"], item["type"]), ("tt0000123", "48340", "movie"))
        self.assertNotIn("imdbRating", item)  # it was TMDB's score
        self.assertEqual(self.card["id"], "abc:https://site/post")

    def test_unmatched_and_ordinary_items_stay(self):
        with patch("src.database.get_cached_metadata", return_value={"title": "Some Film"}):
            self.assertIs(hero_details.identified(self.card), self.card)
        item = {"id": "tmdb:1", "type": "movie"}
        with patch("src.database.get_cached_metadata", side_effect=AssertionError("looked up")):
            self.assertIs(hero_details.identified(item), item)

    def test_logo_is_looked_up_by_the_matched_id(self):
        from src import title_logos
        remembered = {"movie:abc:https://site/post": "", "movie:tt0000123": "https://x/logo.png"}
        picture = type("P", (), {})()
        with patch("src.database.get_cached_metadata", return_value=self.saved), \
                patch.object(title_logos, "cached_logo", side_effect=remembered.get), \
                patch.object(title_logos, "load_image_into_picture") as load:
            title_logos.load_title_logo(self.card, picture, 440, 130, on_missing=lambda: self.fail("no logo"))
        self.assertEqual(load.call_args.args[0], "https://x/logo.png")
        self.assertEqual(picture._title_logo_key, "movie:tt0000123")


class TestImprove(unittest.TestCase):
    thumb = "https://site/up/x-185x278.jpg"
    art = "https://image.tmdb.org/t/p/w1280/b.jpg"

    def card(self, n=1, **more):
        return {"id": f"abc:https://site/{n}", "type": "movie", "title": f"Film {n}", "year": "2026",
                "medium_cover_image": self.thumb, "background": self.thumb, **more}

    def test_a_poster_is_no_backdrop(self):
        self.assertFalse(hero_details.has_backdrop(self.card()))
        self.assertFalse(hero_details.has_backdrop(self.card(medium_cover_image="https://other/p.jpg")))
        self.assertFalse(hero_details.has_backdrop({"id": "x"}))
        self.assertTrue(hero_details.has_backdrop(self.card(background=self.art)))
        self.assertTrue(hero_details.has_backdrop(self.card(background="https://site/up/y-1280x720.jpg")))

    def test_saved_details_need_no_lookup(self):
        saved = {"id": "other", "background": self.art, "description": "Story", "poster": "https://p/p.jpg"}
        with patch("src.database.get_cached_metadata", return_value=saved), \
                patch.object(hero_details, "_allowed", return_value=True), \
                patch("src.api.fetch_movie_details", side_effect=AssertionError("looked up")):
            found = []
            hero_details.improve([self.card()], [], lambda old, new: found.append(new))
        self.assertEqual((found[0]["background"], found[0]["description"]), (self.art, "Story"))
        self.assertEqual(found[0]["id"], self.card()["id"])  # opens as the catalog's card

    def improve(self, details, shown=6, spares=14, allowed=True):
        cards = [self.card(n) for n in range(shown + spares)]
        found = []
        with patch("src.database.get_cached_metadata", return_value=None), \
                patch.object(hero_details, "_allowed", return_value=allowed), \
                patch("src.api.fetch_movie_details", side_effect=details) as fetch:
            hero_details.improve(cards[:shown], cards[shown:], lambda old, new: found.append((old, new)))
        return found, fetch

    def test_each_shown_title_is_looked_up_once(self):
        found, fetch = self.improve(lambda *_a, **_k: {"background": self.art})
        self.assertEqual(len(found), 6)
        self.assertTrue(all(old["id"] == new["id"] for old, new in found))
        self.assertEqual(fetch.call_count, 6)

    def test_a_title_without_artwork_gives_way_to_another(self):
        def details(item_id, *_a, **_k):
            return {"background": self.art} if item_id.endswith("/1") else None
        found, _fetch = self.improve(details, shown=1, spares=1)
        self.assertEqual([(o["title"], n["title"]) for o, n in found], [("Film 0", "Film 1")])

    def test_lookups_are_limited(self):
        found, fetch = self.improve(lambda *_a, **_k: None)
        self.assertEqual((found, fetch.call_count), ([], hero_details.LOOKUP_ATTEMPTS))

    def test_a_filtered_title_is_reported_for_removal(self):
        found, _fetch = self.improve(lambda *_a, **_k: {"background": self.art}, shown=1, spares=0, allowed=False)
        self.assertEqual([new for _old, new in found], [None])

    def test_real_backdrops_are_left_alone(self):
        with patch("src.api.fetch_movie_details", side_effect=AssertionError("looked up")):
            hero_details.improve([self.card(background=self.art)], [], self.fail)


class TestHeroMeta(unittest.TestCase):
    item = {"type": "movie", "genres": ["Horror", "Thriller"], "year": "2026", "rating": 7.66,
            "original_language": "en"}

    def test_before_details_arrive(self):
        meta = home_hero.hero_meta(self.item)
        self.assertEqual(meta["line1"], ["Movie", "Horror", "2026"])
        self.assertEqual((meta["rating_source"], meta["rating_value"]), ("TMDB", "7.7"))
        self.assertEqual(meta["language"], "EN")
        self.assertEqual(meta["certification"], "")

    def test_with_details(self):
        facts = {"runtime": "1h 49m", "certification": "R", "status": "Released", "imdb_rating": "7.8",
                 "language": "en"}
        meta = home_hero.hero_meta(self.item, facts)
        self.assertEqual(meta["line1"], ["Movie", "Horror", "1h 49m", "2026"])
        self.assertEqual(meta["certification"], "R")
        self.assertEqual(meta["status"], "RELEASED")
        self.assertEqual((meta["rating_source"], meta["rating_value"]), ("IMDb", "7.8"))

    def test_series_shows_seasons(self):
        meta = home_hero.hero_meta({"type": "series", "genres": ["Drama"], "year": "2024"},
                                   {"runtime": "45m", "seasons": "2 Seasons"})
        self.assertEqual(meta["line1"], ["Series", "Drama", "2 Seasons", "2024"])

    def test_placeholder_imdb_rating_falls_back_to_tmdb(self):
        meta = home_hero.hero_meta(self.item, {"imdb_rating": "N/A"})
        self.assertEqual((meta["rating_source"], meta["rating_value"]), ("TMDB", "7.7"))

    def test_rating_text(self):
        for junk in (None, "", 0, "0", "0.0", "N/A", "None", "abc"):
            self.assertEqual(home_hero.rating_text(junk), "", junk)
        self.assertEqual(home_hero.rating_text("7.66667"), "7.7")
        self.assertEqual(home_hero.rating_text(8), "8.0")

    def test_channel_is_neither_movie_nor_series(self):
        meta = home_hero.hero_meta({"type": "channel", "genres": ["News"]}, {"runtime": "Live"})
        self.assertEqual(meta["line1"], ["News", "Live"])


class TestHeroSize(unittest.TestCase):
    def test_title_has_the_details_page_size(self):
        from src.details_hero import DetailsHeroMixin
        self.assertEqual(home_hero.HERO_LOGO_MAX, DetailsHeroMixin.TITLE_LOGO_MAX)

    def test_short_banner_shortens_the_description(self):
        lines = [home_hero.hero_desc_lines(h) for h in (356, 393, 430, 470, 700)]
        self.assertEqual(lines, [0, 1, 2, 3, 3])


if __name__ == "__main__":
    unittest.main()
