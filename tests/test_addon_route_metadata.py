"""Cards from addons with opaque ids (ChanVerse "chan:...") keep their own film.

'#Cult' (Telugu) and 'Cult' (Kannada) both matched 'Cult', and TMDb's order
picked the Telugu one; five different 'My Lucky Star' films all became the
2013 Chinese one because the year lived only in the addon's own metadata.
"""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import api, database, tmdb_helper

CULT_RESULTS = [
    {"id": 1637705, "title": "#Cult", "original_title": "#కల్ట్", "original_language": "te", "release_date": "2026-10-30"},
    {"id": 393345, "title": "Cult of Chucky", "original_language": "en", "release_date": "2017-10-12"},
    {"id": 1622354, "title": "Cult", "original_title": "ಕಲ್ಟ್", "original_language": "kn", "release_date": "2026-01-25"},
]


class TestTitleLanguageHints(unittest.TestCase):
    def test_release_name_languages(self):
        self.assertEqual(tmdb_helper._title_language_hints("Cult (2026) Dual Audio [Hindi + Kannada] WeB-DL"), {"hi", "kn"})
        self.assertIn("cn", tmdb_helper._title_language_hints("My Lucky Stars (1985) [Hindi + Chinese]"))
        self.assertEqual(tmdb_helper._title_language_hints("Cult"), set())

    def test_two_letter_words_are_not_codes(self):
        self.assertEqual(tmdb_helper._title_language_hints("It Is In Me"), set())


class TestExactTitleRanking(unittest.TestCase):
    def _exact(self):
        return [r for r in CULT_RESULTS if r["id"] != 393345]

    def test_literal_spelling_beats_punctuation_only_match(self):
        ranked = tmdb_helper._rank_exact_title_results(self._exact(), "Cult", set())
        self.assertEqual(ranked[0]["id"], 1622354)

    def test_listed_language_wins(self):
        ranked = tmdb_helper._rank_exact_title_results(self._exact(), "Cult", {"hi", "kn"})
        self.assertEqual(ranked[0]["id"], 1622354)
        # A Hindi dub of the Telugu film names Telugu: language beats spelling.
        ranked = tmdb_helper._rank_exact_title_results(self._exact(), "Cult", {"hi", "te"})
        self.assertEqual(ranked[0]["id"], 1637705)

    def test_resolve_picks_kannada_cult(self):
        with patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"), \
             patch.object(tmdb_helper, "_get_cached_request", return_value={"results": CULT_RESULTS}):
            # The route branch passes the cleaned name ("Cult"), as here.
            self.assertEqual(tmdb_helper.resolve_to_tmdb_id(None, "movie", title="Cult"), "1622354")


