"""Live channels: no Continue Watching, every stream listed with the
recommended one first, and Download records for a chosen time."""
import http.server
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import database, growing_file, http_downloader, live_items, live_recorder, local_downloads, player  # noqa: E402
from src.window_record import RecordMixin  # noqa: E402


class TestLiveItems(unittest.TestCase):
    def test_what_is_live(self):
        for item in ({"id": "chan:1", "type": "tv"}, {"id": "r", "type": "radio"},
                     {"id": "chan:1", "type": "tv", "season": 1, "episode": 1, "is_live": True}):
            self.assertTrue(live_items.is_live(item), item)
        for item in ({"id": "tt1", "type": "movie"}, {"id": "tt2", "type": "tv"}, {"id": "tmdb:3", "type": "tv"},
                     {"id": "x:1", "type": "tv", "season": 1, "episode": 2}, {"id": "yt_id:a", "type": "channel"},
                     {"id": "x:1", "type": "tv", "videos": [1, 2]}, {"id": "p", "type": "podcast"}, None):
            self.assertFalse(live_items.is_live(item), item)

    def test_recommended_then_hls(self):
        dash = {"title": "Kids One 1080p DASH", "url": "http://a/x.mpd"}
        hls = {"title": "Kids One 720p", "url": "http://a/x.m3u8"}
        best = {"title": "auto quality (recommended) HLS", "url": "http://a/y"}
        self.assertEqual(sorted([dash, hls, best], key=live_items.stream_rank, reverse=True), [best, hls, dash])

    def test_not_in_continue_watching(self):
        saved = database.get_continue_watching()
        database.save_continue_watching({"id": "chan:77", "type": "tv", "title": "Kids One", "position": 90.0})
        self.assertEqual(len(database.get_continue_watching()), len(saved))
        self.assertIsNone(database.get_continue_watching_item("chan:77"))


class TestSavedChannel(unittest.TestCase):
    """Played from Continue Watching, without the channel's page."""

    def test_is_live_entry(self):
        known = {"chan:1": {"videos": [{"id": "chan:1:1:1"}]}, "show:1": {"videos": [{}, {}]}, "chan:1:1:1": {"title": "Kids"}}
        with patch.object(database, "get_cached_metadata", side_effect=lambda i, _t=None: known.get(i)):
            for args, live in ((("tv", "chan:1:1:1", 1, 1), True), (("tv", "chan:1", 1, 1), True),
                               (("radio", "fm:1"), True), (("music", "m:1", None, None), True),
                               (("tv", "show:1:1:1", 1, 1), False), (("tv", "chan:1", 2, 1), False),
                               (("tv", "unknown:1", 1, 1), False), (("series", "chan:1", 1, 1), False),
                               (("tv", "tt123:1:1", 1, 1), False)):
                self.assertIs(live_items.is_live_entry(*args), live, args)


