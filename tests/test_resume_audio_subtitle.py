import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

_schema_dir = tempfile.TemporaryDirectory()
_schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if _schema_path.exists():
    _dest = Path(_schema_dir.name) / _schema_path.name
    _dest.write_text(_schema_path.read_text())
    subprocess.run(["glib-compile-schemas", _schema_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = _schema_dir.name

from gi.repository import Gio
res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if res_file.exists():
    try:
        res = Gio.Resource.load(str(res_file))
        Gio.resources_register(res)
    except Exception:
        pass

from src import database, window


class TestResumeAudioSubtitle(unittest.TestCase):
    def setUp(self):
        self.orig_read_db = database._read_db
        self.orig_write_db = database._write_db
        self.fake_db = {
            "continue_watching": [],
            "settings": {},
            "history": [],
        }
        database._read_db = lambda: self.fake_db
        database._write_db = lambda data: True

    def tearDown(self):
        database._read_db = self.orig_read_db
        database._write_db = self.orig_write_db

    def test_get_continue_watching_item_by_any_id(self):
        """Verify continue watching item is found by imdb_id, id, or alias_ids."""
        cw_item = {
            "id": "tmdb:12345",
            "imdb_id": "tt9876543",
            "alias_ids": ["alt:abc", "slug:the-movie"],
            "title": "The Movie",
            "position": 1500.0,
            "duration": 6000.0,
            "progress": 0.25,
            "audio_track_lang": "eng",
            "audio_track_title": "English 5.1",
            "sub_track_lang": "spa",
            "sub_visibility": "yes",
        }
        database.save_continue_watching(cw_item)

        # Lookup by tmdb id
        found1 = database.get_continue_watching_item("tmdb:12345")
        self.assertIsNotNone(found1)
        self.assertEqual(found1["position"], 1500.0)

        # Lookup by imdb id
        found2 = database.get_continue_watching_item("tt9876543")
        self.assertIsNotNone(found2)
        self.assertEqual(found2["title"], "The Movie")

        # Lookup by alias
        found3 = database.get_continue_watching_item("alt:abc")
        self.assertIsNotNone(found3)
        self.assertEqual(found3["position"], 1500.0)

        # Lookup with list of IDs
        found4 = database.get_continue_watching_item(["other:id", "slug:the-movie"])
        self.assertIsNotNone(found4)
        self.assertEqual(found4["position"], 1500.0)

    def test_save_continue_watching_protects_established_position(self):
        """An unseeked startup tick (< 5s) must not overwrite established progress (> 10s)."""
        cw_item = {
            "id": "tt11111",
            "title": "Test Film",
            "position": 1200.0,
            "duration": 5000.0,
            "progress": 0.24,
        }
        database.save_continue_watching(cw_item)

        # Simulated startup progress tick with unseeked position 0.1s
        stale_tick = {
            "id": "tt11111",
            "title": "Test Film",
            "position": 0.1,
            "duration": 5000.0,
            "progress": 0.00002,
        }
        database.save_continue_watching(stale_tick)

        item = database.get_continue_watching_item("tt11111")
        self.assertEqual(item["position"], 1200.0)
        self.assertEqual(item["progress"], 0.24)

        # Legitimate progress update beyond 10s or with force_reset
        advanced_tick = {
            "id": "tt11111",
            "title": "Test Film",
            "position": 1450.0,
            "duration": 5000.0,
            "progress": 0.29,
        }
        database.save_continue_watching(advanced_tick)
        item2 = database.get_continue_watching_item("tt11111")
        self.assertEqual(item2["position"], 1450.0)

    def test_audio_and_subtitle_preference_persistence(self):
        """Audio and subtitle preferences are retained in continue_watching and settings."""
        cw_item = {
            "id": "tt22222",
            "title": "Anime Show",
            "season": 1,
            "episode": 3,
            "position": 500.0,
            "duration": 1400.0,
            "progress": 0.35,
            "audio_track_id": 2,
            "audio_track_lang": "jpn",
            "audio_track_title": "Japanese Original",
            "sub_track_id": 4,
            "sub_track_lang": "eng",
            "sub_track_title": "English Full",
            "sub_visibility": "yes",
            "sub_disabled": False,
        }
        database.save_continue_watching(cw_item)

        item = database.get_continue_watching_item("tt22222")
        self.assertEqual(item.get("audio_track_lang"), "jpn")
        self.assertEqual(item.get("sub_track_lang"), "eng")
        self.assertEqual(item.get("sub_visibility"), "yes")

        # Update without explicit track fields preserves existing preferences
        update_tick = {
            "id": "tt22222",
            "title": "Anime Show",
            "season": 1,
            "episode": 3,
            "position": 600.0,
            "duration": 1400.0,
            "progress": 0.42,
        }
        database.save_continue_watching(update_tick)
        item_updated = database.get_continue_watching_item("tt22222")
        self.assertEqual(item_updated["position"], 600.0)
        self.assertEqual(item_updated.get("audio_track_lang"), "jpn")
        self.assertEqual(item_updated.get("sub_track_lang"), "eng")

    def test_restore_audio_and_subtitle_preferences(self):
        """_restore_audio_and_subtitle_preferences matches track list and applies aid / sid."""
        win = MagicMock()
        win._is_playing_trailer.return_value = False
        win.mpv.idle_active = False
        win.mpv.aid = 1
        win.mpv.sid = "no"
        win.mpv.__getitem__.side_effect = lambda k: "no" if k == "sub-visibility" else None
        win._current_playing_item = {
            "id": "tt33333",
            "audio_track_lang": "fra",
            "audio_track_title": "French Audio",
            "sub_track_lang": "eng",
            "sub_track_title": "English Subtitles",
            "sub_visibility": "yes",
            "sub_disabled": False,
        }

        # Mock track list from MPV
        track_list = [
            {"type": "video", "id": 1},
            {"type": "audio", "id": 1, "lang": "eng", "title": "English 2.0"},
            {"type": "audio", "id": 2, "lang": "fra", "title": "French Audio 5.1"},
            {"type": "sub", "id": 1, "lang": "spa", "title": "Spanish"},
            {"type": "sub", "id": 2, "lang": "eng", "title": "English Subtitles"},
        ]
        win.mpv.track_list = track_list

        # Bind the real method from PopcornBoxWindow
        win._playback_preference_keys = window.PopcornBoxWindow._playback_preference_keys.__get__(win, window.PopcornBoxWindow)
        win._get_saved_audio_preference = window.PopcornBoxWindow._get_saved_audio_preference.__get__(win, window.PopcornBoxWindow)
        win._get_saved_subtitle_preference = window.PopcornBoxWindow._get_saved_subtitle_preference.__get__(win, window.PopcornBoxWindow)
        win._restore_audio_and_subtitle_preferences = window.PopcornBoxWindow._restore_audio_and_subtitle_preferences.__get__(win, window.PopcornBoxWindow)

        win._preselect_hook_installed = False
        win._current_audio_track_id.return_value = 1
        win._restore_audio_and_subtitle_preferences(track_list)

        # French audio (id 2) should be selected
        win._set_audio_track.assert_called_once_with(2)
        # English subtitle (id 2) should be selected and visible
        self.assertEqual(win.mpv.sid, 2)
        win.mpv.__setitem__.assert_any_call("sub-visibility", "yes")

    def test_restore_disabled_subtitles_preference(self):
        """When user previously disabled subtitles, restoration keeps them disabled."""
        win = MagicMock()
        win._is_playing_trailer.return_value = False
        win.mpv.idle_active = False
        win.mpv.sid = 2
        win._current_playing_item = {
            "id": "tt44444",
            "sub_visibility": "no",
            "sub_disabled": True,
        }
        track_list = [
            {"type": "sub", "id": 1, "lang": "eng", "title": "English"},
        ]
        win.mpv.track_list = track_list

        win._playback_preference_keys = window.PopcornBoxWindow._playback_preference_keys.__get__(win, window.PopcornBoxWindow)
        win._get_saved_audio_preference = lambda item: None
        win._get_saved_subtitle_preference = window.PopcornBoxWindow._get_saved_subtitle_preference.__get__(win, window.PopcornBoxWindow)
        win._restore_audio_and_subtitle_preferences = window.PopcornBoxWindow._restore_audio_and_subtitle_preferences.__get__(win, window.PopcornBoxWindow)

        win._restore_audio_and_subtitle_preferences(track_list)

        self.assertEqual(win.mpv.sid, "no")
        win.mpv.__setitem__.assert_any_call("sub-visibility", "no")
        self.assertTrue(win._subtitles_configured_for_file)

    def test_prepare_track_plan_resolves_preferences(self):
        """The plan read by the on_preloaded hook carries the saved choices and language lists."""
        win = MagicMock()
        win._current_playing_item = {
            "id": "tt77777",
            "audio_track_lang": "hin",
            "audio_track_title": "Hindi",
        }
        for name in ("_playback_preference_keys", "_external_subtitle_setting_keys",
                     "_get_saved_external_subtitle", "_get_saved_audio_preference",
                     "_get_saved_subtitle_preference", "_prepare_track_plan", "_arm_track_plan"):
            setattr(win, name, getattr(window.PopcornBoxWindow, name).__get__(win, window.PopcornBoxWindow))

        win._prepare_track_plan(is_trailer=False)
        plan = win._track_plan
        self.assertIsNotNone(plan)
        self.assertEqual(plan["audio_pref"]["lang"], "hin")
        self.assertFalse(plan["has_saved_external"])
        self.assertTrue(plan["embedded_wins"])
        self.assertTrue(plan["audio_langs"])
        self.assertTrue(plan["sub_langs"])
        self.assertEqual(plan["paths"], set())
        win._arm_track_plan("https://cdn.example/master.m3u8")
        self.assertIn("https://cdn.example/master.m3u8", plan["paths"])

        win._prepare_track_plan(is_trailer=True)
        self.assertIsNone(win._track_plan)

    def test_prepare_track_plan_only_user_saved_subtitle_holds_back_inbuilt(self):
        """An automatically saved subtitle file must not stop the inbuilt track being chosen."""
        import tempfile
        fd, sub_path = tempfile.mkstemp(suffix=".srt")
        os.close(fd)
        self.addCleanup(os.remove, sub_path)
        win = MagicMock()
        win._current_playing_item = {"id": "tt88888"}
        for name in ("_playback_preference_keys", "_external_subtitle_setting_keys",
                     "_get_saved_external_subtitle", "_get_saved_audio_preference",
                     "_get_saved_subtitle_preference", "_prepare_track_plan"):
            setattr(win, name, getattr(window.PopcornBoxWindow, name).__get__(win, window.PopcornBoxWindow))
        key = win._external_subtitle_setting_keys()[0]

        self.fake_db["settings"][key] = {"path": sub_path, "lang": "eng", "title": "auto"}
        win._prepare_track_plan()
        self.assertFalse(win._track_plan["has_saved_external"])

        self.fake_db["settings"][key] = {"path": sub_path, "lang": "eng", "title": "mine", "user": True}
        win._prepare_track_plan()
        self.assertTrue(win._track_plan["has_saved_external"])

    def test_choose_fitting_subtitle(self):
        """Downloaded subtitles: the one fitting the video's length is selected, same language only."""
        import tempfile
        from tests.test_subtitle_fit import srt
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        def make(name, last):
            path = os.path.join(tmp.name, name)
            with open(path, "w") as f:
                f.write(srt(last))
            return path
        other_cut, iplayer, hindi = make("o.srt", 802.88), make("ip.srt", 1748.64), make("h.srt", 1760.0)

        win = MagicMock()
        win._is_hls_proxy_active = False
        win._file_load_seq = 1
        win._subtitle_mismatch_warned_seq = None
        for name in ("_choose_fitting_subtitle", "_subtitle_video_duration", "_warn_subtitle_mismatch"):
            setattr(win, name, getattr(window.PopcornBoxWindow, name).__get__(win, window.PopcornBoxWindow))
        files = [(other_cut, "eng", True), (hindi, "hin", False), (iplayer, "eng", False)]

        win.mpv.duration = 1768.1
        self.assertEqual(win._choose_fitting_subtitle(files), 2)
        win._show_toast.assert_not_called()

        # Sliced HLS: mpv sees only the remainder; the proxy total is the length.
        win.mpv.duration = 1500.0
        win._is_hls_proxy_active = True
        win._hls_total_duration = 1768.1
        self.assertEqual(win._choose_fitting_subtitle(files), 2)

        # Another edit: nothing fits -> keep the ranking and search other releases.
        win._hls_total_duration = 1624.0
        self.assertIsNone(win._choose_fitting_subtitle(files))
        win._start_fitting_subtitle_search.assert_called_once_with(files, "eng", 1624.0)
        win._show_toast.assert_not_called()

    def test_fitting_subtitle_search(self):
        """When nothing fits, further releases are downloaded until one fits and it is selected."""
        import tempfile
        import threading as _threading
        from tests.test_subtitle_fit import srt
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        def make(name, last):
            path = os.path.join(tmp.name, name)
            with open(path, "w") as f:
                f.write(srt(last))
            return path
        iplayer = make("ip.srt", 1748.64)
        bodies = {"u-dup": srt(1748.64), "u-short": srt(802.88), "u-fit": srt(1590.0), "u-late": srt(1600.0)}
        subs = [{"url": u, "lang": "eng"} for u in ("u-dup", "u-hin", "u-short", "u-fit", "u-late")]
        subs[1]["lang"] = "hin"
        downloaded = []

        def fake_download(s, name, tag):
            downloaded.append(s["url"])
            return _write(s["url"])

        def _write(url):
            path = os.path.join(tmp.name, url + ".srt")
            with open(path, "w") as f:
                f.write(bodies[url])
            return path

        win = MagicMock()
        win._file_load_seq = 7
        win._fit_search_seq = None
        win._subtitle_meta = {}
        win._user_selected_subtitle = False
        win._session_downloaded_subtitles = {}
        win._active_subtitle_request = {"key": ("tt1", "series", 1, 1), "imdb_id": "tt1", "media_type": "series",
                                        "season": 1, "episode": 1}
        win._list_subtitles_blocking.return_value = (subs, "tt1")
        win._download_one_subtitle.side_effect = fake_download
        win.FIT_SEARCH_MAX_DOWNLOADS = 10
        win.mpv.track_list = [{"type": "sub", "id": 1, "external": True, "selected": True}]
        win._start_fitting_subtitle_search = window.PopcornBoxWindow._start_fitting_subtitle_search.__get__(win, window.PopcornBoxWindow)

        threads = []
        real_thread = _threading.Thread
        def capture(*a, **k):
            t = real_thread(*a, **k)
            threads.append(t)
            return t
        applied = []
        with patch("src.window_subtitles.threading.Thread", side_effect=capture), \
             patch("src.window_subtitles.GLib.idle_add", side_effect=lambda fn, *a: applied.append(fn(*a))):
            win._start_fitting_subtitle_search([(iplayer, "eng", True)], "eng", 1624.0)
            threads[0].join(5)
            # Once per file: a second call does nothing.
            win._start_fitting_subtitle_search([(iplayer, "eng", True)], "eng", 1624.0)

        # Hindi skipped, the duplicate of the iPlayer file skipped, stops at the first fit.
        self.assertEqual(downloaded, ["u-dup", "u-short", "u-fit"])
        win._apply_external_subtitle.assert_called_once()
        self.assertTrue(win._apply_external_subtitle.call_args[0][0].endswith("u-fit.srt"))
        self.assertEqual(len(threads), 1)

        # An inbuilt subtitle on screen is never replaced: only offered.
        win._fit_search_seq = None
        win._file_load_seq = 8
        win._apply_external_subtitle.reset_mock()
        win._subtitle_meta = {}
        downloaded.clear()
        threads.clear()
        win.mpv.track_list = [{"type": "sub", "id": 1, "external": False, "selected": True}]
        with patch("src.window_subtitles.threading.Thread", side_effect=capture), \
             patch("src.window_subtitles.GLib.idle_add", side_effect=lambda fn, *a: applied.append(fn(*a))):
            win._start_fitting_subtitle_search([(iplayer, "eng", True)], "eng", 1624.0)
            threads[0].join(5)
        win._apply_external_subtitle.assert_not_called()
        self.assertEqual(win.mpv.command.call_args[0][0], "sub-add")
        self.assertEqual(win.mpv.command.call_args[0][2], "auto")

    def test_stream_subtitles_are_added_without_waiting(self):
        """mpv downloads each subtitle file: waiting for it froze the window."""
        win = MagicMock()
        win._user_selected_subtitle = False
        win._mpv_file_loaded = True
        win.mpv.idle_active = False
        win._get_saved_subtitle_preference.return_value = None
        subs = [{"url": f"http://h.example/{lang}.vtt", "lang": lang, "title": lang} for lang in ("es", "en")]
        window.PopcornBoxWindow._apply_extracted_hls_subtitles(win, subs)
        win.mpv.command.assert_not_called()
        calls = [c.args[:2] for c in win._add_remote_subtitle.call_args_list]
        self.assertEqual(sorted(url for url, _mode in calls), sorted(s["url"] for s in subs))
        self.assertEqual([mode for _url, mode in calls], ["select", "auto"])

    def test_subtitle_search_when_no_stream_subtitle_loads(self):
        from concurrent.futures import Future
        for outcomes, searched in (([False, False], True), ([False, True], False), ([True, False], False)):
            win = MagicMock()
            win._user_selected_subtitle = False
            win._mpv_file_loaded = True
            win.mpv.idle_active = False
            win._get_saved_subtitle_preference.return_value = None
            win._pending_subtitle_request = wanted = {"imdb_id": "tt1"}
            win._cancel_external_subtitle_fetch.side_effect = lambda w=win: setattr(w, "_pending_subtitle_request", None)
            win._search_subtitles_if_none_loads = (
                window.PopcornBoxWindow._search_subtitles_if_none_loads.__get__(win))
            futures = [Future() for _ in outcomes]
            win._add_remote_subtitle.side_effect = futures
            with patch("src.window_subtitles.GLib.idle_add", side_effect=lambda fn: fn()):
                window.PopcornBoxWindow._apply_extracted_hls_subtitles(
                    win, [{"url": f"http://h.example/{i}.vtt", "lang": "en"} for i in range(2)])
                for future, ok in zip(futures, outcomes):
                    future.set_result(None) if ok else future.set_exception(SystemError("loading failed"))
            self.assertEqual(win._check_and_configure_subtitles.called, searched, outcomes)
            if searched:
                self.assertEqual(win._extracted_hls_subtitles, [])
                self.assertIs(win._pending_subtitle_request, wanted)

    def test_end_of_an_unfinished_download_is_not_the_end_of_the_film(self):
        from types import SimpleNamespace
        from src.utils import playing_duration
        mpv_stub = SimpleNamespace(duration=900.0)
        self.assertEqual(playing_duration(SimpleNamespace(mpv=mpv_stub, _unfinished_length=5400.0)), 5400.0)
        self.assertEqual(playing_duration(SimpleNamespace(mpv=mpv_stub, _unfinished_length=0.0)), 900.0)
        self.assertEqual(playing_duration(SimpleNamespace(mpv=mpv_stub)), 900.0)

    def test_clear_saved_external_subtitle_accepts_item_context(self):
        """_clear_saved_external_subtitle supports both item and item_context kwargs."""
        win = MagicMock()
        win._playback_preference_keys = window.PopcornBoxWindow._playback_preference_keys.__get__(win, window.PopcornBoxWindow)
        win._external_subtitle_setting_keys = window.PopcornBoxWindow._external_subtitle_setting_keys.__get__(win, window.PopcornBoxWindow)
        win._clear_saved_external_subtitle = window.PopcornBoxWindow._clear_saved_external_subtitle.__get__(win, window.PopcornBoxWindow)

        item = {"id": "tt55555", "season": 1, "episode": 2}
        # Calling with item_context should not raise TypeError
        win._clear_saved_external_subtitle(item_context=item)
        # Calling with item should not raise TypeError
        win._clear_saved_external_subtitle(item=item)
        # Calling with no arguments should not raise TypeError
        win._clear_saved_external_subtitle()

    def test_languages_match(self):
        """api.languages_match matches ISO 639-1, 639-2, English names, and country tags."""
        from src import api
        self.assertTrue(api.languages_match("en", "eng"))
        self.assertTrue(api.languages_match("eng", "English"))
        self.assertTrue(api.languages_match("en-US", "en"))
        self.assertTrue(api.languages_match("hin", "hi"))
        self.assertTrue(api.languages_match("hi", "Hindi"))
        self.assertTrue(api.languages_match("tam", "ta"))
        self.assertTrue(api.languages_match("ta", "Tamil"))
        self.assertFalse(api.languages_match("ta", "en"))
        self.assertFalse(api.languages_match("tam", "hi"))

    def test_find_best_audio_track_priority(self):
        """find_best_audio_track respects the priority order (e.g. en before hi)."""
        from src import api
        tracks = [
            {"type": "audio", "id": 1, "lang": "hin", "title": "Hindi DDP 5.1", "default": True},
            {"type": "audio", "id": 2, "lang": "tam", "title": "Tamil DDP 5.1"},
            {"type": "audio", "id": 3, "lang": "tel", "title": "Telugu DDP 5.1"},
            {"type": "audio", "id": 4, "lang": "eng", "title": "English Atmos 5.1", "default": True},
        ]
        best = api.find_best_audio_track(tracks, preferred_langs=["en", "hi"])
        self.assertIsNotNone(best)
        self.assertEqual(best["id"], 4)
        self.assertEqual(best["lang"], "eng")

    def test_restore_audio_never_selects_unmatched_track_id(self):
        """Saved track_id from an older stream must never select an unrelated language (e.g. Tamil for English)."""
        win = MagicMock()
        win._is_playing_trailer.return_value = False
        win.mpv.idle_active = False
        win.mpv.aid = 1
        # Saved preference had track_id 2 from a previous release (where 2 was English),
        # but in this release, track 2 is Tamil!
        win._current_playing_item = {
            "id": "tt66666",
            "audio_track_id": 2,
            "audio_track_lang": "en",
            "audio_track_title": "English 5.1",
        }
        track_list = [
            {"type": "audio", "id": 1, "lang": "hin", "title": "Hindi DDP 5.1", "default": True},
            {"type": "audio", "id": 2, "lang": "tam", "title": "Tamil DDP 5.1"},
            {"type": "audio", "id": 3, "lang": "tel", "title": "Telugu DDP 5.1"},
            {"type": "audio", "id": 4, "lang": "eng", "title": "English Atmos 5.1", "default": True},
        ]
        win.mpv.track_list = track_list

        win._playback_preference_keys = window.PopcornBoxWindow._playback_preference_keys.__get__(win, window.PopcornBoxWindow)
        win._get_saved_audio_preference = window.PopcornBoxWindow._get_saved_audio_preference.__get__(win, window.PopcornBoxWindow)
        win._get_saved_subtitle_preference = lambda item: None
        win._restore_audio_and_subtitle_preferences = window.PopcornBoxWindow._restore_audio_and_subtitle_preferences.__get__(win, window.PopcornBoxWindow)

        win._preselect_hook_installed = False
        win._current_audio_track_id.return_value = 1
        win._restore_audio_and_subtitle_preferences(track_list)

        # Must select Track 4 (English), NEVER Track 2 (Tamil)
        win._set_audio_track.assert_called_once_with(4)

    def test_match_stream_to_movie_rejects_unrelated_substring_match(self):
        """Movie name matching rejects unrelated substring match (e.g. Muskurahatein for Musk)."""
        from src import api
        stream = {
            "title": "🎬FilmStream 🧊 1080p • ChanVerse Bridge",
            "url": "https://qrtgf.b-cdn.net/s3/upload/videos/2026/08/[Fibview.Com]Muskurahatein.(2017).Hindi.1080P.mkv",
            "behaviorHints": {
                "filename": "Musk.2026.1080p-FilmTmdb.mkv",
            }
        }
        res = api.match_stream_to_movie(stream, target_title="Musk", expected_year=2026)
        self.assertEqual(res, api.MATCH_MISMATCH)

    def test_match_stream_to_movie_accepts_valid_stream(self):
        """Valid streams matching the title and year must not be flagged as MATCH_MISMATCH."""
        from src import api
        stream = {
            "title": "🎬Nebula 🧊 1080p",
            "url": "https://content.api.nebula.app/video_episodes/123/manifest.m3u8",
            "behaviorHints": {
                "filename": "Musk.2026.1080p.WEB-DL.English-Nebula"
            }
        }
        res = api.match_stream_to_movie(stream, target_title="Musk", expected_year=2026)
        self.assertEqual(res, api.MATCH_UNKNOWN)

    def test_match_stream_to_movie_accepts_opaque_hash_url(self):
        """Opaque CDN resource hashes must not be treated as conflicting titles."""
        from src import api
        stream = {
            "title": "🎬FilmStream 🧊 1080p",
            "addon_name": "FilmStream",
            "url": "https://bcdnxw.hakunaymatata.com/resource/47e474a252957c4090155ac7a2b53068.mp4?sign=abc",
            "behaviorHints": {
                "filename": "Musk.2026.1080p-FilmTmdb.mp4"
            }
        }
        res = api.match_stream_to_movie(stream, target_title="Musk", expected_year=2026)
        self.assertEqual(res, api.MATCH_UNKNOWN)

    def test_match_stream_to_movie_rejects_release_stating_other_year(self):
        """A release name stating a different year (beyond +-1 of TMDB's) is another film."""
        from src import api
        stream = {
            "title": "Avatar.The.Way.of.Water.2022.1080p.mkv",
            "url": "https://example.com/Avatar.The.Way.of.Water.2022.1080p.mkv",
        }
        res = api.match_stream_to_movie(stream, target_title="Avatar", expected_year=2009)
        self.assertEqual(res, api.MATCH_MISMATCH)
        same_name_other_film = {"title": "Love (2008) Hindi 1080p", "url": "https://example.com/a.mkv"}
        self.assertEqual(api.match_stream_to_movie(same_name_other_film, target_title="Love", expected_year=2015), api.MATCH_MISMATCH)

    def test_match_stream_to_movie_keeps_streams_without_year_or_within_one(self):
        """No stated year, or a year within +-1, is not evidence of another film."""
        from src import api
        for title in ("Love.2014.1080p.WEB", "Love.2015.UNRATED.1080p", "Torrentflow 1080p"):
            stream = {"title": title, "url": "https://example.com/a.mkv", "addon_name": "Torrentflow"}
            self.assertEqual(api.match_stream_to_movie(stream, target_title="Love", expected_year=2015), api.MATCH_UNKNOWN, title)

    def test_adult_marked_streams_dropped_for_non_adult_title(self):
        """An adult-marked stream for a normal title is a wrong match and must never be listed."""
        from src import api
        streams = [
            {"name": "Torrentflow", "title": "Love.2015.1080p.BluRay", "infoHash": "a" * 40, "addon_names": ["Torrentflow"]},
            {"name": "Addon", "title": "Love (2015) Hindi ULLU Web Series 1080p", "url": "https://x/a.mp4", "addon_names": ["Addon"]},
            {"name": "Addon", "title": "Love 2015", "url": "https://x/c.mp4",
             "behaviorHints": {"filename": "Love.2015.HotShots.Original.mp4"}, "addon_names": ["Addon"]},
        ]
        kept = api.process_raw_streams(streams, title="Love", expected_year="2015")
        self.assertEqual([k.get("addon_names") for k in kept], [["Torrentflow"]])

    def test_adult_marked_stream_kept_from_opened_catalog_provider(self):
        """Streams from the catalog provider whose card was opened are the user's own choice."""
        from src import api
        stream = {"name": "Filmdoze", "title": "Filmdoze 1080p", "url": "https://x/Love.2015.Ullu.Original.mp4", "addon_names": ["Filmdoze"]}
        self.assertEqual(len(api.process_raw_streams([stream], title="Love", expected_year="2015", preferred_provider="Filmdoze")), 1)
        self.assertEqual(len(api.process_raw_streams([stream], title="Love", expected_year="2015", preferred_provider="SampleFilms")), 0)

    def test_numbered_titles_match_their_own_releases(self):
        """Numbers in the title ("Iron Man 2", "Blade Runner 2049", "M3GAN 2.0") are title words, not noise."""
        from src import api
        for target, name in (("Iron Man 2", "Iron Man 2 (2010)"), ("Blade Runner 2049", "Blade Runner 2049 (2017)"),
                             ("M3GAN 2.0", "M3GAN 2.0 (2025)"), ("Toy Story 4", "Toy Story 4 (2019)"), ("1917", "1917 (2019)")):
            self.assertFalse(api.check_movie_title_mismatch(target, name), name)
        for target, name in (("Iron Man 2", "Iron Man 3 (2013)"), ("Toy Story 4", "Toy Story 3 (2010)"), ("M3GAN 2.0", "M3GAN (2022)")):
            self.assertTrue(api.check_movie_title_mismatch(target, name), name)

    def test_match_stream_to_movie_accepts_tuner_and_various_stream_formats(self):
        """Streams for Tuner (torrents, QTX badges, opaque links) must be accepted."""
        from src import api
        test_streams = [
            # Standard scene torrent
            {
                "title": "Torrentflow 2160p",
                "addon_name": "Torrentflow",
                "url": "magnet:?xt=urn:btih:90c6258c02ef2151362baf673b39c52a9fe6915c&dn=Tuner.2025.2160p",
            },
            # QTX stream badge format (quality | seeds | size)
            {
                "name": "Popcorn 1080p",
                "title": "1080p | 👤 15 | 2.1 GB",
                "magnet": "magnet:?xt=urn:btih:abc&dn=Tuner",
            },
            # Direct Google Drive or Pixeldrain stream
            {
                "title": "Fast Server · 1080p",
                "url": "https://video-downloads.googleusercontent.com/ADGPM2nXoYgoRvR14WJx8xPi0frnqHogr8",
            },
        ]
        for s in test_streams:
            self.assertEqual(api.match_stream_to_movie(s, target_title="Tuner"), api.MATCH_UNKNOWN)
        # A file named after another title is refused, also when it is a translation.
        self.assertEqual(api.match_stream_to_movie({
            "title": "Torrentflow 1080p",
            "url": "magnet:?xt=urn:btih:b785ad68e920fd3647eb5c933145e93a6995dd45&dn=El.Afinador.2026",
        }, target_title="Tuner"), api.MATCH_MISMATCH)

    def test_match_stream_to_movie_accepts_shaun_the_sheep_qtx_streams(self):
        """Multi-word title movie (Shaun the Sheep) with QTX badges must be accepted."""
        from src import api
        stream = {
            "name": "Popcorn 1080p",
            "title": "1080p | 👤 15 | 2.1 GB",
            "magnet": "magnet:?xt=urn:btih:def&dn=Shaun+the+Sheep",
        }
        self.assertEqual(
            api.match_stream_to_movie(stream, target_title="Shaun the Sheep: The Beast of Mossy Bottom"),
            api.MATCH_UNKNOWN
        )

    def test_dialogue_preferred_over_sdh_in_subtitles(self):
        """find_best_subtitle_track chooses standard dialogue over SDH / CC roll-up subtitles."""
        from src import api
        tracks = [
            {"type": "sub", "id": 1, "lang": "eng", "title": "English [CC]", "hearing-impaired": True},
            {"type": "sub", "id": 2, "lang": "eng", "title": "English", "hearing-impaired": False},
        ]
        best = api.find_best_subtitle_track(tracks, preferred_langs=["en"])
        self.assertIsNotNone(best)
        self.assertEqual(best["id"], 2)

    def test_filter_subtitles_by_language_ranks_dialogue_before_sdh(self):
        """_filter_subtitles_by_language places clean dialogue subtitles ahead of SDH."""
        from src import api
        rank_sets = api._build_language_rank_sets(["en"])
        subs = [
            {"lang": "eng", "title": "English (SDH)", "hearing-impaired": True},
            {"lang": "eng", "title": "English Dialogue", "hearing-impaired": False},
        ]
        filtered = api._filter_subtitles_by_language(subs, rank_sets)
        self.assertEqual(len(filtered), 2)
        self.assertEqual(filtered[0]["title"], "English Dialogue")
        self.assertEqual(filtered[1]["title"], "English (SDH)")

    def test_find_best_audio_track_fallback(self):
        """When no tracks match preferred_langs, find_best_audio_track falls back to default/first audio track."""
        from src import api
        tracks = [
            {"type": "audio", "id": 1, "lang": "und", "title": "Main Audio", "default": True, "audio-channels": 6},
            {"type": "audio", "id": 2, "lang": "und", "title": "Commentary", "default": False, "audio-channels": 2},
        ]
        # preferred_langs is 'en' which does not match 'und'
        best = api.find_best_audio_track(tracks, preferred_langs=["en"])
        self.assertIsNotNone(best)
        self.assertEqual(best["id"], 1)

    def test_capture_track_preferences_ignores_idle_aid_false(self):
        """_capture_current_track_preferences does NOT mark audio disabled when mpv.aid is False (idle)."""
        win = MagicMock()
        win.mpv.idle_active = False
        win._audio_graph = None
        win.mpv.aid = False  # MPV idle / stopped returns False, which is == 0 in raw Python
        win.mpv.sid = False
        win.mpv.track_list = [
            {"type": "audio", "id": 1, "lang": "eng", "title": "English"},
        ]
        win._remember_audio_preference = MagicMock()
        win._remember_subtitle_preference = MagicMock()
        win._capture_current_track_preferences = window.PopcornBoxWindow._capture_current_track_preferences.__get__(win, window.PopcornBoxWindow)

        item = {"id": "tt77777"}
        win._capture_current_track_preferences(item)

        # Must NOT mark audio disabled
        self.assertFalse(item.get("audio_disabled", False))
        win._remember_audio_preference.assert_not_called()

    def test_subtitle_manual_selection_prevents_bounce(self):
        """Manual subtitle selection sets _user_selected_subtitle and prevents _on_track_list_for_subtitles override."""
        win = MagicMock()
        win.mpv.idle_active = False
        win.mpv.track_list = [
            {"type": "sub", "id": 1, "lang": "eng", "title": "English 1"},
            {"type": "sub", "id": 2, "lang": "eng", "title": "English 2"},
        ]
        win._playback_preference_keys = window.PopcornBoxWindow._playback_preference_keys.__get__(win, window.PopcornBoxWindow)
        win._remember_subtitle_preference = MagicMock()
        win._clear_saved_external_subtitle = MagicMock()
        win._on_subtitle_selected = window.PopcornBoxWindow._on_subtitle_selected.__get__(win, window.PopcornBoxWindow)
        win._on_track_list_for_subtitles = window.PopcornBoxWindow._on_track_list_for_subtitles.__get__(win, window.PopcornBoxWindow)

        # User selects track 2 (English 2)
        action = MagicMock()
        parameter = MagicMock()
        parameter.get_int32.return_value = 2
        win._on_subtitle_selected(action, parameter)

        self.assertEqual(win.mpv.sid, 2)
        self.assertTrue(win._user_selected_subtitle)
        self.assertTrue(win._subtitles_configured_for_file)

        # Subsequent track_list change must NOT overwrite sid to 1
        win._on_track_list_for_subtitles(win.mpv.track_list)
        self.assertEqual(win.mpv.sid, 2)

    def test_history_dialog_activates_via_play_stream(self):
        """HistoryDialog._on_row_activated delegates to win._play_stream."""
        from src import history
        mock_win = MagicMock()
        diag = MagicMock(spec=history.HistoryDialog)
        diag._win = mock_win
        diag.close = MagicMock()
        history.HistoryDialog._on_row_activated(diag, "/tmp/test_video.mkv")

        mock_win._play_stream.assert_called_once_with("/tmp/test_video.mkv", title="test_video.mkv")
        diag.close.assert_called_once()

    def test_update_track_menus_groups_many_subtitles(self):
        """When media has > 6 subtitle tracks, non-preferred foreign tracks are grouped into an 'Other Languages' submenu."""
        win = MagicMock()
        win.subtitles_menu = Gio.Menu.new()
        win.audio_tracks_menu = Gio.Menu.new()
        win.video_tracks_menu = Gio.Menu.new()
        win.mpv.sid = 1
        win._format_sub_label = window.PopcornBoxWindow._format_sub_label.__get__(win, window.PopcornBoxWindow)
        win._format_audio_label = window.PopcornBoxWindow._format_audio_label.__get__(win, window.PopcornBoxWindow)
        win._format_video_label = window.PopcornBoxWindow._format_video_label.__get__(win, window.PopcornBoxWindow)
        win._update_track_menus = window.PopcornBoxWindow._update_track_menus.__get__(win, window.PopcornBoxWindow)

        # 2 English tracks + 10 foreign tracks
        track_list = [
            {"type": "sub", "id": 1, "lang": "en", "title": "", "selected": True},
            {"type": "sub", "id": 2, "lang": "en", "title": ""},
            {"type": "sub", "id": 3, "lang": "bg", "title": ""},
            {"type": "sub", "id": 4, "lang": "cs", "title": ""},
            {"type": "sub", "id": 5, "lang": "da", "title": ""},
            {"type": "sub", "id": 6, "lang": "de", "title": ""},
            {"type": "sub", "id": 7, "lang": "el", "title": ""},
            {"type": "sub", "id": 8, "lang": "es", "title": ""},
            {"type": "sub", "id": 9, "lang": "fr", "title": ""},
            {"type": "sub", "id": 10, "lang": "he", "title": ""},
            {"type": "sub", "id": 11, "lang": "it", "title": ""},
            {"type": "sub", "id": 12, "lang": "ja", "title": ""},
        ]

        with patch("src.api.get_user_preferred_languages", return_value=["en"]):
            win._update_track_menus(track_list)

        # In subtitles_menu: 2 sections (actions_section, tracks_section)
        self.assertEqual(win.subtitles_menu.get_n_items(), 2)
        # Check tracks_section items: None + 2 English tracks + 1 "Other Languages" submenu item = 4 items
        # Gio.Menu structure: section 1 is at index 1
        tracks_section_model = win.subtitles_menu.get_item_link(1, Gio.MENU_LINK_SECTION)
        self.assertIsNotNone(tracks_section_model)
        # Verify it has 4 items (None + English 1 + English 2 + Other Languages submenu)
        self.assertEqual(tracks_section_model.get_n_items(), 4)

        # Verify the 4th item has a submenu link
        other_submenu = tracks_section_model.get_item_link(3, Gio.MENU_LINK_SUBMENU)
        self.assertIsNotNone(other_submenu)
        # Verify other_submenu contains the remaining 10 foreign language tracks
        self.assertEqual(other_submenu.get_n_items(), 10)

    def test_update_track_menus_few_subtitles_no_submenu(self):
        """When media has <= 6 subtitle tracks, all tracks remain at the primary level without a submenu."""
        win = MagicMock()
        win.subtitles_menu = Gio.Menu.new()
        win.audio_tracks_menu = Gio.Menu.new()
        win.video_tracks_menu = Gio.Menu.new()
        win.mpv.sid = 1
        win._format_sub_label = window.PopcornBoxWindow._format_sub_label.__get__(win, window.PopcornBoxWindow)
        win._format_audio_label = window.PopcornBoxWindow._format_audio_label.__get__(win, window.PopcornBoxWindow)
        win._format_video_label = window.PopcornBoxWindow._format_video_label.__get__(win, window.PopcornBoxWindow)
        win._update_track_menus = window.PopcornBoxWindow._update_track_menus.__get__(win, window.PopcornBoxWindow)

        track_list = [
            {"type": "sub", "id": 1, "lang": "en", "title": ""},
            {"type": "sub", "id": 2, "lang": "fr", "title": ""},
            {"type": "sub", "id": 3, "lang": "es", "title": ""},
        ]

        with patch("src.api.get_user_preferred_languages", return_value=["en"]):
            win._update_track_menus(track_list)

        tracks_section_model = win.subtitles_menu.get_item_link(1, Gio.MENU_LINK_SECTION)
        # None + 3 tracks = 4 items, NO submenu
        self.assertEqual(tracks_section_model.get_n_items(), 4)
        for i in range(tracks_section_model.get_n_items()):
            self.assertIsNone(tracks_section_model.get_item_link(i, Gio.MENU_LINK_SUBMENU))


if __name__ == "__main__":
    unittest.main()
