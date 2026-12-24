"""A stream's subtitles are downloaded first: mpv only gets finished files."""
import os
import sys
import threading
import unittest
from concurrent.futures import Future
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import subtitle_files  # noqa: E402
from src.window_subtitles import SubtitlesMixin  # noqa: E402
from src.window_tracks import TracksMixin  # noqa: E402

asked = []


class Host(BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        asked.append((self.path, self.headers.get("Referer")))
        self.send_response(404 if "missing" in self.path else 200)
        self.end_headers()
        self.wfile.write(b"WEBVTT\n\n00:01.000 --> 00:02.000\nHello\n")


class TestSubtitleFiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Host)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        asked.clear()

    def window(self):
        win = SimpleNamespace(stream_request_id=1, _file_load_seq=4, _user_selected_subtitle=False,
                              _stream_http_headers={"Referer": "https://site.example/", "User-Agent": ""}, mpv=MagicMock())
        self.added = Future()
        win.mpv.command_async.return_value = self.added
        return win

    def add(self, win, url, mode="select", before=lambda: None):
        ready, idle = threading.Event(), []
        with patch("src.window_subtitles.GLib.idle_add", side_effect=lambda *a: (idle.append(a), ready.set())):
            outcome = SubtitlesMixin._add_remote_subtitle(win, url, mode, "English", "en")
            outcome.add_done_callback(lambda _f: ready.set())
            self.assertTrue(ready.wait(5))
        win.mpv.command.assert_not_called()
        before()
        for fn, *args in idle:
            fn(*args)
        return outcome

    def test_mpv_gets_the_finished_file(self):
        win = self.window()
        outcome = self.add(win, self.base + "/a.vtt")
        name, path, mode, title, lang = win.mpv.command_async.call_args.args
        self.assertEqual((name, mode, title, lang), ("sub-add", "select", "English", "en"))
        with open(path) as f:
            self.assertIn("Hello", f.read())
        self.assertEqual(asked, [("/a.vtt", "https://site.example/")])
        self.assertTrue(subtitle_files.is_from_stream(path))
        self.assertFalse(outcome.done())
        self.added.set_result(None)
        self.assertIsNone(outcome.exception(5))
        # The stream opened again (another audio language): nothing to download.
        self.add(self.window(), self.base + "/a.vtt")
        self.assertEqual(len(asked), 1)

    def test_not_added_to_another_stream(self):
        win = self.window()
        outcome = self.add(win, self.base + "/b.vtt", before=lambda: setattr(win, "_file_load_seq", 5))
        win.mpv.command_async.assert_not_called()
        self.assertIsNotNone(outcome.exception(5))

    def test_a_choice_made_meanwhile_stays(self):
        win = self.window()
        self.add(win, self.base + "/c.vtt", before=lambda: setattr(win, "_user_selected_subtitle", True))
        self.assertEqual(win.mpv.command_async.call_args.args[2], "auto")

    def test_failed_download(self):
        win = self.window()
        self.assertIsNotNone(self.add(win, self.base + "/missing.vtt").exception(5))
        win.mpv.command_async.assert_not_called()

    def test_playlist_is_left_to_mpv(self):
        self.assertEqual(subtitle_files.fetch("https://h.example/s.m3u8").result(5), "https://h.example/s.m3u8")

    def restore(self, own):
        win = MagicMock(_file_load_seq=4, _own_subtitles_added_for=4 if own else 3)
        win._extracted_hls_subtitles = [{"title": "English", "lang": "en"}]
        win._subtitle_content_key.return_value = ("tt1", 1, 1)
        win._carried_subtitles = {"key": ("tt1", 1, 1), "tracks": [
            {"path": "https://h.example/en.vtt", "title": "English", "lang": "en", "selected": True, "user": True},
            {"path": os.path.abspath(__file__), "title": "Mine", "lang": "en", "selected": False, "user": True}]}
        win.mpv.track_list = []
        TracksMixin._restore_carried_subtitles(win)
        return win

    def test_carried_subtitles_never_wait_for_a_download(self):
        win = self.restore(own=False)
        self.assertEqual([c.args[1] for c in win.mpv.command.call_args_list], [os.path.abspath(__file__)])
        win._add_remote_subtitle.assert_called_once_with("https://h.example/en.vtt", "select", "English", "en")
        # The reopened stream adds its own again.
        self.restore(own=True)._add_remote_subtitle.assert_not_called()


if __name__ == "__main__":
    unittest.main()
