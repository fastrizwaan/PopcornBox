import unittest
from unittest.mock import patch

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from src import tmdb_helper, tmdb_languages, window_addons


class TestCatalogLanguages(unittest.TestCase):
    def setUp(self):
        self.settings = {}
        db = tmdb_languages.database
        for p in (patch.object(db, "get_setting", side_effect=lambda k, d=None: self.settings.get(k, d)),
                  patch.object(db, "set_setting", side_effect=self.settings.__setitem__),
                  patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"),
                  patch.object(tmdb_helper, "rating_discover_params", return_value={})):
            p.start()
            self.addCleanup(p.stop)

    def url(self, catalog_id, media_type="movie", **filters):
        with patch.object(tmdb_helper, "_get_cached_request", return_value={"results": []}) as req:
            tmdb_helper.fetch_default_tmdb_catalog_page(catalog_id, media_type=media_type, **filters)
        return req.call_args[0][0]

    def test_defaults(self):
        self.assertNotIn("with_original_language", self.url("popular"))
        self.assertIn("/trending/movie/week", self.url("trending"))
        self.assertIn("with_original_language=hi", self.url("hindi-new-on-streaming"))

    def test_chosen_languages(self):
        self.settings.update(tmdb_primary_language="sw", tmdb_secondary_language="ta")
        self.assertIn("with_original_language=sw", self.url("top-rated", "series", home_language="sw"))
        self.assertIn("with_original_language=ta", self.url("hindi-new-on-streaming", language="Hindi"))
        row = tmdb_helper.get_hindi_tmdb_catalogs("movie")[0]
        self.assertEqual(row["addon_name"], "PopcornBox Secondary")
        self.assertEqual(row["catalog_name"], "Tamil Popular")
        self.assertFalse(tmdb_helper.cinemeta_can_stand_in("popular", "sw"))

    def test_all_languages_is_the_plain_catalog(self):
        self.settings["tmdb_primary_language"] = "all"
        self.assertNotIn("with_original_language", self.url("popular"))
        self.assertIn("/trending/movie/week", self.url("trending"))

    def test_filters_replace_the_primary_language(self):
        self.assertIn("with_original_language=ko", self.url("popular", language="Korean", home_language="en"))
        self.assertNotIn("with_original_language", self.url("popular", country="India", home_language="en"))

    def test_trending_differs_from_popular(self):
        self.assertIn("primary_release_date.gte=", self.url("trending", home_language="en"))
        self.assertIn("air_date.gte=", self.url("trending", "series", home_language="en"))
        self.assertNotIn("date.gte=", self.url("popular", home_language="en"))

    def test_discover_ignores_the_primary_language(self):
        self.settings["tmdb_primary_language"] = "te"
        self.assertNotIn("with_original_language", self.url("popular"))

    def test_secondary_sections(self):
        self.settings["tmdb_secondary_language"] = "ta"
        for section, expect in (("popular", "sort_by=popularity.desc"), ("trending", "primary_release_date.gte="),
                                ("new-on-streaming", "with_release_type=4"), ("top-rated", "vote_count.gte=20")):
            url = self.url("hindi-" + section)
            self.assertIn(expect, url)
            self.assertIn("with_original_language=ta", url)
            self.assertFalse(tmdb_helper.cinemeta_can_stand_in("hindi-" + section))
        self.assertIn("vote_count.gte=300", self.url("top-rated"))

    def test_dropdown_saves_the_choice(self):
        Adw.init()
        changed = []
        for setting, shown, count in (("tmdb_primary_language", "All Languages", 187),
                                      ("tmdb_secondary_language", "Hindi", 187)):
            dd = window_addons._builtin_language_dropdown(setting, lambda: changed.append(1))
            self.assertEqual(dd.get_selected_item().get_string(), shown)
            self.assertEqual(dd.get_model().get_n_items(), count)
            names = [dd.get_model().get_string(i) for i in range(count)]
            dd.set_selected(names.index("Tamil"))
            self.assertEqual(self.settings[setting], "ta")
        self.assertEqual(len(changed), 2)


if __name__ == "__main__":
    unittest.main()
