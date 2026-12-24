import unittest
import io
import urllib.error
import urllib.request
import urllib.parse
from unittest.mock import patch

from src import hls_proxy

SAMPLE_FMP4_PLAYLIST = """#EXTM3U
#EXT-X-VERSION:7
#EXT-X-TARGETDURATION:4
#EXT-X-MEDIA-SEQUENCE:0
#EXT-X-PLAYLIST-TYPE:VOD
#EXT-X-INDEPENDENT-SEGMENTS
#EXT-X-MAP:URI="init.mp4"
#EXTINF:4.000000,
playlist_000.png
#EXTINF:4.000000,
playlist_001.jpeg
#EXTINF:4.000000,
playlist_002.jpg
#EXTINF:4.000000,
playlist_003.png
#EXTINF:4.000000,
playlist_004.jpeg
#EXT-X-ENDLIST
"""

SAMPLE_MASTER_PLAYLIST = """#EXTM3U
#EXT-X-VERSION:7
#EXT-X-STREAM-INF:BANDWIDTH=2628000,RESOLUTION=1280x720,NAME="720p"
https://cdn.example.com/720p/manifest.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=5692000,RESOLUTION=1920x1080,NAME="1080p"
https://cdn.example.com/1080p/manifest.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=1200000,RESOLUTION=854x480,NAME="480p"
https://cdn.example.com/480p/manifest.m3u8
"""

