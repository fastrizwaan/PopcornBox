"""Stream (HTTP) downloads interrupted by closing the app (src/http_downloader.py).

The worker renames Rizwan.mp4 to Rizwan.mkv once the server says it is
Matroska; the record kept the .mp4 path, so after a restart the partial file
was not found and the row sat at "Downloading... 0.0 MB" forever.
"""
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import database, http_downloader, player

BODY = os.urandom(512 * 1024)


class _MkvIgnoringRange(BaseHTTPRequestHandler):
    """Like Google's download host: Matroska, Range ignored."""

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "video/x-matroska")
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)

    def log_message(self, *a):
        pass


class _ClosesEarly(BaseHTTPRequestHandler):
    """Promises the whole body, sends a third of it, then hangs up."""

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(BODY)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(BODY[: len(BODY) // 3])
        self.close_connection = True

    def log_message(self, *a):
        pass


class TestHttpDownloadResume(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pbx-http-resume-")
        self.orig_base = database.BASE_DIR
        database.BASE_DIR = Path(self.tmp) / "popcorn-box"
        os.makedirs(database.BASE_DIR, exist_ok=True)
        database.clear_downloads()
        self.dl_dir = os.path.join(self.tmp, "downloads")
        os.makedirs(self.dl_dir)

    def tearDown(self):
        # Workers leave their task behind; it would decide the next test's status.
        with http_downloader._downloads_lock:
            http_downloader._active_downloads.pop("http_x", None)
        database.BASE_DIR = self.orig_base
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _record(self, status="downloading"):
        path = os.path.join(self.dl_dir, "Rizwan.mp4")
        database.add_download("http_x", "Rizwan", is_http=True, url="https://example.com/v",
                              file_path=path, status=status)
        return path

    def test_partial_twin_file_is_found_and_shown_as_paused(self):
        path = self._record()
        with open(os.path.join(self.dl_dir, "Rizwan.mkv.part"), "wb") as f:
            f.write(b"x" * 1000)
        self.assertEqual(http_downloader.find_existing(path),
                         (None, os.path.join(self.dl_dir, "Rizwan.mkv.part")))
        stats = http_downloader.get_http_download_stats("http_x")
        self.assertEqual(stats["status"], "paused")
        self.assertEqual(stats["downloaded"], 1000)

    def test_interrupted_without_any_file_is_not_shown_as_downloading(self):
        self._record()
        self.assertEqual(http_downloader.get_http_download_stats("http_x")["status"], "paused")

    def test_finished_twin_file_is_found(self):
        path = self._record(status="finished")
        with open(os.path.join(self.dl_dir, "Rizwan.mkv"), "wb") as f:
            f.write(b"y" * 10)
        self.assertEqual(http_downloader.get_http_download_stats("http_x")["status"], "finished")

    def test_resume_adopts_the_twin_part_and_records_the_real_path(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _MkvIgnoringRange)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/v"
            path = os.path.join(self.dl_dir, "Rizwan.mp4")
            database.add_download("http_x", "Rizwan", is_http=True, url=url, file_path=path, status="downloading")
            with open(path + ".part", "wb") as f:  # partial file under the old name
                f.write(b"z" * 100)
            http_downloader._start_worker_thread("http_x", url, path, clean_title="Rizwan")
            deadline = time.time() + 10
            while time.time() < deadline:
                stats = http_downloader.get_http_download_stats("http_x")
                if stats and stats.get("status") == "finished":
                    break
                time.sleep(0.05)
            final = os.path.join(self.dl_dir, "Rizwan.mkv")
            self.assertTrue(os.path.exists(final))
            with open(final, "rb") as f:
                self.assertEqual(f.read(), BODY)  # host ignored Range: restarted cleanly
            self.assertFalse(os.path.exists(path + ".part"))
            rec = next(d for d in database.get_downloads() if d["info_hash"] == "http_x")
            self.assertEqual(rec["file_path"], final)
            self.assertEqual(rec["status"], "finished")
        finally:
            server.shutdown()

    def test_early_close_is_not_passed_off_as_complete(self):
        """A server that closes the connection part-way leaves a .part to
        resume, not a truncated "finished" file."""
        server = ThreadingHTTPServer(("127.0.0.1", 0), _ClosesEarly)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/v"
            path = os.path.join(self.dl_dir, "Rizwan.mp4")
            database.add_download("http_x", "Rizwan", is_http=True, url=url, file_path=path, status="downloading")
            http_downloader._start_worker_thread("http_x", url, path, clean_title="Rizwan")
            deadline = time.time() + 10
            stats = None
            while time.time() < deadline:
                stats = http_downloader.get_http_download_stats("http_x")
                if stats and stats.get("status") in ("finished", "failed"):
                    break
                time.sleep(0.05)
            self.assertEqual(stats.get("status"), "failed")
            self.assertFalse(os.path.exists(path))
            self.assertTrue(os.path.exists(path + ".part"))
        finally:
            server.shutdown()

    def test_startup_plan_resumes_only_interrupted_downloads(self):
        downloads = [
            {"info_hash": "a", "is_http": True, "status": "downloading"},
            {"info_hash": "b", "is_http": True, "status": "paused"},
            {"info_hash": "c", "is_http": True, "status": "finished"},
            {"info_hash": "d", "is_http": True, "status": "failed"},
            {"info_hash": "e", "magnet": "magnet:?xt=urn:btih:" + "e" * 40},
            {"info_hash": "f", "is_http": True, "status": "downloading"},
        ]
        self.assertEqual([d["info_hash"] for d in player.plan_http_resume(downloads, 5)], ["a", "f"])
        self.assertEqual([d["info_hash"] for d in player.plan_http_resume(downloads, 1)], ["a"])


if __name__ == "__main__":
    unittest.main()
