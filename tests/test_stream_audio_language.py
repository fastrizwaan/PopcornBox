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
            {"title": "Peachify 1080p", "quality": "1080p", "is_http": True,
             "url": "http://a/peach", "addon_name": "Peachify", "addon_names": ["Peachify"]},
        ]
        with mock.patch.object(ml, "get_user_preferred_audio_languages", return_value="en, hi"), \
                mock.patch.object(app_prefs, "provider_priority", return_value=["Peachify"]):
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

    def test_preferred_language_lists_above_more_trusted_sources(self):
        """The list puts the first-choice language on top even when another
        stream comes from a more trusted (ID-based) source."""
        from src import window_common
        english_id = {"title": "Movie 1080p English", "quality": "1080p", "is_http": True,
                      "url": "http://a/en", "id_lookup": True, "catalog_backed": True}
        hindi_search = {"title": "Movie 720p Hindi", "quality": "720p", "is_http": True,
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
        stream = {"stream_title": "HDhub4u 1080p - Film • 🎧 Audio: Hindi, Tamil, Telugu • 📝 Subtitles: English"}
        self.assertEqual(ml.stream_audio_languages(stream), ["hindi", "tamil", "telugu"])
        self.assertEqual(ml.stream_audio_languages({"title": "Film 1080p Hindi | Subs: English, French"}), ["hindi"])


class SingleAudioTrackGuessTests(unittest.TestCase):
    def _guess(self, tracks, stream, details=None):
        return ml.guess_single_audio_language(tracks, stream, (details or {}).get("language"))

    def test_blank_mp4_english_on_spanish_title_shows_spanish(self):
        stream = {"title": "Peachify · Vidy Miami · 1080p", "is_http": True, "stream_type": "hls"}
        self.assertEqual(self._guess([{"type": "audio", "lang": "eng"}], stream, {"language": "Spanish"}), "Spanish")

    def test_english_kept_when_stream_says_english_or_title_is_english(self):
        stream = {"title": "Movie 1080p English", "is_http": True}
        self.assertEqual(self._guess([{"lang": "eng"}], stream, {"language": "Spanish"}), "english")
        self.assertEqual(self._guess([{"lang": "eng"}], {"title": "x", "is_http": True}, {"language": "English"}), "")

    def test_torrent_tags_trusted(self):
        stream = {"title": "Movie 1080p", "is_torrent": True}
        self.assertEqual(self._guess([{"lang": "eng"}], stream, {"language": "Spanish"}), "")

    def test_real_english_tag_kept_when_video_is_not_english(self):
        # NetMirror's "Gajab Raat 1080p | Hindi" file: mpv shows video with
        # no language (und) and audio "eng": a real tag, the audio is English.
        stream = {"title": "Gajab Raat 1080p | Hindi | 1.76 GB", "is_http": True}
        video = [{"type": "video", "lang": None}]
        self.assertEqual(ml.guess_single_audio_language([{"lang": "eng"}], stream, "Hindi", video), "")
        # A blank MP4 field reads "eng" on every track: still relabelled
        # (DNK on Vidy Miami, a Telugu film).
        hls = {"title": "Peachify · Vidy Miami · 1080p", "is_http": True, "stream_type": "hls"}
        self.assertEqual(ml.guess_single_audio_language(
            [{"lang": "eng"}], hls, "te", [{"type": "video", "lang": "eng"}]), "te")

    def test_untagged_track_uses_stream_language(self):
        self.assertEqual(self._guess([{"lang": ""}], {"title": "Show S01E01 Hindi"}), "hindi")
        self.assertEqual(self._guess([{"lang": ""}, {"lang": ""}], {"title": "Show Hindi"}), "")


class PlayerTitleLanguageTests(unittest.TestCase):
    """The player reads the title language from the details page, else TMDB."""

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

    def _player(self, details=None, stub=None, item=None):
        import sys
        from types import SimpleNamespace
        sys.modules.setdefault("mpv", mock.MagicMock())
        from src.window_player_ui import PlayerUiMixin

        class _Player(PlayerUiMixin):
            pass

        player = _Player()
        page = SimpleNamespace(movie_details=details or {}, movie_stub=stub or {})
        player.details_box = SimpleNamespace(get_first_child=lambda: page)
        player._current_playing_item = item or {"imdb_id": "tt43738410", "type": "movie"}
        player.stream_queue = [{"title": "Peachify · Vidy Miami · 1080p", "is_http": True, "stream_type": "hls"}]
        player.stream_queue_index = 0
        return player

    def test_details_page_language_relabels_blank_english_track(self):
        player = self._player(details={"language": "Telugu, Hindi"})
        self.assertEqual(player._guess_single_audio_language([{"id": 1, "lang": "eng"}]), "Telugu")

    def test_tmdb_original_language_when_details_have_none(self):
        player = self._player(details={"tmdb_id": "1641520"})
        player._update_track_menus = mock.MagicMock()
        player.mpv = mock.MagicMock(track_list=[{"id": 1, "type": "audio", "lang": "eng"}])
        done = __import__("threading").Event()

        def fake_lookup(item_id, media_type="movie", tmdb_id=None):
            done.set()
            return "te"

        with mock.patch("src.tmdb_helper.original_language_for", side_effect=fake_lookup) as lookup, \
             mock.patch("src.window_player_ui.GLib.idle_add", side_effect=lambda fn, *a: fn(*a)):
            self.assertEqual(player._guess_single_audio_language([{"id": 1, "lang": "eng"}]), "")
            self.assertTrue(done.wait(5))
            for _ in range(50):
                if player._update_track_menus.called:
                    break
                __import__("time").sleep(0.02)
            self.assertEqual(lookup.call_args.args[:2], ("tt43738410", "movie"))
            self.assertEqual(lookup.call_args.args[2], "1641520")
            player._update_track_menus.assert_called_once()
            # Known now: the menu labels the track Telugu, without asking again.
            self.assertEqual(player._guess_single_audio_language([{"id": 1, "lang": "eng"}]), "te")
            self.assertEqual(lookup.call_count, 1)


if __name__ == "__main__":
    unittest.main()
