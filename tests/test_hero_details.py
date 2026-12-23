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
    def test_text_block_grows_with_the_banner(self):
        self.assertEqual(home_hero.hero_size_for(400)[1], "")
        self.assertEqual(home_hero.hero_size_for(520)[1], "size-l")
        self.assertEqual(home_hero.hero_size_for(700)[1], "size-xl")
        small, large = home_hero.hero_size_for(400)[2], home_hero.hero_size_for(700)[2]
        self.assertGreater(large[0], small[0])
        self.assertGreater(large[1], small[1])
        # A short banner shows less text, so its title clears the header bar.
        lines = [home_hero.hero_size_for(h)[5] for h in (300, 380, 420, 470, 700)]
        self.assertEqual(lines, [0, 1, 2, 3, 3])


if __name__ == "__main__":
    unittest.main()
