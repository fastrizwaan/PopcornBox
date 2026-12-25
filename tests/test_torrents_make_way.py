"""Torrents and downloads make way while a stream plays, and go on by themselves."""
import sys
import threading
import types
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import app_prefs, database, download_hold, http_downloader, libtorrent_stream, player
from src import season_downloads, window_playback
from tests.test_stream_history import _DbTestCase

Playback = next(c for c in vars(window_playback).values()
                if isinstance(c, type) and c.__module__ == window_playback.__name__ and "_watch_line" in vars(c))


class TestDefaults(unittest.TestCase):
    def test_limits(self):
        self.assertEqual(app_prefs.default(download_hold.PREF), 50)
        self.assertEqual(app_prefs.default("torrent_upload_limit_kbps"), 50)


class TestTorrents(unittest.TestCase):
    def test_all_but_the_watched_one_are_slow(self):
        engines = {"watched": MagicMock(), "other": MagicMock(), "whole": MagicMock()}
        engines["other"].stats.return_value = {"progress": 0.7}
        engines["whole"].stats.return_value = {"progress": 1.0}
        with patch.object(player, "_engines", engines), patch.object(player, "_streaming_hash", "watched"):
            self.assertEqual(player.moving_torrents(), 1)
            player.slow_torrents(1000)
        engines["other"].slow_down.assert_called_with(1000)
        engines["watched"].slow_down.assert_called_with(0)

    def test_the_users_own_limit_comes_back(self):
        engine = libtorrent_stream.TorrentStreamEngine.__new__(libtorrent_stream.TorrentStreamEngine)
        engine.session, engine.handle = MagicMock(), MagicMock()
        with patch.object(libtorrent_stream, "_pref", return_value=500):
            for limit in (0, 1000, 1000, 2000):
                engine.slow_down(limit)
            engine.resume()  # it is watched now
        self.assertEqual([c.args[0] for c in engine.session.apply_settings.call_args_list],
                         [{"download_rate_limit": n} for n in (1000, 2000, 500 * 1024)])


class TestDirectDownload(unittest.TestCase):
    def test_keeps_to_its_share_and_is_whole(self):
        import http.server
        import os
        import tempfile
        import time
        body = os.urandom(120 * 1024)

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_a):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with tempfile.TemporaryDirectory() as folder, patch.object(http_downloader, "database"), \
                patch.object(http_downloader, "_finalize_http_download"), \
                patch.object(http_downloader, "_active_downloads", {}) as tasks, \
                patch.object(download_hold, "_share", 100 * 1024):
            path = os.path.join(folder, "a.mp4")
            started = time.monotonic()
            http_downloader._start_worker_thread("h", f"http://127.0.0.1:{server.server_address[1]}/a.mp4", path)
            tasks["h"]["thread"].join(10)
            took = time.monotonic() - started
            with open(path + ".part", "rb") as f:
                self.assertEqual(f.read(), body)
        self.assertGreater(took, 1.0)
        self.assertLess(took, 6.0)