class TestGrowingFile(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "film.mkv.part")
        self.addCleanup(shutil.rmtree, os.path.dirname(self.path), True)
        with open(self.path, "wb") as f:
            f.write(b"a" * 1000)
        self.growing = True
        self.url = growing_file.url_for(self.path, lambda: self.growing)

    def get(self, start=None):
        headers = {} if start is None else {"Range": f"bytes={start}-"}
        return urllib.request.urlopen(urllib.request.Request(self.url, headers=headers), timeout=10)

    def test_waits_for_the_rest_and_ends_with_the_download(self):
        def finish():
            with open(self.path, "ab") as f:
                f.write(b"b" * 500)
            os.rename(self.path, self.path[:-5])
            self.growing = False
        threading.Timer(1.0, finish).start()
        began = time.monotonic()
        with self.get() as resp:
            self.assertEqual(resp.read(), b"a" * 1000 + b"b" * 500)
        self.assertGreater(time.monotonic() - began, 0.8)
        with self.get(1400) as resp:  # under its final name now
            self.assertEqual((resp.status, resp.read()), (206, b"b" * 100))
            self.assertRegex(resp.headers["Content-Range"], r"^bytes 1400-\d{6,}$")

    def test_what_is_not_there_yet_is_refused_at_once(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.get(5000)
        self.assertEqual(caught.exception.code, 416)
        caught.exception.close()

    def test_path_of(self):
        self.assertEqual(growing_file.path_of(self.url), self.path)
        self.assertIsNone(growing_file.path_of("http://127.0.0.1:1/seek/x"))
        self.assertIsNone(growing_file.path_of("http://site/growing/x"))


class TestRecordButton(unittest.TestCase):
    def window(self, item, url):
        win = MagicMock(_current_playing_item=item, _record_timer=1)
        win._current_queue_stream.return_value = {"url": url} if url else None
        win._recordable_stream = lambda: RecordMixin._recordable_stream(win)
        return win

    def test_only_for_live_web_streams(self):
        chan, url = {"id": "chan:1", "type": "tv", "title": "Kids"}, "https://site.example/live.m3u8"
        self.assertIsNotNone(self.window(chan, url)._recordable_stream())
        for item, link in ((chan, None), (chan, "magnet:?x"), ({"id": "tt1", "type": "movie"}, url), (None, url)):
            self.assertIsNone(self.window(item, link)._recordable_stream())

    def test_the_player_moves_to_the_file_where_the_stream_is(self):
        win = self.window({"id": "chan:1", "type": "tv", "title": "Kids"}, "https://site.example/live.m3u8")
        win._record_move = {"url": "https://site.example/live.m3u8", "position": 100.0}
        win.is_loading_stream, win.mpv.time_pos, win.mpv.pause = False, 108.0, False
        win.main_stack.get_visible_child_name.return_value = "player"
        with patch.object(database, "get_downloads", return_value=[{"info_hash": "k", "file_path": "/x.mkv"}]), \
                patch.object(http_downloader, "playable_url", return_value="http://127.0.0.1:1/growing/a"):
            RecordMixin._move_to_recording(win, "k", 4)
            win._play_stream.assert_not_called()
            RecordMixin._move_to_recording(win, "k", 12)
            RecordMixin._move_to_recording(win, "k", 13)
        win._play_stream.assert_called_once()
        self.assertEqual(win._play_stream.call_args.kwargs, {"preserve_queue": True, "start_time": 6.0})
        self.assertIs(win._watching_recording, True)
        RecordMixin._back_to_live(win)
        self.assertEqual(win._play_stream.call_args.args[0], "https://site.example/live.m3u8")

    def test_click_starts_then_stops(self):
        win = self.window({"id": "chan:1", "type": "tv", "title": "Kids"}, "https://site.example/live.m3u8")
        with patch.object(http_downloader, "start_http_download") as start, \
                patch.object(http_downloader, "finish_recording") as finish, \
                patch.object(http_downloader, "active_recording", side_effect=[None, "key"]):
            RecordMixin._on_record_clicked(win, None)
            self.assertEqual(start.call_args.kwargs["record_seconds"], 3600)
            finish.assert_not_called()
            RecordMixin._on_record_clicked(win, None)
            finish.assert_called_once_with("key")
            start.assert_called_once()


HAS_FFMPEG = bool(shutil.which("ffmpeg"))


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class TestRecording(unittest.TestCase):
    """A real live playlist: ffmpeg writes segments as time passes."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.gone = False
        test = cls

        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a):
                super().__init__(*a, directory=test.dir)

            def do_GET(self):
                if test.gone:
                    return self.send_error(404)
                super().do_GET()

            def log_message(self, *a):
                pass

        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}/"
        def src(codec, rate):
            return ["ffmpeg", "-y", "-loglevel", "error", "-re", "-f", "lavfi", "-i", f"testsrc=size=160x90:rate={rate}",
                    "-f", "lavfi", "-i", "sine", "-t", "100", "-c:v", codec, "-g", str(rate), "-c:a", "aac"]
        cls.sources = [
            subprocess.Popen(src("mpeg2video", 25) + ["-f", "hls", "-hls_time", "1", "-hls_list_size", "4", cls.dir + "/live.m3u8"]),
            subprocess.Popen(src("mpeg4", 10) + ["-f", "dash", "-seg_duration", "1", "-window_size", "6", cls.dir + "/live.mpd"]),
            subprocess.Popen(src("mpeg2video", 25) + ["-c:a", "mp2", "-f", "hls", "-hls_time", "1", "-hls_list_size", "4",
                                                      cls.dir + "/mp2.m3u8"]),
        ]
        with open(cls.dir + "/master.m3u8", "w") as f:
            f.write("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nlive.m3u8\n")
        with open(cls.dir + "/vod.m3u8", "w") as f:
            f.write("#EXTM3U\n#EXTINF:1,\na.ts\n#EXT-X-ENDLIST\n")
        deadline = time.time() + 25
        while time.time() < deadline and not (
                os.path.exists(cls.dir + "/live2.ts") and os.path.exists(cls.dir + "/live.mpd")):
            time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        for p in cls.sources:
            p.kill()
            p.wait()
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def setUp(self):
        type(self).gone = False
        self.out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.out, True)
        for target, value in ((http_downloader, "get_downloads_dir"),):
            p = patch.object(target, value, return_value=self.out)
            p.start()
            self.addCleanup(p.stop)
        for p in (patch.object(http_downloader.api, "_is_remote_http_url", return_value=True),
                  patch.object(live_recorder, "MIN_FREE_BYTES", 0)):
            p.start()
            self.addCleanup(p.stop)

    def start(self, name, seconds):
        key = http_downloader.start_http_download(
            self.base + name, clean_title="Kids: One", item_id="chan:1", media_type="tv", record_seconds=seconds)
        self.addCleanup(http_downloader.delete_http_download, key)
        return key

    def wait(self, key, check, timeout=25):
        end = time.time() + timeout
        while time.time() < end:
            stats = http_downloader.get_http_download_stats(key)
            if check(stats):
                return stats
            time.sleep(0.2)
        self.fail(f"timed out: {stats}")

    def finished(self, key):
        path = self.wait(key, lambda s: s["status"] in ("finished", "failed"))
        self.assertEqual(path["status"], "finished", path)
        return path["filePath"]

    def test_sniff(self):
        got = [live_recorder.sniff(self.base + n, {}) for n in ("live.m3u8", "master.m3u8", "vod.m3u8", "live.mpd")]
        self.assertEqual(got, ["hls", "hls", "file", "dash"])
        self.assertEqual(live_recorder.sniff(self.base + "live1.ts", {}), "file")

    def test_records_hls_and_dash_for_the_chosen_time(self):
        keys = [self.start("master.m3u8", 4), self.start("live.mpd", 5)]
        for key, seconds in zip(keys, (4, 5)):
            path = self.finished(key)
            self.assertRegex(os.path.basename(path), r"^Kids One \d{4}-\d\d-\d\d \d\d-\d\d( \(\d\))?\.mkv$")
            self.assertGreaterEqual(http_downloader._probe_media_duration(path), seconds - 1.5)
            self.assertLess(http_downloader._probe_media_duration(path), seconds + 8)

    def test_the_unfinished_file_says_what_its_aac_sound_is(self):
        key = self.start("live.m3u8", 3600)
        self.wait(key, lambda s: s["recordedSeconds"] > 2)
        record = next(d for d in database.get_downloads() if d["info_hash"] == key)
        found = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_name,extradata_size",
             "-of", "csv=p=0", record["file_path"] + ".part"], capture_output=True, text=True).stdout.strip()
        with open(record["file_path"] + ".part", "rb") as f:
            head = f.read(20000)
        self.assertTrue(found.startswith("aac"), found)
        # CodecPrivate of a track in the head, right behind its codec: AAC-LC
        self.assertRegex(head[head.index(b"A_AAC"):][:200], rb"(?s)\x63\xa2.{0,8}[\x11\x12]")

    def test_sound_other_than_aac(self):
        self.assertGreater(os.path.getsize(self.finished(self.start("mp2.m3u8", 2))), 1000)

    def test_time_changed_while_recording_and_stop_keeps_the_file(self):
        key = self.start("live.m3u8", 3600)
        self.wait(key, lambda s: s["recordedSeconds"] > 1)
        self.assertEqual(self.start("live.m3u8", 3600), key)
        other = self.start("live.mpd", 3600)
        http_downloader.set_record_seconds(key, 2)
        self.finished(key)
        self.wait(other, lambda s: s["recordedSeconds"] > 1)
        self.assertTrue(http_downloader.finish_recording(other))
        self.assertGreater(os.path.getsize(self.finished(other)), 1000)

    def test_an_interruption_adds_a_piece_and_they_are_joined(self):
        key = self.start("live.m3u8", 3600)
        self.wait(key, lambda s: s["recordedSeconds"] > 2)
        http_downloader.stop_http_download(key)
        self.wait(key, lambda s: s["status"] == "paused")
        time.sleep(1.5)
        record = next(d for d in database.get_downloads() if d["info_hash"] == key)
        self.assertEqual(player.plan_http_resume([dict(record, status="downloading")], 5), [])
        self.assertIsNone(local_downloads.download_stream(["chan:1"]))
        before = live_recorder.pieces(record["file_path"] + ".part")
        self.assertEqual(len(before), 1)
        http_downloader.resume_http_download(record)
        first = http_downloader._probe_media_duration(before[0])
        self.wait(key, lambda s: s["recordedSeconds"] > first + 2)
        http_downloader.finish_recording(key)
        path = self.finished(key)
        self.assertGreater(http_downloader._probe_media_duration(path), first + 1)
        self.assertEqual([f for f in os.listdir(self.out) if ".part" in f], [])

    def test_ffmpeg_ends_with_the_app(self):
        out = os.path.join(self.out, "x.mkv.part")
        code = ("import sys, threading, time, os\n"
                "from unittest.mock import MagicMock\n"
                "sys.modules.setdefault('mpv', MagicMock())\n"
                "from src import live_recorder as r\n"
                "task = {'abort_event': threading.Event(), 'record_seconds': 3600}\n"
                f"threading.Thread(target=r.record, args=(task, {self.base + 'live.m3u8'!r}, {{}}, {out!r},"
                " lambda p: 0), daemon=True).start()\n"
                "while task.get('recorded_seconds', 0) < 1: time.sleep(0.2)\n"
                "os._exit(0)\n")
        subprocess.run([sys.executable, "-c", code], timeout=30, check=True)
        time.sleep(1.5)
        left = subprocess.run(["pgrep", "-f", "--", out], capture_output=True, text=True).stdout.split()
        self.assertEqual(left, [])
        self.assertGreater(os.path.getsize(out), 0)

    def test_a_dead_link_fails(self):
        type(self).gone = True
        key = self.start("live.m3u8", 60)
        stats = self.wait(key, lambda s: s["status"] == "failed")
        self.assertIn("404", stats["error"])


if __name__ == "__main__":
    unittest.main()
