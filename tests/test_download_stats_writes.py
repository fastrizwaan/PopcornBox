"""A running torrent must not rewrite data.json every 10-30 s."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ["POPCORN_TEST"] = "1"

from src import database


class TestDownloadStatsWrites(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.orig = (database.DB_FILE, database.CONFIG_DIR)
        database.CONFIG_DIR = Path(self.tmp_dir.name)
        database.DB_FILE = database.CONFIG_DIR / "data.json"
        database.reset_json_cache()
        db = database._read_db()
        db["downloads"] = [{"info_hash": "h1", "finished": False}]
        database._write_db(db)
        database._download_stats_written_at = 0.0
        database._download_stats_unsaved.clear()
        writes = patch.object(database, "_write_db", wraps=database._write_db)
        self.writes = writes.start()
        self.addCleanup(writes.stop)

    def tearDown(self):
        database.DB_FILE, database.CONFIG_DIR = self.orig
        database.reset_json_cache()
        self.tmp_dir.cleanup()

    def _download(self):
        return database._read_db()["downloads"][0]

    def test_finished_flag_written_once(self):
        for _ in range(5):
            database.set_download_finished("h1", True)
        self.assertEqual(self.writes.call_count, 1)
        self.assertTrue(self._download()["finished"])

    def test_stats_written_at_most_every_interval(self):
        clock = [1000.0]
        with patch.object(database.time, "monotonic", side_effect=lambda: clock[0]):
            for i in range(1, 10):  # every 30 s for 4.5 minutes
                database.update_download_stats("h1", i * 100, i * 1000)
                clock[0] += 30
            self.assertEqual(self.writes.call_count, 1)  # the first one
            self.assertEqual(self._download()["all_time_upload"], 900)  # memory is current
            clock[0] += 300
            database.update_download_stats("h1", 1000, 10000)
            self.assertEqual(self.writes.call_count, 2)

    def test_exit_writes_totals_held_in_memory(self):
        database.update_download_stats("h1", 100, 1000)  # written
        database.update_download_stats("h1", 200, 2000)  # memory only
        self.assertEqual(self.writes.call_count, 1)
        # Exit asks with the same totals the monitor already applied.
        database.update_download_stats("h1", 200, 2000, force=True)
        self.assertEqual(self.writes.call_count, 2)
        database.reset_json_cache()
        self.assertEqual(self._download()["all_time_download"], 2000)


if __name__ == "__main__":
    unittest.main()
