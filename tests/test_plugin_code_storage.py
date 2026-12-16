"""Nuvio plugin code is stored beside data.json, not inside it."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["POPCORN_TEST"] = "1"

from src import database

CODE_A = "module.exports = { getStreams: () => [] }; // " + "a" * 40000
CODE_B = "module.exports = { getStreams: () => [1] }; // " + "b" * 40000


class TestPluginCodeStorage(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.orig = (database.DB_FILE, database.CONFIG_DIR)
        database.CONFIG_DIR = Path(self.tmp_dir.name)
        database.DB_FILE = database.CONFIG_DIR / "data.json"
        database.reset_json_cache()

    def tearDown(self):
        database.DB_FILE, database.CONFIG_DIR = self.orig
        database.reset_json_cache()
        self.tmp_dir.cleanup()

    def _save(self, scrapers):
        db = database._read_db()
        db["plugin_scrapers"] = scrapers
        self.assertTrue(database._write_db(db))

    def _on_disk(self):
        return json.loads(database.DB_FILE.read_text())

    def _code_files(self):
        code_dir = database.CONFIG_DIR / "plugin_code"
        return sorted(p.name for p in code_dir.iterdir()) if code_dir.exists() else []

    def test_code_lives_outside_data_json_and_loads_back(self):
        self._save([{"id": "a", "name": "A", "code": CODE_A}, {"id": "b", "name": "B", "code": CODE_B}])
        stored = self._on_disk()["plugin_scrapers"]
        self.assertTrue(all("code" not in s and s.get("code_file") for s in stored))
        self.assertLess(database.DB_FILE.stat().st_size, len(CODE_A))
        self.assertEqual(len(self._code_files()), 2)

        database.reset_json_cache()
        loaded = {s["id"]: s for s in database.get_plugin_scrapers()}
        self.assertEqual(loaded["a"]["code"], CODE_A)
        self.assertEqual(loaded["b"]["code"], CODE_B)
        self.assertNotIn("code_file", loaded["a"])

    def test_updated_and_removed_plugins_leave_no_files(self):
        self._save([{"id": "a", "name": "A", "code": CODE_A}, {"id": "b", "name": "B", "code": CODE_B}])
        self._save([{"id": "a", "name": "A", "code": CODE_B}])
        self.assertEqual(len(self._code_files()), 1)
        database.reset_json_cache()
        self.assertEqual(database.get_plugin_scrapers()[0]["code"], CODE_B)

    def test_old_inline_database_still_loads(self):
        database.DB_FILE.write_text(json.dumps({"plugin_scrapers": [{"id": "a", "code": CODE_A}]}))
        database.reset_json_cache()
        self.assertEqual(database.get_plugin_scrapers()[0]["code"], CODE_A)


if __name__ == "__main__":
    unittest.main()
