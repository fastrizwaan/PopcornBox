"""Search results pass the content filters before they become cards.

Under Kids Safe Mode a search result without an age rating is looked up
first (one TMDb request for a tmdb: id). A vote score is not an age rating.
A search result whose lookup fails is dropped, not shown unchecked; browse
rows keep their older, cheaper rule.
"""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import content_filters as cf  # noqa: E402
from src import tmdb_helper  # noqa: E402


def _tmdb(tmdb_id, title, rating=7.5, **extra):
    return {"id": f"tmdb:{tmdb_id}", "raw_id": tmdb_id, "title": title,
            "type": "movie", "rating": rating, "genres": ["Comedy"], **extra}


class _Filters:
    """Patch the content-filter settings and the local metadata cache."""

    def __init__(self, kids, hide_adult=True):
        self.patches = [
            patch.object(cf.database, "is_kids_safe_mode", return_value=kids),
            patch.object(cf.database, "is_adult_content_hidden", return_value=hide_adult or kids),
            patch.object(cf.database, "hydrate_items_from_metadata", return_value=None),
            patch.object(cf.database, "get_cached_metadata", return_value=None),
        ]

    def __enter__(self):
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()


class AgeCertificationTests(unittest.TestCase):
    def test_vote_scores_are_not_age_ratings(self):
        self.assertEqual(cf.item_age_certification({"rating": 7.6}), "")
        self.assertEqual(cf.item_age_certification({"rating": "8.1"}), "")
        self.assertEqual(cf.item_age_certification({"certification": "7.0"}), "")

    def test_age_ratings_are_kept(self):
        self.assertEqual(cf.item_age_certification({"certification": "pg-13"}), "PG-13")
        self.assertEqual(cf.item_age_certification({"certification": "16"}), "16")
        self.assertEqual(cf.item_age_certification({"rating": "TV-MA"}), "TV-MA")


class SearchPrefilterTests(unittest.TestCase):
    def test_kids_mode_looks_up_scored_results_and_drops_mature(self):
        certs = {293660: "R", 10193: "G"}

        def lookup(tmdb_id, media_type="movie", timeout=6.0):
            return {"certification": certs[int(tmdb_id)], "all_certifications": [], "adult": False}

        items = [_tmdb(293660, "Deadpool"), _tmdb(10193, "Toy Story 3")]
        with _Filters(kids=True), \
                patch.object(tmdb_helper, "fetch_tmdb_certification", side_effect=lookup) as fetch:
            out = cf.prefilter_kids_safe_items(items, drop_unverified=True)
        self.assertEqual([it["title"] for it in out], ["Toy Story 3"])
        self.assertEqual(fetch.call_count, 2)

    def test_failed_lookup_drops_search_result_after_one_retry(self):
        items = [_tmdb(1, "Unknown")]
        with _Filters(kids=True), \
                patch.object(tmdb_helper, "fetch_tmdb_certification", return_value=None) as fetch:
            out = cf.prefilter_kids_safe_items(list(items), drop_unverified=True)
        self.assertEqual(out, [])
        self.assertEqual(fetch.call_count, 2)

    def test_retry_recovers_a_refused_lookup(self):
        answers = iter([None, {"certification": "PG", "all_certifications": [], "adult": False}])
        with _Filters(kids=True), \
                patch.object(tmdb_helper, "fetch_tmdb_certification", side_effect=lambda *a, **k: next(answers)):
            out = cf.prefilter_kids_safe_items([_tmdb(2, "Paddington")], drop_unverified=True)
        self.assertEqual([it["title"] for it in out], ["Paddington"])
        self.assertEqual(out[0]["certification"], "PG")

    def test_tt_ids_use_the_full_resolver(self):
        item = {"id": "tt0000001", "title": "Old Film", "type": "movie", "rating": 6.0}
        with _Filters(kids=True), \
                patch.object(tmdb_helper, "fetch_tmdb_certification") as fast, \
                patch.object(tmdb_helper, "fetch_title_language_and_genres",
                             return_value={"certification": "TV-MA", "adult": False}) as full:
            out = cf.prefilter_kids_safe_items([item], drop_unverified=True)
        self.assertEqual(out, [])
        fast.assert_not_called()
        full.assert_called_once()

    def test_browse_rows_keep_the_old_rule(self):
        items = [_tmdb(3, "Scored"), _tmdb(4, "Unscored", rating=None)]
        with _Filters(kids=True), \
                patch.object(tmdb_helper, "fetch_tmdb_certification", return_value=None) as fetch:
            out = cf.prefilter_kids_safe_items(list(items))
        # The scored item is not looked up; a failed lookup is kept, as before.
        self.assertEqual([it["title"] for it in out], ["Scored", "Unscored"])
        self.assertEqual([c.args[0] for c in fetch.call_args_list], [4, 4])

    def test_hide_adult_only_makes_no_lookups(self):
        items = [_tmdb(5, "Film"), _tmdb(6, "Adult Film", adult=True)]
        with _Filters(kids=False, hide_adult=True), \
                patch.object(tmdb_helper, "fetch_tmdb_certification") as fetch:
            out = cf.prefilter_kids_safe_items(list(items), drop_unverified=True)
        self.assertEqual([it["title"] for it in out], ["Film"])
        fetch.assert_not_called()

    def test_filters_off_leaves_results_alone(self):
        items = [_tmdb(7, "Film"), _tmdb(8, "Adult Film", adult=True)]
        with _Filters(kids=False, hide_adult=False), \
                patch.object(tmdb_helper, "fetch_tmdb_certification") as fetch:
            out = cf.prefilter_kids_safe_items(list(items), drop_unverified=True)
        self.assertEqual(len(out), 2)
        fetch.assert_not_called()


class TmdbCertificationLookupTests(unittest.TestCase):
    def test_one_request_with_release_dates(self):
        details = {"adult": False, "release_dates": {"results": [
            {"iso_3166_1": "US", "release_dates": [{"certification": "R"}]}]}}
        with patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"), \
                patch.object(tmdb_helper, "_get_cached_request", return_value=details) as req:
            res = tmdb_helper.fetch_tmdb_certification(293660, "movie")
        self.assertEqual(res["certification"], "R")
        self.assertEqual(req.call_count, 1)
        self.assertIn("/movie/293660?", req.call_args.args[0])
        self.assertIn("append_to_response=release_dates", req.call_args.args[0])

    def test_missing_answer_is_none_not_unrated(self):
        with patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"), \
                patch.object(tmdb_helper, "_get_cached_request", return_value={"id": 1}):
            self.assertIsNone(tmdb_helper.fetch_tmdb_certification(1, "movie"))
        with patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"), \
                patch.object(tmdb_helper, "_get_cached_request", return_value=None):
            self.assertIsNone(tmdb_helper.fetch_tmdb_certification(1, "series"))


if __name__ == "__main__":
    unittest.main()