class TestHlsProxy(unittest.TestCase):
    def test_playlist_reader_rejects_oversized_body(self):
        class OversizedResponse:
            def __init__(self):
                self.remaining = hls_proxy.MAX_PLAYLIST_BYTES + 1

            def read(self, count):
                amount = min(count, self.remaining)
                self.remaining -= amount
                return b"x" * amount

        with self.assertRaises(ValueError):
            hls_proxy._read_playlist_text(OversizedResponse())

    def test_is_hls_stream(self):
        self.assertTrue(hls_proxy.is_hls_stream("https://example.com/stream.m3u8"))
        self.assertTrue(hls_proxy.is_hls_stream("https://example.com/hls/manifest.m3u8?token=123"))
        self.assertTrue(hls_proxy.is_hls_stream("https://example.com/hls/video.ts"))
        self.assertFalse(hls_proxy.is_hls_stream("https://example.com/movie.mp4"))
        self.assertFalse(hls_proxy.is_hls_stream("magnet:?xt=urn:btih:123"))
        self.assertFalse(hls_proxy.is_hls_stream(None))

    def test_parse_and_slice_fmp4_session(self):
        session = hls_proxy.HlsSession("test_sess", "https://cdn.example.com/stream/manifest.m3u8")
        
        # Manually parse sample lines
        lines = SAMPLE_FMP4_PLAYLIST.splitlines()
        headers = []
        segments = []
        cum_times = []
        cur_time = 0.0
        i = 0
        in_header = True

        while i < len(lines):
            line = lines[i].strip()
            if not line:
                i += 1
                continue
            if line.startswith("#EXT-X-MAP:"):
                session.is_fmp4 = True
                full_map = urllib.parse.urljoin(session.url, "init.mp4")
                line = f'#EXT-X-MAP:URI="{full_map}"'
                headers.append(line)
                i += 1
            elif line.startswith("#EXT-X-TARGETDURATION:"):
                session.target_duration = 4.0
                headers.append(line)
                i += 1
            elif line.startswith("#EXTINF:"):
                in_header = False
                inf_line = line
                dur = 4.0
                i += 1
                if i < len(lines):
                    seg_url = lines[i].strip()
                    full_seg_url = urllib.parse.urljoin(session.url, seg_url)
                    segments.append((dur, inf_line, full_seg_url))
                    cum_times.append(cur_time)
                    cur_time += dur
                    i += 1
            elif in_header:
                if not line.startswith("#EXT-X-ENDLIST"):
                    headers.append(line)
                i += 1
            else:
                i += 1

        session.header_lines = headers
        session.segments = segments
        session.cumulative_times = cum_times
        session.total_duration = cur_time
        session.is_ready = True

        self.assertTrue(session.is_fmp4)
        self.assertEqual(len(session.segments), 5)
        self.assertEqual(session.total_duration, 20.0)

        # Slice at offset 0
        body_0, off_0 = session.slice_manifest(0.0)
        text_0 = body_0.decode("utf-8")
        self.assertEqual(off_0, 0.0)
        self.assertIn("#EXT-X-MEDIA-SEQUENCE:0", text_0)
        self.assertIn("playlist_000.png", text_0)
        self.assertIn("playlist_004.jpeg", text_0)

        # Slice at offset 8.0s (segment 2)
        body_8, off_8 = session.slice_manifest(8.0)
        text_8 = body_8.decode("utf-8")
        self.assertEqual(off_8, 8.0)
        self.assertIn("#EXT-X-MEDIA-SEQUENCE:2", text_8)
        self.assertNotIn("playlist_000.png", text_8)
        self.assertNotIn("playlist_001.jpeg", text_8)
        self.assertIn("playlist_002.jpg", text_8)
        self.assertIn("playlist_004.jpeg", text_8)

    def test_extract_best_variant_url(self):
        session = hls_proxy.HlsSession("test_var", "https://cdn.example.com/master.m3u8")
        best = session._extract_best_variant_url(SAMPLE_MASTER_PLAYLIST, "https://cdn.example.com/master.m3u8")
        self.assertEqual(best, "https://cdn.example.com/1080p/manifest.m3u8")

    def test_master_playlist_with_separate_audio_bypasses_proxy(self):
        from unittest.mock import patch, MagicMock
        master_with_audio = """#EXTM3U
#EXT-X-VERSION:7
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="English",DEFAULT=YES,URI="audio-en/playlist.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=6577000,AUDIO="audio"
1080p/playlist.m3u8
"""
        mock_resp = MagicMock()
        mock_resp.read.side_effect = io.BytesIO(master_with_audio.encode("utf-8")).read
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = False

        with patch("urllib.request.urlopen", return_value=mock_resp):
            session = hls_proxy.HlsSession("test_audio", "https://cdn.example.com/master.m3u8")
            session.fetch_and_parse()
            self.assertFalse(session.is_fmp4)
            self.assertTrue(session.is_ready)

    def test_proxy_server_http_request(self):
        port = hls_proxy.start_proxy_server()
        self.assertIsInstance(port, int)
        self.assertGreater(port, 0)

        session = hls_proxy.HlsSession("test_http", "https://cdn.example.com/manifest.m3u8")
        session.header_lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:4", '#EXT-X-MAP:URI="https://cdn.example.com/init.mp4"']
        session.segments = [
            (4.0, "#EXTINF:4.0,", "https://cdn.example.com/seg0.mp4"),
            (4.0, "#EXTINF:4.0,", "https://cdn.example.com/seg1.mp4"),
        ]
        session.cumulative_times = [0.0, 4.0]
        session.total_duration = 8.0
        session.is_fmp4 = True
        session.is_ready = True
        hls_proxy._sessions["test_http"] = session

        url = hls_proxy.get_sliced_url("test_http", offset=4.0)
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Content-Type"), "application/vnd.apple.mpegurl")
            self.assertEqual(resp.headers.get("X-HLS-Total-Duration"), "8.0")
            body = resp.read().decode("utf-8")
            self.assertIn("#EXT-X-MEDIA-SEQUENCE:1", body)
            self.assertNotIn("seg0.mp4", body)
            self.assertIn("seg1.mp4", body)

        hls_proxy.close_session("test_http")
        self.assertNotIn("test_http", hls_proxy._sessions)

    def _placeholder_session(self, bad):
        """A 16-segment disguised session whose upstream serves a stand-in picture for `bad` segments."""
        webp = bytes.fromhex("524946464000000057454250565038580a000000") + b"\0" * 52
        ts = b"\x89PNG\r\n\x1a\n" + b"\0" * 60 + (b"\x47" + b"\x11" * 187) * 8

        class FakeResponse(io.BytesIO):
            status = 200

            def __exit__(self, *_a):
                return False

        def fake_urlopen(req, timeout=None):
            idx = int(req.full_url.rsplit("/", 1)[1])
            return FakeResponse(webp if bad(idx) else ts)

        session = hls_proxy.HlsSession("placeholders", "https://cdn.example.com/index.m3u8")
        session.segments = [(5.0, "#EXTINF:5.0,", f"https://cdn.example.com/seg/{i}") for i in range(16)]
        return session, fake_urlopen

    def test_mostly_placeholder_segments_fail_preparation(self):
        """VidStone's Nova served stand-in pictures for most of a film; mpv skipped
        them and the timeline ran to 100%."""
        session, fake = self._placeholder_session(lambda i: i not in (0, 1, 2, 4))
        with patch("urllib.request.urlopen", side_effect=fake):
            with self.assertRaises(hls_proxy.PlaceholderSegmentsError):
                session.check_segments_not_placeholders()
        # The worker treats it like an unreachable stream: blocked, so failover moves on.
        self.assertTrue(issubclass(hls_proxy.PlaceholderSegmentsError, urllib.error.URLError))

    def test_occasional_placeholder_segment_is_tolerated(self):
        session, fake = self._placeholder_session(lambda i: i == 3)
        with patch("urllib.request.urlopen", side_effect=fake):
            session.check_segments_not_placeholders()

    def test_stand_in_first_segment_uses_segment_proxy(self):
        session, fake = self._placeholder_session(lambda i: i == 0)
        with patch("urllib.request.urlopen", side_effect=fake):
            session._probe_segment_header({})
        self.assertTrue(session.is_segment_proxy)
        self.assertEqual(session._seg_sync_offset, 68)

    def test_placeholder_body_detection(self):
        webp = bytes.fromhex("524946464000000057454250565038580a000000") + b"\0" * 52
        self.assertTrue(hls_proxy._is_placeholder_body(webp))
        self.assertFalse(hls_proxy._is_placeholder_body(b"\x89PNG\r\n\x1a\n" + b"\0" * 60 + (b"\x47" + b"\0" * 187) * 8))
        self.assertFalse(hls_proxy._is_placeholder_body((b"\x47" + b"\0" * 187) * 8))

    def test_extract_subtitles_from_master(self):
        from unittest.mock import patch, MagicMock
        master_with_subs = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English  [CC]",DEFAULT=NO,AUTOSELECT=YES,FORCED=NO,LANGUAGE="en-us.[CC]",URI="subs/en.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="Spanish",DEFAULT=NO,AUTOSELECT=NO,FORCED=NO,LANGUAGE="es",URI="https://cdn.example.com/subs/es.vtt"
