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

    def test_stop_on_exit_flushes_partial_and_keeps_downloading_status_for_resume(self):
        first_chunk_written = threading.Event()
        stop_server = threading.Event()

        class _SlowStream(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(BODY)))
                self.end_headers()
                pos = 0
                while pos < len(BODY) and not stop_server.is_set():
                    end = min(len(BODY), pos + 16384)
                    try:
                        self.wfile.write(BODY[pos:end])
                        self.wfile.flush()
                    except OSError:
                        break
                    pos = end
                    first_chunk_written.set()
                    time.sleep(0.05)

            def log_message(self, *a):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), _SlowStream)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/v"
            path = os.path.join(self.dl_dir, "Rizwan.mp4")
            database.add_download("http_x", "Rizwan", is_http=True, url=url, file_path=path, status="downloading")
            http_downloader._start_worker_thread("http_x", url, path, clean_title="Rizwan")
            self.assertTrue(first_chunk_written.wait(timeout=5))
            time.sleep(0.1)
            http_downloader.stop_all_http_downloads_on_exit(timeout=3.0)

            self.assertTrue(os.path.exists(path + ".part"))
            self.assertGreater(os.path.getsize(path + ".part"), 0)
            rec = next(d for d in database.get_downloads() if d["info_hash"] == "http_x")
            self.assertEqual(rec["status"], "downloading")
            self.assertGreater(rec["downloaded_bytes"], 0)
            self.assertEqual([d["info_hash"] for d in player.plan_http_resume(database.get_downloads(), 5)], ["http_x"])
        finally:
            stop_server.set()
            server.shutdown()

    def test_headers_persisted_and_reused_on_resume(self):
        seen_headers = []

        class _RequireReferer(BaseHTTPRequestHandler):
            def do_GET(self):
                seen_headers.append(self.headers.get("Referer"))
                if self.headers.get("Referer") != "https://ref.example/":
                    self.send_response(403)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", "10")
                self.end_headers()
                self.wfile.write(b"\0\0\0\x18ftypis")

            def log_message(self, *a):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), _RequireReferer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/v"
            with patch.object(http_downloader, "_start_worker_thread") as mock_start:
                info_hash = http_downloader.start_http_download(
                    url,
                    headers={"Referer": "https://ref.example/"},
                    clean_title="Rizwan",
                )
                self.assertTrue(mock_start.called)
            rec = next(d for d in database.get_downloads() if d["info_hash"] == info_hash)
            self.assertEqual(rec.get("headers"), {"Referer": "https://ref.example/"})

            self.assertTrue(http_downloader.resume_http_download(rec))
            deadline = time.time() + 5
            while time.time() < deadline:
                stats = http_downloader.get_http_download_stats(info_hash)
                if stats and stats.get("status") == "finished":
                    break
                time.sleep(0.05)
            with http_downloader._downloads_lock:
                http_downloader._active_downloads.pop(info_hash, None)
            self.assertEqual(seen_headers, ["https://ref.example/"])
            self.assertEqual(stats.get("status"), "finished")
        finally:
            server.shutdown()

    def test_resume_direct_http_uses_range_and_preserves_initial_progress(self):
        range_headers = []
        first_chunk = threading.Event()
        release_rest = threading.Event()

        class _RangeServer(BaseHTTPRequestHandler):
            def do_GET(self):
                rng = self.headers.get("Range")
                range_headers.append(rng)
                start = 0
                if rng and rng.startswith("bytes="):
                    start = int(rng[6:].split("-", 1)[0])
                    if start >= len(BODY):
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{len(BODY)}")
                        self.end_headers()
                        return
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(BODY) - 1}/{len(BODY)}")
                else:
                    self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(BODY) - start))
                self.end_headers()
                pos = start
                if start == 0:
                    mid = len(BODY) // 2
                    self.wfile.write(BODY[pos:mid])
                    self.wfile.flush()
                    first_chunk.set()
                    release_rest.wait(timeout=5)
                    return
                self.wfile.write(BODY[start:])
                self.wfile.flush()

            def log_message(self, *a):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), _RangeServer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/video.mp4"
            info_hash = http_downloader.start_http_download(url, clean_title="ResumeTest")
            self.assertTrue(first_chunk.wait(timeout=5))
            time.sleep(0.1)
            http_downloader.stop_all_http_downloads_on_exit(timeout=3.0)
            release_rest.set()

            with http_downloader._downloads_lock:
                http_downloader._active_downloads.pop(info_hash, None)

            rec = next(d for d in database.get_downloads() if d["info_hash"] == info_hash)
            self.assertEqual(rec["status"], "downloading")
            saved_bytes = rec["downloaded_bytes"]
            self.assertGreater(saved_bytes, 0)
            self.assertLess(saved_bytes, len(BODY))

            # Resuming should immediately report saved progress (never reset to 0)
            self.assertTrue(http_downloader.resume_http_download(rec))
            immediate_stats = http_downloader.get_http_download_stats(info_hash)
            self.assertGreaterEqual(immediate_stats["downloaded"], saved_bytes)
            self.assertEqual(immediate_stats["totalLength"], len(BODY))
            self.assertGreater(immediate_stats["progress"], 0.0)

            deadline = time.time() + 10
            stats = None
            while time.time() < deadline:
                stats = http_downloader.get_http_download_stats(info_hash)
                if stats and stats.get("status") == "finished":
                    break
                time.sleep(0.05)

            self.assertEqual(stats.get("status"), "finished")
            self.assertEqual(range_headers[0], None)
            self.assertEqual(range_headers[1], f"bytes={saved_bytes}-")
            with open(stats["filePath"], "rb") as f:
                self.assertEqual(f.read(), BODY)
        finally:
            release_rest.set()
            with http_downloader._downloads_lock:
                for k in list(http_downloader._active_downloads):
                    if k != "http_x":
                        http_downloader._active_downloads.pop(k, None)
            server.shutdown()

    def test_wildcard_content_range_falls_back_to_content_length_and_416_finalizes(self):
        class _WildcardAnd416(BaseHTTPRequestHandler):
            def do_GET(self):
                rng = self.headers.get("Range")
                if rng and rng == f"bytes={len(BODY)}-":
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(BODY)}")
                    self.end_headers()
                    return
                start = int(rng[6:].split("-", 1)[0]) if rng else 0
                self.send_response(206 if rng else 200)
                if rng:
                    self.send_header("Content-Range", f"bytes {start}-{len(BODY) - 1}/*")
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(BODY) - start))
                self.end_headers()
                self.wfile.write(BODY[start:])

            def log_message(self, *a):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), _WildcardAnd416)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/v.mp4"
            path = os.path.join(self.dl_dir, "Wild.mp4")
            database.add_download("http_x", "Wild", is_http=True, url=url, file_path=path, status="downloading")
            with open(path + ".part", "wb") as f:
                f.write(BODY[:1000])
            http_downloader._start_worker_thread("http_x", url, path, clean_title="Wild")
            deadline = time.time() + 10
            stats = None
            while time.time() < deadline:
                stats = http_downloader.get_http_download_stats("http_x")
                if stats and stats.get("status") == "finished":
                    break
                time.sleep(0.05)
            self.assertEqual(stats.get("status"), "finished")
            self.assertEqual(stats.get("totalLength"), len(BODY))

            # Now test 416 when .part already contains the entire file
            os.remove(path)
            with open(path + ".part", "wb") as f:
                f.write(BODY)
            database.add_download("http_x", "Wild", is_http=True, url=url, file_path=path, status="downloading")
            http_downloader._start_worker_thread("http_x", url, path, clean_title="Wild")
            deadline = time.time() + 10
            while time.time() < deadline:
                stats = http_downloader.get_http_download_stats("http_x")
                if stats and stats.get("status") == "finished":
                    break
                time.sleep(0.05)
            self.assertEqual(stats.get("status"), "finished")
            self.assertEqual(os.path.getsize(path), len(BODY))
        finally:
            server.shutdown()

    def test_transient_early_close_auto_retries_with_range(self):
        attempts = [0]

        class _DropOnceThenRange(BaseHTTPRequestHandler):
            def do_GET(self):
                attempts[0] += 1
                rng = self.headers.get("Range")
                start = int(rng[6:].split("-", 1)[0]) if rng else 0
                if attempts[0] == 1:
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(BODY)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(BODY[: len(BODY) // 2])
                    self.close_connection = True
                    return
                self.send_response(206 if rng else 200)
                if rng:
                    self.send_header("Content-Range", f"bytes {start}-{len(BODY) - 1}/{len(BODY)}")
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(BODY) - start))
                self.end_headers()
                self.wfile.write(BODY[start:])

            def log_message(self, *a):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), _DropOnceThenRange)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/v.mp4"
            path = os.path.join(self.dl_dir, "DropOnce.mp4")
            database.add_download("http_x", "DropOnce", is_http=True, url=url, file_path=path, status="downloading")
            http_downloader._start_worker_thread("http_x", url, path, clean_title="DropOnce")
            deadline = time.time() + 10
            stats = None
            while time.time() < deadline:
                stats = http_downloader.get_http_download_stats("http_x")
                if stats and stats.get("status") in ("finished", "failed"):
                    break
                time.sleep(0.05)
            self.assertEqual(stats.get("status"), "finished")
            self.assertEqual(attempts[0], 2)
            with open(path, "rb") as f:
                self.assertEqual(f.read(), BODY)
        finally:
            server.shutdown()


if __name__ == "__main__":
    unittest.main()
