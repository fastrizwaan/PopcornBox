"""Search results pass the content filters before they become cards.

A search result without an age rating is looked up first (one TMDb
request for a tmdb: id), under Kids Safe Mode and under Hide 18+. A vote score is not an age rating.
Under Kids Safe Mode (and R-Rated / 18+ Only) a title whose lookup fails
is dropped, not shown unchecked, in search and browse rows alike.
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

    def __init__(self, kids, hide_adult=True, hide_restricted=False, adults_only=False,
                 eighteen_only=False):
        adults_only = adults_only or eighteen_only
        self.patches = [
            patch.object(cf.database, "is_kids_safe_mode", return_value=kids),
            patch.object(cf.database, "is_restricted_content_hidden", return_value=hide_restricted),
            patch.object(cf.database, "is_adults_only_mode", return_value=adults_only),
            patch.object(cf.database, "is_18_only_mode", return_value=eighteen_only),
            patch.object(cf.database, "is_adult_content_hidden",
                         return_value=hide_adult or hide_restricted or kids or adults_only),
            patch.object(cf.database, "hydrate_items_from_metadata", return_value=None),
            patch.object(cf.database, "get_cached_metadata", return_value=None),
            patch.object(cf.database, "get_cached_item_ratings", return_value={}),
            patch.object(cf.database, "save_item_ratings", return_value=None),
            patch.object(cf, "_on_ui_thread", return_value=False),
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

    def test_tt_ids_use_the_imdb_rating_lookup(self):
        item = {"id": "tt0000001", "title": "Old Film", "type": "movie", "rating": 6.0}
        with _Filters(kids=True), \
                patch.object(tmdb_helper, "fetch_tmdb_rating_by_imdb",
                             return_value={"certification": "TV-MA", "adult": False}) as by_imdb, \
                patch.object(tmdb_helper, "fetch_title_language_and_genres") as full:
            out = cf.prefilter_kids_safe_items([item], drop_unverified=True)
        self.assertEqual(out, [])
        by_imdb.assert_called_once()
        full.assert_not_called()

    def test_other_ids_use_the_title_resolver(self):
        item = {"id": "kitsu:1", "title": "Some Anime", "type": "series"}
        with _Filters(kids=True), \
                patch.object(tmdb_helper, "fetch_title_language_and_genres",
                             return_value={"certification": "TV-PG"}) as full:
            out = cf.prefilter_kids_safe_items([item])
        self.assertEqual(out, [item])
        full.assert_called_once()

    def test_browse_rows_look_up_unrated_items(self):
        items = [_tmdb(3, "Scored"), _tmdb(4, "Unscored", rating=None)]
        with _Filters(kids=True), \
                patch.object(tmdb_helper, "fetch_tmdb_certification", return_value=None) as fetch:
            out = cf.prefilter_kids_safe_items(list(items))
        # A vote score is not an age rating; a failed lookup is dropped under
        # Kids Safe Mode, in rows as in search.
        self.assertEqual(out, [])
        self.assertEqual(sorted(c.args[0] for c in fetch.call_args_list), [3, 3, 4, 4])

    def test_hide_adult_looks_up_search_results(self):
        # Blonde (2022) is NC-17; TMDb's search answer carries no rating.
        answers = {
            5: {"certification": "R", "all_certifications": ["R"], "adult": False},
            6: {"certification": "NC-17", "all_certifications": ["NC-17"], "adult": False},
            7: {"certification": "A", "all_certifications": ["A", "NC-17"], "adult": False},
            8: None,
        }
        items = [_tmdb(5, "Deadpool"), _tmdb(6, "Blonde"), _tmdb(7, "Foreign Cut"),
                 _tmdb(8, "Unknown"), _tmdb(9, "Adult Film", adult=True)]
        with _Filters(kids=False, hide_adult=True), \
                patch.object(tmdb_helper, "fetch_tmdb_certification",
                             side_effect=lambda tid, **k: answers[int(tid)]):
            out = cf.prefilter_kids_safe_items(list(items), drop_unverified=True)
        # R is not explicit; a failed lookup is kept, as Hide 18+ did before.
        self.assertEqual([it["title"] for it in out], ["Deadpool", "Unknown"])

    def test_hide_adult_browse_rows_drop_unrated_movies(self):
        # Another Gay Movie: US NR. Scandalous Sex: TMDb lists no rating.
        answers = {5: {"certification": "PG-13"}, 6: {"certification": "NR"},
                   7: {"certification": "NR"}}
        items = [_tmdb(5, "Film"), _tmdb(6, "Another Gay Movie"), _tmdb(7, "Scandalous Sex"),
                 _tmdb(8, "Adult Film", adult=True)]
        with _Filters(kids=False, hide_adult=True), \
                patch.object(tmdb_helper, "fetch_tmdb_certification",
                             side_effect=lambda tid, **k: answers[int(tid)]) as fetch:
            out = cf.prefilter_kids_safe_items(list(items))
        self.assertEqual([it["title"] for it in out], ["Film"])
        self.assertEqual(fetch.call_count, 3)

    def test_no_lookups_on_the_ui_thread(self):
        items = [_tmdb(5, "Film")]
        with _Filters(kids=False, hide_adult=True), \
                patch.object(cf, "_on_ui_thread", return_value=True), \
                patch.object(tmdb_helper, "fetch_tmdb_certification") as fetch:
            out = cf.prefilter_kids_safe_items(list(items))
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



def _release_dates(**by_country):
    return {"release_dates": {"results": [
        {"iso_3166_1": iso, "release_dates": [{"certification": c}]} for iso, c in by_country.items()]}}


class KidsRatingRuleTests(unittest.TestCase):
    """Kids mode judges a title by one country's rating, the same table the
    TMDb list filter uses, not by the strictest rating anywhere."""

    def setUp(self):
        p = patch.object(tmdb_helper, "get_user_country_code", return_value="IN")
        p.start()
        self.addCleanup(p.stop)

    def _mature(self, item):
        with _Filters(kids=True):
            return cf.is_mature_item(item, check_cache=False)

    def test_region_rating_wins_over_stricter_foreign_ratings(self):
        details = _release_dates(US="PG-13", IN="U/A 13+", AU="M", DE="12", SG="15+")
        cert = tmdb_helper.extract_tmdb_certification(details, "movie")
        self.assertEqual((cert, details["certification_country"]), ("U/A 13+", "IN"))
        item = {"type": "movie", "certification": cert, "certification_country": "IN",
                "all_certifications": details["all_certifications"], "genres": ["Science Fiction"]}
        self.assertFalse(self._mature(item))

    def test_falls_back_to_us_when_region_has_no_rating(self):
        details = _release_dates(US="R", SG="M18")
        cert = tmdb_helper.extract_tmdb_certification(details, "movie")
        self.assertEqual((cert, details["certification_country"]), ("R", "US"))

    def test_tv_uses_us_ratings(self):
        details = {"content_ratings": {"results": [
            {"iso_3166_1": "IN", "rating": "U/A 16+"}, {"iso_3166_1": "US", "rating": "TV-PG"}]}}
        cert = tmdb_helper.extract_tmdb_certification(details, "tv")
        self.assertEqual((cert, details["certification_country"]), ("TV-PG", "US"))

    def test_explicit_adult_rating_anywhere_still_counts(self):
        details = _release_dates(US="R", FR="X")
        self.assertEqual(tmdb_helper.extract_tmdb_certification(details, "movie"), "X")
        self.assertTrue(self._mature({"type": "movie", "certification": "PG", "certification_country": "US",
                                      "all_certifications": ["PG", "XXX"]}))
        # R18 is an ordinary R film in New Zealand.
        details = _release_dates(US="PG-13", NZ="R18")
        self.assertEqual(tmdb_helper.extract_tmdb_certification(details, "movie"), "PG-13")

    def test_a_depends_on_its_country(self):
        self.assertTrue(self._mature({"type": "movie", "certification": "A", "certification_country": "IN",
                                      "genres": ["Action"]}))
        self.assertFalse(self._mature({"type": "movie", "certification": "A", "certification_country": "ES",
                                       "genres": ["Action"]}))

    def test_list_filter_and_title_check_agree(self):
        for (iso, kind), allowed in tmdb_helper.KIDS_ALLOWED_CERTIFICATIONS.items():
            item_type = "series" if kind == "tv" else "movie"
            for cert in allowed:
                self.assertFalse(self._mature({"type": item_type, "certification": cert,
                                               "certification_country": iso, "genres": ["Drama"]}),
                                 (iso, kind, cert))
        self.assertTrue(self._mature({"type": "series", "certification": "TV-MA",
                                      "certification_country": "US", "genres": ["Drama"]}))
        self.assertTrue(self._mature({"type": "movie", "certification": "U/A 16+",
                                      "certification_country": "IN", "genres": ["Drama"]}))

    def test_hong_kong_categories(self):
        # Crazy Love (1993): Hong Kong Category III is its only rating.
        details = _release_dates(HK="III")
        cert = tmdb_helper.extract_tmdb_certification(details, "movie")
        item = {"type": "movie", "title": "Crazy Love", "certification": cert,
                "certification_country": details["certification_country"], "genres": ["Romance"]}
        self.assertEqual((cert, item["certification_country"]), ("III", "HK"))
        self.assertTrue(self._mature(item))
        with _Filters(kids=False, hide_adult=True):
            self.assertTrue(cf.is_adult_item(item, check_cache=False))
        self.assertTrue(self._mature(dict(item, certification="IIB")))
        self.assertFalse(self._mature(dict(item, certification="IIA")))
        # A Category III elsewhere does not override a US or regional rating.
        details = _release_dates(US="R", HK="III", IN="A")
        self.assertEqual(tmdb_helper.extract_tmdb_certification(details, "movie"), "A")

    def test_tv_ma_is_18_plus(self):
        details = {"content_ratings": {"results": [{"iso_3166_1": "US", "rating": "TV-MA"}]}}
        cert = tmdb_helper.extract_tmdb_certification(details, "tv")
        item = {"type": "series", "title": "MobLand", "certification": cert, "genres": ["Crime"]}
        self.assertEqual(cert, "TV-MA")
        with _Filters(kids=False, hide_adult=True):
            self.assertTrue(cf.is_adult_item(item, check_cache=False))
            self.assertTrue(cf.is_adult_item(dict(item, certification="TVMA"), check_cache=False))
            self.assertFalse(cf.is_adult_item(dict(item, certification="TV-14"), check_cache=False))

    def test_nc17_is_18_plus_however_written(self):
        item = {"type": "movie", "title": "Blonde", "genres": ["Drama"]}
        with _Filters(kids=False, hide_adult=True):
            for cert in ("NC-17", "NC17", "NC 17", "nc-17", "Rated NC-17"):
                self.assertTrue(cf.is_adult_item(dict(item, certification=cert), check_cache=False), cert)
            self.assertFalse(cf.is_adult_item(dict(item, certification="R"), check_cache=False))

    def test_18_plus_ratings_however_written(self):
        item = {"type": "movie", "title": "Q", "genres": ["Drama"]}
        with _Filters(kids=False, hide_adult=True):
            for cert in ("TV MA", "TV-MA-L", "TV-MA-S", "FSK18", "BBFC 18", "R 18",
                         "M18", "C18", "K-18", "-18", "R21", "U/A 18+"):
                self.assertTrue(cf.is_adult_item(dict(item, certification=cert), check_cache=False), cert)
            for cert in ("16+", "MA 15+", "TV-14", "PG-13", "R", "15", "7.8"):
                self.assertFalse(cf.is_adult_item(dict(item, certification=cert), check_cache=False), cert)

    def test_india_a_is_adults_only(self):
        item = {"type": "movie", "title": "Q", "certification": "A", "genres": ["Drama"]}
        with _Filters(kids=False, hide_adult=True):
            self.assertTrue(cf.is_adult_item(dict(item, certification_country="IN"), check_cache=False))
            # In Spain, Mexico and Macau "A" means all ages.
            for iso in ("ES", "MX", "MO", None):
                self.assertFalse(cf.is_adult_item(dict(item, certification_country=iso), check_cache=False), iso)

    def test_r_rated_is_hidden_only_by_hide_restricted(self):
        item = {"type": "movie", "title": "Q", "genres": ["Crime"]}
        restricted = ("R", "Rated R", "MPAA: R", "16", "FSK 16", "R-16", "17", "17+", "M17",
                      "TV-MA", "NC-17", "18")
        milder = ("PG-13", "R-13", "15", "TV-14", "PG")
        with _Filters(kids=False, hide_adult=True):
            self.assertFalse(cf.is_adult_item(dict(item, certification="R"), check_cache=False))
            self.assertFalse(cf.is_adult_item(dict(item, certification="16"), check_cache=False))
        with _Filters(kids=False, hide_restricted=True):
            for cert in restricted:
                self.assertTrue(cf.is_adult_item(dict(item, certification=cert), check_cache=False), cert)
                self.assertTrue(cf.is_content_filtered(dict(item, certification=cert), check_cache=False), cert)
            for cert in milder:
                self.assertFalse(cf.is_adult_item(dict(item, certification=cert), check_cache=False), cert)

    def test_hide_restricted_hides_sex_titles_whatever_the_rating(self):
        # Sex with P3 (2022): a 15-rated Danish documentary series.
        item = {"type": "series", "title": "Sex with P3", "genres": ["Documentary"],
                "certification": "15"}
        with _Filters(kids=False, hide_adult=True):
            self.assertFalse(cf.is_adult_item(item, check_cache=False))
        with _Filters(kids=False, hide_restricted=True):
            for title in ("Sex with P3", "Sexify", "Lust Stories", "Porn Stars", "18+ Only"):
                self.assertTrue(cf.is_adult_item(dict(item, title=title), check_cache=False), title)
            for title in ("Essex Boys", "Middlesex", "Comic Strip", "Swing Kids"):
                self.assertFalse(cf.is_adult_item(dict(item, title=title), check_cache=False), title)

    def test_hide_restricted_hides_unrated_documentaries(self):
        # Indie Sex (2007): an NR documentary series.
        item = {"type": "series", "title": "Indie Sex", "genres": ["Documentary"], "certification": "NR"}
        with _Filters(kids=False, hide_adult=True):
            self.assertFalse(cf.is_adult_item(item, check_cache=False))
        with _Filters(kids=False, hide_restricted=True):
            self.assertTrue(cf.is_adult_item(item, check_cache=False))

    def test_tmdb_title_with_no_rating_is_unrated(self):
        # Scandalous Sex (2004): TMDb lists only a blank US release.
        details = {"release_dates": {"results": [
            {"iso_3166_1": "US", "release_dates": [{"certification": ""}]}]}}
        self.assertEqual(tmdb_helper.extract_tmdb_certification(details, "movie"), "NR")
        # Ratings that were not fetched are still unknown, not unrated.
        self.assertEqual(tmdb_helper.extract_tmdb_certification({}, "movie"), "")
        item = {"type": "movie", "title": "Scandalous Sex", "genres": ["Drama", "Romance"],
                "certification": "NR"}
        with _Filters(kids=False, hide_adult=True):
            self.assertTrue(cf.is_adult_item(item, check_cache=False))
            # A series TMDb lists no rating for is unrated too.
            self.assertEqual(tmdb_helper.extract_tmdb_certification(
                {"content_ratings": {"results": []}}, "series"), "NR")
            self.assertTrue(cf.is_adult_item(dict(item, type="series"), check_cache=False))
            # Unrated documentaries and concerts stay.
            self.assertFalse(cf.is_adult_item(dict(item, title="K2", genres=["Documentary"]),
                                              check_cache=False))

    def test_discover_params(self):
        self.assertEqual(tmdb_helper.kids_discover_params("movie"),
                         {"certification_country": "IN", "certification": "U|UA|U/A 7+|U/A 13+"})
        self.assertEqual(tmdb_helper.kids_discover_params("series"),
                         {"certification_country": "US", "certification": "TV-Y|TV-Y7|TV-G|TV-PG|TV-14"})
        with patch.object(tmdb_helper, "get_user_country_code", return_value="BR"):
            self.assertEqual(tmdb_helper.kids_discover_params("movie")["certification_country"], "US")

    def test_kids_trending_asks_discover_with_the_rating_filter(self):
        with patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"), \
                patch.object(tmdb_helper.database, "is_kids_safe_mode", return_value=True), \
                patch.object(tmdb_helper, "_get_cached_request", return_value={"results": []}) as req:
            tmdb_helper.fetch_default_tmdb_catalog_page("trending", media_type="movie")
        url = req.call_args.args[0]
        self.assertIn("/3/discover/movie?", url)
        self.assertIn("certification_country=IN", url)


class AdultsOnlyTests(unittest.TestCase):
    """R-Rated & 18+ Only: the filters turned around."""

    def _hidden(self, **item):
        item.setdefault("type", "movie")
        item.setdefault("title", "Film")
        with _Filters(kids=False, hide_adult=False, adults_only=True):
            return cf.is_adult_item(item, check_cache=False), cf.is_content_filtered(item, check_cache=False)

    def test_r_and_18_plus_ratings_are_shown(self):
        for cert in ("R", "NC-17", "TV-MA", "16", "FSK 18", "18", "R18"):
            self.assertEqual(self._hidden(certification=cert), (False, False), cert)
        self.assertEqual(self._hidden(certification="A", certification_country="IN"), (False, False))
        self.assertEqual(self._hidden(adult=True), (False, False))
        self.assertEqual(self._hidden(certification="PG-13", all_certifications=["PG-13", "NC-17"]),
                         (False, False))

    def test_ratings_below_r_are_hidden(self):
        for cert in ("G", "PG", "PG-13", "TV-14", "TV-PG", "12A", "U/A 13+"):
            self.assertEqual(self._hidden(certification=cert), (True, True), cert)
        # Spain's "A" is all ages.
        self.assertEqual(self._hidden(certification="A", certification_country="ES"), (True, True))

    def test_unrated_titles_need_adult_signals(self):
        self.assertEqual(self._hidden(certification="NR", genres=["Documentary"]), (True, True))
        self.assertEqual(self._hidden(certification="NR", title="Scandalous Sex"), (False, False))
        self.assertEqual(self._hidden(certification="NR", genres=["Erotic"]), (False, False))

    def test_unknown_rating_is_kept_unless_family(self):
        self.assertEqual(self._hidden(genres=["Thriller"]), (False, False))
        self.assertEqual(self._hidden(genres=["Family", "Comedy"]), (True, True))

    def test_plot_words_do_not_lift_a_rated_title(self):
        self.assertEqual(self._hidden(certification="PG-13", overview="A tale of pure evil."),
                         (True, True))

    def test_rows_look_up_ratings_and_keep_only_r_and_up(self):
        answers = {1: {"certification": "R"}, 2: {"certification": "PG-13"},
                   3: {"certification": "NR"}, 4: None, 5: {"certification": "TV-MA"}}
        items = [_tmdb(1, "Deadpool"), _tmdb(2, "Avengers"), _tmdb(3, "K2", genres=["Documentary"]),
                 _tmdb(4, "Unknown"), _tmdb(5, "Show", type="series")]
        with _Filters(kids=False, hide_adult=False, adults_only=True), \
                patch.object(tmdb_helper, "fetch_tmdb_certification",
                             side_effect=lambda tid, **k: answers[int(tid)]):
            out = cf.prefilter_kids_safe_items(list(items))
        # A title whose rating stays unknown is dropped, in rows too.
        self.assertEqual([it["title"] for it in out], ["Deadpool", "Show"])

    def test_discover_params(self):
        with patch.object(tmdb_helper, "get_user_country_code", return_value="US"):
            self.assertEqual(tmdb_helper.adults_only_discover_params("movie"),
                             {"certification_country": "US", "certification": "R|NC-17"})
            self.assertEqual(tmdb_helper.adults_only_discover_params("series"),
                             {"certification_country": "US", "certification": "TV-MA"})
        with patch.object(tmdb_helper, "get_user_country_code", return_value="IN"):
            self.assertEqual(tmdb_helper.adults_only_discover_params("movie"),
                             {"certification_country": "IN", "certification": "U/A 16+|A"})
        with patch.object(tmdb_helper, "get_user_country_code", return_value="BR"):
            self.assertEqual(tmdb_helper.adults_only_discover_params("movie")["certification_country"], "US")

    def test_trending_asks_discover_with_the_rating_filter(self):
        with patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"), \
                patch.object(tmdb_helper, "get_user_country_code", return_value="US"), \
                patch.object(tmdb_helper.database, "is_kids_safe_mode", return_value=False), \
                patch.object(tmdb_helper.database, "is_adults_only_mode", return_value=True), \
                patch.object(tmdb_helper.database, "is_adult_content_hidden", return_value=False), \
                patch.object(tmdb_helper, "_get_cached_request", return_value={"results": []}) as req:
            tmdb_helper.fetch_default_tmdb_catalog_page("trending", media_type="movie")
        url = req.call_args.args[0]
        self.assertIn("/3/discover/movie?", url)
        self.assertIn("certification=R%7CNC-17", url)


class EighteenOnlyTests(unittest.TestCase):
    """18+ Only: R and 16+ are hidden as well."""

    def _hidden(self, **item):
        item.setdefault("type", "movie")
        item.setdefault("title", "Film")
        with _Filters(kids=False, hide_adult=False, eighteen_only=True):
            return cf.is_adult_item(item, check_cache=False), cf.is_content_filtered(item, check_cache=False)

    def test_18_plus_ratings_are_shown(self):
        for cert in ("NC-17", "TV-MA", "18", "FSK 18", "R18", "R21"):
            self.assertEqual(self._hidden(certification=cert), (False, False), cert)
        self.assertEqual(self._hidden(certification="A", certification_country="IN"), (False, False))
        self.assertEqual(self._hidden(adult=True), (False, False))
        self.assertEqual(self._hidden(certification="R", all_certifications=["R", "NC-17"]),
                         (False, False))

    def test_r_and_16_plus_are_hidden(self):
        for cert in ("R", "16", "FSK 16", "17+", "PG-13", "U/A 16+"):
            self.assertEqual(self._hidden(certification=cert), (True, True), cert)

    def test_mild_title_words_do_not_count(self):
        # Hide R-rated's word list ("sex", "seduction") is not 18+ by itself.
        self.assertEqual(self._hidden(certification="R", title="Sex and Lucia"), (True, True))
        self.assertEqual(self._hidden(certification="NR", title="Hentai Film"), (False, False))

    def test_rows_keep_only_18_plus(self):
        answers = {1: {"certification": "R"}, 2: {"certification": "NC-17"},
                   3: {"certification": "TV-MA"}}
        items = [_tmdb(1, "Deadpool"), _tmdb(2, "Blonde"), _tmdb(3, "Show", type="series")]
        with _Filters(kids=False, hide_adult=False, eighteen_only=True), \
                patch.object(tmdb_helper, "fetch_tmdb_certification",
                             side_effect=lambda tid, **k: answers[int(tid)]):
            out = cf.prefilter_kids_safe_items(list(items))
        self.assertEqual([it["title"] for it in out], ["Blonde", "Show"])

    def test_discover_params(self):
        with patch.object(tmdb_helper, "get_user_country_code", return_value="US"):
            self.assertEqual(tmdb_helper.adults_only_discover_params("movie", eighteen_only=True),
                             {"certification_country": "US", "certification": "NC-17"})
            self.assertEqual(tmdb_helper.adults_only_discover_params("series", eighteen_only=True),
                             {"certification_country": "US", "certification": "TV-MA"})
        # India's "A" takes in R films, so 18+ Only always asks by US ratings.
        with patch.object(tmdb_helper, "get_user_country_code", return_value="IN"):
            self.assertEqual(tmdb_helper.adults_only_discover_params("movie", eighteen_only=True),
                             {"certification_country": "US", "certification": "NC-17"})

    def test_us_rating_settles_an_indian_a(self):
        # Fight Club: "A" in India, R in the US.
        fight_club = {"certification": "A", "certification_country": "IN", "us_certification": "R"}
        self.assertEqual(self._hidden(**fight_club), (True, True))
        self.assertEqual(self._hidden(**dict(fight_club, us_certification="NC-17")), (False, False))
        # No US rating: India's "A" still counts.
        self.assertEqual(self._hidden(certification="A", certification_country="IN"), (False, False))
        # R-Rated & 18+ Only is unchanged.
        with _Filters(kids=False, hide_adult=False, adults_only=True):
            self.assertFalse(cf.is_content_filtered(dict(fight_club, type="movie"), check_cache=False))

    def test_lookup_records_the_us_rating(self):
        details = {"release_dates": {"results": [
            {"iso_3166_1": "IN", "release_dates": [{"certification": "A"}]},
            {"iso_3166_1": "US", "release_dates": [{"certification": "R"}]}]}}
        with patch.object(tmdb_helper, "get_user_country_code", return_value="IN"), \
                patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"), \
                patch.object(tmdb_helper, "_get_cached_request", return_value=details):
            res = tmdb_helper.fetch_tmdb_certification(550)
        self.assertEqual((res["certification"], res["us_certification"]), ("A", "R"))
        item = _tmdb(550, "Fight Club")
        with _Filters(kids=False, hide_adult=False, eighteen_only=True), \
                patch.object(tmdb_helper, "fetch_tmdb_certification", return_value=res):
            self.assertEqual(cf.prefilter_kids_safe_items([item]), [])


if __name__ == "__main__":
    unittest.main()


class AddonCatalogRatingTests(unittest.TestCase):
    """Stremio, custom and Nuvio addon titles are judged like TMDb's lists."""

    def _addon(self, n, **extra):
        return {"id": f"tt{1000000 + n}", "title": f"Addon {n}", "type": "movie", **extra}

    def test_kids_mode_looks_up_every_addon_title(self):
        items = [self._addon(n) for n in range(60)]
        certs = {f"tt{1000000 + n}": ("R" if n % 2 else "PG") for n in range(60)}
        with _Filters(kids=True), \
                patch.object(tmdb_helper, "fetch_tmdb_rating_by_imdb",
                             side_effect=lambda iid, **k: {"certification": certs[iid]}) as full:
            out = cf.prefilter_kids_safe_items(list(items))
        self.assertEqual(full.call_count, 60)
        self.assertEqual(len(out), 30)
        self.assertTrue(all(it["certification"] == "PG" for it in out))

    def test_batches_come_in_list_order_before_the_lookups_end(self):
        items = [self._addon(n) for n in range(20)]
        batches = []
        with _Filters(kids=True), \
                patch.object(tmdb_helper, "fetch_tmdb_rating_by_imdb",
                             return_value={"certification": "PG"}):
            out = cf.prefilter_kids_safe_items(list(items), on_batch=batches.append)
        shown = [it["id"] for b in batches for it in b]
        self.assertTrue(batches)
        self.assertTrue(all(len(b) >= cf._BATCH_SIZE for b in batches))
        self.assertEqual(shown, [it["id"] for it in out][:len(shown)])
        self.assertEqual(len(out), 20)

    def test_movie_imdb_lookup_is_one_request(self):
        details = {"release_dates": {"results": [
            {"iso_3166_1": "US", "release_dates": [{"certification": "PG-13"}]}]}}
        with patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"), \
                patch.object(tmdb_helper, "_get_cached_request", return_value=details) as req:
            res = tmdb_helper.fetch_tmdb_rating_by_imdb("tt0137523", media_type="movie")
        self.assertEqual(req.call_count, 1)
        self.assertIn("/movie/tt0137523?", req.call_args.args[0])
        self.assertEqual(res["certification"], "PG-13")

    def test_series_imdb_lookup_finds_then_asks_ratings(self):
        answers = [
            {"tv_results": [{"id": 1399}], "movie_results": []},
            {"content_ratings": {"results": [{"iso_3166_1": "US", "rating": "TV-MA"}]}},
        ]
        with patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"), \
                patch.object(tmdb_helper, "_get_cached_request", side_effect=answers) as req:
            res = tmdb_helper.fetch_tmdb_rating_by_imdb("tt0944947", media_type="series")
        self.assertEqual(req.call_count, 2)
        self.assertIn("/tv/1399?", req.call_args_list[1].args[0])
        self.assertEqual(res["certification"], "TV-MA")

    def test_r_rated_mode_keeps_only_r_addon_titles(self):
        items = [self._addon(1), self._addon(2), self._addon(3)]
        certs = {"tt1000001": "R", "tt1000002": "PG-13", "tt1000003": "NR"}
        with _Filters(kids=False, adults_only=True), \
                patch.object(tmdb_helper, "fetch_tmdb_rating_by_imdb",
                             side_effect=lambda iid, **k: {"certification": certs[iid]}):
            out = cf.prefilter_kids_safe_items(list(items))
        self.assertEqual([it["id"] for it in out], ["tt1000001"])

    def test_tmdb_lists_filtered_for_the_mode_need_no_lookup(self):
        items = [_tmdb(n, f"Kids {n}", rating_mode="kids") for n in range(5)]
        with _Filters(kids=True), \
                patch.object(tmdb_helper, "fetch_tmdb_certification") as fetch:
            out = cf.prefilter_kids_safe_items(list(items))
        fetch.assert_not_called()
        self.assertEqual(len(out), 5)

    def test_saved_ratings_answer_without_a_lookup(self):
        item = self._addon(7)
        with _Filters(kids=True), \
                patch.object(cf, "_on_ui_thread", return_value=True), \
                patch.object(cf.database, "get_cached_item_ratings",
                             return_value={"movie:tt1000007": {"certification": "PG"}}), \
                patch.object(tmdb_helper, "fetch_tmdb_rating_by_imdb") as full:
            out = cf.prefilter_kids_safe_items([item])
        full.assert_not_called()
        self.assertEqual([it["id"] for it in out], ["tt1000007"])

    def test_lookups_are_saved(self):
        with _Filters(kids=True), \
                patch.object(cf.database, "save_item_ratings") as save, \
                patch.object(tmdb_helper, "fetch_tmdb_rating_by_imdb",
                             return_value={"certification": "G"}):
            cf.prefilter_kids_safe_items([self._addon(8)])
        save.assert_called_once()
        self.assertEqual(save.call_args.args[0]["movie:tt1000008"]["certification"], "G")

    def test_live_channels_are_not_looked_up_in_kids_mode(self):
        channel = {"id": "iptv:42", "title": "News 24", "type": "tv"}
        with _Filters(kids=True), \
                patch.object(tmdb_helper, "fetch_title_language_and_genres") as full:
            out = cf.prefilter_kids_safe_items([channel])
        full.assert_not_called()
        self.assertEqual(out, [channel])

    def test_found_title_without_rating_data_is_not_verified(self):
        with _Filters(kids=True), \
                patch.object(tmdb_helper, "fetch_tmdb_rating_by_imdb",
                             return_value={"certification": "", "not_found": True}):
            out = cf.prefilter_kids_safe_items([self._addon(9)])
        self.assertEqual(out, [])


class CancelledLookupTests(unittest.TestCase):
    def test_a_superseded_view_stops_its_lookups(self):
        items = [{"id": f"tt{2000000 + n}", "title": f"T{n}", "type": "movie"} for n in range(40)]
        calls = []
        stop = [False]

        def lookup(iid, **k):
            calls.append(iid)
            if len(calls) >= 4:
                stop[0] = True
            return {"certification": "PG"}

        with _Filters(kids=True), \
                patch.object(tmdb_helper, "fetch_tmdb_rating_by_imdb", side_effect=lookup):
            out = cf.prefilter_kids_safe_items(list(items), is_cancelled=lambda: stop[0])
        self.assertLess(len(calls), 40)
        self.assertLess(len(out), 40)
