import os
import tempfile
import unittest
from pathlib import Path

from src import database


class TestItemIdentity(unittest.TestCase):
    def setUp(self):
        self.orig_read_db = database._read_db
        self.orig_write_db = database._write_db
        self.fake_db = {"favorites": [], "watched": [], "history": [], "continue_watching": [], "settings": {}}
        database._read_db = lambda: self.fake_db
        database._write_db = lambda data: True
        database._invalidate_id_sets()

    def tearDown(self):
        database._read_db = self.orig_read_db
        database._write_db = self.orig_write_db
        database._invalidate_id_sets()

    def test_normalisations_kept(self):
        ids = database._extract_all_item_ids
        self.assertIn("tt12345", ids("cinemeta:tt12345"))
        self.assertIn("tt12345", ids("tt12345:1:2"))
        self.assertIn("123", ids("tmdb:123"))

    def test_no_shared_tokens(self):
        ids = database._extract_all_item_ids
        for bad in ("tmdb", "https", "samplefilms", "1", "2", "kitsu"):
            self.assertNotIn(bad, ids({"id": "tmdb:288385", "alias_ids": ["tt40407840"]}) |
                             ids("samplefilms:https://example.com/x") | ids("tt12345:1:2") | ids("kitsu:44"))

    def test_history_keeps_every_tmdb_title(self):
        # Real case: opening Cunk on Cinema evicted Paolo (both carried "tmdb").
        paolo = {"id": "tt40407840", "title": "Paolo", "alias_ids": ["tmdb:288385"]}
        cunk = {"id": "tmdb:335981", "imdb_id": "tt47021035", "title": "Cunk on Cinema"}
        walker = {"id": "tmdb:99121", "imdb_id": "tt11006642", "title": "Walker"}
        for item in (paolo, cunk, walker):
            database.add_history(dict(item), sync_to_remote=False)
        self.assertEqual([h["title"] for h in database.get_history()], ["Walker", "Cunk on Cinema", "Paolo"])
        # Re-opening a title still moves it to the top instead of duplicating it.
        database.add_history({"id": "tt47021035", "title": "Cunk on Cinema"}, sync_to_remote=False)
        self.assertEqual([h["title"] for h in database.get_history()], ["Cunk on Cinema", "Walker", "Paolo"])

    def test_favourite_does_not_bleed_to_other_tmdb_titles(self):
        database.add_favorite({"id": "tmdb:335981", "imdb_id": "tt47021035", "title": "Cunk on Cinema"}, sync_to_remote=False)
        self.assertTrue(database.is_favorite({"id": "tt47021035"}))
        self.assertFalse(database.is_favorite({"id": "tmdb:99121", "imdb_id": "tt11006642", "title": "Walker"}))


if __name__ == "__main__":
    unittest.main()
