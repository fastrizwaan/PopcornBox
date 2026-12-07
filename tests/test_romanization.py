"""Romanized Hindi/Urdu spellings ("Main"/"Mein") count as the same title."""
import sys
import unittest
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

from src import stream_matching as sm
from src import title_match as tm

YOUTUBE_EP1 = {
    "name": "YouTube [1080p]",
    "title": "Mein Abdul Qadir Hoon Episode 01 | Fahad Mustafa | HUM Classic Drama\n"
             "YouTube • HUM Classics • 36:04",
    "url": "https://www.youtube.com/watch?v=vopdCN19NWw",
    "is_youtube": True,
    "behaviorHints": {"filename": "Main Abdul Qadir Hoon.S01E01.mp4"},
}


class TestRomanizedSpellings(unittest.TestCase):
    def test_youtube_episode_with_other_spelling_is_kept(self):
        title = "Main Abdul Qadir Hoon"
        self.assertNotEqual(sm.match_stream_to_movie(YOUTUBE_EP1, target_title=title), sm.MATCH_MISMATCH)
        self.assertEqual(sm.match_stream_to_episode(YOUTUBE_EP1, 1, 1, series_title=title), sm.MATCH_EXACT)
        self.assertEqual(sm.match_stream_to_episode(YOUTUBE_EP1, 1, 2, series_title=title), sm.MATCH_MISMATCH)

    def test_variants_match_but_other_titles_do_not(self):
        self.assertEqual(tm.judge_name("Mai Abdul Qadir Hun 2010 1080p", "Main Abdul Qadir Hoon"), tm.MATCH)
        self.assertEqual(tm.judge_name("Pyar Ke Sadqay 2020 720p", "Pyaar Ke Sadqay"), tm.MATCH)
        self.assertEqual(tm.judge_name("Abdul Qadir 2010 1080p", "Main Abdul Qadir Hoon"), tm.OTHER)
        self.assertTrue(sm.check_movie_title_mismatch("Main Hoon Na", "Main Tera Hero 2014 1080p.mkv"))


if __name__ == "__main__":
    unittest.main()
