"""The player's Streams menu merges the queue with the page's streams every
second while it is open."""

import unittest
from unittest.mock import patch

from src import streams_dialog


def _torrent(i):
    return {"infoHash": f"{i:040x}", "magnet": f"magnet:?xt=urn:btih:{i:040x}&dn=Film%20{i}"}


class StreamsMenuMergeTest(unittest.TestCase):
    def test_each_stream_is_identified_once(self):
        """Comparing every pair of a long list froze the window during playback."""
        queue = [_torrent(i) for i in range(50)]
        page = [_torrent(i) for i in range(400)]
        with patch("src.streams_dialog._stream_identity", wraps=streams_dialog._stream_identity) as ident:
            merged = streams_dialog.merge_streams(queue, page)
        self.assertEqual(len(merged), 400)
        self.assertLessEqual(ident.call_count, len(queue) + len(page))

    def test_lists_what_is_new_in_order(self):
        a = {"url": "https://host.example/a%20b.mkv"}
        same = {"url": "https://host.example/a b.mkv/"}
        other = {"url": "https://host.example/c.mkv"}
        self.assertEqual(streams_dialog.merge_streams([a, None], [same, other, dict(other), "x"]), [a, other])
        self.assertEqual(streams_dialog.merge_streams(None, None), [])


if __name__ == "__main__":
    unittest.main()
