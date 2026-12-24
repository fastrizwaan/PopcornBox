import unittest
from unittest import mock

from src import media_languages as ml


class StreamAudioLanguageTests(unittest.TestCase):
    def test_detects_names_codes_pairs_and_flags(self):
        cases = {
            "Movie.2020.1080p.BluRay.x264-QTX": [],
            "Movie 2020 1080p WEB-DL Tamil": ["tamil"],
            "Movie [Hin-Eng] 1080p": ["hindi", "english"],
            "Movie 1080p Multi Audio 🇬🇧 / 🇮🇳": ["english", "hindi"],
            "Movie 1080p HINDI": ["hindi"],
            "Movie.2020.MULTi.VOSTFR.1080p": ["french"],
            # SampleHub names the audio in each language's own script.
            "Show S01E01\n1080p? | HLS | 🔊 हिन्दी, తెలుగు": ["hindi", "telugu"],
            "Película 1080p Español Latino": ["spanish"],
            "Фильм 1080p Русский": ["russian"],
            # Lower-case three-letter words are not language codes.
            "The Ben Affleck Collection 720p": [],
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(ml.stream_audio_languages({"title": title}), expected)

    def test_unlabelled_link_of_a_dubbing_site(self):
        site = ml.dubbing_site_language("es-MX")
        self.assertEqual(site, "spanish")
        self.assertEqual([ml.dubbing_site_language(c) for c in ("en", "hi", "id", "", None)], [""] * 5)
        link = {"title": "Movie (2026) 1080p | Server", "site_audio_language": site}
        self.assertEqual(ml.stream_audio_languages(link), ["spanish"])
        self.assertEqual(ml.stream_audio_filter_keys(link, "en"), ["spanish"])
        self.assertFalse(ml.stream_matches_audio_filter(link, "english", "en"))
        sets = ml._build_language_rank_sets(["en"])
        self.assertGreater(ml.stream_language_score({"title": "Movie 480p"}, sets, "en"),
                           ml.stream_language_score(link, sets, "en"))
        # What the link itself says comes first.
        self.assertEqual(ml.stream_audio_languages(dict(link, name="English")), ["english"])
        self.assertEqual(ml.stream_audio_languages(dict(link, name="Subtitulado")), [])

    def test_reads_description_and_filename_hint(self):
        stream = {"name": "Torrentflow\n1080p", "description": "Movie 💾 2 GB\nTelugu",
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

    def test_unlabelled_stream_takes_the_title_language(self):
        sets = ml._build_language_rank_sets(["en", "hi"])
        dual = ml.stream_language_score({"title": "Up 480p Audio: Hindi, English"}, sets)
        # An English film's unlabelled link is English: as good as the dual-audio one.
        self.assertEqual(ml.stream_language_score({"title": "Up 1080p"}, sets, title_language="en"), dual)
        # A Hindi film's unlabelled link ranks as the second choice, Hindi.
        hindi = ml.stream_language_score({"title": "Film 1080p Hindi"}, sets)
        self.assertEqual(ml.stream_language_score({"title": "Film 1080p"}, sets, title_language="hi"), hindi)
        # A title language the user did not choose keeps the unlabelled score.
        unlabelled = ml.stream_language_score({"title": "Film 1080p"}, sets)
        self.assertEqual(ml.stream_language_score({"title": "Film 1080p"}, sets, title_language="ko"), unlabelled)

    def test_provider_priority_decides_between_equal_language_streams(self):
        from src import window_common, app_prefs
        streams = [
            {"title": "Up 480p Audio: Hindi, English", "quality": "480p", "is_http": True,
             "url": "http://a/bridge", "addon_name": "Bridge", "addon_names": ["Bridge"]},
            {"title": "SampleHub 1080p", "quality": "1080p", "is_http": True,
             "url": "http://a/peach", "addon_name": "SampleHub", "addon_names": ["SampleHub"]},
        ]
        with mock.patch.object(ml, "get_user_preferred_audio_languages", return_value="en, hi"), \
                mock.patch.object(app_prefs, "provider_priority", return_value=["SampleHub"]):
            ml._pref_audio_cache[:] = [0.0, None]
            best = max(streams, key=lambda t: window_common.stream_sort_key_all(t, title_lang="en"))
        ml._pref_audio_cache[:] = [0.0, None]
        self.assertEqual(best["url"], "http://a/peach")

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

    def test_resolution_before_the_order_of_the_chosen_languages(self):
        """"hi, en" with 1080p first: Hindi 1080p, English 1080p, Hindi
        720p, English 720p; other languages after all of them."""
        from src import window_common
        def s(lang, q):
            return {"title": f"Movie {q} {lang}", "quality": q, "is_http": True, "url": f"http://a/{lang}{q}"}
        streams = [s("Tamil", "1080p"), s("English", "720p"), s("Hindi", "720p"),
                   s("English", "1080p"), s("Hindi", "1080p")]
        with mock.patch.object(ml, "get_user_preferred_audio_languages", return_value="hi, en"):
            ml._pref_audio_cache[:] = [0.0, None]
            ranked = sorted(streams, key=window_common.stream_sort_key_all, reverse=True)
        ml._pref_audio_cache[:] = [0.0, None]
        self.assertEqual([r["url"] for r in ranked], [
            "http://a/Hindi1080p", "http://a/English1080p", "http://a/Hindi720p",
            "http://a/English720p", "http://a/Tamil1080p"])

    def test_dropdown_offers_all_chosen_languages_together(self):
        streams = [{"title": "Movie 1080p Hindi"}, {"title": "Movie 1080p English"},
                   {"title": "Movie 1080p Tamil"}]
        with mock.patch.object(ml, "get_user_preferred_audio_languages", return_value="hi, en"):
            ml._pref_audio_cache[:] = [0.0, None]
            keys = ml.audio_filter_options(streams)
            self.assertEqual(keys, [ml.MY_LANGUAGES, "hindi", "english", "tamil"])
            self.assertEqual(ml.default_audio_filter(keys), ml.MY_LANGUAGES)
            self.assertEqual(ml.audio_filter_label(ml.MY_LANGUAGES, "", keys), "Hindi, English")
            shown = [s["title"] for s in streams if ml.stream_matches_audio_filter(s, ml.MY_LANGUAGES)]
            self.assertEqual(shown, ["Movie 1080p Hindi", "Movie 1080p English"])
            # Only one of them found: no combined entry, that one opens.
            keys = ml.audio_filter_options(streams[1:])
            self.assertEqual(keys, ["english", "tamil"])
            self.assertEqual(ml.default_audio_filter(keys), "english")
        ml._pref_audio_cache[:] = [0.0, None]

    def test_same_resolution_follows_the_language_order_over_trust(self):
        """At one resolution, the first-choice language lists on top even
        when another stream comes from a more trusted (ID-based) source."""
        from src import window_common
        english_id = {"title": "Movie 1080p English", "quality": "1080p", "is_http": True,
                      "url": "http://a/en", "id_lookup": True, "catalog_backed": True}
        hindi_search = {"title": "Movie 1080p Hindi", "quality": "1080p", "is_http": True,
                        "url": "http://a/hi"}
        trailer = {"title": "Trailer Hindi", "ytId": "abc", "url": "https://youtube.com/watch?v=abc"}
        streams = [english_id, trailer, hindi_search]
        with mock.patch.object(ml, "get_user_preferred_audio_languages", return_value="hi, en"):
            ml._pref_audio_cache[:] = [0.0, None]
            ranked = sorted(streams, key=window_common.stream_sort_key_all, reverse=True)
        ml._pref_audio_cache[:] = [0.0, None]
        self.assertEqual([s["url"] for s in ranked[:2]], ["http://a/hi", "http://a/en"])
        with mock.patch.object(ml, "get_user_preferred_audio_languages", return_value=""):
            ml._pref_audio_cache[:] = [0.0, None]
            ranked = sorted([hindi_search, english_id], key=window_common.stream_sort_key_all, reverse=True)
        ml._pref_audio_cache[:] = [0.0, None]
        self.assertEqual(ranked[0]["url"], "http://a/en")

    def test_user_picked_stream_stays_on_top_whatever_its_resolution(self):
        from src import window_common
        picked_720 = {"title": "Movie 720p Hindi", "quality": "720p", "is_http": True, "url": "http://a/7"}
        best_1080 = {"title": "Movie 1080p", "quality": "1080p", "is_http": True, "url": "http://a/1"}
        saved = dict(picked_720, url="http://a/7?token=old-but-same-path-xxxxxx", user_picked=True)
        with mock.patch.object(ml, "get_user_preferred_audio_languages", return_value=""):
            ml._pref_audio_cache[:] = [0.0, None]
            key = lambda t, rem: window_common.stream_sort_key_all(t, rem_st=rem)
            top = max([best_1080, picked_720], key=lambda t: key(t, saved))
            self.assertIs(top, picked_720)
            auto = dict(saved)
            auto.pop("user_picked")
            top = max([best_1080, picked_720], key=lambda t: key(t, auto))
            self.assertIs(top, best_1080)
        ml._pref_audio_cache[:] = [0.0, None]


class TmdbOriginalLanguageTests(unittest.TestCase):
    def test_spoken_language_beats_wrong_original_language(self):
        from src.tmdb_helper import tmdb_original_language
        # TMDB's entry for "Guardián de mi vida" (tv/320315).
        data = {"original_language": "en", "languages": ["es"],
                "spoken_languages": [{"iso_639_1": "es", "english_name": "Spanish"}]}
        self.assertEqual(tmdb_original_language(data), "es")

    def test_original_language_kept_when_spoken(self):
        from src.tmdb_helper import tmdb_original_language
        data = {"original_language": "en",
                "spoken_languages": [{"iso_639_1": "en"}, {"iso_639_1": "fr"}]}
        self.assertEqual(tmdb_original_language(data), "en")
        self.assertEqual(tmdb_original_language({"original_language": "hi"}), "hi")

    def test_correction_filters_catalog_results(self):
        from src import tmdb_helper
        data = {"id": 320315, "name": "Guardián de mi vida", "first_air_date": "2026-01-01",
                "original_language": "en", "languages": ["es"],
                "spoken_languages": [{"iso_639_1": "es"}], "external_ids": {"imdb_id": "tt40588829"}}
        self.assertEqual(tmdb_helper.tmdb_original_language(data), "es")
        items = [
            {"id": "tmdb:320315", "type": "series", "language": "English", "original_language": "en"},
            {"id": "tmdb:1", "type": "series", "language": "English", "original_language": "en"},
            # A movie with the same number is a different title.
            {"id": "tmdb:320315", "type": "movie", "language": "English", "original_language": "en"},
        ]
        kept = tmdb_helper._apply_language_fixes([dict(i) for i in items], "en")
        self.assertEqual([(i["id"], i["type"]) for i in kept],
                         [("tmdb:1", "series"), ("tmdb:320315", "movie")])
        fixed = tmdb_helper._apply_language_fixes([dict(items[0])])
        self.assertEqual((fixed[0]["original_language"], fixed[0]["language"]), ("es", "Spanish"))


class SubtitleListIsNotAudioTests(unittest.TestCase):
    def test_subtitle_languages_are_not_audio_languages(self):
        stream = {"stream_title": "HDVault4u 1080p - Film • 🎧 Audio: Hindi, Tamil, Telugu • 📝 Subtitles: English"}
        self.assertEqual(ml.stream_audio_languages(stream), ["hindi", "tamil", "telugu"])
        self.assertEqual(ml.stream_audio_languages({"title": "Film 1080p Hindi | Subs: English, French"}), ["hindi"])


class SingleAudioTrackGuessTests(unittest.TestCase):
    HLS = {"title": "SampleHub · Vidy Miami · 1080p", "is_http": True, "stream_type": "hls"}
    ENG_VIDEO = [{"type": "video", "lang": "eng"}]

    def _guess(self, tracks, stream, video=None):
        return ml.guess_single_audio_language(tracks, stream, video)

    def test_blank_mp4_english_field_shows_original(self):
        # A blank MP4 field reads "eng" on every track (DNK, a Telugu film):
        # "Original", not a language looked up on TMDB.
        self.assertEqual(self._guess([{"lang": "eng"}], self.HLS, self.ENG_VIDEO), ml.ORIGINAL_AUDIO)

    def test_blank_mp4_english_field_uses_stream_language(self):
        stream = {"title": "Movie 1080p | Hindi", "is_http": True}
        self.assertEqual(self._guess([{"lang": "eng"}], stream, self.ENG_VIDEO), "hindi")
        stream = {"title": "Movie 1080p English", "is_http": True}
        self.assertEqual(self._guess([{"lang": "eng"}], stream, self.ENG_VIDEO), "")

    def test_torrent_tags_trusted(self):
        stream = {"title": "Movie 1080p", "is_torrent": True}
        self.assertEqual(self._guess([{"lang": "eng"}], stream, self.ENG_VIDEO), "")

    def test_real_english_tag_kept_when_video_is_not_english(self):
        # NetGlass's English dub of "Gajab Raat": video "und", audio "eng".
        stream = {"title": "Gajab Raat 1080p | Hindi | 1.76 GB", "is_http": True}
        self.assertEqual(self._guess([{"lang": "eng"}], stream, [{"type": "video", "lang": None}]), "")
        self.assertEqual(self._guess([{"lang": "eng"}], self.HLS), "")

    def test_untagged_track(self):
        self.assertEqual(self._guess([{"lang": ""}], {"title": "Show S01E01 Hindi"}), "hindi")
        self.assertEqual(self._guess([{"lang": ""}], {"title": "Show S01E01"}), ml.ORIGINAL_AUDIO)
        self.assertEqual(self._guess([{"lang": "und"}], {"title": "Show S01E01"}), ml.ORIGINAL_AUDIO)
        self.assertEqual(self._guess([{"lang": ""}, {"lang": ""}], {"title": "Show Hindi"}), "")


class PlayerOriginalAudioLabelTests(unittest.TestCase):
    """The player labels an untagged audio track "Original"."""

    @classmethod
    def setUpClass(cls):
        # Importing the player UI loads window templates: register resources.
        import os, subprocess, tempfile
        from pathlib import Path
        cls._schema_dir = tempfile.TemporaryDirectory()
        schema = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
        if schema.exists():
            (Path(cls._schema_dir.name) / schema.name).write_text(schema.read_text())
            subprocess.run(["glib-compile-schemas", cls._schema_dir.name], check=True)
            os.environ["GSETTINGS_SCHEMA_DIR"] = cls._schema_dir.name
        from gi.repository import Gio
        res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
        if res_file.exists():
            try:
                Gio.resources_register(Gio.Resource.load(str(res_file)))
            except Exception:
                pass

    @classmethod
    def tearDownClass(cls):
        cls._schema_dir.cleanup()

    def test_original_label(self):
        import sys
        sys.modules.setdefault("mpv", mock.MagicMock())
        from src.window_player_ui import PlayerUiMixin

        class _Player(PlayerUiMixin):
            pass

        player = _Player()
        player.stream_queue = [{"title": "Film 1080p", "is_http": True, "stream_type": "hls"}]
        player.stream_queue_index = 0
        track = {"id": 1, "type": "audio", "lang": "eng", "codec": "aac", "audio-channels": 2}
        guessed = player._guess_single_audio_language([track], [{"type": "video", "lang": "eng"}])
        self.assertEqual(guessed, "original")
        self.assertEqual(player._format_audio_label(track, 1, guessed), "Original (Stereo AAC)")


if __name__ == "__main__":
    unittest.main()