#EXT-X-STREAM-INF:BANDWIDTH=4998400,RESOLUTION=1920x1080,SUBTITLES="subs"
1080p.m3u8
"""
        sub_m3u8_content = """#EXTM3U
#EXT-X-TARGETDURATION:99999
#EXTINF:99999.0,
en-us.[CC].vtt
#EXT-X-ENDLIST
"""
        mock_resp = MagicMock()
        mock_resp.read.side_effect = io.BytesIO(sub_m3u8_content.encode("utf-8")).read
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = False

        with patch("urllib.request.urlopen", return_value=mock_resp):
            session = hls_proxy.HlsSession("test_subs", "https://cdn.example.com/hls/master.m3u8")
            subs = session._extract_subtitles(master_with_subs, "https://cdn.example.com/hls/master.m3u8", {})
            self.assertEqual(len(subs), 2)
            self.assertEqual(subs[0]["title"], "English  [CC]")
            self.assertEqual(subs[0]["lang"], "en-us")
            self.assertEqual(subs[0]["url"], "https://cdn.example.com/hls/subs/en-us.%5BCC%5D.vtt")
            self.assertEqual(subs[1]["title"], "Spanish")
            self.assertEqual(subs[1]["lang"], "es")
            self.assertEqual(subs[1]["url"], "https://cdn.example.com/subs/es.vtt")

    def test_strip_subtitles_from_master(self):
        master_with_both = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="English",DEFAULT=YES,URI="audio/en.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English  [CC]",URI="subs/en.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=4998400,RESOLUTION=1920x1080,AUDIO="audio",SUBTITLES="subs"
1080p.m3u8
"""
        session = hls_proxy.HlsSession("test_strip", "https://cdn.example.com/hls/master.m3u8")
        sanitized = session._strip_subtitles_from_master(master_with_both, "https://cdn.example.com/hls/master.m3u8")
        self.assertNotIn("TYPE=SUBTITLES", sanitized)
        self.assertNotIn('SUBTITLES="subs"', sanitized)
        self.assertIn('TYPE=AUDIO', sanitized)
        self.assertIn('URI="https://cdn.example.com/hls/audio/en.m3u8"', sanitized)
        self.assertIn('https://cdn.example.com/hls/1080p.m3u8', sanitized)

    def test_master_playlist_with_subtitles_and_audio_uses_master_proxy(self):
        from unittest.mock import patch, MagicMock
        master_with_both = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="English",DEFAULT=YES,URI="audio/en.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",URI="https://cdn.example.com/sub.vtt"
#EXT-X-STREAM-INF:BANDWIDTH=4998400,RESOLUTION=1920x1080,AUDIO="audio",SUBTITLES="subs"
1080p.m3u8
"""
        mock_resp = MagicMock()
        mock_resp.read.side_effect = io.BytesIO(master_with_both.encode("utf-8")).read
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = False

        with patch("urllib.request.urlopen", return_value=mock_resp):
            session = hls_proxy.HlsSession("test_master_proxy", "https://cdn.example.com/hls/master.m3u8")
            session.fetch_and_parse()
            self.assertTrue(session.is_master_proxy)
            self.assertEqual(len(session.extracted_subtitles), 1)
            self.assertNotIn("TYPE=SUBTITLES", session.master_sanitized_text)

        # Test serving the sanitized master proxy
        hls_proxy._sessions["test_master_proxy"] = session
        master_proxy_url = hls_proxy.get_master_proxy_url("test_master_proxy")
        req = urllib.request.Request(master_proxy_url)
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Content-Type"), "application/vnd.apple.mpegurl")
            body = resp.read().decode("utf-8")
            self.assertNotIn("TYPE=SUBTITLES", body)
            self.assertIn("TYPE=AUDIO", body)
        hls_proxy.close_session("test_master_proxy")


# SPS payloads (after the NAL header byte) captured from a real provider whose
# master playlist labels a 640x360 decoy as 1920x1080.
SPS_1080 = bytes.fromhex("0028acca501e0089f9701100000303e90000bb80e440001312d00002faf0a4c30078c18cb0")
SPS_360 = bytes.fromhex("001eacd940a02ff97016a02020280000030008000003019078b16cb0")
SPS_720 = bytes.fromhex("001facca5014016ec04400000fa40002ee038980006acfc0003567e930c01e30632c")


def _make_ts(sps: bytes, prefix: bytes = b"") -> bytes:
    """Build two MPEG-TS packets whose video PES carries the given H.264 SPS."""
    pes = b"\x00\x00\x01\xe0\x00\x00\x80\x80\x05\x21\x00\x01\x00\x01"
    es = b"\x00\x00\x00\x01\x09\xf0" + b"\x00\x00\x00\x01\x67" + sps + b"\x00\x00\x00\x01\x68\xeb\xe3\xcb"
    payload = (pes + es).ljust(184, b"\xff")
    first = b"\x47\x41\x00\x10" + payload
    second = b"\x47\x01\x00\x11" + b"\xff" * 184
    return prefix + first + second


DECOY_MASTER = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aac",LANGUAGE="eng",NAME="English",DEFAULT=YES,URI="track_english.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=5000000,AUDIO="aac",RESOLUTION=1920x1080
tiles.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2000000,AUDIO="aac",DEFAULT=YES,RESOLUTION=1280x720
video_720p.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=800000,AUDIO="aac",RESOLUTION=854x480
video_480p.m3u8
"""