class TestDownloads(_DbTestCase):
    def setUp(self):
        super().setUp()
        def task(**more):
            return dict({"status": "downloading", "abort_event": threading.Event(), "url": "https://cdn.example/a",
                         "record_seconds": 0, "by_ffmpeg": True}, **more)
        clip = task()
        del clip["record_seconds"]
        self.tasks = {"file": task(), "recording": task(record_seconds=600), "clip": clip, "done": task(status="finished"),
                      "direct": task(by_ffmpeg=False)}
        for p in (patch.object(download_hold, "_stop", True),
                  patch.object(http_downloader, "_active_downloads", self.tasks),
                  patch.object(player, "_engines", {}),
                  patch.object(http_downloader, "resume_http_download")):
            self.resume = p.start()
            self.addCleanup(p.stop)
        self.record("file", "downloading")

    def record(self, key, status):
        database.add_download(key, key, is_http=True, url="https://cdn.example/a", file_path="/x/a.mp4", status=status)

    def test_only_what_can_go_on_stops_and_goes_on(self):
        download_hold._sync(True)
        self.assertEqual({k: t["abort_event"].is_set() for k, t in self.tasks.items()},
                         {"file": True, "recording": False, "clip": False, "done": False,
                          "direct": False})
        download_hold._sync(True)
        self.assertEqual(database.get_setting(download_hold.SAVED), ["file"])
        database.update_http_download_status("file", status="paused")
        download_hold._sync(False)
        self.assertEqual([c.args[0]["info_hash"] for c in self.resume.call_args_list], ["file"])
        self.assertEqual(database.get_setting(download_hold.SAVED), [])

    def test_a_search_does_not_stop_a_playlist_download(self):
        with patch.object(download_hold, "_stop", False):
            download_hold._sync(True)
        self.assertFalse(self.tasks["file"]["abort_event"].is_set())

    def test_they_share_the_limit(self):
        with patch.object(player, "moving_torrents", return_value=3):
            download_hold._sync(True)
            self.assertEqual(download_hold.share(), 50 * 1024 // 4)
        with patch.object(player, "moving_torrents", return_value=99):
            download_hold._sync(True)
            self.assertEqual(download_hold.share(), download_hold.LEAST)
        download_hold._sync(False)
        self.assertEqual(download_hold.share(), 0)

    def test_one_the_user_paused_or_deleted_stays_so(self):
        self.tasks["file"]["status"] = "paused"
        download_hold._sync(True)
        download_hold._sync(False)
        self.resume.assert_not_called()
        self.tasks["file"]["status"] = "downloading"
        download_hold._sync(True)
        database.remove_download("file")
        download_hold._sync(False)
        self.resume.assert_not_called()

    def test_closing_the_app_meanwhile_does_not_leave_it_paused(self):
        download_hold._sync(True)
        database.update_http_download_status("file", status="paused")
        self.record("other", "paused")  # by the user
        download_hold.restore_after_restart()
        self.assertEqual({d["info_hash"]: d["status"] for d in database.get_downloads()},
                         {"file": "downloading", "other": "paused"})

    def test_the_last_wish_wins(self):
        seen = []
        with patch.object(download_hold, "_sync", side_effect=seen.append):
            download_hold.set_active(True)
            download_hold.set_active(False)
            for t in threading.enumerate():
                if t.name == "HoldDownloads":
                    t.join(5)
        self.assertIs(seen[-1], False)
        self.assertFalse(download_hold.active() or download_hold._busy)


class TestSeasonQueue(unittest.TestCase):
    def test_nothing_starts_and_nothing_counts_as_stalled(self):
        with patch.object(download_hold, "active", return_value=True), patch.object(season_downloads, "snapshot") as snap, \
             patch.dict(season_downloads._progress, {"x": (1, 0.0)}):
            self.assertTrue(season_downloads.tick())
            snap.assert_not_called()
            self.assertEqual(season_downloads._progress, {})


class TestWatch(unittest.TestCase):
    def setUp(self):
        self.win = Playback.__new__(Playback)
        self.page = types.SimpleNamespace(_fetching_streams=False)
        self.win.__dict__.update(is_loading_stream=True, details_box=types.SimpleNamespace(
            get_first_child=lambda: self.page), mpv=types.SimpleNamespace(idle_active=False))
        self.glib = MagicMock(SOURCE_REMOVE=False, SOURCE_CONTINUE=True)
        self.held = MagicMock()
        for p in (patch.object(window_playback, "GLib", self.glib),
                  patch.object(download_hold, "set_active", self.held),
                  patch.object(download_hold, "enabled", side_effect=lambda: self.on)):
            p.start()
            self.addCleanup(p.stop)
        self.on = True

    def step(self):
        return self.win._watch_line(), self.held.call_args.args[0]

    def test_from_opening_to_a_little_after_the_end(self):
        self.win._start_line_watch("https://cdn.example/a.mkv")
        self.held.assert_called_with(True)
        self.win._start_line_watch("https://cdn.example/b.mkv")
        self.glib.timeout_add_seconds.assert_called_once()
        self.win.is_loading_stream = False
        self.assertEqual(self.step(), (True, True))
        self.win.mpv.idle_active = True
        self.assertEqual([self.step() for _ in range(3)], [(True, True), (True, True), (False, False)])
        self.assertIsNone(self.win._line_watch_id)

    def test_a_search_gets_the_line_and_stops_nothing(self):
        self.win.is_loading_stream, self.win.mpv.idle_active = False, True
        self.page._fetching_streams = True
        self.win._give_line_to_search()
        self.held.assert_called_once_with(True, stop=False)
        self.assertEqual(self.step(), (True, True))
        self.assertIs(self.held.call_args.kwargs["stop"], False)
        self.page._fetching_streams = False
        self.assertEqual([self.step()[1] for _ in range(3)], [True, True, False])

    def test_not_when_off_or_for_files_here(self):
        with patch.object(window_playback.growing_file, "path_of", side_effect=lambda u: "growing" in u):
            for on, url in ((False, "https://cdn.example/a.mkv"), (True, "/home/x/a.mkv"),
                            (True, "http://127.0.0.1:5/growing/ab")):
                self.on = on
                self.win._start_line_watch(url)
                self.assertEqual(self.step(), (True, False), url)


if __name__ == "__main__":
    unittest.main()
