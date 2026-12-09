import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ["POPCORN_TEST"] = "1"
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from src import database


class TestDbWriteSize(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.orig_db_file = database.DB_FILE
        self.orig_config_dir = database.CONFIG_DIR
        database.CONFIG_DIR = Path(self.tmp_dir.name)
        database.DB_FILE = database.CONFIG_DIR / "data.json"
        database.reset_json_cache()

    def tearDown(self):
        database.CONFIG_DIR = self.orig_config_dir
        database.DB_FILE = self.orig_db_file
        database.reset_json_cache()
        self.tmp_dir.cleanup()

    def test_prune_keeps_newest_and_just_written(self):
        now = time.time()
        settings = {"other": 1}
        for i in range(10):
            settings[f"working_stream_tt{i}_1_1"] = {"url": f"u{i}", "saved_at": now - 1000 + i}
        # Re-saved remembered stream: old saved_at, but just written.
        settings["working_stream_ttold_1_1"] = {"url": "old", "saved_at": 1.0}
        settings["working_stream_legacy_1_1"] = {"url": "legacy"}  # no saved_at

        removed = database._prune_working_streams(settings, keep=["working_stream_ttold_1_1"], limit=5)

        self.assertEqual(removed, 7)
        remaining = sorted(k for k in settings if k.startswith("working_stream_"))
        self.assertIn("working_stream_ttold_1_1", remaining)
        self.assertNotIn("working_stream_legacy_1_1", remaining)
        self.assertEqual(
            remaining,
            sorted(["working_stream_ttold_1_1"] + [f"working_stream_tt{i}_1_1" for i in range(6, 10)]),
        )
        self.assertEqual(settings["other"], 1)

    def test_prune_noop_under_limit(self):
        settings = {"working_stream_a__": {"saved_at": 1}}
        self.assertEqual(database._prune_working_streams(settings, limit=5), 0)
        self.assertIn("working_stream_a__", settings)

    def test_save_working_stream_is_capped(self):
        orig = database.WORKING_STREAM_LIMIT
        database.WORKING_STREAM_LIMIT = 3
        try:
            for i in range(6):
                database.save_working_stream(f"tt900{i}", 1, 1, {"url": f"https://x/{i}", "saved_at": 100.0 + i})
            settings = json.loads(database.DB_FILE.read_text())["settings"]
            keys = sorted(k for k in settings if k.startswith("working_stream_"))
            self.assertEqual(keys, [f"working_stream_tt900{i}_1_1" for i in (3, 4, 5)])
        finally:
            database.WORKING_STREAM_LIMIT = orig

    def test_worker_write_clean_payload_keeps_live_cache(self):
        payload = {"settings": {"a": 1}, "favorites": [{"id": "tt1", 5: "x"}], "history": [(1, 2)]}
        database._json_cache = payload
        database._json_cache_valid = True
        database._write_db_file(database.DB_FILE, payload)
        self.assertIs(database._json_cache, payload)
        on_disk = json.loads(database.DB_FILE.read_text())
        self.assertEqual(on_disk["favorites"], [{"id": "tt1", "5": "x"}])
        self.assertEqual(on_disk["history"], [[1, 2]])

    def test_worker_write_strips_callables_and_sets(self):
        payload = {"settings": {"cb": lambda: 1, "s": {"b"}}, "favorites": [{"id": "tt1", "_on_hydrated": print}]}
        database._json_cache = payload
        database._json_cache_valid = True
        database._write_db_file(database.DB_FILE, payload)
        on_disk = json.loads(database.DB_FILE.read_text())
        self.assertEqual(on_disk["settings"], {"s": ["b"]})
        self.assertEqual(on_disk["favorites"], [{"id": "tt1"}])
        # Readers are moved to the cleaned copy, without the callables.
        self.assertIsNot(database._json_cache, payload)
        self.assertNotIn("cb", database._json_cache["settings"])


if __name__ == "__main__":
    unittest.main()
