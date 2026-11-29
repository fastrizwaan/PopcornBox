"""Kept torrents expire by age and make room when the disk is low (src/player.py)."""
import os
import shutil
import sys
import tempfile
import time
import unittest
from collections import namedtuple
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import player

GB = 1024 ** 3
DAY = 86400


def _e(h, age_days, size_gb=1, now=1_000_000_000):
    return {"hash": h, "time": now - age_days * DAY, "size": size_gb * GB}


class TestPlan(unittest.TestCase):
    now = 1_000_000_000

    def test_age_limit(self):
        entries = [_e("old", 10), _e("new", 2), _e("edge", 7)]
        self.assertEqual(player.plan_torrent_pruning(entries, self.now, 7, 100 * GB, 0), ["old", "edge"])

    def test_zero_days_keeps_forever(self):
        entries = [_e("ancient", 900)]
        self.assertEqual(player.plan_torrent_pruning(entries, self.now, 0, 100 * GB, 0), [])

    def test_low_disk_deletes_oldest_until_enough(self):
        entries = [_e("a", 1, 2), _e("b", 5, 2), _e("c", 3, 2)]
        # 1 GB free, want 4: the two oldest (b, then c) free 4 GB -> 5 GB.
        self.assertEqual(player.plan_torrent_pruning(entries, self.now, 0, 1 * GB, 4 * GB), ["b", "c"])

    def test_enough_space_deletes_nothing(self):
        entries = [_e("a", 1), _e("b", 5)]
        self.assertEqual(player.plan_torrent_pruning(entries, self.now, 0, 50 * GB, 5 * GB), [])

    def test_expired_count_towards_free_space(self):
        entries = [_e("old", 30, 3), _e("new", 1, 3)]
        self.assertEqual(player.plan_torrent_pruning(entries, self.now, 7, 3 * GB, 5 * GB), ["old"])


class TestPrune(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="pbx-prune-")
        self.prefs = {"torrent_keep_days": 7, "torrent_min_free_gb": 0}

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def _torrent(self, h, age_days):
        path = os.path.join(self.base, h)
        os.makedirs(path)
        with open(os.path.join(path, "video.mkv"), "wb") as f:
            f.write(b"x" * 1024)
        stamp = time.time() - age_days * DAY
        os.utime(path, (stamp, stamp))
        return path

    def _run(self, records, exclude=(), engines=None, free=100 * GB):
        Usage = namedtuple("Usage", "total used free")
        removed = []
        with patch.object(player, "DOWNLOAD_BASE", self.base), \
             patch.object(player, "_torrent_dirs", lambda: [self.base]), \
             patch.object(player, "_engines", engines or {}), \
             patch("src.app_prefs.get", lambda k: self.prefs[k]), \
             patch("src.database.get_downloads", lambda: records), \
             patch("src.database.remove_download", removed.append), \
             patch.object(player.shutil, "disk_usage", lambda _p: Usage(0, 0, free)):
            deleted = player.prune_kept_torrents(exclude=exclude)
        return deleted, removed

    def test_old_record_deleted_new_kept(self):
        now = time.time()
        self._torrent("aaa", 0)
        self._torrent("bbb", 0)
        records = [
            {"info_hash": "aaa", "finished_at": now - 10 * DAY},
            {"info_hash": "bbb", "finished_at": now - 1 * DAY},
        ]
        deleted, removed = self._run(records)
        self.assertEqual(deleted, ["aaa"])
        self.assertEqual(removed, ["aaa"])
        self.assertFalse(os.path.exists(os.path.join(self.base, "aaa")))
        self.assertTrue(os.path.exists(os.path.join(self.base, "bbb")))

    def test_old_record_without_timestamp_uses_folder_date(self):
        self._torrent("legacy", 20)
        deleted, _removed = self._run([{"info_hash": "legacy"}])
        self.assertEqual(deleted, ["legacy"])

    def test_running_and_excluded_torrents_are_never_touched(self):
        self._torrent("playing", 30)
        self._torrent("starting", 30)
        deleted, _removed = self._run([], exclude=("starting",), engines={"playing": object()})
        self.assertEqual(deleted, [])
        self.assertTrue(os.path.exists(os.path.join(self.base, "playing")))
        self.assertTrue(os.path.exists(os.path.join(self.base, "starting")))

    def test_low_disk_frees_the_oldest(self):
        self.prefs = {"torrent_keep_days": 0, "torrent_min_free_gb": 5}
        self._torrent("older", 3)
        self._torrent("newer", 1)
        deleted, _removed = self._run([], free=1 * GB)
        # Each folder is tiny, so even deleting both cannot reach 5 GB free:
        # everything kept goes, oldest first.
        self.assertEqual(deleted, ["older", "newer"])

    def test_both_off_does_nothing(self):
        self.prefs = {"torrent_keep_days": 0, "torrent_min_free_gb": 0}
        self._torrent("old", 300)
        deleted, _removed = self._run([], free=0)
        self.assertEqual(deleted, [])


if __name__ == "__main__":
    unittest.main()
