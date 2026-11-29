"""Direct video files too small to be a film (promo/notice clips) are dropped."""

import unittest
from unittest.mock import MagicMock, patch

from src import api

PROMO = "https://macdn.aoneroom.com/other/2026/10/10/80da52722ee7de7a4303290af6783424.mp4"
FILM = "https://macdn.hakunaymatata.com/resource/67f7ec1b9341772e9ce88c038b2a5c14.mp4?Expires=1&Signature=x"


def _response(total_bytes, status=206):
    resp = MagicMock()
    resp.status = status
    resp.headers = {"Content-Range": f"bytes 0-1/{total_bytes}"} if total_bytes is not None else {}
    resp.__enter__ = lambda self: self
    resp.__exit__ = lambda self, *a: False
    return resp


class TestTinyMovieFiles(unittest.TestCase):
    def setUp(self):
        api._DIRECT_FILE_SIZES.clear()

    def test_promo_clip_is_dropped_and_film_kept(self):
        sizes = {PROMO: 824_720, FILM.split("?")[0]: 3_124_500_626}

        def fake_urlopen(req, *a, **k):
            return _response(sizes[req.full_url.split("?")[0]])

        streams = [{"url": PROMO, "name": "MovieBox"}, {"url": FILM, "name": "Peachify"}]
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            kept = api.drop_tiny_movie_files(streams)
        self.assertEqual([s["name"] for s in kept], ["Peachify"])
        # The measurement travels with the stream, so the cache knows it too.
        self.assertEqual(kept[0]["behaviorHints"]["videoSize"], 3_124_500_626)

    def test_declared_size_needs_no_request(self):
        streams = [{"url": PROMO, "behaviorHints": {"videoSize": 824_720}}]
        with patch("urllib.request.urlopen") as urlopen:
            self.assertEqual(api.drop_tiny_movie_files(streams), [])
        urlopen.assert_not_called()

    def test_cached_cards_are_not_probed(self):
        streams = [{"url": PROMO}]
        with patch("urllib.request.urlopen") as urlopen:
            self.assertEqual(api.drop_tiny_movie_files(streams, allow_network_probe=False), streams)
        urlopen.assert_not_called()

    def test_unknown_size_hls_and_torrents_are_kept(self):
        streams = [
            {"url": "https://cdn.example/master.m3u8"},
            {"url": "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"},
            {"url": "https://cdn.example/film.mkv"},
        ]
        with patch("urllib.request.urlopen", side_effect=OSError("offline")) as urlopen:
            kept = api.drop_tiny_movie_files(streams)
        self.assertEqual(len(kept), 3)
        # Only the progressive file was measured.
        self.assertEqual(urlopen.call_count, 1)

    def test_each_url_is_measured_once(self):
        streams = [{"url": PROMO}, {"url": PROMO}]
        with patch("urllib.request.urlopen", side_effect=lambda *a, **k: _response(824_720)) as urlopen:
            self.assertEqual(api.drop_tiny_movie_files(streams), [])
        self.assertEqual(urlopen.call_count, 1)


if __name__ == "__main__":
    unittest.main()