class TestHlsVariantCorrection(unittest.TestCase):
    def test_sps_height(self):
        self.assertEqual(hls_proxy._h264_sps_height(SPS_1080), 1080)
        self.assertEqual(hls_proxy._h264_sps_height(SPS_360), 360)
        self.assertEqual(hls_proxy._h264_sps_height(SPS_720), 720)

    def test_mpegts_video_height(self):
        self.assertEqual(hls_proxy._mpegts_video_height(_make_ts(SPS_1080)), 1080)
        # Disguised segment with a fake PNG header in front of the TS packets
        self.assertEqual(hls_proxy._mpegts_video_height(_make_ts(SPS_360, b"\x89PNG\r\n\x1a\n" + b"\x00" * 40)), 360)
        self.assertEqual(hls_proxy._mpegts_video_height(b"not a transport stream" * 20), 0)

    def test_rewrite_reranks_decoy(self):
        variants = hls_proxy._parse_master_variants(DECOY_MASTER)
        text = hls_proxy._rewrite_variant_attributes(DECOY_MASTER, variants, [360, 1080, 720])
        ranked = hls_proxy._parse_master_variants(text)
        best = max(ranked, key=lambda v: v["bandwidth"])
        self.assertEqual(best["uri"], "video_720p.m3u8")
        self.assertEqual((best["width"], best["height"]), (1920, 1080))
        by_uri = {v["uri"]: v for v in ranked}
        self.assertEqual(by_uri["tiles.m3u8"]["bandwidth"], 800000)
        self.assertEqual((by_uri["tiles.m3u8"]["width"], by_uri["tiles.m3u8"]["height"]), (640, 360))

    def test_rewrite_keeps_correct_master(self):
        variants = hls_proxy._parse_master_variants(DECOY_MASTER)
        self.assertEqual(hls_proxy._rewrite_variant_attributes(DECOY_MASTER, variants, [1080, 720, 480]), DECOY_MASTER)

    def _fake_cdn(self, segments):
        from unittest.mock import MagicMock

        def urlopen(req, timeout=None):
            url = req.full_url if hasattr(req, "full_url") else req
            name = url.rsplit("/", 1)[-1].split("?", 1)[0]
            if name == "master.m3u8":
                body = DECOY_MASTER.encode()
            elif name.endswith(".m3u8") and name[:-5] in segments:
                body = f"#EXTM3U\n#EXTINF:6.0,\n{name[:-5]}/00000.png\n#EXT-X-ENDLIST\n".encode()
            elif name == "00000.png":
                body = segments[url.rsplit("/", 2)[-2]]
            else:
                raise urllib.error.HTTPError(url, 404, "not found", {}, None)
            resp = MagicMock()
            resp.read.side_effect = io.BytesIO(body).read
            resp.__enter__.return_value = resp
            resp.__exit__.return_value = False
            return resp

        return urlopen

    def test_fetch_and_parse_corrects_decoy_variant(self):
        from unittest.mock import patch
        segments = {"tiles": _make_ts(SPS_360), "video_720p": _make_ts(SPS_1080), "video_480p": _make_ts(SPS_720)}
        with patch("urllib.request.urlopen", side_effect=self._fake_cdn(segments)):
            session = hls_proxy.HlsSession("decoy", "https://cdn.example.com/media/master.m3u8?api_key=k")
            session.fetch_and_parse()
        self.assertTrue(session.is_master_proxy)
        self.assertTrue(session.variants_corrected)
        best = max(hls_proxy._parse_master_variants(session.master_sanitized_text), key=lambda v: v["bandwidth"])
        self.assertEqual(best["uri"], "https://cdn.example.com/media/video_720p.m3u8?api_key=k")
        hls_proxy._sessions["decoy"] = session
        self.assertTrue(hls_proxy.session_has_corrected_variants("decoy"))
        hls_proxy.close_session("decoy")

    def test_fetch_and_parse_passes_through_when_labels_are_right(self):
        from unittest.mock import patch
        segments = {"tiles": _make_ts(SPS_1080), "video_720p": _make_ts(SPS_720), "video_480p": _make_ts(SPS_360)}
        with patch("urllib.request.urlopen", side_effect=self._fake_cdn(segments)):
            session = hls_proxy.HlsSession("honest", "https://cdn.example.com/media/master.m3u8")
            session.fetch_and_parse()
        self.assertFalse(session.is_master_proxy)
        self.assertFalse(session.variants_corrected)

    def test_split_variant_pin(self):
        url = "https://cdn.example.com/media/master.m3u8?api_key=k"
        self.assertEqual(hls_proxy.split_variant_pin(url), (url, None))
        self.assertEqual(hls_proxy.split_variant_pin(url + "#pb-variant=video_720p.m3u8"), (url, "video_720p.m3u8"))
        # Unrelated fragments are left alone
        self.assertEqual(hls_proxy.split_variant_pin(url + "#t=10"), (url + "#t=10", None))

    def test_keep_only_variant_with_same_named_variants(self):
        master = "\n".join([
            "#EXTM3U",
            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="EN",DEFAULT=YES,URI="audio-en/playlist.m3u8"',
            '#EXT-X-STREAM-INF:BANDWIDTH=853000,RESOLUTION=640x360,AUDIO="audio"', "360p/playlist.m3u8",
            '#EXT-X-STREAM-INF:BANDWIDTH=8128000,RESOLUTION=1920x1080,AUDIO="audio"', "1080p/playlist.m3u8",
            '#EXT-X-STREAM-INF:BANDWIDTH=23328000,RESOLUTION=3840x2160,AUDIO="audio"', "2160p/playlist.m3u8",
        ])
        text = hls_proxy._keep_only_variant(master, "1080p/playlist.m3u8")
        self.assertIsNotNone(text)
        self.assertIn("1080p/playlist.m3u8", text)
        self.assertNotIn("360p/playlist.m3u8", text)
        self.assertNotIn("2160p/playlist.m3u8", text)
        self.assertIn("audio-en/playlist.m3u8", text)  # audio rendition kept

    def test_keep_only_variant(self):
        text = hls_proxy._keep_only_variant(DECOY_MASTER, "video_720p.m3u8")
        variants = hls_proxy._parse_master_variants(text)
        self.assertEqual([v["uri"] for v in variants], ["video_720p.m3u8"])
        self.assertIn("TYPE=AUDIO", text)
        self.assertIsNone(hls_proxy._keep_only_variant(DECOY_MASTER, "missing.m3u8"))

    def test_fetch_and_parse_with_pin_serves_single_variant(self):
        from unittest.mock import patch
        segments = {"tiles": _make_ts(SPS_360), "video_720p": _make_ts(SPS_1080), "video_480p": _make_ts(SPS_720)}
        with patch("urllib.request.urlopen", side_effect=self._fake_cdn(segments)):
            session = hls_proxy.HlsSession(
                "pinned", "https://cdn.example.com/media/master.m3u8?api_key=k#pb-variant=video_480p.m3u8"
            )
            session.fetch_and_parse()
        self.assertTrue(session.is_master_proxy)
        self.assertTrue(session.variant_pinned)
        self.assertEqual(session.url, "https://cdn.example.com/media/master.m3u8?api_key=k")
        uris = [v["uri"] for v in hls_proxy._parse_master_variants(session.master_sanitized_text)]
        self.assertEqual(uris, ["https://cdn.example.com/media/video_480p.m3u8?api_key=k"])
        hls_proxy._sessions["pinned"] = session
        self.assertTrue(hls_proxy.session_has_corrected_variants("pinned"))
        hls_proxy.close_session("pinned")

    def test_disguised_multi_audio_master_routes_every_playlist(self):
        import http.client
        from unittest.mock import patch
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 62
        segments = {
            "tiles": _make_ts(SPS_1080, png), "video_720p": _make_ts(SPS_720, png),
            "video_480p": _make_ts(SPS_360, png), "track_english": _make_ts(SPS_360, png),
        }
        with patch("urllib.request.urlopen", side_effect=self._fake_cdn(segments)):
            session = hls_proxy.HlsSession("routed", "https://cdn.example.com/media/master.m3u8")
            session.fetch_and_parse()
            self.assertTrue(session.is_master_proxy)
            self.assertEqual(session.default_audio_language, "eng")
            # 3 variants + 1 audio rendition, all pointing at the local proxy
            self.assertEqual(len(session.routed_media), 4)
            self.assertNotIn("cdn.example.com", session.master_sanitized_text)
            self.assertIn("/hls/routed/media/0.m3u8", session.master_sanitized_text)
            hls_proxy._sessions["routed"] = session
            self.assertTrue(hls_proxy.session_has_corrected_variants("routed"))
            self.assertEqual(hls_proxy.session_default_audio_language("routed"), "eng")

            port = hls_proxy.start_proxy_server()
            audio_index = next(i for i, u in session.routed_media.items() if "track_english" in u)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", f"/hls/routed/media/{audio_index}.m3u8")
            body = conn.getresponse().read().decode()
            self.assertIn(f"/hls/routed-m{audio_index}/seg/0.ts", body)
            conn.request("GET", f"/hls/routed-m{audio_index}/seg/0.ts")
            seg = conn.getresponse().read()
            self.assertEqual(seg[:1], b"\x47")  # fake PNG header stripped
            conn.close()

        hls_proxy.close_session("routed")
        self.assertNotIn(f"routed-m{audio_index}", hls_proxy._sessions)

    def test_probe_failure_leaves_master_untouched(self):
        from unittest.mock import patch
        segments = {"tiles": _make_ts(SPS_360), "video_720p": b"garbage" * 50, "video_480p": _make_ts(SPS_720)}
        with patch("urllib.request.urlopen", side_effect=self._fake_cdn(segments)):
            session = hls_proxy.HlsSession("unknown", "https://cdn.example.com/media/master.m3u8")
            session.fetch_and_parse()
        self.assertFalse(session.variants_corrected)

    def _refusing_cdn(self, segments, ranged_only=False):
        """``_fake_cdn`` whose segments answer 403 (only to ranged requests
        when ``ranged_only``), like tokens bound to another network."""
        inner = self._fake_cdn(segments)

        def urlopen(req, timeout=None):
            url = req.full_url if hasattr(req, "full_url") else req
            ranged = hasattr(req, "get_header") and req.get_header("Range")
            if url.split("?", 1)[0].endswith(".png") and (ranged or not ranged_only):
                raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
            return inner(req, timeout)

        return urlopen

    def test_refused_segments_fail_preparation(self):
        from unittest.mock import patch
        segments = {"tiles": _make_ts(SPS_360), "video_720p": _make_ts(SPS_1080), "video_480p": _make_ts(SPS_720)}
        with patch("urllib.request.urlopen", side_effect=self._refusing_cdn(segments)):
            session = hls_proxy.HlsSession(
                "refused", "https://cdn.example.com/media/master.m3u8#pb-variant=video_480p.m3u8")
            # The playlists load but no segment ever will: report it at once
            # (the prepare callback marks the stream blocked and fails over)
            # instead of letting MPV skip every segment until the timeout.
            with self.assertRaises(urllib.error.HTTPError) as caught:
                session.fetch_and_parse()
        self.assertEqual(caught.exception.code, 403)

    def test_segments_refused_only_when_ranged_still_play(self):
        from unittest.mock import patch
        segments = {"tiles": _make_ts(SPS_360), "video_720p": _make_ts(SPS_1080), "video_480p": _make_ts(SPS_720)}
        with patch("urllib.request.urlopen", side_effect=self._refusing_cdn(segments, ranged_only=True)):
            session = hls_proxy.HlsSession(
                "ranged", "https://cdn.example.com/media/master.m3u8#pb-variant=video_480p.m3u8")
            session.fetch_and_parse()
        self.assertTrue(session.is_master_proxy)