class TestRouteOwnerAddonMeta(unittest.TestCase):
    ADDON = {
        "id": "com.chanverse.test", "name": "ChanVerse", "enabled": True,
        "manifest_url": "https://cnc.example/u/x/manifest.json",
        "resources": ["catalog", "meta", "stream"], "types": ["movie", "series", "other"],
        "idPrefixes": ["chan:", "tt", "tmdb:"], "catalogs": [],
    }
    MLS_2024 = {"id": "chan:MLS2024", "name": "My Lucky Star", "releaseInfo": "2024",
                "description": "A romantic drama set against the backdrop of power.",
                "poster": "https://pbcdn.example/p.jpg"}

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.patch_db = patch.object(database, "DB_FILE", Path(self.temp_dir) / "data.json")
        self.patch_db.start()
        database._json_cache = None
        database._json_cache_valid = False
        database._ensure_db()
        database.add_addon(dict(self.ADDON), sync_to_remote=False)

    def tearDown(self):
        self.patch_db.stop()
        database.reset_json_cache()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_owner_meta_found_by_prefix_only(self):
        with patch.object(api, "_get_cached_request", return_value={"meta": self.MLS_2024}) as get:
            self.assertEqual(api._route_owner_addon_meta("chan:MLS2024", "other")["releaseInfo"], "2024")
            self.assertIn("/meta/other/chan:MLS2024.json", get.call_args[0][0])
            # Scraper-plugin routes ("vegafilms:https://...") are not addon ids.
            self.assertIsNone(api._route_owner_addon_meta("vegafilms:https://v.example/x", "movie"))

    def test_stand_in_name_is_not_the_title(self):
        """An addon that could not read a post answers "Unknown Title", with the
        year, plot and artwork of a film really called that."""
        wrong = {"id": "chan:LY", "type": "other", "name": "Unknown Title", "releaseInfo": "1988", "year": 1988,
                 "description": "A short film.", "background": "https://img.example/1988.jpg", "cast": ["Someone"]}
        saved = {"id": "chan:LY", "title": "Unknown Title", "year": "1988", "type": "series", "description": "A short film."}
        asked = []

        def no_match(item_id, media_type="movie", title=None, poster=None, year=None):
            asked.append((title, year))

        with patch.object(api, "_get_cached_request", return_value={"meta": wrong}), \
             patch.object(api.database, "get_cached_metadata", return_value=saved), \
             patch.object(api.tmdb_helper, "fetch_tmdb_standalone_metadata", side_effect=no_match), \
             patch.object(api, "_save_and_return_meta", side_effect=lambda res, *a, **k: res):
            meta = api.fetch_movie_details("chan:LY", media_type="other", title="Seven Paper Boats \u2022 S1",
                                           poster="https://img.example/boats.jpg")
        self.assertEqual((meta["title"], meta["year"], meta["cast"]), ("Seven Paper Boats", "", []))
        self.assertEqual(meta["background"], "https://img.example/boats.jpg")
        self.assertNotIn("short film", meta["description"])
        self.assertIn(("Seven Paper Boats", None), asked)

    def test_series_keeps_addon_year_and_all_episodes(self):
        """'Lovely Runner (2025) Season 1 ... (Hindi + Korean)' is the 2024 show:
        the release year missed TMDb and the page fell back to one episode."""
        videos = [{"id": f"chan:LR{e}", "season": 1, "episode": e, "title": f"Episode {e}"} for e in range(1, 17)]
        owner = {"id": "chan:LR", "name": "Lovely Runner", "releaseInfo": "2024", "videos": videos,
                 "description": "A fan travels back in time to save her idol."}
        seen_years = []

        def no_tmdb_match(item_id, media_type="movie", title=None, poster=None, year=None):
            seen_years.append(year)
            return None

        with patch.object(api, "_get_cached_request", return_value={"meta": owner}), \
             patch.object(api.tmdb_helper, "fetch_tmdb_standalone_metadata", side_effect=no_tmdb_match), \
             patch.object(api, "_save_and_return_meta", side_effect=lambda res, *a, **k: res):
            meta = api.fetch_movie_details(
                "chan:LR", media_type="other", use_cache=False,
                title="Lovely Runner (2025) Season 1 Dual Audio (Hindi + Korean) K-Drama Series 480p | 720p | 1080p WEB-DL")
        self.assertEqual(set(seen_years), {"2024"})
        self.assertEqual(meta["year"], "2024")
        self.assertEqual(len(meta["videos"]), 16)

    def test_other_typed_card_with_episodes_is_a_series(self):
        """ChanVerse types series "other" and names them plainly ("Mirzapur",
        "Bloodlines"): the addon's episode list makes it a series, so the
        page lists episodes instead of treating it as a film."""
        videos = [{"id": f"chan:BL{e}", "season": 1, "episode": e} for e in range(1, 7)]
        owner = {"id": "chan:BL", "name": "Bloodlines", "releaseInfo": "2026", "videos": videos}
        with patch.object(api, "_get_cached_request", return_value={"meta": owner}), \
             patch.object(api.tmdb_helper, "fetch_tmdb_standalone_metadata", return_value=None), \
             patch.object(api, "_save_and_return_meta", side_effect=lambda res, *a, **k: res):
            meta = api.fetch_movie_details("chan:BL", media_type="other", title="Bloodlines", use_cache=False)
        self.assertEqual(meta["type"], "series")
        self.assertEqual(len(meta["videos"]), 6)

    def test_cached_film_entry_ignored_once_addon_lists_episodes(self):
        videos = [{"id": f"chan:BL{e}", "season": 1, "episode": e} for e in range(1, 7)]
        owner = {"id": "chan:BL", "name": "Bloodlines", "releaseInfo": "2026", "videos": videos}
        stale = {"id": "chan:BL", "title": "Bloodlines", "type": "other", "videos": []}
        with patch.object(api, "_get_cached_request", return_value={"meta": owner}), \
             patch.object(api.database, "get_cached_metadata", return_value=stale), \
             patch.object(api.tmdb_helper, "fetch_tmdb_standalone_metadata", return_value=None), \
             patch.object(api, "_save_and_return_meta", side_effect=lambda res, *a, **k: res):
            meta = api.fetch_movie_details("chan:BL", media_type="other", title="Bloodlines")
        self.assertEqual(meta["type"], "series")
        self.assertEqual(len(meta["videos"]), 6)

    def test_addon_year_used_and_addon_details_kept_without_tmdb_match(self):
        seen_years = []

        def no_tmdb_match(item_id, media_type="movie", title=None, poster=None, year=None):
            seen_years.append(year)
            return None

        with patch.object(api, "_get_cached_request", return_value={"meta": self.MLS_2024}), \
             patch.object(api.tmdb_helper, "fetch_tmdb_standalone_metadata", side_effect=no_tmdb_match), \
             patch.object(api, "_save_and_return_meta", side_effect=lambda res, *a, **k: res):
            meta = api.fetch_movie_details("chan:MLS2024", media_type="other", title="My Lucky Star", use_cache=False)
        self.assertIn("2024", seen_years)  # TMDb asked for the 2024 film only
        self.assertEqual(meta["title"], "My Lucky Star")
        self.assertEqual(meta["year"], "2024")
        self.assertTrue(meta["description"].startswith("A romantic drama"))
        self.assertEqual(meta["poster"], "https://pbcdn.example/p.jpg")
        self.assertNotEqual(meta["type"], "series")  # no episode list: a film



