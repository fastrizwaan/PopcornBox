import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from src import http_downloader


class TestHttpDownloaderProcess(unittest.TestCase):
    def test_hls_ffmpeg_stderr_cannot_block_worker(self):
        response = MagicMock()
        response.headers = {"Content-Type": "application/vnd.apple.mpegurl"}
        response.geturl.return_value = "https://cdn.example.com/video.m3u8"
        process = MagicMock()
        process.poll.return_value = 0
        process.returncode = 0

        with tempfile.TemporaryDirectory() as temp_dir, \
             patch("src.http_downloader.urllib.request.urlopen", return_value=response), \
             patch("src.http_downloader.shutil.which", return_value="/usr/bin/ffmpeg"), \
             patch("src.http_downloader.subprocess.Popen", return_value=process) as popen, \
             patch("src.http_downloader.database.update_http_download_status"):
            http_downloader._start_worker_thread(
                "http_test_hls", "https://cdn.example.com/video.m3u8",
                str(Path(temp_dir) / "video.mp4"),
            )
            worker = http_downloader._active_downloads["http_test_hls"]["thread"]
            worker.join(timeout=2)

        self.assertFalse(worker.is_alive(), "HLS worker unexpectedly remained blocked")
        self.assertIsNot(popen.call_args.kwargs["stderr"], http_downloader.subprocess.PIPE)
        cmd = popen.call_args[0][0]
        # Must pass explicit muxer format (-f mp4) so writing to .part doesn't exit 234.
        f_idx = cmd.index("-f")
        self.assertEqual(cmd[f_idx + 1], "mp4")
        # The unfinished file is written so that a player can open it.
        self.assertIn("frag_keyframe", cmd[cmd.index("-movflags") + 1])
        self.assertIn("-allowed_extensions", cmd)

    def test_hls_variant_pin_stripped_and_real_ffmpeg_downloads_to_mp4(self):
        import os
        import shutil
        import subprocess
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from src import database

        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not installed")

        with tempfile.TemporaryDirectory() as temp_dir:
            # Generate a tiny real TS segment and HLS playlist using ffmpeg.
            seg_path = Path(temp_dir) / "seg0.ts"
            gen = subprocess.run(
                [
                    "ffmpeg", "-y", "-f", "lavfi", "-i", "sine=duration=1",
                    "-c:a", "aac", "-f", "mpegts", str(seg_path),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if gen.returncode != 0 or not seg_path.exists():
                self.skipTest("could not generate sample TS segment")

            seg_bytes = seg_path.read_bytes()
            master_m3u8 = (
                "#EXTM3U\n"
                "#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=1280x720\n"
                "720p/index.m3u8\n"
                "#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1920x1080\n"
                "1080p/index.m3u8\n"
            ).encode()
            media_m3u8 = (
                "#EXTM3U\n"
                "#EXT-X-VERSION:3\n"
                "#EXT-X-TARGETDURATION:2\n"
                "#EXTINF:1.0,\n"
                "seg0.ts\n"
                "#EXT-X-ENDLIST\n"
            ).encode()

            requested_paths = []

            class _HlsServer(BaseHTTPRequestHandler):
                def do_GET(self):
                    requested_paths.append(self.path)
                    if self.path == "/master.m3u8":
                        self.send_response(200)
                        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                        self.send_header("Content-Length", str(len(master_m3u8)))
                        self.end_headers()
                        self.wfile.write(master_m3u8)
                    elif self.path.endswith("/index.m3u8"):
                        self.send_response(200)
                        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                        self.send_header("Content-Length", str(len(media_m3u8)))
                        self.end_headers()
                        self.wfile.write(media_m3u8)
                    elif self.path.endswith("/seg0.ts"):
                        self.send_response(200)
                        self.send_header("Content-Type", "video/mp2t")
                        self.send_header("Content-Length", str(len(seg_bytes)))
                        self.end_headers()
                        self.wfile.write(seg_bytes)
                    else:
                        self.send_response(404)
                        self.end_headers()

                def log_message(self, *a):
                    pass

            server = ThreadingHTTPServer(("127.0.0.1", 0), _HlsServer)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            orig_base = database.BASE_DIR
            try:
                database.BASE_DIR = Path(temp_dir) / "db"
                os.makedirs(database.BASE_DIR, exist_ok=True)
                url = f"http://127.0.0.1:{server.server_address[1]}/master.m3u8#pb-variant=1080p/index.m3u8"
                info_hash = http_downloader.start_http_download(url, clean_title="TestHLS")
                self.assertIsNotNone(info_hash)
                worker = http_downloader._active_downloads[info_hash]["thread"]
                worker.join(timeout=10)

                stats = http_downloader.get_http_download_stats(info_hash)
                self.assertEqual(stats["status"], "finished", stats)
                self.assertTrue(os.path.isfile(stats["filePath"]))
                self.assertGreater(os.path.getsize(stats["filePath"]), 0)
                self.assertIn("/1080p/index.m3u8", requested_paths)
                self.assertNotIn("/720p/index.m3u8", requested_paths)
            finally:
                database.BASE_DIR = orig_base
                server.shutdown()

    def test_hls_reports_progress_and_resumes_after_exit(self):
        import os
        import shutil
        import subprocess
        import threading
        import time
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from src import database

        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe not installed")

        with tempfile.TemporaryDirectory() as temp_dir:
            # Generate 5 separate 2-second TS segments (10s total VOD).
            seg_files = []
            for idx in range(5):
                seg_path = Path(temp_dir) / f"seg{idx}.ts"
                gen = subprocess.run(
                    [
                        "ffmpeg", "-y", "-f", "lavfi", "-i", f"sine=frequency={440 + idx * 50}:duration=2",
                        "-c:a", "aac", "-f", "mpegts", str(seg_path),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                if gen.returncode != 0 or not seg_path.exists():
                    self.skipTest("could not generate sample TS segment")
                seg_files.append(seg_path.read_bytes())

            playlist_lines = [
                "#EXTM3U",
                "#EXT-X-VERSION:3",
                "#EXT-X-TARGETDURATION:2",
            ]
            for idx in range(len(seg_files)):
                playlist_lines.append("#EXTINF:2.0,")
                playlist_lines.append(f"seg{idx}.ts")
            playlist_lines.append("#EXT-X-ENDLIST")
            media_m3u8 = ("\n".join(playlist_lines) + "\n").encode()

            phase1_requests = []
            phase2_requests = []
            in_phase2 = threading.Event()
            seg2_served = threading.Event()
            gate_seg3 = threading.Event()

            class _SlowHlsServer(BaseHTTPRequestHandler):
                def do_GET(self):
                    if in_phase2.is_set() and self.headers.get("Range") != "bytes=0-1023":
                        phase2_requests.append(self.path)
                    elif not in_phase2.is_set():
                        phase1_requests.append(self.path)
                    if self.path == "/index.m3u8":
                        self.send_response(200)
                        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                        self.send_header("Content-Length", str(len(media_m3u8)))
                        self.end_headers()
                        self.wfile.write(media_m3u8)
                    elif self.path.startswith("/seg") and self.path.endswith(".ts"):
                        idx = int(self.path[4:-3])
                        if idx == 3 and not in_phase2.is_set():
                            gate_seg3.wait(timeout=5)
                        elif idx == 4 and not in_phase2.is_set():
                            time.sleep(0.5)
                        data = seg_files[idx]
                        self.send_response(200)
                        self.send_header("Content-Type", "video/mp2t")
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        try:
                            self.wfile.write(data)
                            self.wfile.flush()
                        except OSError:
                            return
                        if idx == 2 and not in_phase2.is_set():
                            seg2_served.set()
                    else:
                        self.send_response(404)
                        self.end_headers()

                def log_message(self, *a):
                    pass

            server = ThreadingHTTPServer(("127.0.0.1", 0), _SlowHlsServer)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            orig_base = database.BASE_DIR
            info_hash = None
            try:
                database.BASE_DIR = Path(temp_dir) / "db"
                os.makedirs(database.BASE_DIR, exist_ok=True)
                database.clear_downloads()
                url = f"http://127.0.0.1:{server.server_address[1]}/index.m3u8"
                info_hash = http_downloader.start_http_download(url, clean_title="ResumeHLS")
                self.assertIsNotNone(info_hash)

                self.assertTrue(seg2_served.wait(timeout=8))
                # Wait briefly for ffmpeg -progress to report non-zero progress
                deadline = time.time() + 5
                saw_progress = False
                while time.time() < deadline:
                    st = http_downloader.get_http_download_stats(info_hash)
                    if st and st.get("progress", 0.0) > 0.0 and st.get("downloaded", 0) > 0:
                        saw_progress = True
                        break
                    time.sleep(0.1)
                self.assertTrue(saw_progress, f"HLS download did not report progress: {http_downloader.get_http_download_stats(info_hash)}")

                gate_seg3.set()
                http_downloader.stop_all_http_downloads_on_exit(timeout=3.0)

                with http_downloader._downloads_lock:
                    http_downloader._active_downloads.pop(info_hash, None)

                rec = next(d for d in database.get_downloads() if d["info_hash"] == info_hash)
                self.assertEqual(rec["status"], "downloading")
                partial_size = os.path.getsize(rec["file_path"] + ".part")
                self.assertGreater(partial_size, 0)

                in_phase2.set()
                self.assertTrue(http_downloader.resume_http_download(rec))
                worker = http_downloader._active_downloads[info_hash]["thread"]
                worker.join(timeout=15)

                stats = http_downloader.get_http_download_stats(info_hash)
                self.assertEqual(stats["status"], "finished", stats)
                self.assertTrue(os.path.isfile(stats["filePath"]))
                final_dur = http_downloader._probe_media_duration(stats["filePath"])
                self.assertGreater(final_dur, 8.0)
                # Segment 0 was already downloaded in phase 1 and must not be re-fetched on resume
                self.assertNotIn("/seg0.ts", phase2_requests)
            finally:
                gate_seg3.set()
                if info_hash:
                    with http_downloader._downloads_lock:
                        http_downloader._active_downloads.pop(info_hash, None)
                database.BASE_DIR = orig_base
                server.shutdown()

    def test_hls_merge_failure_auto_retries_cleanly(self):
        import os
        import shutil
        import subprocess
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from src import database

        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe not installed")

        with tempfile.TemporaryDirectory() as temp_dir:
            seg_path = Path(temp_dir) / "seg0.ts"
            gen = subprocess.run(
                [
                    "ffmpeg", "-y", "-f", "lavfi", "-i", "sine=duration=3",
                    "-c:a", "aac", "-f", "mpegts", str(seg_path),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if gen.returncode != 0 or not seg_path.exists():
                self.skipTest("could not generate sample TS segment")

            seg_bytes = seg_path.read_bytes()
            media_m3u8 = (
                "#EXTM3U\n"
                "#EXT-X-VERSION:3\n"
                "#EXT-X-TARGETDURATION:3\n"
                "#EXTINF:3.0,\n"
                "seg0.ts\n"
                "#EXTINF:3.0,\n"
                "seg0.ts\n"
                "#EXT-X-ENDLIST\n"
            ).encode()

            class _HlsServer(BaseHTTPRequestHandler):
                def do_GET(self):
                    if self.path == "/index.m3u8":
                        self.send_response(200)
                        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                        self.send_header("Content-Length", str(len(media_m3u8)))
                        self.end_headers()
                        self.wfile.write(media_m3u8)
                    elif self.path == "/seg0.ts":
                        self.send_response(200)
                        self.send_header("Content-Type", "video/mp2t")
                        self.send_header("Content-Length", str(len(seg_bytes)))
                        self.end_headers()
                        self.wfile.write(seg_bytes)
                    else:
                        self.send_response(404)
                        self.end_headers()

                def log_message(self, *a):
                    pass

            server = ThreadingHTTPServer(("127.0.0.1", 0), _HlsServer)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            orig_base = database.BASE_DIR
            try:
                database.BASE_DIR = Path(temp_dir) / "db"
                os.makedirs(database.BASE_DIR, exist_ok=True)
                database.clear_downloads()
                dl_dir = http_downloader.get_downloads_dir()
                dest = os.path.join(dl_dir, "AutoRetryHLS.mp4")
                # Seed an existing 2s .part file so resume path triggers _concat_media_files
                subprocess.run(
                    ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=duration=2", "-c:a", "aac", "-f", "mp4", dest + ".part"],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                url = f"http://127.0.0.1:{server.server_address[1]}/index.m3u8"
                database.add_download("http_hls_retry", "AutoRetryHLS", is_http=True, url=url, file_path=dest, status="downloading")

                # Force _concat_media_files to fail once to verify automatic fresh retry
                orig_concat = http_downloader._concat_media_files
                calls = [0]

                def _fail_once(*a, **kw):
                    calls[0] += 1
                    if calls[0] == 1:
                        return False
                    return orig_concat(*a, **kw)

                with patch.object(http_downloader, "_concat_media_files", side_effect=_fail_once):
                    http_downloader._start_worker_thread("http_hls_retry", url, dest, clean_title="AutoRetryHLS")
                    worker = http_downloader._active_downloads["http_hls_retry"]["thread"]
                    worker.join(timeout=15)

                stats = http_downloader.get_http_download_stats("http_hls_retry")
                self.assertEqual(stats["status"], "finished", stats)
                self.assertTrue(os.path.isfile(dest))
                self.assertGreater(http_downloader._probe_media_duration(dest), 5.0)
            finally:
                with http_downloader._downloads_lock:
                    http_downloader._active_downloads.pop("http_hls_retry", None)
                database.BASE_DIR = orig_base
                server.shutdown()

    def test_ffmpeg_hls_demuxer_flags_and_extensionless_segments(self):
        import os
        import shutil
        import subprocess
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from src import database

        with patch.dict(http_downloader._FFMPEG_HLS_EXTRA_FLAGS, {}, clear=True):
            with patch("src.http_downloader.subprocess.check_output", return_value="  -allowed_segment_extensions ...\n  -extension_picky ...\n"):
                flags = http_downloader._ffmpeg_hls_demuxer_flags("/fake/ffmpeg8")
                self.assertEqual(flags, ["-allowed_segment_extensions", "ALL", "-extension_picky", "0"])
            with patch("src.http_downloader.subprocess.check_output", return_value="  -allowed_extensions ...\n"):
                flags_old = http_downloader._ffmpeg_hls_demuxer_flags("/fake/ffmpeg6")
                self.assertEqual(flags_old, [])

        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not installed")

        with tempfile.TemporaryDirectory() as temp_dir:
            ts_path = os.path.join(temp_dir, "seg.ts")
            subprocess.run(
                [
                    "ffmpeg", "-y", "-f", "lavfi", "-i", "sine=duration=1",
                    "-c:a", "aac", "-f", "mpegts", ts_path,
                ],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            with open(ts_path, "rb") as f:
                ts_bytes = f.read()

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_GET(self):
                    if self.path.startswith("/m/master"):
                        body = (
                            "#EXTM3U\n"
                            "#EXT-X-VERSION:3\n"
                            "#EXT-X-TARGETDURATION:2\n"
                            "#EXTINF:1.0,\n"
                            f"http://127.0.0.1:{self.server.server_address[1]}/s/opaque_token_no_ext\n"
                            "#EXT-X-ENDLIST\n"
                        ).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    elif self.path.startswith("/s/opaque_token_no_ext"):
                        self.send_response(200)
                        self.send_header("Content-Type", "video/mp2t")
                        self.send_header("Content-Length", str(len(ts_bytes)))
                        self.end_headers()
                        self.wfile.write(ts_bytes)
                    else:
                        self.send_response(404)
                        self.end_headers()

            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            orig_base = database.BASE_DIR
            database.BASE_DIR = Path(temp_dir)
            dest = os.path.join(temp_dir, "extensionless.mp4")
            try:
                url = f"http://127.0.0.1:{server.server_address[1]}/m/master?f=.m3u8"
                database.add_download("http_extless", "Extless", is_http=True, url=url, file_path=dest, status="downloading")
                http_downloader._start_worker_thread("http_extless", url, dest, clean_title="Extless")
                worker = http_downloader._active_downloads["http_extless"]["thread"]
                worker.join(timeout=15)

                stats = http_downloader.get_http_download_stats("http_extless")
                self.assertEqual(stats["status"], "finished", stats)
                self.assertTrue(os.path.isfile(dest))
                self.assertGreater(os.path.getsize(dest), 0)
            finally:
                with http_downloader._downloads_lock:
                    http_downloader._active_downloads.pop("http_extless", None)
                database.BASE_DIR = orig_base
                server.shutdown()

    def test_growing_mp4_options(self):
        with patch.dict(http_downloader._FFMPEG_HAS_HYBRID_MP4, {"new": True, "old": False}, clear=True):
            args = http_downloader._growing_mp4_args("new", "mp4")
            self.assertEqual(args[:2], ["-bsf:a", "aac_adtstoasc"])
            self.assertIn("hybrid_fragmented", args[-1])
            self.assertNotIn("hybrid_fragmented", http_downloader._growing_mp4_args("old", "mp4")[-1])
            self.assertEqual(http_downloader._growing_mp4_args("new", "matroska"), [])

    def _download_stream(self, audio_codec, name, crash=False):
        """Download a four-part stream whose last part is held back. Returns
        (length of the unfinished file, final stats, length, plain MP4 used).
        ``crash``: FFmpeg is killed at that point and the download started again."""
        import os
        import shutil
        import subprocess
        import threading
        import time
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from src import database

        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe not installed")
        release = threading.Event()
        with tempfile.TemporaryDirectory() as temp_dir:
            made = subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=24:duration=16",
                 "-f", "lavfi", "-i", "sine=duration=16", "-c:v", "mpeg2video", "-g", "24", "-c:a", audio_codec,
                 "-f", "segment", "-segment_time", "4", "-segment_format", "mpegts", os.path.join(temp_dir, "s%d.ts")],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if made.returncode != 0:
                self.skipTest(f"ffmpeg cannot make {audio_codec} samples")
            parts = {f"/s{i}.ts": Path(temp_dir, f"s{i}.ts").read_bytes() for i in range(4)}
            playlist = ("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n"
                        + "".join(f"#EXTINF:4.0,\ns{i}.ts\n" for i in range(4)) + "#EXT-X-ENDLIST\n").encode()

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_GET(self):
                    if self.path == "/s3.ts":
                        release.wait(15)
                    body = parts.get(self.path, playlist)
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t" if self.path in parts
                                     else "application/vnd.apple.mpegurl")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except OSError:
                        pass

            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            orig_base = database.BASE_DIR
            database.BASE_DIR = Path(temp_dir)
            dest = os.path.join(temp_dir, name + ".mp4")
            try:
                url = f"http://127.0.0.1:{server.server_address[1]}/index.m3u8"
                database.add_download(name, name, is_http=True, url=url, file_path=dest, status="downloading")
                real_popen = subprocess.Popen

                def popen(cmd, *args, **kwargs):
                    proc = real_popen(cmd, *args, **kwargs)
                    if "-progress" in cmd:
                        procs.append(proc)
                    return proc

                procs = []
                patcher = patch.object(http_downloader.subprocess, "Popen", popen)
                patcher.start()
                self.addCleanup(patcher.stop)
                http_downloader._start_worker_thread(name, url, dest, clean_title=name)
                task = http_downloader._active_downloads[name]
                unfinished, deadline = 0.0, time.monotonic() + 8
                while not unfinished and time.monotonic() < deadline:
                    time.sleep(0.2)
                    unfinished = http_downloader._probe_media_duration(dest + ".part")
                full = http_downloader.unfinished_length(dest + ".part")
                self.assertAlmostEqual(full, 16.0, delta=0.5)  # not what is written so far
                self.assertEqual(http_downloader.unfinished_length(dest), 0.0)
                if crash:
                    task["exiting"] = True  # what closing the app sets
                    task["abort_event"].set()
                    for proc in procs:
                        proc.kill()
                    task["thread"].join(timeout=10)
                    with http_downloader._downloads_lock:
                        http_downloader._active_downloads.pop(name, None)
                    self.assertGreater(http_downloader._probe_media_duration(dest + ".part"), 0.5)
                    release.set()
                    http_downloader._start_worker_thread(name, url, dest, clean_title=name)
                    task = http_downloader._active_downloads[name]
                release.set()
                task["thread"].join(timeout=15)
                if crash:
                    check = subprocess.run(["ffmpeg", "-v", "error", "-i", dest, "-f", "null", "-"],
                                           capture_output=True, text=True)
                    # At most the frame that was being written is damaged.
                    self.assertEqual(check.returncode, 0)
                    self.assertLessEqual(len(check.stderr.splitlines()), 2, check.stderr)
                return (unfinished, http_downloader.get_http_download_stats(name),
                        http_downloader._probe_media_duration(dest), task.get("plain_mp4", False))
            finally:
                release.set()
                with http_downloader._downloads_lock:
                    http_downloader._active_downloads.pop(name, None)
                database.BASE_DIR = orig_base
                server.shutdown()
                server.server_close()

    def test_unfinished_stream_download_is_playable(self):
        unfinished, stats, length, plain = self._download_stream("aac", "growing_aac")
        self.assertGreater(unfinished, 0.5)
        self.assertEqual(stats["status"], "finished", stats)
        self.assertGreater(length, 15.0)
        self.assertFalse(plain)

    def test_killed_stream_download_continues_where_it_was(self):
        unfinished, stats, length, _plain = self._download_stream("aac", "killed_aac", crash=True)
        self.assertGreater(unfinished, 0.5)
        self.assertEqual(stats["status"], "finished", stats)
        # It goes on from the start of a segment, and nothing is there twice.
        self.assertGreater(length, 15.5)
        self.assertLess(length, 16.5)

    def test_stream_with_other_audio_still_downloads(self):
        _unfinished, stats, length, plain = self._download_stream("mp2", "growing_mp2")
        self.assertEqual(stats["status"], "finished", stats)
        self.assertGreater(length, 15.0)
        self.assertTrue(plain)


if __name__ == "__main__":
    unittest.main()