# A provider master (pengu.uk) with two identical 1080p variants that differ
# only in their audio group, each group holding two renditions.
TWO_GROUP_MASTER = """#EXTM3U
#EXT-X-VERSION:7
#EXT-X-INDEPENDENT-SEGMENTS
#EXT-X-MEDIA:TYPE=AUDIO,LANGUAGE="en",GROUP-ID="audio_aac",NAME="English",DEFAULT=YES,AUTOSELECT=YES,CHANNELS="2",URI="https://cdn.example/a_aac_1.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,LANGUAGE="es",GROUP-ID="audio_aac",NAME="Spanish",DEFAULT=NO,AUTOSELECT=YES,CHANNELS="2",URI="https://cdn.example/a_aac_2.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,LANGUAGE="en",GROUP-ID="audio_ec3",NAME="English",DEFAULT=YES,AUTOSELECT=YES,CHANNELS="6",URI="https://cdn.example/a_ec3_1.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,LANGUAGE="es",GROUP-ID="audio_ec3",NAME="Spanish",DEFAULT=NO,AUTOSELECT=YES,CHANNELS="6",URI="https://cdn.example/a_ec3_2.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=3396711,RESOLUTION=1920x1080,AUDIO="audio_ec3",CODECS="avc1.4d4028,ec-3"
https://cdn.example/v_ec3.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=3396711,RESOLUTION=1920x1080,AUDIO="audio_aac",CODECS="avc1.4d4028,mp4a.40.2"
https://cdn.example/v_aac.m3u8
"""