class TestAddonOwnsItemId(unittest.TestCase):
    """Streams an addon returns for its own id are the opened card's: a card
    named "The Detective Is Already Dead [Hindi]" lost all 15 ChanVerse streams
    (files "The.Detective.Is.Already.Dead.1080p.Hindi...") to the title check."""

    CHAN = {"idPrefixes": ["chan:", "tt", "tmdb:", "tvdb:", "mal:", "kitsu:", "anilist:", "anidb:", "tvmaze:"]}

    def test_own_prefix_only(self):
        self.assertTrue(api.addon_owns_item_id(self.CHAN, "chan:TW92aWVCb3hJTjo6"))
        for shared in ("tt0903747", "tmdb:1622354", "tvdb:1", "mal:5", "kitsu:9", "anilist:2", "anidb:3", "tvmaze:4"):
            self.assertFalse(api.addon_owns_item_id(self.CHAN, shared), shared)
        self.assertFalse(api.addon_owns_item_id({}, "chan:x"))
        self.assertFalse(api.addon_owns_item_id(self.CHAN, None))

    def test_own_page_streams_pass_the_title_check(self):
        from src.stream_matching import filter_movie_streams
        stream = {"url": "https://cdn.example/a.mp4", "is_http": True,
                  "filename": "The.Detective.Is.Already.Dead.1080p.Hindi-FilmCrateIN.mp4"}
        title = "The Detective Is Already Dead [Hindi]"
        kept, _ = filter_movie_streams([dict(stream, own_page=True)], title, "2021", strict=True)
        self.assertEqual(len(kept), 1)



class TestTrailingTitleTags(unittest.TestCase):
    """"Thiruchitrambalam [Hindi]" searched TMDb with the tag, found nothing,
    so the card never got an IMDb id and PengoPlay (IMDb ids only) was never
    asked for streams."""

    def test_trailing_language_tags_dropped(self):
        from src.stream_matching import clean_media_title
        self.assertEqual(clean_media_title("Thiruchitrambalam [Hindi]"), ("Thiruchitrambalam", None))
        self.assertEqual(clean_media_title("Asuran (Hindi Dubbed)"), ("Asuran", None))
        self.assertEqual(clean_media_title("Cult (2026) [Hindi ORG. + Kannada]"), ("Cult", "2026"))
        self.assertEqual(
            clean_media_title("Thiruchitrambalam (2022) [Hindi ORG. + Tamil + Telugu + Malayalam + Kannada]"),
            ("Thiruchitrambalam", "2022"))

    def test_real_titles_kept(self):
        from src.stream_matching import clean_media_title
        self.assertEqual(clean_media_title("[REC]")[0], "[REC]")
        self.assertEqual(clean_media_title("Title (Extended)")[0], "Title (Extended)")
        self.assertEqual(clean_media_title("Mission: Impossible (1996)"), ("Mission: Impossible", "1996"))



