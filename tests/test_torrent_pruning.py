"""Kept torrents expire by age and stay under the storage limit (src/player.py)."""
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
        self.assertEqual(player.plan_torrent_pruning(entries, self.now, 7, 0), ["old", "edge"])

    def test_zero_days_keeps_forever(self):
        entries = [_e("ancient", 900)]
        self.assertEqual(player.plan_torrent_pruning(entries, self.now, 0, 0), [])

    def test_over_limit_deletes_oldest_until_under(self):
        entries = [_e("a", 1, 2), _e("b", 5, 2), _e("c", 3, 2)]
        # 6 GB used, limit 3: the oldest (b, then c) go -> 2 GB.
        self.assertEqual(player.plan_torrent_pruning(entries, self.now, 0, 3 * GB), ["b", "c"])

    def test_under_limit_deletes_nothing(self):
        entries = [_e("a", 1), _e("b", 5)]
        self.assertEqual(player.plan_torrent_pruning(entries, self.now, 0, 5 * GB), [])

    def test_newest_is_kept_even_when_larger_than_the_limit(self):
        entries = [_e("older", 3, 1), _e("film", 1, 8)]
        self.assertEqual(player.plan_torrent_pruning(entries, self.now, 0, 5 * GB), ["older"])
        self.assertEqual(player.plan_torrent_pruning([_e("film", 1, 8)], self.now, 0, 5 * GB), [])

    def test_low_disk_deletes_oldest_even_under_the_limit(self):
        entries = [_e("a", 1, 2), _e("b", 5, 2), _e("c", 3, 2)]
        # 6 GB used, 10 GB limit, but only 1 GB free of the 4 wanted.
        self.assertEqual(player.plan_torrent_pruning(entries, self.now, 0, 10 * GB, 1 * GB, 4 * GB), ["b", "c"])

    def test_low_disk_still_keeps_the_newest(self):
        entries = [_e("old", 2, 1), _e("new", 1, 1)]
        self.assertEqual(player.plan_torrent_pruning(entries, self.now, 0, 0, 0, 50 * GB), ["old"])

    def test_expired_do_not_count_towards_the_limit(self):
        entries = [_e("old", 30, 3), _e("mid", 2, 3), _e("new", 1, 3)]
        self.assertEqual(player.plan_torrent_pruning(entries, self.now, 7, 6 * GB), ["old"])


class TestStorageLimit(unittest.TestCase):
    def _limit(self, prefs, total=500 * GB):
        Usage = namedtuple("Usage", "total used free")
        with patch("src.app_prefs.get", lambda k: prefs[k]), \
             patch.object(player.shutil, "disk_usage", lambda _p: Usage(total, 0, 0)):
            return player.storage_limit_bytes(["/downloads"])

    def test_percent_of_disk(self):
        prefs = {"torrent_storage_limit": "percent", "torrent_storage_limit_percent": 10}
        self.assertEqual(self._limit(prefs), 50 * GB)

    def test_fixed_size(self):
        prefs = {"torrent_storage_limit": "size", "torrent_storage_limit_gb": 5}
        self.assertEqual(self._limit(prefs), 5 * GB)

    def test_no_limit(self):
        self.assertEqual(self._limit({"torrent_storage_limit": "off"}), 0)


