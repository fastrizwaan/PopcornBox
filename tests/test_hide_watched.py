import unittest
from unittest.mock import patch

from src import app_prefs, database


class TestHideWatched(unittest.TestCase):
    def setUp(self):
        self.orig_read_db = database._read_db
        self.orig_write_db = database._write_db
        self.fake_db = {"favorites": [], "watched": [], "history": [], "continue_watching": [], "settings": {}}
        database._read_db = lambda: self.fake_db
        database._write_db = lambda data: True
        database._invalidate_id_sets()
        self.prefs = {"home_hide_watched": True}
        self.patch_get = patch.object(app_prefs, "get", side_effect=lambda key, *a, **k: self.prefs.get(key))
        self.patch_get.start()

    def tearDown(self):
        self.patch_get.stop()
        database._read_db = self.orig_read_db
        database._write_db = self.orig_write_db
        database._invalidate_id_sets()

    def test_watched_title_is_hidden(self):
        self.fake_db["watched"] = [{"id": "tt0111161", "title": "A"}]
        self.assertTrue(database.is_hidden_watched({"id": "tmdb:278", "imdb_id": "tt0111161"}))
        self.assertFalse(database.is_hidden_watched({"id": "tt0068646"}))

    def test_pref_off_shows_watched(self):
        self.fake_db["watched"] = [{"id": "tt0111161"}]
        self.prefs["home_hide_watched"] = False
        self.assertFalse(database.is_hidden_watched({"id": "tt0111161"}))

    def test_non_dict_is_not_hidden(self):
        self.assertFalse(database.is_hidden_watched(None))

    def test_pref_defaults_on(self):
        self.patch_get.stop()
        try:
            self.assertTrue(app_prefs.default("home_hide_watched")
                            if hasattr(app_prefs, "default") else app_prefs.get("home_hide_watched"))
        finally:
            self.patch_get.start()


if __name__ == "__main__":
    unittest.main()
