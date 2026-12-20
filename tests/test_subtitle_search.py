import unittest
import sys
import tempfile
import os
import subprocess
import time
from pathlib import Path
from unittest.mock import patch, MagicMock
sys.modules["mpv"] = MagicMock()

schema_temp_dir = tempfile.TemporaryDirectory()
schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if schema_path.exists():
    dest = Path(schema_temp_dir.name) / "io.github.fastrizwaan.PopcornBox.gschema.xml"
    dest.write_text(schema_path.read_text())
    subprocess.run(["glib-compile-schemas", schema_temp_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = schema_temp_dir.name

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Gio, GLib

res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if res_file.exists():
    try:
        res = Gio.Resource.load(str(res_file))
        Gio.resources_register(res)
    except Exception:
        pass

import json
import io
import copy

from src import api
from src.subtitle_search_dialog import SubtitleSearchDialog, SUPPORTED_LANGUAGES


def _opensubtitles_addon(enabled=True):
    from src import database
    addon = copy.deepcopy(next(a for a in database.DEFAULT_ADDONS
                               if a["id"] == "org.stremio.opensubtitlesv3"))
    addon["enabled"] = enabled
    return addon


class TestSubtitleSearch(unittest.TestCase):

    def setUp(self):
        # Subtitles now come only from enabled addons; pin the addon list so
        # the tests never read the user's own data.json.
        patcher = patch("src.api.database.get_addons", return_value=[_opensubtitles_addon()])
        self.mock_get_addons = patcher.start()
        self.addCleanup(patcher.stop)
        online = patch("src.api.is_addon_online", return_value=True)
        online.start()
        self.addCleanup(online.stop)

    def test_get_language_name(self):
        self.assertEqual(api.get_language_name("eng"), "English")
        self.assertEqual(api.get_language_name("en"), "English")
        self.assertEqual(api.get_language_name("spa"), "Spanish")
        self.assertEqual(api.get_language_name("es"), "Spanish")
        self.assertEqual(api.get_language_name("pob"), "Portuguese (BR)")
        self.assertEqual(api.get_language_name("pt-br"), "Portuguese (BR)")
        self.assertEqual(api.get_language_name("hin"), "Hindi")
        self.assertEqual(api.get_language_name("ara"), "Arabic")
        self.assertEqual(api.get_language_name("fra"), "French")
        self.assertEqual(api.get_language_name("cze"), "Czech")
        self.assertEqual(api.get_language_name("xyz123"), "XYZ123")
        self.assertEqual(api.get_language_name(""), "")

    @patch("src.api._get_cached_request")
    def test_search_subtitles_movie(self, mock_cached_request):
        sample_response = {
            "subtitles": [
                {
                    "id": "1001",
                    "url": "https://subs.strem.io/file1.srt",
                    "lang": "eng",
                    "subtitleFileName": "Inception.2010.1080p.srt",
                    "movieReleaseName": "Inception 2010 BluRay",
                    "fpsMilli": 23976,
                    "format": "SRT"
                },
                {
                    "id": "1002",
                    "url": "https://subs.strem.io/file2.srt",
                    "lang": "spa",
                    "subtitleFileName": "Inception.Spanish.srt",
                    "movieReleaseName": "Inception Spanish",
                    "fpsMilli": 24000,
                    "format": "SRT"
                },
                # Duplicate url to test deduplication
                {
                    "id": "1003",
                    "url": "https://subs.strem.io/file1.srt",
                    "lang": "eng",
                    "subtitleFileName": "Inception.Duplicate.srt",
                }
            ]
        }

        mock_cached_request.return_value = sample_response

        results = api.search_subtitles_online(
            query="Inception",
            imdb_id="tt1375666",
            media_type="movie"
        )

        self.assertEqual(len(results), 2)
        r0 = results[0]
        self.assertEqual(r0["lang"], "eng")
        self.assertEqual(r0["lang_name"], "English")
        self.assertEqual(r0["file_name"], "Inception.2010.1080p.srt")
        self.assertEqual(r0["release_name"], "Inception 2010 BluRay")
        self.assertEqual(r0["fps"], "23.976 fps")

        r1 = results[1]
        self.assertEqual(r1["lang"], "spa")
        self.assertEqual(r1["lang_name"], "Spanish")

    @patch("src.api._get_cached_request")
    def test_search_subtitles_series_and_cinemeta_resolution(self, mock_cached_request):
        cinemeta_response = {
            "metas": [
                {
                    "id": "tt0903747",
                    "name": "Breaking Bad",
                    "type": "series"
                }
            ]
        }
        subtitles_response = {
            "subtitles": [
                {
                    "id": "2001",
                    "url": "https://subs.strem.io/bb_s1e1.srt",
                    "lang": "eng",
                    "subtitleFileName": "Breaking.Bad.S01E01.srt",
                    "movieReleaseName": "Breaking Bad S01E01 Pilot",
                    "fpsMilli": 23976
                }
            ]
        }

        def cached_request_side_effect(url, *args, **kwargs):
            if "cinemeta" in url:
                return cinemeta_response
            self.assertIn("series/tt0903747:1:1.json", url)
            return subtitles_response

        mock_cached_request.side_effect = cached_request_side_effect

        results = api.search_subtitles_online(
            query="Breaking Bad",
            imdb_id=None,
            media_type="series",
            season=1,
            episode=1
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["file_name"], "Breaking.Bad.S01E01.srt")
        self.assertEqual(results[0]["lang_name"], "English")

    def test_opensubtitles_is_a_default_addon_enabled(self):
        from src import database
        addon = next(a for a in database.DEFAULT_ADDONS if a["id"] == "org.stremio.opensubtitlesv3")
        self.assertTrue(addon["enabled"])
        self.assertEqual(addon["manifest_url"], "https://opensubtitles-v3.strem.io/manifest.json")
        self.assertTrue(api.has_subtitles_resource(addon, media_type="movie", item_id="tt1375666"))

    @patch("src.api._get_cached_request")
    def test_search_queries_enabled_opensubtitles_addon(self, mock_cached_request):
        mock_cached_request.return_value = {"subtitles": []}
        api.search_subtitles_online(query="Inception", imdb_id="tt1375666", media_type="movie")
        urls = {c.args[0] for c in mock_cached_request.call_args_list}
        self.assertEqual(urls, {
            "https://opensubtitles-v3.strem.io/subtitles/movie/tt1375666.json",
            "https://subtitles.strem.io/subtitles/movie/tt1375666.json",
            "https://opensubtitles.strem.io/subtitles/movie/tt1375666.json",
        })

    @patch("src.api._get_cached_request")
    def test_search_skips_opensubtitles_when_disabled(self, mock_cached_request):
        self.mock_get_addons.return_value = [_opensubtitles_addon(enabled=False)]
        mock_cached_request.return_value = {"subtitles": [{"id": "1", "url": "https://x/1.srt", "lang": "eng"}]}
        results = api.search_subtitles_online(query="Inception", imdb_id="tt1375666", media_type="movie")
        self.assertEqual(results, [])
        mock_cached_request.assert_not_called()
        self.assertFalse(api.has_subtitle_addons())

    @patch("src.api.urllib.request.urlopen")
    @patch("src.api.database.get_cached_subtitles", return_value=None)
    @patch("src.api.resolve_to_imdb_id", return_value="tt1375666")
    def test_get_subtitles_skips_opensubtitles_when_disabled(self, _resolve, _cached, mock_urlopen):
        self.mock_get_addons.return_value = [_opensubtitles_addon(enabled=False)]
        self.assertEqual(api.get_subtitles("tt1375666", "movie"), [])
        mock_urlopen.assert_not_called()

    def test_subtitle_cache_key_follows_enabled_sources(self):
        keys = []

        def remember_key(key, max_age_hours=24):
            keys.append(key)
            return None

        with patch("src.api.database.get_cached_subtitles", side_effect=remember_key), \
             patch("src.api.resolve_to_imdb_id", return_value="tt1375666"), \
             patch("src.api.urllib.request.urlopen", side_effect=OSError("offline")):
            api.get_subtitles("tt1375666", "movie")
            self.mock_get_addons.return_value = [_opensubtitles_addon(enabled=False)]
            api.get_subtitles("tt1375666", "movie")
        self.assertEqual(len(keys), 2)
        self.assertNotEqual(keys[0], keys[1])

    def test_dialog_explains_when_no_subtitle_addon_enabled(self):
        dialog = SubtitleSearchDialog(window=MagicMock(), title="", imdb_id=None, media_type="movie")
        dialog._set_empty_reason(False)
        self.assertEqual(dialog.empty_page.get_title(), "No Subtitle Addons Enabled")
        dialog._set_empty_reason(True)
        self.assertEqual(dialog.empty_page.get_title(), "No Subtitles Found")

    def test_subtitle_dialog_filter(self):
        # Test client-side filtering logic
        mock_win = MagicMock()
        dialog = SubtitleSearchDialog(
            window=mock_win,
            title="Test Movie",
            imdb_id="tt1234567",
            media_type="movie"
        )

        test_data = [
            {"id": "1", "url": "http://sub1", "lang": "eng", "lang_name": "English", "release_name": "Release 1", "file_name": "1.srt", "source": "OpenSubtitles", "fps": "", "format": "SRT"},
            {"id": "2", "url": "http://sub2", "lang": "spa", "lang_name": "Spanish", "release_name": "Release 2", "file_name": "2.srt", "source": "OpenSubtitles", "fps": "", "format": "SRT"},
            {"id": "3", "url": "http://sub3", "lang": "fre", "lang_name": "French", "release_name": "Release 3", "file_name": "3.srt", "source": "OpenSubtitles", "fps": "", "format": "SRT"},
        ]
        dialog._all_subtitles = test_data

        # 1. Filter: All Languages (index 0)
        dialog.lang_dropdown.set_selected(0)
        dialog._apply_filter()
        self.assertEqual(dialog.stack.get_visible_child_name(), "results")
        self.assertIn("3 subtitle(s)", dialog.lbl_count.get_text())

        # 2. Filter: English (index 1)
        dialog.lang_dropdown.set_selected(1)
        dialog._apply_filter()
        self.assertEqual(dialog.stack.get_visible_child_name(), "results")
        self.assertIn("1 subtitle(s)", dialog.lbl_count.get_text())
        self.assertIn("English", dialog.lbl_count.get_text())

        # 3. Filter: German (index 4) -> 0 results
        dialog.lang_dropdown.set_selected(4)
        dialog._apply_filter()
        self.assertEqual(dialog.stack.get_visible_child_name(), "empty")
        self.assertEqual(dialog.lbl_count.get_text(), "0 subtitles found")

    def test_window_track_menus_has_search_subtitle(self):
        from src.window import PopcornBoxWindow
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio

        mock_win = MagicMock(spec=PopcornBoxWindow)
        mock_win.subtitles_menu = Gio.Menu()
        mock_win.audio_tracks_menu = Gio.Menu()
        mock_win.video_tracks_menu = Gio.Menu()
        mock_win.video_tracks_menu_btn = MagicMock()
        mock_win.subtitles_menu_btn = MagicMock()
        mock_win.audio_tracks_menu_btn = MagicMock()

        # Run _update_track_menus unbound on mock_win
        PopcornBoxWindow._update_track_menus(mock_win, [])

        # The first section holds the two actions
        section = mock_win.subtitles_menu.get_item_link(0, Gio.MENU_LINK_SECTION)
        items = [(section.get_item_attribute_value(i, Gio.MENU_ATTRIBUTE_LABEL).get_string(),
                  section.get_item_attribute_value(i, Gio.MENU_ATTRIBUTE_ACTION).get_string())
                 for i in range(section.get_n_items())]
        self.assertEqual(items, [("Add Subtitle Track", "win.add-sub-tracks"),
                                 ("Search Subtitle", "win.search-subtitles")])

    def test_is_sdh_track(self):
        # Explicit SDH / CC / Hearing Impaired titles & flags
        self.assertTrue(api.is_sdh_track({"title": "English [SDH]"}))
        self.assertTrue(api.is_sdh_track({"title": "English (SDH)"}))
        self.assertTrue(api.is_sdh_track({"title": "SDH"}))
        self.assertTrue(api.is_sdh_track({"title": "English [CC]"}))
        self.assertTrue(api.is_sdh_track({"title": "English (CC)"}))
        self.assertTrue(api.is_sdh_track({"title": "English [HI]"}))
        self.assertTrue(api.is_sdh_track({"title": "English (Hearing Impaired)"}))
        self.assertTrue(api.is_sdh_track({"title": "Closed Captions"}))
        self.assertTrue(api.is_sdh_track({"hearing-impaired": True}))
        self.assertTrue(api.is_sdh_track({"hearing_impaired": True}))
        self.assertTrue(api.is_sdh_track({"subtitleFileName": "Movie.2024.SDH.srt"}))
        self.assertTrue(api.is_sdh_track({"lang": "en-sdh"}))

        # Non-SDH titles
        self.assertFalse(api.is_sdh_track({"title": "English"}))
        self.assertFalse(api.is_sdh_track({"title": "Spanish"}))
        self.assertFalse(api.is_sdh_track({"title": "Director Commentary"}))
        self.assertFalse(api.is_sdh_track({"title": "Signs & Songs"}))

    def test_find_best_subtitle_track_prefers_dialogue_over_sdh(self):
        tracks = [
            {"type": "sub", "id": 1, "lang": "eng", "title": "English (Standard)", "external": False},
            {"type": "sub", "id": 2, "lang": "eng", "title": "English [SDH]", "external": False},
        ]
        best = api.find_best_subtitle_track(tracks, preferred_langs=["en"], only_embedded=True)
        self.assertIsNotNone(best)
        self.assertEqual(best["id"], 1)

    def test_find_best_subtitle_track_language_order(self):
        tracks = [
            {"type": "sub", "id": 1, "lang": "eng", "title": "English [SDH]", "external": False},
            {"type": "sub", "id": 2, "lang": "spa", "title": "Spanish [SDH]", "external": False},
        ]
        # Spanish is 1st preference -> should pick Spanish SDH
        best_spa = api.find_best_subtitle_track(tracks, preferred_langs=["es", "en"], only_embedded=True)
        self.assertEqual(best_spa["id"], 2)

        # English is 1st preference -> should pick English SDH
        best_eng = api.find_best_subtitle_track(tracks, preferred_langs=["en", "es"], only_embedded=True)
        self.assertEqual(best_eng["id"], 1)

    def test_find_best_subtitle_track_only_embedded(self):
        tracks = [
            {"type": "sub", "id": 1, "lang": "eng", "title": "External English [SDH]", "external": True},
        ]
        best = api.find_best_subtitle_track(tracks, preferred_langs=["en"], only_embedded=True)
        self.assertIsNone(best)

        # When only_embedded is False, external is allowed
        best_ext = api.find_best_subtitle_track(tracks, preferred_langs=["en"], only_embedded=False)
        self.assertIsNotNone(best_ext)
        self.assertEqual(best_ext["id"], 1)

    def test_has_embedded_subtitles(self):
        self.assertFalse(api.has_embedded_subtitles([]))
        self.assertFalse(api.has_embedded_subtitles([
            {"type": "audio", "id": 1, "external": False},
            {"type": "sub", "id": 2, "external": True},
        ]))
        self.assertTrue(api.has_embedded_subtitles([
            {"type": "audio", "id": 1, "external": False},
            {"type": "sub", "id": 2, "external": False},
        ]))

    def test_smart_subtitles_skips_download_when_embedded_present(self):
        from src.window import PopcornBoxWindow
        mock_win = MagicMock(spec=PopcornBoxWindow)
        mock_win._is_playing_trailer.return_value = False
        mock_win._get_saved_subtitle_preference.return_value = None
        mock_win._get_saved_external_subtitle.return_value = None
        mock_win._subtitles_configured_for_file = False
        mock_win._pending_subtitle_request = {
            "imdb_id": "tt1234567",
            "media_type": "movie",
            "season": None,
            "episode": None,
            "stream_subtitles": None,
            "stream_title": "Test Movie"
        }
        mock_win.mpv = MagicMock()
        mock_win.mpv.idle_active = False
        mock_win.mpv.track_list = [
            {"type": "video", "id": 1, "external": False},
            {"type": "audio", "id": 2, "external": False},
            {"type": "sub", "id": 3, "lang": "eng", "title": "English", "external": False},
            {"type": "sub", "id": 4, "lang": "eng", "title": "English [SDH]", "external": False},
        ]

        # Call _check_and_configure_subtitles unbound
        PopcornBoxWindow._check_and_configure_subtitles(mock_win)

        # The dialogue track is preferred over the SDH one
        self.assertEqual(mock_win.mpv.sid, 3)
        self.assertTrue(mock_win._subtitles_configured_for_file)
        self.assertIsNone(mock_win._pending_subtitle_request)
        # Verify fetch_and_add_subtitles was NOT called!
        mock_win.fetch_and_add_subtitles.assert_not_called()

    def test_smart_subtitles_downloads_when_no_embedded_present(self):
        from src.window import PopcornBoxWindow
        mock_win = MagicMock(spec=PopcornBoxWindow)
        mock_win._is_playing_trailer.return_value = False
        mock_win._get_saved_subtitle_preference.return_value = None
        mock_win._get_saved_external_subtitle.return_value = None
        mock_win._subtitles_configured_for_file = False
        mock_win._pending_subtitle_request = {
            "imdb_id": "tt1234567",
            "media_type": "movie",
            "season": None,
            "episode": None,
            "stream_subtitles": None,
            "stream_title": "Test Movie"
        }
        mock_win.mpv = MagicMock()
        mock_win.mpv.idle_active = False
        # Media has NO embedded subtitle tracks
        mock_win.mpv.track_list = [
            {"type": "video", "id": 1, "external": False},
            {"type": "audio", "id": 2, "external": False},
        ]

        # Call _check_and_configure_subtitles unbound
        PopcornBoxWindow._check_and_configure_subtitles(mock_win)

        # Verify fetch_and_add_subtitles WAS called with pending request!
        mock_win.fetch_and_add_subtitles.assert_called_once_with(
            imdb_id="tt1234567",
            media_type="movie",
            season=None,
            episode=None,
            stream_subtitles=None,
            stream_title="Test Movie"
        )
        self.assertIsNone(mock_win._pending_subtitle_request)

    def test_track_list_observer_auto_selects_dialogue_and_clears_pending_download(self):
        from src.window import PopcornBoxWindow
        mock_win = MagicMock(spec=PopcornBoxWindow)
        mock_win._is_playing_trailer.return_value = False
        mock_win._get_saved_subtitle_preference.return_value = None
        mock_win._get_saved_external_subtitle.return_value = None
        mock_win._subtitles_configured_for_file = False
        mock_win._pending_subtitle_request = {
            "imdb_id": "tt1234567",
            "media_type": "movie"
        }
        mock_win.mpv = MagicMock()
        mock_win.mpv.idle_active = False

        track_list = [
            {"type": "sub", "id": 1, "lang": "eng", "title": "English", "external": False},
            {"type": "sub", "id": 2, "lang": "eng", "title": "English [SDH]", "external": False},
        ]

        PopcornBoxWindow._on_track_list_for_subtitles(mock_win, track_list)

        self.assertEqual(mock_win.mpv.sid, 1)
        self.assertTrue(mock_win._subtitles_configured_for_file)
        mock_win._cancel_external_subtitle_fetch.assert_called_once_with()

    def test_smart_subtitles_falls_back_to_regular_when_no_sdh(self):
        from src.window import PopcornBoxWindow
        mock_win = MagicMock(spec=PopcornBoxWindow)
        mock_win._is_playing_trailer.return_value = False
        mock_win._get_saved_subtitle_preference.return_value = None
        mock_win._get_saved_external_subtitle.return_value = None
        mock_win._subtitles_configured_for_file = False
        mock_win._pending_subtitle_request = {
            "imdb_id": "tt1234567",
            "media_type": "movie"
        }
        mock_win.mpv = MagicMock()
        mock_win.mpv.idle_active = False
        # Media has regular English embedded subtitles, no SDH
        mock_win.mpv.track_list = [
            {"type": "sub", "id": 1, "lang": "eng", "title": "English", "external": False},
        ]

        PopcornBoxWindow._check_and_configure_subtitles(mock_win)

        self.assertEqual(mock_win.mpv.sid, 1)
        self.assertTrue(mock_win._subtitles_configured_for_file)
        self.assertIsNone(mock_win._pending_subtitle_request)
        mock_win.fetch_and_add_subtitles.assert_not_called()

    @patch("src.database.get_cached_subtitles")
    @patch("src.database.save_cached_subtitles")
    @patch("urllib.request.urlopen")
    def test_get_subtitles_ranks_dialogue_before_sdh(self, mock_urlopen, mock_save_cache, mock_get_cache):
        mock_get_cache.return_value = None
        sample_api_response = {
            "subtitles": [
                {
                    "id": "1",
                    "url": "http://sub-regular.srt",
                    "lang": "en",
                    "subtitleFileName": "Movie.2024.1080p.srt",
                },
                {
                    "id": "2",
                    "url": "http://sub-sdh.srt",
                    "lang": "en",
                    "subtitleFileName": "Movie.2024.1080p.SDH.srt",
                },
            ]
        }
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps(sample_api_response).encode("utf-8")
        mock_resp.headers = {}
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        subs = api.get_subtitles(imdb_id="tt9999999")
        self.assertGreaterEqual(len(subs), 2)
        self.assertEqual(subs[0]["id"], "1")
        self.assertNotIn("SDH", subs[0]["subtitleFileName"])

    @staticmethod
    def _subtitle_response(entries):
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({"subtitles": entries}).encode("utf-8")
        mock_resp.headers = {}
        mock_resp.__enter__.return_value = mock_resp
        return mock_resp

    @patch("src.database.get_addons", return_value=[_opensubtitles_addon()])
    @patch("src.database.save_cached_subtitles")
    @patch("src.database.get_cached_subtitles", return_value=None)
    @patch("src.api.get_user_preferred_languages", return_value="en")
    @patch("urllib.request.urlopen")
    def test_get_subtitles_keeps_only_preferred_language(self, mock_urlopen, mock_pref, mock_get_cache, mock_save_cache, mock_addons):
        mock_urlopen.return_value = self._subtitle_response([
            {"id": "b1", "url": "http://subs/b1.srt", "lang": "ben", "subtitleFileName": "Movie.Bengali.srt"},
            {"id": "e1", "url": "http://subs/e1.srt", "lang": "eng", "subtitleFileName": "Movie.en.srt"},
            {"id": "s1", "url": "http://subs/s1.srt", "lang": "spa", "subtitleFileName": "Movie.es.srt"},
            {"id": "e2", "url": "http://subs/e2.srt", "lang": "English"},
            {"id": "u1", "url": "http://subs/u1.srt", "lang": "", "title": "Bengali (Original Audio)"},
        ])

        subs = api.get_subtitles(imdb_id="tt9999998")

        # "ben" must not be treated as English by substring matching, and
        # language names must match the "en" preference.
        self.assertEqual([s["id"] for s in subs], ["e1", "e2"])
        self.assertIn("_en_", mock_save_cache.call_args.args[0])

    @patch("src.database.get_addons", return_value=[_opensubtitles_addon()])
    @patch("src.database.save_cached_subtitles")
    @patch("src.database.get_cached_subtitles", return_value=None)
    @patch("src.api.get_user_preferred_languages", return_value="en")
    @patch("urllib.request.urlopen")
    def test_get_subtitles_returns_nothing_when_preferred_language_missing(self, mock_urlopen, mock_pref, mock_get_cache, mock_save_cache, mock_addons):
        mock_urlopen.return_value = self._subtitle_response([
            {"id": "b1", "url": "http://subs/b1.srt", "lang": "ben"},
            {"id": "s1", "url": "http://subs/s1.srt", "lang": "spa"},
        ])

        subs = api.get_subtitles(imdb_id="tt9999997")

        # Showing no subtitles is better than selecting a language the user
        # did not ask for.
        self.assertEqual(subs, [])
        mock_save_cache.assert_not_called()

    @patch("src.database.get_addons", return_value=[_opensubtitles_addon()])
    @patch("src.database.save_cached_subtitles")
    @patch("src.database.get_cached_subtitles")
    @patch("src.api.get_user_preferred_languages", return_value="en")
    def test_get_subtitles_refilters_cached_mixed_languages(self, mock_pref, mock_get_cache, mock_save_cache, mock_addons):
        # Older builds cached unfiltered lists; they must be filtered on read.
        mock_get_cache.return_value = [
            {"id": "b1", "url": "http://subs/b1.srt", "lang": "ben"},
            {"id": "e1", "url": "http://subs/e1.srt", "lang": "eng"},
            {"id": "s1", "url": "http://subs/s1.srt", "lang": "spa"},
        ]

        subs = api.get_subtitles(imdb_id="tt9999996")

        self.assertEqual([s["id"] for s in subs], ["e1"])

    @patch("src.database.get_addons", return_value=[_opensubtitles_addon()])
    @patch("src.database.save_cached_subtitles")
    @patch("src.database.get_cached_subtitles", return_value=None)
    @patch("urllib.request.urlopen")
    def test_get_subtitles_cache_key_includes_language(self, mock_urlopen, mock_get_cache, mock_save_cache, mock_addons):
        mock_urlopen.return_value = self._subtitle_response([
            {"id": "e1", "url": "http://subs/e1.srt", "lang": "eng"},
        ])

        with patch("src.api.get_user_preferred_languages", return_value="en"):
            api.get_subtitles(imdb_id="tt9999995")
        with patch("src.api.get_user_preferred_languages", return_value="hi"):
            api.get_subtitles(imdb_id="tt9999995")

        keys = [call.args[0] for call in mock_get_cache.call_args_list]
        # The trailing part names the enabled subtitle sources.
        self.assertTrue(keys[0].startswith("subs_tt9999995_movie_None_None_en_"))
        self.assertTrue(keys[1].startswith("subs_tt9999995_movie_None_None_hi_"))

    def test_fetch_and_add_subtitles_selects_first_successful_download(self):
        from src.window import PopcornBoxWindow

        win = PopcornBoxWindow.__new__(PopcornBoxWindow)
        win.pending_subtitles = []
        win._subtitle_fetch_id = 0
        win._try_add_pending_subtitles = MagicMock()

        subs = [
            {"url": "http://subs/1.srt", "lang": "eng"},
            {"url": "http://subs/2.srt", "lang": "eng"},
        ]

        def download(url, filename):
            return None if url.endswith("1.srt") else "/tmp/pb_sub_2.srt"

        with patch("src.api.get_subtitles", return_value=subs), \
             patch("src.api.download_subtitle", side_effect=download), \
             patch("src.window.GLib.idle_add", side_effect=lambda fn, *a: fn()):
            win.fetch_and_add_subtitles("tt1234567", "movie", None, None)
            deadline = time.time() + 5
            while not win.pending_subtitles and time.time() < deadline:
                time.sleep(0.02)

        self.assertEqual(win.pending_subtitles, [("/tmp/pb_sub_2.srt", "eng", True)])


if __name__ == "__main__":
    unittest.main()


