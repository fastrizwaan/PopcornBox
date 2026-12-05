"""TMDB id resolution keeps TMDB's own movie / tv kind and never takes a
same-name title of the other kind for an IMDb id (tt14902008, the 2022 Tamil
film "Oh My Ghost", is TMDB movie 1023568, not the Thai series tv/82792)."""

import unittest
from unittest.mock import patch

from src import home_hero, share_links, tmdb_helper
from src.stream_matching import stream_language_mismatch

FIND_MOVIE = {"movie_results": [{"id": 1023568, "title": "Oh My Ghost"}], "tv_results": []}
FIND_NONE = {"movie_results": [], "tv_results": []}
SEARCH_TV = {"results": [{"id": 82792, "name": "Oh My Ghost", "first_air_date": "2018-09-24"}]}
SEARCH_MOVIE = {"results": [{"id": 1023568, "title": "Oh My Ghost", "release_date": "2022-12-30"}]}
EXTERNAL = {"tv/82792": "tt9048794", "movie/1023568": "tt14902008"}


def fake_request(find):
    def request(url, *args, **kwargs):
        if "/find/" in url:
            return find
        if "/search/tv" in url:
            return SEARCH_TV
        if "/search/movie" in url:
            return SEARCH_MOVIE
        for path, imdb in EXTERNAL.items():
            if f"/3/{path}?" in url:
                return {"external_ids": {"imdb_id": imdb}}
        return None
    return request


class TestResolveTmdbRef(unittest.TestCase):
    def resolve(self, find, *args, **kwargs):
        with patch.object(tmdb_helper, "get_tmdb_api_key", return_value="key"), \
                patch.object(tmdb_helper, "_get_cached_request", side_effect=fake_request(find)):
            return tmdb_helper.resolve_tmdb_ref(*args, **kwargs)

    def test_imdb_id_keeps_tmdb_kind_when_opened_as_series(self):
        self.assertEqual(self.resolve(FIND_MOVIE, "tt14902008", "series", "Oh My Ghost"), ("1023568", "movie"))
        self.assertEqual(self.resolve(FIND_MOVIE, "tt14902008", "movie", "Oh My Ghost"), ("1023568", "movie"))

    def test_title_fallback_needs_the_same_imdb_id(self):
        # /find has nothing: the TV show of the same name links another IMDb
        # id and is skipped; the movie links back to tt14902008.
        self.assertEqual(self.resolve(FIND_NONE, "tt14902008", "series", "Oh My Ghost"), ("1023568", "movie"))

    def test_title_fallback_rejects_every_mismatch(self):
        with patch.dict(EXTERNAL, {"movie/1023568": "tt0000001"}):
            self.assertEqual(self.resolve(FIND_NONE, "tt14902008", "series", "Oh My Ghost"), (None, "tv"))

    def test_plain_ids_keep_the_requested_kind(self):
        self.assertEqual(self.resolve(FIND_NONE, "tmdb:82792", "series"), ("82792", "tv"))
        self.assertEqual(self.resolve(FIND_NONE, "bolly:m:550", "series"), ("550", "movie"))
        self.assertEqual(tmdb_helper.resolve_to_tmdb_id("tmdb:550"), "550")


class TestTmdbLinks(unittest.TestCase):
    def test_link_uses_tmdb_kind(self):
        details = {"tmdb_id": "1023568", "tmdb_type": "movie", "type": "series"}
        self.assertEqual(share_links.tmdb_link(details, "series"), "https://www.themoviedb.org/movie/1023568")
        self.assertEqual(share_links.tmdb_link({"tmdb_id": "82792"}, "series"), "https://www.themoviedb.org/tv/82792")

    def test_hero_shows_tmdb_next_to_imdb(self):
        item = {"type": "movie", "rating": 7.66}
        meta = home_hero.hero_meta(item, {"imdb_rating": "7.8", "tmdb_rating": "6.9"})
        self.assertEqual(meta["ratings"], [("IMDb", "7.8"), ("TMDB", "6.9")])
        # A card's own rating may be IMDb's: it is not shown as TMDB next to IMDb.
        meta = home_hero.hero_meta(item, {"imdb_rating": "7.8", "tmdb_id": "550"})
        self.assertEqual(meta["ratings"], [("IMDb", "7.8"), ("TMDB", "")])
        meta = home_hero.hero_meta(item)
        self.assertEqual(meta["ratings"], [("TMDB", "7.7")])

    def test_new_title_without_scores_still_links_both(self):
        # The Twist (2026): tt43651031 / TMDB movie 1810464, no ratings yet.
        meta = home_hero.hero_meta({"type": "movie"}, {"imdb_id": "tt43651031", "tmdb_id": "1810464"})
        self.assertEqual(meta["ratings"], [("IMDb", ""), ("TMDB", "")])
        self.assertEqual((meta["rating_source"], meta["rating_value"]), ("", ""))
        meta = home_hero.hero_meta({"type": "movie"}, {"imdb_id": "tt43651031", "tmdb_rating": "6.1"})
        self.assertEqual(meta["ratings"], [("IMDb", ""), ("TMDB", "6.1")])
        self.assertEqual((meta["rating_source"], meta["rating_value"]), ("TMDB", "6.1"))


class TestReleaseLanguage(unittest.TestCase):
    def test_other_language_release_is_another_film(self):
        korean = {"name": "StreamIMDB Server 1 1080p",
                  "title": "Oh My Ghost (2022)\n1080p | HLS | Oh.My.Ghost.2022.KOREAN.1080p.WEBRip.x264.AAC-[YTS.MX].mp4"}
        self.assertEqual(stream_language_mismatch(korean, "ta"), "ko")
        self.assertEqual(stream_language_mismatch(korean, "ko"), "")

    def test_dubs_and_untagged_releases_stay(self):
        for name in ("Oh.My.Ghost.2022.Tamil.1080p.mkv", "Oh.My.Ghost.2022.1080p.mkv",
                     "Oh.My.Ghost.2022.Telugu.1080p.mkv", "Oh.My.Ghost.2022.Hindi.1080p.mkv",
                     "Oh.My.Ghost.2022.English.1080p.mkv", "Oh.My.Ghost.2022.Dual.Audio.Korean.mkv",
                     "Oh.My.Ghost.2022.Korean.ESub.mkv"):
            self.assertEqual(stream_language_mismatch({"filename": name}, "ta"), "", name)
        self.assertEqual(stream_language_mismatch({"filename": "X.2022.KOREAN.mkv"}, ""), "")


if __name__ == "__main__":
    unittest.main()
