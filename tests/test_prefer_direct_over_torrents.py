"""Prefer Direct Links: a direct stream plays before any torrent.

Regression: for RRR an ID-based torrent (higher trust, an audio language
label) outranked 187 title-searched direct streams, so Play started a
torrent and showed the P2P notice.
"""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import app_prefs  # noqa: E402
from src.window_common import stream_sort_key_all  # noqa: E402

TORRENT = {"name": "Torrentflow\n1080p", "title": "RRR.2022.1080p.WEB-DL.Hindi.Telugu", "infoHash": "a" * 40,
           "seeders": 900, "quality": "1080p", "id_lookup": True, "catalog_backed": True,
           "addon_names": ["Torrentflow"]}
DIRECT = {"name": "VidStone 1080p", "title": "VidStone | 1080p", "url": "https://v.example/rrr.m3u8",
          "is_http": True, "quality": "1080p", "addon_names": ["VidStone"]}
DIRECT_720 = dict(DIRECT, name="Other 720p", quality="720p", url="https://o.example/rrr-720.m3u8")


def _ranked(streams, prefer_direct=True):
    real_get = app_prefs.get

    def fake_get(key):
        return prefer_direct if key == "stream_prefer_direct" else real_get(key)

    with patch.object(app_prefs, "get", fake_get):
        return sorted(streams, key=stream_sort_key_all, reverse=True)


class TestPreferDirect(unittest.TestCase):
    def test_direct_beats_a_more_trusted_torrent(self):
        self.assertIs(_ranked([TORRENT, DIRECT])[0], DIRECT)

    def test_every_direct_comes_before_torrents(self):
        ranked = _ranked([TORRENT, DIRECT_720, DIRECT])
        self.assertEqual(ranked[:2], [DIRECT, DIRECT_720])
        self.assertIs(ranked[-1], TORRENT)

    def test_off_keeps_the_trust_order(self):
        self.assertIs(_ranked([DIRECT, TORRENT], prefer_direct=False)[0], TORRENT)


if __name__ == "__main__":
    unittest.main()