class TestHlsMasterTrimming(unittest.TestCase):
    """FFmpeg probes every variant and rendition before a master loads; on a
    slow host six playlists took 40 s+, past the loading timeout."""

    def test_keeps_one_variant_and_its_whole_audio_group(self):
        trimmed = hls_proxy._trim_master_renditions(TWO_GROUP_MASTER)
        self.assertIsNotNone(trimmed)
        self.assertEqual(trimmed.count("#EXT-X-STREAM-INF"), 1)
        self.assertIn("https://cdn.example/v_aac.m3u8", trimmed)  # AAC wins the tie
        self.assertNotIn("v_ec3.m3u8", trimmed)
        self.assertIn("a_aac_1.m3u8", trimmed)
        self.assertIn("a_aac_2.m3u8", trimmed)  # other languages stay
        self.assertNotIn("audio_ec3", trimmed)

    def test_quality_ladder_left_alone(self):
        # Different pictures are real quality choices, each with its own
        # audio group still in use: nothing to drop.
        master = TWO_GROUP_MASTER.replace(
            'BANDWIDTH=3396711,RESOLUTION=1920x1080,AUDIO="audio_aac"',
            'BANDWIDTH=1396711,RESOLUTION=1280x720,AUDIO="audio_aac"')
        self.assertIsNone(hls_proxy._trim_master_renditions(master))
        self.assertIsNone(hls_proxy._trim_master_renditions(DECOY_MASTER))

    def test_single_variant_single_group_unchanged(self):
        master = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="English",DEFAULT=YES,URI="audio-en/playlist.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=6577000,AUDIO="audio"