class TestPrune(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="pbx-prune-")
        self.http_dir = tempfile.mkdtemp(prefix="pbx-prune-http-")
        self.prefs = {"torrent_keep_days": 7, "torrent_storage_limit": "off", "torrent_keep_free_gb": 0}

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)
        shutil.rmtree(self.http_dir, ignore_errors=True)

    def _stream_file(self, name, folder=None):
        path = os.path.join(folder or self.http_dir, name)
        with open(path, "wb") as f:
            f.write(b"v" * 2048)
        return path

    def _torrent(self, h, age_days):
        path = os.path.join(self.base, h)
        os.makedirs(path)
        with open(os.path.join(path, "video.mkv"), "wb") as f:
            f.write(b"x" * 1024)
        stamp = time.time() - age_days * DAY
        os.utime(path, (stamp, stamp))
        return path

    def _run(self, records, exclude=(), engines=None, free=100 * GB, active_http=None):
        from src import http_downloader
        Usage = namedtuple("Usage", "total used free")
        removed = []
        with patch.object(http_downloader, "get_downloads_dir", lambda: self.http_dir), \
             patch.object(http_downloader, "_active_downloads", active_http or {}), \
             patch("src.http_downloader.database.remove_download", removed.append), \
             patch.object(player, "DOWNLOAD_BASE", self.base), \
             patch.object(player, "_torrent_dirs", lambda: [self.base]), \
             patch.object(player, "_engines", engines or {}), \
             patch("src.app_prefs.get", lambda k: self.prefs[k]), \
             patch("src.database.get_downloads", lambda: records), \
             patch("src.database.remove_download", removed.append), \
             patch.object(player.shutil, "disk_usage", lambda _p: Usage(0, 0, free)):
            deleted = player.prune_kept_downloads(exclude=exclude)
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
        records = [{"info_hash": "playing"}, {"info_hash": "starting"}]
        deleted, _removed = self._run(records, exclude=("starting",), engines={"playing": object()})
        self.assertEqual(deleted, [])
        self.assertTrue(os.path.exists(os.path.join(self.base, "playing")))
        self.assertTrue(os.path.exists(os.path.join(self.base, "starting")))

    def test_over_the_limit_frees_the_oldest_and_keeps_the_newest(self):
        # Each folder holds 1 KiB; a 1 KiB limit leaves room for one.
        self.prefs = {"torrent_keep_days": 0, "torrent_storage_limit": "size", "torrent_storage_limit_gb": 1, "torrent_keep_free_gb": 0}
        now = time.time()
        self._torrent("oldest", 0)
        self._torrent("older", 0)
        self._torrent("newest", 0)
        records = [{"info_hash": "oldest", "finished_at": now - 3 * DAY},
                   {"info_hash": "older", "finished_at": now - 2 * DAY},
                   {"info_hash": "newest", "finished_at": now - 1 * DAY}]
        with patch.object(player, "storage_limit_bytes", lambda _f: 1024):
            deleted, _removed = self._run(records)
        self.assertEqual(deleted, ["oldest", "older"])
        self.assertTrue(os.path.exists(os.path.join(self.base, "newest")))

    def test_low_disk_frees_the_oldest(self):
        self.prefs = {"torrent_keep_days": 0, "torrent_storage_limit": "off", "torrent_keep_free_gb": 5}
        now = time.time()
        self._torrent("older", 0)
        self._torrent("newer", 0)
        records = [{"info_hash": "older", "finished_at": now - 2 * DAY},
                   {"info_hash": "newer", "finished_at": now - 1 * DAY}]
        deleted, _removed = self._run(records, free=1 * GB)
        self.assertEqual(deleted, ["older"])

    def test_both_off_does_nothing(self):
        self.prefs = {"torrent_keep_days": 0, "torrent_storage_limit": "off", "torrent_keep_free_gb": 0}
        self._torrent("old", 300)
        deleted, _removed = self._run([], free=0)
        self.assertEqual(deleted, [])

    def test_old_finished_stream_download_is_deleted(self):
        now = time.time()
        old = self._stream_file("old.mkv")
        new = self._stream_file("new.mkv")
        records = [
            {"info_hash": "http_old", "is_http": True, "status": "finished", "file_path": old,
             "finished_at": now - 10 * DAY},
            {"info_hash": "http_new", "is_http": True, "status": "finished", "file_path": new,
             "finished_at": now - 1 * DAY},
        ]
        deleted, removed = self._run(records)
        self.assertEqual(deleted, ["http_old"])
        self.assertEqual(removed, ["http_old"])
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(new))

    def test_stream_downloads_in_progress_or_unfinished_are_kept(self):
        old = time.time() - 30 * DAY
        running = self._stream_file("running.mkv")
        partial = self._stream_file("partial.mkv")
        records = [
            {"info_hash": "http_run", "is_http": True, "status": "finished", "file_path": running,
             "finished_at": old},
            {"info_hash": "http_part", "is_http": True, "status": "paused", "file_path": partial,
             "added_at": old},
        ]
        deleted, _removed = self._run(records, active_http={"http_run": {"status": "downloading"}})
        self.assertEqual(deleted, [])
        self.assertTrue(os.path.exists(running))
        self.assertTrue(os.path.exists(partial))

    def test_files_outside_the_downloads_folder_are_never_deleted(self):
        outside_dir = tempfile.mkdtemp(prefix="pbx-prune-outside-")
        try:
            path = self._stream_file("mine.mkv", folder=outside_dir)
            records = [{"info_hash": "http_x", "is_http": True, "status": "finished", "file_path": path,
                        "finished_at": time.time() - 30 * DAY}]
            deleted, _removed = self._run(records)
            self.assertEqual(deleted, [])
            self.assertTrue(os.path.exists(path))
        finally:
            shutil.rmtree(outside_dir, ignore_errors=True)

    def test_folders_unknown_to_this_downloads_list_are_never_deleted(self):
        # Regression: a second instance (test copy) with other data pruned
        # the real torrents folder and deleted a download it had no record of.
        self.prefs = {"torrent_keep_days": 1, "torrent_storage_limit": "size", "torrent_storage_limit_gb": 1, "torrent_keep_free_gb": 5}
        self._torrent("someone_elses", 30)
        deleted, removed = self._run([], free=0)
        self.assertEqual(deleted, [])
        self.assertEqual(removed, [])
        self.assertTrue(os.path.exists(os.path.join(self.base, "someone_elses")))

    def test_only_the_own_download_folder_is_considered(self):
        with patch.object(player, "DOWNLOAD_BASE", self.base):
            self.assertEqual(player._torrent_dirs(), [self.base])


if __name__ == "__main__":
    unittest.main()