class TestOwnerEpisodeStreams(unittest.TestCase):
    """"Hai Taubba [Hindi] S1": once resolved to IMDb the addon was asked only
    by tt id (nothing there); its streams live under its own episode ids, and
    their files ("Hai.Taubba.1080p.Hindi...") name no episode."""

    VIDEOS = [{"id": "chan:EP11", "season": 1, "episode": 1}, {"id": "chan:EP12", "season": 1, "episode": 2}]

    def test_owner_own_id(self):
        self.assertEqual(api.route_owner_own_id("chan:CARD"), "chan:CARD")
        with patch.object(api, "_route_owner_addon_meta", return_value={"videos": self.VIDEOS}):
            self.assertEqual(api.route_owner_own_id("chan:CARD", 1, 2), "chan:EP12")
            self.assertIsNone(api.route_owner_own_id("chan:CARD", 2, 1))

    def test_post_without_episode_list_is_asked_by_its_card_id(self):
        # "Seaside Story (Season 1 - 2) Complete": one file per season, no episodes.
        with patch.object(api, "_route_owner_addon_meta", return_value={"name": "Seaside Story"}):
            self.assertEqual(api.route_owner_own_id("chan:PACK", 1, 3), "chan:PACK")
        with patch.object(api, "_route_owner_addon_meta", return_value=None):
            self.assertIsNone(api.route_owner_own_id("chan:PACK", 1, 3))

    def test_stand_in_episode_id_is_not_sent_to_the_addon(self):
        addon = {"id": "chan", "name": "ChanVerse", "enabled": True, "manifest_url": "https://cnc.example/manifest.json",
                 "resources": ["meta", "stream"], "types": ["series", "other"], "idPrefixes": ["chan:"], "catalogs": []}
        asked = []

        def fetch(search, _addon, item_id, *_args, **_kwargs):
            asked.append(item_id)
            return item_id, []

        from src.api_stream_search_state import _StreamSearch
        with patch.object(database, "get_addons", return_value=[addon]), \
             patch.object(api, "_route_owner_addon_meta", return_value={"name": "Seaside Story"}), \
             patch.object(api, "_verified_route_imdb", return_value=None), \
             patch.object(api.tmdb_helper, "resolve_to_tmdb_id", return_value=None), \
             patch.object(_StreamSearch, "fetch_from_addon", fetch):
            api._get_torrents_streamed_all("chan:PACK:1:1", "series", 1, 1, title="Seaside Story",
                                           custom_plugin_route_id="chan:PACK", force_refresh=True)
        self.assertEqual(set(asked), {"chan:PACK"})

    def test_trailing_season_marker_dropped(self):
        from src.stream_matching import clean_media_title
        self.assertEqual(clean_media_title("Hai Taubba [Hindi] S1")[0], "Hai Taubba")
        self.assertEqual(clean_media_title("Hai Taubba (Season 1)")[0], "Hai Taubba")
        self.assertEqual(clean_media_title("Hai Taubba: The Return \u2022 S1", "series")[0], "Hai Taubba: The Return")
        self.assertEqual(clean_media_title("Open Season 2")[0], "Open Season 2")

    def test_own_episode_streams_survive_parsing(self):
        from src.stream_processing import process_raw_streams
        raw = [{"url": f"https://cdn.example/hai.{q}.mp4", "is_http": True, "addon_name": "ChanVerse",
                "behaviorHints": {"filename": f"Hai.Taubba.{q}.Hindi-FilmCrateIN.mp4"}}
               for q in ("1080p", "720p", "480p")]
        own = process_raw_streams([dict(s, own_page=True) for s in raw], season=1, episode=1, title="Hai Taubba")
        self.assertEqual(len(own), 3)


