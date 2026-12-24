"""Clips cut out of a video: the times, the sound, and keeping them apart
from the film they came from."""
import http.server
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Gdk  # noqa: E402

from src import clips, database, http_downloader, local_downloads, player, window_clip  # noqa: E402


class _Store(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.db = {"downloads": []}
        for target, value in (("_read_db", lambda: self.db), ("_write_db", lambda db: None)):
            p = patch.object(database, target, side_effect=value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(http_downloader, "get_downloads_dir", return_value=self.dir)
        p.start()
        self.addCleanup(p.stop)

    def clip(self, **more):
        return {"start": 13.0, "end": 23.0, "url": os.path.join(self.dir, "film.mkv"), "headers": {}, "hls": False,
                "video": {"index": 0}, "audio": {"index": 0}, "item_id": "tt1", "media_type": "movie", **more}


class TestRecords(_Store):
    def test_a_clip_never_takes_the_place_of_the_film(self):
        with patch.object(clips, "_run_in_background"):
            clips.start(self.clip(), "Some Film")
        record = self.db["downloads"][0]
        self.assertTrue(record["file_path"].endswith("Some Film 0.00.13-0.00.23.mp4"))
        self.assertFalse(record.get("item_id"))
        open(record["file_path"], "w").close()
        self.assertIsNone(local_downloads.download_stream(["tt1"]))
        self.assertEqual(player.plan_http_resume([record], 5), [])
        with patch.object(clips, "_run_in_background") as run, \
                patch.object(http_downloader, "_start_worker_thread") as download:
            http_downloader.resume_http_download(record)
        run.assert_called_once()
        download.assert_not_called()

    def test_the_clean_up_of_old_downloads_leaves_clips(self):
        path = os.path.join(self.dir, "a.mp4")
        open(path, "w").close()
        record = {"is_http": True, "status": "finished", "file_path": path, "finished_at": 1}
        self.assertIn("x", player._finished_http_downloads({"x": record}))
        self.assertEqual(player._finished_http_downloads({"x": {**record, "clip": self.clip()}}), {})

    def test_deleting_a_clip_leaves_other_files(self):
        film = os.path.join(self.dir, "Film 0.00.13-0.00.23.mkv")
        open(film, "w").close()
        with patch.object(clips, "_run_in_background"):
            key = clips.start(self.clip(), "Film")
        path = self.db["downloads"][0]["file_path"]
        self.assertTrue(path.endswith("(2).mp4"))
        open(path, "w").close()
        http_downloader.delete_http_download(key, path)
        self.assertEqual(os.listdir(self.dir), [os.path.basename(film)])

    def test_the_playing_quality_and_language_are_taken(self):
        def s(i, kind, **k):
            return {"index": i, "codec_type": kind, **k}
        streams = [s(0, "video", height=1080), s(1, "video", height=480),
                   s(2, "audio", tags={"language": "en"}), s(3, "audio", tags={"language": "hi"})]
        self.assertEqual(clips.pick_tracks(streams, self.clip(
            video={"height": 480}, audio={"index": 0, "lang": "hi"})), ["0:1", "0:3"])
        self.assertEqual(clips.pick_tracks(streams, self.clip(audio=None)), ["0:0"])


class TestChoosing(unittest.TestCase):
    def window(self):
        win = SimpleNamespace(
            mpv=MagicMock(time_pos=5.0, pause=True, duration=100.0, eof_reached=False), main_stack=MagicMock(), _hls_time_offset=0.0,
            clip_label=MagicMock(), clip_entry=MagicMock(), clip_length=MagicMock(), _clip_shown="",
            get_focus=lambda: None, set_focus=MagicMock(), clip_set_btn=MagicMock(), clip_bar=MagicMock(), title_widget=MagicMock(),
            _show_toast=MagicMock(), _hide_ui_timeout=MagicMock(), _clip_source=lambda: {"url": "/x", "of": "/x"}, _clip_timer=0,
            video_progress_adj=MagicMock(),
            _clip={"start": None, "wanted": None, "seeks": 0, "still": 0, "at": None, "resume": True})
        win.main_stack.get_visible_child_name.return_value = "player"
        win.title_widget.get_title.return_value = "Film"
        for name in ("_set_clip_time", "_clip_position", "_show_clip", "_end_clip", "_on_clip_key", "_clip_at_end",
                     "_clip_film_length", "_clip_typing",
                     "_take_typed_time"):
            setattr(win, name, getattr(window_clip.ClipMixin, name).__get__(win))
        return win

    def test_enter_sets_start_then_end(self):
        win = self.window()
        with patch.object(clips, "start") as cut:
            window_clip.wants(win, 60.0)
            self.assertTrue(win._on_clip_key(Gdk.KEY_Return, "keypress"))
            self.assertTrue(win._on_clip_key(Gdk.KEY_Return, "keyup"))
            window_clip.wants(win, 50.0)
            win._on_clip_key(Gdk.KEY_Return, "keypress")  # before the start
            cut.assert_not_called()
            window_clip.wants(win, 75.5)
            win._on_clip_key(Gdk.KEY_KP_Enter, "keypress")
        source, title, _win = cut.call_args[0]
        self.assertEqual((source["start"], source["end"], title), (60.0, 75.5, "Film"))
        self.assertIsNone(win._clip)
        self.assertTrue(win.mpv.pause)  # stays paused

    def test_playing_to_the_end_sets_the_end(self):
        win = self.window()
        window_clip.wants(win, 90.0)
        win._on_clip_key(Gdk.KEY_Return, "keypress")
        win._clip_at_end()
        with patch.object(clips, "start") as cut:
            win._on_clip_key(Gdk.KEY_Return, "keypress")
        source = cut.call_args[0][0]
        self.assertEqual((source["start"], source["end"], source["to_end"]), (90.0, 100.0, True))

    def test_the_picture_is_brought_to_the_time_dragged_to(self):
        """A seek in HLS ends at the keyframe after it: the time stays."""
        win = self.window()
        win._mpv_file_loaded = True
        for name in ("_follow_clip", "_clip_seek"):
            setattr(win, name, getattr(window_clip.ClipMixin, name).__get__(win))
        win.mpv.configure_mock(time_pos=35.0, seeking=False, demuxer_cache_time=60.0)

        def ticks():
            for _i in range(window_clip.SETTLED_TICKS):
                win._follow_clip(win._clip)
        window_clip.wants(win, 33.4)
        ticks()
        win.mpv.command_async.assert_called_with("seek", 21.4, "absolute+exact")
        win.mpv.time_pos = 25.0
        ticks()
        win.mpv.command_async.assert_called_with("seek", 33.4, "absolute+exact")
        win.mpv.time_pos = 33.4
        ticks()
        self.assertEqual(win._clip_position(), 33.4)
        win.mpv.time_pos = 33.44  # one frame on, with the keys
        ticks()
        self.assertEqual(win._clip_position(), 33.44)

    def test_arrows_move_the_time_dragged_to(self):
        win = self.window()
        window_clip.wants(win, 60.0)  # the picture is still at 5
        self.assertTrue(win._on_clip_key(Gdk.KEY_Right, "keypress"))
        win.video_progress_adj.set_value.assert_called_once_with(65.0)
        win._on_clip_key(Gdk.KEY_Left, "keypress", True)
        win.video_progress_adj.set_value.assert_called_with(59.0)

    def test_the_end_is_not_cut_from_another_video(self):
        win = self.window()
        win._on_clip_key(Gdk.KEY_Return, "keypress")
        win._clip_source = lambda: {"url": "/y", "of": "/y"}
        window_clip.wants(win, 20.0)
        with patch.object(clips, "start") as cut:
            win._on_clip_key(Gdk.KEY_Return, "keypress")
        cut.assert_not_called()
        self.assertFalse(window_clip.choosing(win))

    def test_a_typed_time(self):
        for text, seconds in (("1:02:33.5", 3753.5), ("2:33", 153), ("75", 75), ("0:33,4", 33.4),
                              ("", None), ("a", None), ("1:2:3:4", None), ("-5", None), ("1:", None)):
            self.assertEqual(window_clip.parse_time(text), seconds, text)
        self.assertEqual(window_clip.exact_clock(3753.46), "1:02:33.5")
        win = self.window()
        win.get_focus = lambda: win.clip_entry
        win.clip_entry.get_text.return_value = "0:42.5"
        win._set_clip_time()  # the button, without Enter first
        self.assertEqual(win._clip["start"], 42.5)
        win.clip_entry.get_text.return_value = "9:00"  # longer than the video
        with patch.object(clips, "start") as cut:
            win._set_clip_time()
        cut.assert_not_called()
        win.clip_entry.add_css_class.assert_called_with("error")
        self.assertTrue(window_clip.choosing(win))

    def test_escape_cancels(self):
        win = self.window()
        with patch.object(clips, "start") as cut:
            self.assertTrue(win._on_clip_key(Gdk.KEY_Escape, "keypress"))
        cut.assert_not_called()
        self.assertFalse(window_clip.choosing(win))
        self.assertFalse(win.mpv.pause)  # plays on, as before


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class TestCutting(_Store):
    def setUp(self):
        super().setUp()
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=25",
                        "-f", "lavfi", "-i", "sine", "-t", "60", "-c:v", "mpeg4", "-g", "125", "-c:a", "aac",
                        os.path.join(self.dir, "film.mkv")], check=True)

    def wait(self):
        end = time.time() + 30
        while self.db["downloads"][0]["status"] == "downloading" and time.time() < end:
            time.sleep(0.05)
        time.sleep(0.3)
        return self.db["downloads"][0]

    def test_file(self):
        clips.start(self.clip(), "Film")
        record = self.wait()
        self.assertEqual(record["status"], "finished")
        self.assertAlmostEqual(http_downloader._probe_media_duration(record["file_path"]), 10, delta=0.5)
        self.assertEqual(len(os.listdir(self.dir)), 2)
        # Its picture goes when it is deleted.
        with patch("src.movie_widget.IMAGE_CACHE_DIR", os.path.join(self.dir, "images")):
            picture = clips.thumbnail(record["info_hash"], record["file_path"])
            self.assertGreater(os.path.getsize(picture), 500)
            self.assertIsNone(clips.thumbnail("clip_none", os.path.join(self.dir, "none.mp4")))
            http_downloader.delete_http_download(record["info_hash"], record["file_path"])
            self.assertFalse(os.path.exists(picture))

    def test_up_to_a_length_the_film_does_not_reach(self):
        clips.start(self.clip(start=57.0, end=66.0, to_end=True), "Film")
        self.assertEqual(self.wait()["status"], "finished")

    def test_a_source_that_is_gone_fails_and_leaves_nothing(self):
        clips.start(self.clip(url=os.path.join(self.dir, "none.mkv")), "Film")
        self.assertEqual(self.wait()["status"], "failed")
        self.assertEqual(os.listdir(self.dir), ["film.mkv"])

    def test_stopping_leaves_nothing(self):
        class Slow(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                time.sleep(3)

            def log_message(self, *a):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        key = clips.start(self.clip(url=f"http://127.0.0.1:{server.server_port}/a.mkv"), "Film")
        time.sleep(0.6)
        http_downloader.stop_http_download(key)
        self.assertEqual(self.wait()["status"], "paused")
        # Stopped, then at once cut again from a file.
        record = self.db["downloads"][0]
        record["clip"] = self.clip()
        clips.cut_again(record)
        self.assertEqual(self.wait()["status"], "finished")
        os.remove(record["file_path"])
        self.assertEqual(os.listdir(self.dir), ["film.mkv"])


if __name__ == "__main__":
    unittest.main()
