"""A full movie or episode from the YouTube plugin plays as that title, not
as a trailer (which skips watch progress, subtitles, resume and failover)."""

import unittest

from src.stream_processing import process_raw_streams
from src.stream_types import is_youtube_full_video


def _plugin_stream(**extra):
    stream = {
        "name": "YouTube [1080p]",
        "title": "Sirf Tum Episode 04 | Anmol Baloch\nYouTube • Geo Kahani • 37:39",
        "url": "https://www.youtube.com/watch?v=1oqVKTHkkd4",
        "ytId": "1oqVKTHkkd4",
        "is_youtube": True,
        "is_http": True,
        "is_custom_plugin": True,
        "custom_plugin_id": "custom.youtube",
        "behaviorHints": {"filename": "Sirf Tum.S01E04.mp4"},
    }
    stream.update(extra)
    return stream


class TestYouTubeFullVideo(unittest.TestCase):
    def test_plugin_upload_is_full_video(self):
        self.assertTrue(is_youtube_full_video(_plugin_stream()))

    def test_addon_trailer_ytid_is_not(self):
        self.assertFalse(is_youtube_full_video({"ytId": "abcdefghijk", "name": "Trailer"}))
        self.assertFalse(is_youtube_full_video({"url": "https://www.youtube.com/watch?v=abcdefghijk"}))

    def test_plugin_stream_labelled_trailer_is_not(self):
        self.assertFalse(is_youtube_full_video(_plugin_stream(title="Sirf Tum Official Trailer")))
        self.assertFalse(is_youtube_full_video(_plugin_stream(behaviorHints={"bingeGroup": "trailer"})))

    def test_non_youtube_plugin_stream_is_not(self):
        self.assertFalse(is_youtube_full_video({
            "custom_plugin_id": "custom.bollyflix", "url": "https://cdn.example.com/a.mkv", "name": "BollyFlix 1080p",
        }))

    def test_parsed_plugin_upload_is_not_a_trailer(self):
        parsed = process_raw_streams([_plugin_stream()], season=1, episode=4)
        self.assertTrue(parsed)
        self.assertFalse(parsed[0]["is_trailer"])
        self.assertTrue(is_youtube_full_video(parsed[0]))

    def test_parsed_addon_youtube_link_stays_a_trailer(self):
        parsed = process_raw_streams([{
            "name": "Trailer", "title": "Official Trailer", "ytId": "abcdefghijk",
            "url": "https://www.youtube.com/watch?v=abcdefghijk",
        }])
        self.assertTrue(parsed)
        self.assertTrue(parsed[0]["is_trailer"])


if __name__ == "__main__":
    unittest.main()