1080p/playlist.m3u8
"""
        self.assertIsNone(hls_proxy._trim_master_renditions(master))

    def test_session_serves_trimmed_master_and_skips_height_probe(self):
        from unittest.mock import MagicMock, patch
        resp = MagicMock()
        resp.read.side_effect = io.BytesIO(TWO_GROUP_MASTER.encode()).read
        resp.geturl.return_value = "https://pengu.example/direct/external/abc"
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        with patch("urllib.request.urlopen", return_value=resp), \
             patch.object(hls_proxy.HlsSession, "_probe_variant_height") as probe, \
             patch.object(hls_proxy.HlsSession, "_master_segments_disguised", return_value=False):
            session = hls_proxy.HlsSession("trim", "https://pengu.example/play/xyz").fetch_and_parse()
        probe.assert_not_called()  # same picture, different audio: no probing
        self.assertTrue(session.renditions_trimmed)
        self.assertTrue(session.is_master_proxy)
        self.assertEqual(session.master_sanitized_text.count("#EXT-X-STREAM-INF"), 1)
        hls_proxy._sessions["trim"] = session
        try:
            # A fast-started raw master must switch to the trimmed one.
            self.assertTrue(hls_proxy.session_has_corrected_variants("trim"))
        finally:
            hls_proxy._sessions.pop("trim", None)

    def test_relative_uris_resolve_against_final_url(self):
        from unittest.mock import MagicMock, patch
        master = TWO_GROUP_MASTER.replace("https://cdn.example/", "")
        resp = MagicMock()
        resp.read.side_effect = io.BytesIO(master.encode()).read
        resp.geturl.return_value = "https://cdn.example/path/master"
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        with patch("urllib.request.urlopen", return_value=resp), \
             patch.object(hls_proxy.HlsSession, "_master_segments_disguised", return_value=False):
            session = hls_proxy.HlsSession("rel", "https://redirector.example/play/xyz").fetch_and_parse()
        self.assertIn("https://cdn.example/path/v_aac.m3u8", session.master_sanitized_text)
        self.assertNotIn("redirector.example", session.master_sanitized_text)

    def test_non_playlist_response_stops_at_first_chunk(self):
        reads = []

        class VideoFile:
            def read(self, count):
                reads.append(count)
                return b"\x00\x00\x00 ftypisom" + b"\x00" * 100

        with self.assertRaises(ValueError):
            hls_proxy._read_playlist_text(VideoFile())
        self.assertEqual(len(reads), 1)


def _jpeg_wrapped_ts(picture_bytes=139162, packets=40):
    """A whole JPEG in front of MPEG-TS, as StreamIdx's /staticp/ segments.
    The picture holds a few 0x47 bytes 188 apart that are not TS."""
    picture = bytearray(b"\xff\xd8\xff\xfe" + b"\x00" * (picture_bytes - 4))
    for pos in (5000, 5188, 5376, 90000, 90188, 90376):
        picture[pos] = 0x47
    ts = b"".join(b"\x47" + bytes([i % 256]) * 187 for i in range(packets))
    return bytes(picture) + ts, picture_bytes


class _Body:
    def __init__(self, data, status=200):
        self._buf = io.BytesIO(data)
        self.status = status

    def read(self, n=-1):
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestLargeImagePrefix(unittest.TestCase):
    def test_sync_found_after_whole_jpeg(self):
        data, offset = _jpeg_wrapped_ts()
        self.assertEqual(hls_proxy._find_mpegts_sync_offset(data), offset)

    def test_probe_reads_past_picture_when_range_ignored(self):
        data, offset = _jpeg_wrapped_ts()
        session = hls_proxy.HlsSession("s", "https://h.example/plp/x?token=T")
        session.segments = [(5.0, "#EXTINF:5.0,", "https://h.example/staticp/a.jpg?token=T")]
        with patch.object(hls_proxy.urllib.request, "urlopen", return_value=_Body(data)):
            session._probe_segment_header({})
        self.assertTrue(session.is_segment_proxy)
        self.assertEqual(session._seg_sync_offset, offset)

    def test_probe_refetches_when_range_honoured(self):
        data, offset = _jpeg_wrapped_ts()
        session = hls_proxy.HlsSession("s", "https://h.example/plp/x?token=T")
        session.segments = [(5.0, "#EXTINF:5.0,", "https://h.example/staticp/a.jpg?token=T")]
        bodies = [_Body(data[:1024], status=206), _Body(data)]
        with patch.object(hls_proxy.urllib.request, "urlopen", side_effect=lambda *a, **k: bodies.pop(0)):
            session._probe_segment_header({})
        self.assertEqual(session._seg_sync_offset, offset)

    def test_plain_ts_is_not_a_disguise(self):
        ts = b"".join(b"\x47" + b"\x01" * 187 for _ in range(10))
        self.assertEqual(hls_proxy._find_mpegts_sync_offset(ts), 0)


if __name__ == "__main__":
    unittest.main()


# Shaped like SampleHub's "Hexon Nitro" master: the ladder ascends, so the
# variant MPV plays (highest BANDWIDTH) is listed last, and its segments are
# pictures on an image CDN, some gone (404) or 1x1 PNG stand-ins.
LADDER_MASTER = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio0",NAME="English",LANGUAGE="en",DEFAULT=YES,URI="audio_en.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=571592,RESOLUTION=852x480,AUDIO="audio0"
v480.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=1907221,RESOLUTION=1920x1080,AUDIO="audio0"
v1080.m3u8
"""
_STAND_IN_PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
                 b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc````\x00\x00"
                 b"\x00\x05\x00\x01\xa5\xf6E@\x00\x00\x00\x00IEND\xaeB`\x82")


