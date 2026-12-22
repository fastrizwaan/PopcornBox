"""The player's Streams menu lists and filters like the details page."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules["mpv"] = MagicMock()

schema_temp_dir = tempfile.TemporaryDirectory()
schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if schema_path.exists():
    dest = Path(schema_temp_dir.name) / "io.github.fastrizwaan.PopcornBox.gschema.xml"
    dest.write_text(schema_path.read_text())
    subprocess.run(["glib-compile-schemas", schema_temp_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = schema_temp_dir.name

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")

from src import streams_dialog  # noqa: E402

PREFS = [{"en", "eng", "english"}, {"hi", "hin", "hindi"}]


def _st(name, quality, lang="", torrent=False):
    s = {"stream_title": f"Film {quality} {lang}".strip(), "quality": quality,
         "addon_names": [name], "url": f"https://{name.lower()}.example/{quality}{lang}.mp4",
         "is_http": not torrent}
    if torrent:
        s = dict(s, url="", infoHash=f"{name}{quality}{lang}".ljust(40, "0"))
    return s


STREAMS = [
    _st("VidStone", "720p", "Hindi"),
    _st("IdPlay", "1080p", "English"),
    _st("IdPlay", "1080p", "Hindi"),
    _st("FilmJoy", "1080p"),
    _st("Torrentflow", "1080p", "English", torrent=True),
]


class TestStreamsMenu(unittest.TestCase):
    def _shown(self, popover):
        rows, child = [], popover._list.get_first_child()
        while child is not None:
            if hasattr(child, "stream_index"):
                rows.append(child.stream_index)
            child = child.get_next_sibling()
        return rows

    def test_audio_filter(self):
        with patch("src.media_languages.preferred_audio_rank_sets", return_value=PREFS):
            idx = streams_dialog.filter_streams(STREAMS, audio="hindi", title_language="sv")
        self.assertEqual(idx, [0, 2])

    def test_opens_on_the_details_page_view(self):
        view = {"source": 1, "audio": "english", "quality": "1080p", "provider": None, "title_language": "sv"}
        with patch("src.media_languages.preferred_audio_rank_sets", return_value=PREFS):
            pop = streams_dialog.StreamsPopover(STREAMS, 1, lambda i: None, view=view)
        self.assertEqual(self._shown(pop), [1])          # Direct, English, 1080p
        self.assertTrue(pop._source_btns[1].get_active())
        self.assertEqual(pop._audio_dd.get_selected(), 1 + pop._audios.index("english"))

    def test_without_a_page_opens_on_preferences(self):
        with patch("src.media_languages.preferred_audio_rank_sets", return_value=PREFS):
            view = streams_dialog.preferred_view(STREAMS, "sv")
            # English and Hindi streams are both in: it opens on the two together.
            from src import media_languages
            self.assertEqual((view["audio"], view["quality"]), (media_languages.MY_LANGUAGES, "1080p"))
            keys = media_languages.audio_filter_options(STREAMS, "sv")
            self.assertEqual(media_languages.audio_filter_label(keys[0], "sv", keys), "English, Hindi")

    def test_resolutions_follow_quality_priority(self):
        with patch.object(streams_dialog, "quality_order", return_value=["720p", "1080p", "More", "4K"]):
            pop = streams_dialog.StreamsPopover(STREAMS, -1, lambda i: None)
        self.assertEqual(pop._qualities, ["720p", "1080p"])


if __name__ == "__main__":
    unittest.main()
