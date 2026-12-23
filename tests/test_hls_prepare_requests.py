import sys
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock

from src import hls_proxy

sys.modules.setdefault("mpv", MagicMock())
from src.window_tracks import TracksMixin  # noqa: E402

TS = (b"\x47" + b"\x00" * 187) * 40


class TestPreparingAsksOnce(unittest.TestCase):
    def test_crowded_master(self):
        langs = ("en", "hi", "ta", "te", "kn", "ml", "fr", "it")
        master = "#EXTM3U\n" + "".join(
            f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",LANGUAGE="{x}",NAME="{x}",DEFAULT={"YES" if x == "en" else "NO"},'
            f'URI="/list/{x}.m3u8"\n#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="s",LANGUAGE="{x}",NAME="{x}",URI="/sub/{x}.m3u8"\n'
            for x in langs) + '#EXT-X-STREAM-INF:BANDWIDTH=9000,RESOLUTION=1920x1080,AUDIO="a",SUBTITLES="s"\n/list/v.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=4000,RESOLUTION=1280x720,AUDIO="a",SUBTITLES="s"\n/list/v7.m3u8\n'
        segments = "#EXTM3U\n#EXT-X-TARGETDURATION:4\n" + "".join(f"#EXTINF:4,\n/seg/{i}.ts\n" for i in range(5)) + "#EXT-X-ENDLIST\n"

        asked = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                asked.append(self.path)
                if self.path.startswith("/sub/"):
                    time.sleep(0.3)
                    body = ("#EXTM3U\n#EXTINF:9,\n" + self.path[5:7] + ".vtt\n").encode()
                else:
                    body = (master.encode() if self.path == "/m.m3u8" else TS if self.path.startswith("/seg/")
                            else segments.encode())
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            began = time.monotonic()
            session = hls_proxy.HlsSession("once1", base + "/m.m3u8", audio_languages=["en"]).fetch_and_parse()
            self.assertLess(time.monotonic() - began, 1.5)  # 8 x 0.3 s one by one
            self.assertEqual(asked.count("/list/v.m3u8"), 1)
            deadline = time.monotonic() + 3
            while session.extracted_subtitles[-1]["url"].endswith("m3u8") and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual([s["url"] for s in session.extracted_subtitles],
                             [f"{base}/sub/{x}.vtt" for x in langs])
            hls_proxy._sessions["once1"] = session
            port = hls_proxy.start_proxy_port()
            child = session.media_child(0)
            session.media_child(1)
            self.assertEqual(asked.count("/list/v.m3u8"), 1)  # not again for playing it
            playlist = urllib.request.urlopen(f"http://127.0.0.1:{port}/hls/once1/media/0.m3u8").read().decode()
            self.assertEqual(playlist.count(f"{base}/seg/"), 5)
            self.assertEqual(len(child.segments), 5)
            # Starts just before a video segment (4 s each); others are left alone.
            self.assertAlmostEqual(hls_proxy.start_without_skipping("once1", 9.5), 7.8)
            self.assertEqual(hls_proxy.start_without_skipping("once1", 3.0), 0.0)
            self.assertEqual(hls_proxy.start_without_skipping("once1", 99.0), 99.0)
            self.assertEqual(hls_proxy.start_without_skipping("unknown", 9.5), 9.5)
            # The other languages are offered, and open without asking again.
            self.assertEqual([lang for lang, _name in hls_proxy.left_out_audio("once1")], list(langs[1:]))
            self.assertEqual(hls_proxy.left_out_audio("unknown"), [])
            asked.clear()
            other = hls_proxy.HlsSession("once3", hls_proxy.same_quality("once1"),
                                         audio_languages=["ta", "en"]).fetch_and_parse()
            self.assertEqual(sorted(path for path in other.routed_media.values()),
                             [f"{base}/list/{x}.m3u8" for x in ("en", "ta", "v")])
            self.assertNotIn("ta", [lang for lang, _name in other.left_out_audio])
            deadline = time.monotonic() + 3
            while "/list/ta.m3u8" not in asked and time.monotonic() < deadline:
                time.sleep(0.02)  # fetched in the background
            self.assertEqual([path for path in asked if not path.startswith("/seg/")], ["/list/ta.m3u8"])
            # An unlabelled copy of the audio inside the video is not offered.
            window = type("W", (TracksMixin,), {"_current_audio_track_id": lambda self: self.aid})()
            window.aid, window._hls_master_session = 1, "once1"
            tracks = [{"type": "audio", "id": 1, "lang": "en"}, {"type": "audio", "id": 2}]
            self.assertEqual([t["id"] for t in window._collapse_hls_variant_audio(tracks)], [1])
            window.aid = 2  # it is playing
            self.assertEqual([t["id"] for t in window._collapse_hls_variant_audio(tracks)], [1, 2])
            window.aid, window._hls_master_session = 1, "unknown"
            self.assertEqual([t["id"] for t in window._collapse_hls_variant_audio(tracks)], [1, 2])
            # One quality lower: everything but the video is known already.
            height, url = hls_proxy.lower_quality("once1")
            self.assertEqual(height, 720)
            asked.clear()
            lower = hls_proxy.HlsSession("once2", url, audio_languages=["en"]).fetch_and_parse()
            hls_proxy._sessions["once2"] = lower
            self.assertEqual(len(lower.routed_media), 2)
            for index in lower.routed_media:
                self.assertEqual(len(lower.media_child(index).segments), 5)
            self.assertIn("/list/v7.m3u8", lower.routed_media.values().__str__())
            self.assertEqual([path for path in asked if not path.startswith("/seg/")], [])
            self.assertEqual([x["url"] for x in lower.extracted_subtitles], [f"{base}/sub/{x}.vtt" for x in langs])
        finally:
            hls_proxy.close_session("once1")
            hls_proxy.close_session("once2")
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
