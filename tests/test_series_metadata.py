import unittest
from unittest.mock import patch, MagicMock
import json

from src import api


class TestSeriesMetadata(unittest.TestCase):

    def test_is_valid_meta_rejects_id_placeholders(self):
        # Raw ID title with no description and no videos should be rejected
        self.assertFalse(api.is_valid_meta({
            "id": "tt43439241",
            "title": "tt43439241",
            "description": "No synopsis available.",
            "videos": [],
            "type": "series"
        }))
        self.assertFalse(api.is_valid_meta({
            "id": "tt43439241",
            "title": "TT43439241",
            "description": "",
            "videos": [],
            "type": "series"
        }))
        # Radio stream placeholder should be rejected
        self.assertFalse(api.is_valid_meta({
            "id": "tt43439241",
            "title": "tt43439241",
            "description": "Stream tt43439241 live - Indian FM Radio HD on Stremio.",
            "videos": [],
            "type": "series"
        }))

    def test_is_valid_meta_accepts_rich_metadata(self):
        # Real title and real synopsis
        self.assertTrue(api.is_valid_meta({
            "id": "tt43439241",
            "title": "Headline",
            "description": "Dhaka, 2006. When a massive money-laundering exposé is wiped from existence...",
            "videos": [],
            "type": "series"
        }))
        # Real title and videos
        self.assertTrue(api.is_valid_meta({
            "id": "tt43439241",
            "title": "Headline",
            "description": "No synopsis available.",
            "videos": [{"season": 1, "episode": 1, "title": "Pilot"}],
            "type": "series"
        }))

    def test_merge_metadata(self):
        base = {
            "id": "tt43439241",
            "title": "tt43439241",
            "description": "No synopsis available.",
            "videos": [
                {"id": "tt43439241:1:1", "season": 1, "episode": 1, "title": "Almost Famous"},
                {"id": "tt43439241:1:2", "season": 1, "episode": 2, "title": "The Insiders"}
            ],
            "imdbRating": "6.9",
            "type": "series"
        }
        extra = {
            "id": "tt43439241",
            "title": "Headline",
            "description": "Dhaka, 2006. An investigative journalist uncovers...",
            "medium_cover_image": "https://banglaplex.biz/poster.jpg",
            "background": "https://banglaplex.biz/bg.jpg",
            "genres": ["Drama", "Bengali Web Series"],
            "year": "2026",
            "type": "series"
        }
        merged = api.merge_metadata(base, extra)
        self.assertEqual(merged["title"], "Headline")
        self.assertEqual(merged["description"], "Dhaka, 2006. An investigative journalist uncovers...")
        self.assertEqual(len(merged["videos"]), 2)
        self.assertEqual(merged["medium_cover_image"], "https://banglaplex.biz/poster.jpg")
        self.assertEqual(merged["imdbRating"], "6.9")
        self.assertEqual(merged["year"], "2026")

    def test_series_fallback_video_synthesis(self):
        # Test that _save_and_return_meta creates Episode 1 if a series has 0 videos
        meta = {
            "id": "tt43695931",
            "title": "Dahan",
            "description": "Can a person's memories remain alive...",
            "type": "series",
            "videos": []
        }
        res = api._save_and_return_meta(meta, "tt43695931", media_type="series", title="Dahan")
        self.assertEqual(len(res["videos"]), 1)
        v0 = res["videos"][0]
        self.assertEqual(v0["season"], 1)
        self.assertEqual(v0["episode"], 1)
        self.assertEqual(v0["id"], "tt43695931:1:1")
        self.assertEqual(v0["title"], "Dahan")


if __name__ == "__main__":
    unittest.main()


class TestCinemetaEpisodes(unittest.TestCase):
    """Series episodes come from Cinemeta's one request for each season whose
    episode count equals TMDb's; the other seasons still come from TMDb."""

    def _future(self, videos):
        from concurrent.futures import Future
        f = Future()
        f.set_result({"meta": {"videos": videos}})
        return f

    def test_matching_seasons_come_from_cinemeta(self):
        from src import tmdb_helper
        videos = [
            {"season": 0, "episode": 1, "name": "Special"},
            {"season": 1, "episode": 1, "name": "Pilot", "overview": "o",
             "released": "2008-01-20T00:00:00.000Z", "thumbnail": "https://t/1.jpg"},
            {"season": 1, "episode": 2, "name": "Cat's in the Bag"},
            {"season": 2, "episode": 1, "name": "Seven Thirty-Seven"},
        ]
        seasons = [{"season_number": 0, "episode_count": 1},
                   {"season_number": 1, "episode_count": 2},
                   {"season_number": 2, "episode_count": 13}]
        got = tmdb_helper._cinemeta_episodes_matching(self._future(videos), seasons, "tt0903747")
        # Season 2 differs (1 vs 13): left to TMDb. Specials are not listed.
        self.assertEqual(sorted(got), [1])
        self.assertEqual(got[1][0], {
            "id": "tt0903747:1:1", "title": "Pilot", "name": "Pilot", "season": 1, "episode": 1,
            "overview": "o", "released": "2008-01-20", "thumbnail": "https://t/1.jpg"})
        self.assertEqual(got[1][1]["id"], "tt0903747:1:2")

    def test_season_requests_only_for_seasons_cinemeta_lacks(self):
        from src import tmdb_helper
        requested = []
        tv = {"id": 1396, "name": "Breaking Bad", "first_air_date": "2008-01-20",
              "external_ids": {"imdb_id": "tt0903747"},
              "seasons": [{"season_number": 1, "episode_count": 1},
                          {"season_number": 2, "episode_count": 1}]}

        def fake_request(url, *a, **k):
            requested.append(url)
            if "cinemeta" in url:
                return {"meta": {"videos": [{"season": 1, "episode": 1, "name": "Pilot"}]}}
            if "/find/" in url:
                return {"tv_results": [{"id": 1396}]}
            if "/season/2" in url:
                return {"episodes": [{"episode_number": 1, "name": "Seven Thirty-Seven"}]}
            if "/tv/1396" in url:
                return tv
            return None

        with patch.object(tmdb_helper, "_get_cached_request", side_effect=fake_request), \
                patch.object(tmdb_helper, "resolve_to_tmdb_id", return_value=1396), \
                patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"):
            details = tmdb_helper.fetch_tmdb_standalone_metadata("tt0903747", "series")
        self.assertEqual([(v["season"], v["episode"], v["title"]) for v in details["videos"]],
                         [(1, 1, "Pilot"), (2, 1, "Seven Thirty-Seven")])
        self.assertFalse(any("/season/1" in u for u in requested))
        self.assertTrue(any("/season/2" in u for u in requested))
