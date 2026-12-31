"""Tests for src/zip_proxy.py: videos that a host wraps in a ZIP."""
import io
import os
import sys
import threading
import unittest
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src import seek_proxy, zip_proxy  # noqa: E402
from src.window_tracks import TracksMixin  # noqa: E402

VIDEO = b"\x1a\x45\xdf\xa3" + os.urandom(300_001)


class _Blocks:
    """A deflater of stored blocks of one length, as those hosts write them."""
    def __init__(self, length, final_empty):
        self.length, self.final_empty, self.data = length, final_empty, b""

    def compress(self, data):
        self.data += bytes(data)
        return b""

    def flush(self):
        parts = [self.data[i:i + self.length] for i in range(0, len(self.data), self.length)]
        if self.final_empty:
            parts.append(b"")
        return b"".join(bytes([i == len(parts) - 1]) + len(p).to_bytes(2, "little")
                        + (len(p) ^ 0xFFFF).to_bytes(2, "little") + p for i, p in enumerate(parts))


def archive(video=VIDEO, method=zipfile.ZIP_DEFLATED, length=32768, final_empty=True, zip64=False, name="Film.mkv"):
    out = io.BytesIO()
    make = (lambda *a, **k: _Blocks(length, final_empty)) if length and method == zipfile.ZIP_DEFLATED \
        else zipfile._get_compressor
    limit = 1000 if zip64 else zipfile.ZIP64_LIMIT
    with patch.object(zipfile, "_get_compressor", make), patch.object(zipfile, "ZIP64_LIMIT", limit), \
            zipfile.ZipFile(out, "w", method) as z:
        z.writestr("readme.txt", "x")
        with z.open(name, "w", force_zip64=zip64) as f:
            f.write(video)
    return out.getvalue()


class _Host(BaseHTTPRequestHandler):
    body = b""
    cut = 0  # close the first long answers after this many bytes

    def do_GET(self):
        body = type(self).body
        start, end = self.headers["Range"].split("=")[1].split("-")
        start, end = int(start), min(int(end or len(body)), len(body) - 1)
        part = body[start:end + 1]
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
        self.send_header("Content-Length", str(len(part)))
        self.end_headers()
        cut = type(self).cut
        if cut and len(part) > cut:
            type(self).cut = 0
            part = part[:cut]
        self.wfile.write(part)

    def log_message(self, *args):
        pass


class TestZipProxy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Host)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/x"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        seek_proxy.close_all()

    def _prepare(self, body, cut=0):
        _Host.body, _Host.cut = body, 0
        link = zip_proxy.prepare(self.url)
        _Host.cut = cut
        return link

    def _read(self, link, start=None, end=""):
        headers = {} if start is None else {"Range": f"bytes={start}-{end}"}
        with urllib.request.urlopen(urllib.request.Request(link, headers=headers), timeout=10) as r:
            return r.read()

    def _check(self, link):
        self.assertIn("/zip/", link)
        self.assertEqual(self._read(link), VIDEO)
        size = len(VIDEO)
        for start, end in ((0, 0), (32767, 32768), (32768, 32768), (100_000, 200_000), (size - 1, ""), (size - 40_000, "")):
            stop = size if end == "" else end + 1
            self.assertEqual(self._read(link, start, end), VIDEO[start:stop], (start, end))

    def test_stored_blocks(self):
        self._check(self._prepare(archive()))
        self._check(self._prepare(archive(final_empty=False, length=65535)))

    def test_zip64(self):
        self._check(self._prepare(archive(zip64=True)))

    def test_plainly_stored(self):
        self._check(self._prepare(archive(method=zipfile.ZIP_STORED)))

    def test_goes_on_after_the_host_hangs_up(self):
        link = self._prepare(archive(), cut=50_000)
        self.assertEqual(self._read(link), VIDEO)

    def test_left_alone(self):
        bodies = {
            "a video": VIDEO,
            "a playlist": b"#EXTM3U\n" * 500,
            "really compressed": archive(video=b"abc" * 100_000, length=0),
            "no video": archive(name="Film.txt"),
        }
        for what, body in bodies.items():
            self.assertIsNone(self._prepare(body), what)

    def test_uneven_blocks_are_refused(self):
        body = bytearray(archive())
        _Host.body, _Host.cut = bytes(body), 0
        found = zip_proxy.find_video(self.url, {})
        middle = found["data"] + ((found["size"] - 1) // found["block"] // 2) * (found["block"] + 5)
        body[middle + 1] ^= 1
        self.assertIsNone(self._prepare(bytes(body)))

    def test_not_wanted_any_more(self):
        _Host.body, _Host.cut = archive(), 0
        with patch.object(seek_proxy, "add_session") as add:
            self.assertIsNone(zip_proxy.prepare(self.url, {}, lambda: False))
        add.assert_not_called()


class TestPlayer(unittest.TestCase):
    def _run(self, link, loaded=False):
        class Mpv(dict):
            commands = []
            def command(self, *a):
                self.commands.append(a)
        Mpv.commands = []
        cand = {"url": "https://h.test/x", "headers": {}, "request_id": 3, "start": 61.0}
        w = SimpleNamespace(_seek_proxy_candidate=cand, stream_request_id=3, _mpv_file_loaded=loaded, mpv=Mpv(),
                            _start_stream_loading_watchdog=lambda r: None, _arm_track_plan=lambda u: None)
        with patch("src.window_tracks.threading.Thread",
                   side_effect=lambda target, **k: SimpleNamespace(start=target)), \
             patch("src.window_tracks.GLib.idle_add", side_effect=lambda f, *a: f(*a)), \
             patch.object(zip_proxy, "prepare", return_value=link) as prepare:
            TracksMixin._play_video_in_zip(w)
            TracksMixin._play_video_in_zip(w)
        self.assertEqual(prepare.call_count, 1)
        return w.mpv.commands

    def test_plays_from_the_resume_point(self):
        self.assertEqual(self._run("http://127.0.0.1:1/zip/a/f.mkv"),
                         [("loadfile", "http://127.0.0.1:1/zip/a/f.mkv", "replace", -1, "start=61.00")])

    def test_nothing_to_do(self):
        self.assertEqual(self._run(None), [])
        self.assertEqual(self._run("http://127.0.0.1:1/zip/a/f.mkv", loaded=True), [])


if __name__ == "__main__":
    unittest.main()
