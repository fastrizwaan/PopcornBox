import unittest
from unittest import mock

from src import media_languages as ml


class StreamAudioLanguageTests(unittest.TestCase):
    def test_detects_names_codes_pairs_and_flags(self):
        cases = {
            "Movie.2020.1080p.BluRay.x264-YTS": [],
            "Movie 2020 1080p WEB-DL Tamil": ["tamil"],
            "Movie [Hin-Eng] 1080p": ["hindi", "english"],
            "Movie 1080p Multi Audio 🇬🇧 / 🇮🇳": ["english", "hindi"],
            "Movie 1080p HINDI": ["hindi"],
            "Movie.2020.MULTi.VOSTFR.1080p": ["french"],
            # Lower-case three-letter words are not language codes.
            "The Ben Affleck Collection 720p": [],
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(ml.stream_audio_languages({"title": title}), expected)

    def test_reads_description_and_filename_hint(self):
        stream = {"name": "Torrentio\n1080p", "description": "Movie 💾 2 GB\nTelugu",
                  "behaviorHints": {"filename": "movie.mkv"}}
        self.assertEqual(ml.stream_audio_languages(stream), ["telugu"])

    def test_score_orders_preferred_unlabelled_later_foreign(self):
        sets = ml._build_language_rank_sets(["en", "hi"])
        english = ml.stream_language_score({"title": "Movie 720p English"}, sets)
        unlabelled = ml.stream_language_score({"title": "Movie 1080p BluRay"}, sets)
        hindi = ml.stream_language_score({"title": "Movie 1080p Hindi"}, sets)
        tamil = ml.stream_language_score({"title": "Movie 1080p Tamil"}, sets)
        self.assertGreater(english, unlabelled)
        self.assertGreater(unlabelled, hindi)
        self.assertGreater(hindi, tamil)

    def test_no_preference_leaves_order_alone(self):
        with mock.patch.object(ml, "get_user_preferred_audio_languages", return_value=""):
            ml._pref_audio_cache[:] = [0.0, None]
            self.assertEqual(ml.stream_language_score({"title": "Movie Tamil"}), 0)
            self.assertEqual(ml.stream_language_score({"title": "Movie English"}), 0)
        ml._pref_audio_cache[:] = [0.0, None]

    def test_sort_key_puts_preferred_language_above_resolution(self):
        from src import window_common
        streams = [
            {"title": "Movie 1080p Tamil", "quality": "1080p", "is_http": True, "url": "http://a/1"},
            {"title": "Movie 720p English", "quality": "720p", "is_http": True, "url": "http://a/2"},
        ]
        with mock.patch.object(ml, "get_user_preferred_audio_languages", return_value="en, hi"):
            ml._pref_audio_cache[:] = [0.0, None]
            best = sorted(streams, key=window_common.stream_sort_key_all, reverse=True)[0]
        ml._pref_audio_cache[:] = [0.0, None]
        self.assertEqual(best["url"], "http://a/2")


if __name__ == "__main__":
    unittest.main()
