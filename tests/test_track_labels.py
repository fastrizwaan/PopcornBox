"""Track menu labels: an external track mpv named after its link."""
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

LINK_TITLE = ("webm&rqh=1&gir=yes&clen=96647774&dur=6547.501&lmt=1797910514867848&keepalive=yes"
              "&sparams=expire,ei,ip,id,itag,source")


class TrackLabelTests(unittest.TestCase):
    def setUp(self):
        resource = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
        if not resource.exists():
            self.skipTest("needs the built resources")
        from gi.repository import Gio
        Gio.resources_register(Gio.Resource.load(str(resource)))
        from src.window_player_ui import PlayerUiMixin
        self.player = PlayerUiMixin()

    def test_a_link_is_no_title(self):
        track = {"id": 1, "lang": "en", "title": LINK_TITLE, "codec": "opus", "audio-channels": 2}
        self.assertEqual(self.player._format_audio_label(track), "English (Stereo OPUS)")
        self.assertEqual(self.player._format_audio_label(dict(track, lang="")), "Track 1 (Stereo OPUS)")
        self.assertEqual(self.player._format_sub_label({"id": 2, "lang": "en", "title": LINK_TITLE}), "English")
        self.assertEqual(self.player._format_video_label(
            {"id": 1, "title": LINK_TITLE, "demux-w": 1920, "demux-h": 1080}), "1920x1080")

    def test_real_titles_stay(self):
        for title in ("Director & Cast Commentary", "Dolby 5.1 & Stereo = Mix", "Q&A"):
            self.assertIn(title, self.player._format_audio_label({"id": 1, "lang": "en", "title": title}))


if __name__ == "__main__":
    unittest.main()
