"""Masters the proxy rewrites for FFmpeg: one whose ?token= is also required
on its playlists (StreamIdx's /pla/ playlists; FFmpeg would request them
without it and get 403), and one naming more playlists than FFmpeg opens
quickly."""

import unittest
import urllib.error
from unittest.mock import MagicMock, patch

from src import hls_proxy

MASTER = (
    "#EXTM3U\n"
    '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Audio",DEFAULT=YES,URI="audio.m3u8"\n'
    '#EXT-X-STREAM-INF:BANDWIDTH=2687311,RESOLUTION=1130x720,AUDIO="aud"\n'
    "720p.m3u8\n"
)
BASE = "https://cdn.example/x/pla/abc/master.m3u8?token=T"


def ok(*args, **kwargs):
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b"#EXTM3U"
    return response


def forbidden(req, *args, **kwargs):
    raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)


class TestMasterQueryRequired(unittest.TestCase):
    def check(self, base, master=MASTER, opener=forbidden):
        session = hls_proxy.HlsSession("t", base)
        requested = []

        def urlopen(req, *args, **kwargs):
            requested.append(req.full_url)
            return opener(req, *args, **kwargs)

        with patch("urllib.request.urlopen", side_effect=urlopen):
            return session._master_query_required(master, base, {}), requested

    def test_refused_without_the_token(self):
        needed, requested = self.check(BASE)
        self.assertTrue(needed)
        self.assertEqual(requested, ["https://cdn.example/x/pla/abc/720p.m3u8"])  # asked without the token

    def test_playlists_open_without_the_token(self):
        self.assertFalse(self.check(BASE, opener=ok)[0])

    def test_nothing_to_carry_over(self):
        self.assertEqual(self.check("https://cdn.example/x/master.m3u8"), (False, []))  # no query
        own_query = MASTER.replace("720p.m3u8\n", "720p.m3u8?token=T\n")
        self.assertEqual(self.check(BASE, master=own_query), (False, []))  # variants name their own
        other_host = MASTER.replace("720p.m3u8\n", "https://other.example/720p.m3u8\n")
        self.assertEqual(self.check(BASE, master=other_host), (False, []))

    def test_server_errors_are_not_a_token_problem(self):
        def bad_gateway(req, *args, **kwargs):
            raise urllib.error.HTTPError(req.full_url, 502, "Bad Gateway", {}, None)
        self.assertFalse(self.check(BASE, opener=bad_gateway)[0])


LADDER = (
    "#EXTM3U\n"
    '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="Hindi (5.1)",LANGUAGE="hi",DEFAULT=YES,URI="/m/hi6"\n'
    '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="Tamil (5.1)",LANGUAGE="ta",DEFAULT=NO,URI="/m/ta6"\n'
    '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="English",LANGUAGE="en",DEFAULT=NO,URI="/m/en2"\n'
    '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="Tamil",LANGUAGE="ta",DEFAULT=NO,URI="/m/ta2"\n'
    '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="Telugu",LANGUAGE="te",DEFAULT=NO,URI="/m/te2"\n'
    '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="Kannada",LANGUAGE="kn",DEFAULT=NO,URI="/m/kn2"\n'
    '#EXT-X-STREAM-INF:BANDWIDTH=2459726,RESOLUTION=1920x1080,AUDIO="audio"\n'
    "/m/v1080\n"
    '#EXT-X-STREAM-INF:BANDWIDTH=1949392,RESOLUTION=1280x720,AUDIO="audio"\n'
    "/m/v720\n"
)


class TestFastOpenTrim(unittest.TestCase):
    """FFmpeg reads every playlist of a master before the first frame: a
    master with 3 qualities and 10 audio renditions took ~45 s to open.
    Ordinary ladders (up to 6 playlists) are kept as they are."""

    def test_routed_playlists_are_prefetched_once(self):
        import threading
        session = hls_proxy.HlsSession("lean", "https://cdn.example/master.m3u8")
        session.routed_media = {0: "https://cdn.example/v.m3u8", 1: "https://cdn.example/a.m3u8"}
        fetched = []
        gate = threading.Event()

        def fake_fetch(self, timeout=10.0, **_kwargs):
            fetched.append(self.url)
            gate.wait(2)
            self.segments = [(1.0, "#EXTINF:1.0,", "https://cdn.example/s0.ts")]
            return self

        with patch.object(hls_proxy.HlsSession, "fetch_and_parse", fake_fetch):
            session.prefetch_routed_media()
            waiter = threading.Thread(target=session.media_child, args=(0,))
            waiter.start()  # mpv asks while the prefetch is still running
            gate.set()
            waiter.join(3)
            self.assertIsNotNone(session.media_child(1))
        self.assertEqual(sorted(fetched), ["https://cdn.example/a.m3u8", "https://cdn.example/v.m3u8"])
        for i in (0, 1):
            hls_proxy._sessions.pop(f"lean-m{i}", None)

    def uris(self, text):
        import re
        return re.findall(r'URI="([^"]+)"', text) + [l for l in text.splitlines() if l.startswith("/m/v")]

    def test_top_variant_and_one_audio_per_language(self):
        lean = hls_proxy._trim_master_for_fast_open(LADDER)
        # Every language stays selectable; only the second Tamil goes.
        self.assertEqual(self.uris(lean), ["/m/hi6", "/m/ta6", "/m/en2", "/m/te2", "/m/kn2", "/m/v1080"])
        self.assertIn('NAME="Hindi (5.1)",LANGUAGE="hi",DEFAULT=YES', lean)

    def test_too_many_languages_keep_the_wanted_ones(self):
        more = "".join(
            f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="{n}",LANGUAGE="{n}",DEFAULT=NO,URI="/m/{n}"\n'
            for n in ("cs", "de", "fr", "it"))
        crowded = LADDER.replace("#EXT-X-STREAM-INF", more + "#EXT-X-STREAM-INF", 1)
        lean = hls_proxy._trim_master_for_fast_open(crowded, ["ta", "en"])
        self.assertEqual(self.uris(lean), ["/m/hi6", "/m/ta6", "/m/en2", "/m/v1080"])  # hi is the DEFAULT
        # Without a list, and with few enough tracks all stay.
        self.assertIn("/m/it", self.uris(hls_proxy._trim_master_for_fast_open(crowded)))
        self.assertIn("/m/kn2", self.uris(hls_proxy._trim_master_for_fast_open(LADDER, ["ta"])))
        # None of the wanted languages and no DEFAULT: never without sound.
        silent = crowded.replace("DEFAULT=YES", "DEFAULT=NO")
        self.assertEqual(self.uris(hls_proxy._trim_master_for_fast_open(silent, ["ja"])), ["/m/hi6", "/m/v1080"])

    def test_small_masters_are_left_alone(self):
        small = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=1920x1080\n/m/v1080\n"
        self.assertIsNone(hls_proxy._trim_master_for_fast_open(small))
        # An ordinary ladder: 2 qualities and 1 audio track.
        ladder = "\n".join(l for l in LADDER.splitlines() if "TYPE=AUDIO" not in l or "/m/hi6" in l)
        self.assertIsNone(hls_proxy._trim_master_for_fast_open(ladder))


if __name__ == "__main__":
    unittest.main()