class TestSiblingSeasons(unittest.TestCase):
    """VegaFilms posts "Maxton Hall (Season 2 - 3)" and a separate "Season 1":
    the S2-3 card listed no Season 1."""
    ADDON = {
        "id": "com.chanverse.test", "name": "ChanVerse", "enabled": True,
        "manifest_url": "https://cnc.example/u/x/manifest.json",
        "resources": ["catalog", "meta", "stream"], "types": ["series", "other"],
        "idPrefixes": ["chan:", "tt"], "catalogs": [],
    }
    METAS = {
        "chan:s23": {"name": "Maxton Hall: The World Between Us", "videos": [
            {"id": "chan:e21", "season": 2, "episode": 1}, {"id": "chan:e31", "season": 3, "episode": 1}]},
        "chan:s1": {"name": "Maxton Hall: The World Between Us", "videos": [
            {"id": "chan:e11", "season": 1, "episode": 1}, {"id": "chan:e12", "season": 1, "episode": 2}]},
        "chan:other": {"name": "Maxton Hall Reunion", "videos": [{"id": "chan:x01", "season": 1, "episode": 1}]},
    }
    ITEMS = [{"id": "chan:s23", "name": "Maxton Hall (Season 2 - 3) PrimeVideo"},
             {"id": "chan:s1", "name": "Maxton Hall: The World Between Us (2024) Season 1"},
             {"id": "chan:other", "name": "Maxton Hall Reunion Special"}]

    def setUp(self):
        api._SIBLING_SEASONS_CACHE.clear()

    def _meta(self, route_id, media_type="series"):
        return self.METAS.get(route_id)

    def test_missing_season_filled_from_same_named_entry(self):
        with patch.object(database, "get_addons", return_value=[self.ADDON]), \
             patch.object(api, "_route_owner_addon_meta", side_effect=self._meta), \
             patch.object(api, "_get_search_catalogs_for_addon",
                          side_effect=lambda a, t, cache_only=False: ["chan_Vega_other"] if t == "other" else []), \
             patch.object(api, "fetch_items", return_value=self.ITEMS):
            meta = api._route_owner_series_meta("chan:s23", "series", "chan_Vega_other")
            self.assertEqual([v["id"] for v in meta["videos"]], ["chan:e11", "chan:e12", "chan:e21", "chan:e31"])
            self.assertEqual(api.route_owner_own_id("chan:s23", 1, 2), "chan:e12")

    def test_a_post_picked_from_the_list_stays_as_posted(self):
        api.set_as_posted("chan:s23", True)
        self.addCleanup(api.set_as_posted, "chan:s23", False)
        with patch.object(api, "_route_owner_addon_meta", side_effect=self._meta), \
             patch.object(api, "fetch_items", side_effect=AssertionError("asked for other posts")):
            meta = api._route_owner_series_meta("chan:s23", "series")
            self.assertEqual([v["id"] for v in meta["videos"]], ["chan:e21", "chan:e31"])
            self.assertEqual(api.route_owner_own_id("chan:s23", 2, 1), "chan:e21")
            self.assertIsNone(api.route_owner_own_id("chan:s23", 1, 1))

    def test_own_episode_needs_no_other_posts(self):
        with patch.object(api, "_route_owner_addon_meta", side_effect=self._meta), \
             patch.object(api, "fetch_items", side_effect=AssertionError("asked for other posts")):
            self.assertEqual(api.route_owner_own_id("chan:s23", 3, 1), "chan:e31")

    def test_complete_seasons_search_nothing(self):
        with patch.object(api, "_route_owner_addon_meta", side_effect=self._meta), \
             patch.object(api, "fetch_items") as fetch:
            self.assertIs(api._route_owner_series_meta("chan:s1"), self.METAS["chan:s1"])
            fetch.assert_not_called()

    def test_failed_search_is_not_remembered(self):
        with patch.object(database, "get_addons", return_value=[self.ADDON]), \
             patch.object(api, "_route_owner_addon_meta", side_effect=self._meta), \
             patch.object(api, "_get_search_catalogs_for_addon",
                          side_effect=lambda a, t, cache_only=False: ["chan_Vega_other"] if t == "other" else []), \
             patch.object(api, "fetch_items", side_effect=OSError("429")):
            api._route_owner_series_meta("chan:s23", "series", "chan_Vega_other")
        self.assertNotIn("chan:s23", api._SIBLING_SEASONS_CACHE)


if __name__ == "__main__":
    unittest.main()
