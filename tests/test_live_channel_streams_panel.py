"""A live TV channel's card opens its stream links.

api gives every "tv" item a placeholder S1E1 video (id ``<item id>:1:1``).
For a live channel that card used to only auto-play, so no other link
could be picked; it now opens the stream list like an episode does.
"""
import sys
import unittest
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from src.details_page import MovieDetailsPage as DetailsPage  # noqa: E402

CHANNEL = "vavoo_SKY%20SCI-FI|group:uk"


class Host:
    _is_placeholder_channel_video = DetailsPage._is_placeholder_channel_video
    is_channel = DetailsPage.is_channel

    def __init__(self, stub, media_type="tv", live=True):
        self.movie_stub = stub
        self.media_type = media_type
        self._live_channel_identity = live
        self.movie_details = {}


def video(vid):
    return {"id": vid, "season": 1, "episode": 1, "title": "SKY SCI-FI"}


class TestLiveChannelStreamsPanel(unittest.TestCase):
    def test_placeholder_video_of_a_channel(self):
        host = Host({"id": CHANNEL})
        self.assertTrue(host._is_placeholder_channel_video([video(f"{CHANNEL}:1:1")], {"id": CHANNEL}))

    def test_placeholder_matches_the_details_id(self):
        # Opened from an entry whose id already carries ":1:1".
        host = Host({"id": f"{CHANNEL}:1:1"})
        self.assertTrue(host._is_placeholder_channel_video([video(f"{CHANNEL}:1:1:1:1")], {"id": f"{CHANNEL}:1:1"}))

    def test_real_channel_videos_are_kept(self):
        host = Host({"id": "yt_id:UCabc"}, media_type="channel", live=False)
        self.assertFalse(host._is_placeholder_channel_video([video("yt_id:UCabc:vid12345678")], {"id": "yt_id:UCabc"}))
        two = [video(f"{CHANNEL}:1:1"), video(f"{CHANNEL}:1:2")]
        self.assertFalse(Host({"id": CHANNEL})._is_placeholder_channel_video(two, {"id": CHANNEL}))

    def test_series_placeholder_is_not_touched(self):
        host = Host({"id": "tt1234567"}, media_type="series", live=False)
        self.assertFalse(host._is_placeholder_channel_video([video("tt1234567:1:1")], {"id": "tt1234567"}))


if __name__ == "__main__":
    unittest.main()