class TestPlayedVariantSegments(unittest.TestCase):
    """The variant MPV plays must have a first segment and real pictures."""

    def _cdn(self, v1080_segments, v480_segments=None, playlist_missing=False):
        good = _make_ts(SPS_1080, b"\x89PNG\r\n\x1a\n" + b"\x00" * 60)
        variants = {"v1080": v1080_segments, "v480": v480_segments or [good] * 20}

        def urlopen(req, timeout=None):
            from unittest.mock import MagicMock
            url = req.full_url if hasattr(req, "full_url") else req
            path = urllib.parse.urlsplit(url).path
            name = path.rsplit("/", 1)[-1]
            if name.endswith(".m3u8") and name[:-5] in variants:
                if playlist_missing and name == "v1080.m3u8":
                    raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
                segs = variants[name[:-5]]
                body = "#EXTM3U\n" + "".join(f"#EXTINF:10.0,\n{name[:-5]}/{i}.png\n" for i in range(len(segs)))
                body = (body + "#EXT-X-ENDLIST\n").encode()
            else:
                folder, file = path.rsplit("/", 2)[-2:]
                seg = variants[folder][int(file.split(".")[0])]
                if seg is None:
                    raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
                body = seg
            resp = MagicMock()
            resp.read.side_effect = io.BytesIO(body).read
            resp.__enter__.return_value = resp
            resp.__exit__.return_value = False
            return resp

        return urlopen

    def _probe(self, cdn):
        session = hls_proxy.HlsSession("ladder", "https://cdn.example.com/m/master.m3u8")
        with patch("urllib.request.urlopen", side_effect=cdn):
            return session._master_segments_disguised(LADDER_MASTER, "https://cdn.example.com/m/master.m3u8", {})

    def test_missing_first_segment_of_played_variant_fails(self):
        good = _make_ts(SPS_1080, b"\x89PNG\r\n\x1a\n" + b"\x00" * 60)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._probe(self._cdn([None] + [good] * 19))
        self.assertEqual(caught.exception.code, 404)

    def test_probes_the_played_variant_not_the_first_listed(self):
        good = _make_ts(SPS_1080, b"\x89PNG\r\n\x1a\n" + b"\x00" * 60)
        # 480p (listed first) is broken, 1080p (played) is fine: plays.
        self.assertTrue(self._probe(self._cdn([good] * 20, v480_segments=[None] * 20)))

    def test_mostly_stand_in_pictures_fail(self):
        good = _make_ts(SPS_1080, b"\x89PNG\r\n\x1a\n" + b"\x00" * 60)
        segments = [good] + [_STAND_IN_PNG if i % 3 else None for i in range(1, 30)]
        with self.assertRaises(hls_proxy.PlaceholderSegmentsError):
            self._probe(self._cdn(segments))

    def test_stand_in_first_segment_still_finds_the_disguise(self):
        """VidStone's Nova: the first segment was a 72-byte WebP stand-in, so
        the stream looked plain and mpv, given the picture-wrapped segments,
        skipped to the end (time-pos 8091 of 8091 s)."""
        webp = bytes.fromhex("524946464000000057454250565038580a000000") + b"\0" * 52
        good = _make_ts(SPS_1080, b"\x89PNG\r\n\x1a\n" + b"\x00" * 60)
        segments = [webp] + [good] * 29
        self.assertTrue(self._probe(self._cdn(segments)))
        segments = [webp] + [good if i % 3 == 0 else webp for i in range(1, 30)]
        with self.assertRaises(hls_proxy.PlaceholderSegmentsError):
            self._probe(self._cdn(segments))

    def test_a_few_gaps_are_tolerated(self):
        good = _make_ts(SPS_1080, b"\x89PNG\r\n\x1a\n" + b"\x00" * 60)
        segments = [good] * 30
        segments[7] = None
        segments[19] = _STAND_IN_PNG
        self.assertTrue(self._probe(self._cdn(segments)))

    def test_missing_variant_playlist_is_left_to_mpv(self):
        self.assertFalse(self._probe(self._cdn([], playlist_missing=True)))

    def test_placeholder_check_counts_missing_segments(self):
        session = hls_proxy.HlsSession("seg", "https://cdn.example.com/m/v1080.m3u8")
        session.segments = [(10.0, "#EXTINF:10.0,", f"https://cdn.example.com/m/v1080/{i}.png") for i in range(30)]
        with patch("urllib.request.urlopen", side_effect=self._cdn([None] * 30)):
            with self.assertRaises(hls_proxy.PlaceholderSegmentsError):
                session.check_segments_not_placeholders()
