import unittest
import tempfile
import os
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
sys.modules["mpv"] = MagicMock()

import subprocess
from gi.repository import Gio


class MockBox:
    def __init__(self):
        self.children = []
    def get_first_child(self):
        return self.children[0] if self.children else None
    def append(self, child):
        self.children.append(child)
    def remove(self, child):
        if child in self.children:
            self.children.remove(child)


class MockStack:
    def __init__(self, initial="library"):
        self.visible_child_name = initial
    def get_visible_child_name(self):
        return self.visible_child_name
    def set_visible_child_name(self, name):
        self.visible_child_name = name


class TestPlayerNavigation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema_temp_dir = tempfile.TemporaryDirectory()
        schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
        if schema_path.exists():
            dest = Path(cls.schema_temp_dir.name) / "io.github.fastrizwaan.PopcornBox.gschema.xml"
            dest.write_text(schema_path.read_text())
            subprocess.run(["glib-compile-schemas", cls.schema_temp_dir.name], check=True)
            os.environ["GSETTINGS_SCHEMA_DIR"] = cls.schema_temp_dir.name

        res_file = Path("popcornbox.gresource")
        if not res_file.exists():
            res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
        if res_file.exists():
            try:
                res = Gio.Resource.load(str(res_file))
                Gio.resources_register(res)
            except Exception as e:
                print("Failed to load resource:", e)

    @classmethod
    def tearDownClass(cls):
        cls.schema_temp_dir.cleanup()

    def setUp(self):
        from src.window import PopcornBoxWindow
        self.win = PopcornBoxWindow.__new__(PopcornBoxWindow)
        self.win.nav_stack = []
        self.win.previous_page_before_player = None
        self.win.is_loading_stream = False
        self.win.stream_request_id = 0
        self.win.stream_queue = []
        self.win.stream_queue_index = 0
        self.win.stream_queue_title = None
        self.win._current_playing_item = None

        self.win.main_stack = MockStack("library")
        self.win.library_stack = MockStack("content")
        self.win.category_btn_stack = MockStack("movies")
        self.win.details_box = MockBox()
        self.win.person_box = MockBox()

        self.win.player_loading_box = MagicMock()
        self.win.spinner = MagicMock()
        self.win.player_buffering_label = MagicMock()
        self.win.revealer_ui = MagicMock()
        self.win._show_ui = MagicMock()
        self.win._show_toast = MagicMock()
        self.win.lookup_action = lambda _name: None
        self.win._populate_local_db_page = MagicMock()
        self.win._update_continue_watching_section = MagicMock()

    def test_back_from_player_to_details(self):
        """User opens details -> plays movie -> clicks back from player -> returns instantly to details."""
        # 1. User starts at Library
        self.win.main_stack.set_visible_child_name("library")
        self.win.library_stack.set_visible_child_name("content")
        self.win.category_btn_stack.set_visible_child_name("movies")

        # 2. Movie clicked -> details opened
        self.win._push_current_nav_state()
        movie_data = {"id": "tt12345", "title": "Test Movie", "type": "movie"}
        mock_page = MagicMock()
        mock_page.movie_stub = movie_data
        mock_page._destroyed = False
        mock_page._auto_play_on_streams_loaded = False
        # No episode streams panel is open, so Back leaves the page.
        mock_page.close_streams_panel_if_open.return_value = False
        # Details was opened to browse, not only to play (return_to_list).
        mock_page._return_past_details = False
        self.win.details_box.append(mock_page)
        self.win.main_stack.set_visible_child_name("details")

        self.assertEqual(len(self.win.nav_stack), 1)
        self.assertEqual(self.win.nav_stack[0]["main_page"], "library")

        # 3. Stream starts loading / player opened
        self.win._show_player_loading_ui("Loading streams...", "Test Movie")
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "player")
        self.assertEqual(len(self.win.nav_stack), 2)
        self.assertEqual(self.win.nav_stack[-1]["main_page"], "details")
        self.assertEqual(self.win.previous_page_before_player, "details")

        # 4. User clicks Back on player
        self.win._close_player(remove_torrent=True)

        # 5. Must return to details page without blank screen
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "details")
        self.assertEqual(self.win.details_box.get_first_child(), mock_page)
        self.assertIsNone(self.win.previous_page_before_player)
        mock_page.update_continue_btn.assert_called_once()

        # 6. Now clicking Back on details returns to library
        self.win._go_back()
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "library")

    def test_back_from_player_to_continue_watching_on_library(self):
        """User clicks Continue Watching card on Library -> plays -> clicks back -> returns to Library."""
        # 1. User on library / discover / series
        self.win.main_stack.set_visible_child_name("library")
        self.win.library_stack.set_visible_child_name("discover")
        self.win.category_btn_stack.set_visible_child_name("series")

        # 2. Continue watching card clicked -> player loading
        curr_page = self.win.main_stack.get_visible_child_name()
        self.win.previous_page_before_player = curr_page
        self.win._push_current_nav_state()

        self.win._show_player_loading_ui("Connecting...", "Series Ep 1")
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "player")
        self.assertEqual(self.win.nav_stack[-1]["main_page"], "library")
        self.assertEqual(self.win.nav_stack[-1]["library_page"], "discover")
        self.assertEqual(self.win.nav_stack[-1]["category_btn"], "series")

        # 3. User clicks back from player
        self.win._close_player(remove_torrent=True)

        # 4. Must return to library with discover and series active, NOT details
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "library")
        self.assertEqual(self.win.library_stack.get_visible_child_name(), "discover")
        self.assertEqual(self.win.category_btn_stack.get_visible_child_name(), "series")

    def test_back_from_player_to_downloads(self):
        """User on downloads page -> plays download -> clicks back -> returns to downloads."""
        self.win.main_stack.set_visible_child_name("downloads")

        self.win.previous_page_before_player = "downloads"
        self.win._push_current_nav_state()

        self.win._show_player_loading_ui("Starting stream...", "Downloaded File")
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "player")

        self.win._close_player(remove_torrent=True)

        self.assertEqual(self.win.main_stack.get_visible_child_name(), "downloads")
        self.win._populate_local_db_page.assert_called_with("downloads")

    def test_go_back_keyboard_alt_left_in_player(self):
        """Pressing Alt+Left (_go_back) while in player cleanly closes player and restores state."""
        self.win.main_stack.set_visible_child_name("library")
        self.win._push_current_nav_state()

        movie_data = {"id": "tt9999", "title": "Alt Left Test"}
        mock_page = MagicMock()
        mock_page.movie_stub = movie_data
        mock_page._destroyed = False
        self.win.details_box.append(mock_page)
        self.win.main_stack.set_visible_child_name("details")

        self.win._show_player_loading_ui("Playing...", "Alt Left Test")
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "player")

        # User presses <Alt>Left -> calls _go_back()
        self.win._go_back()

        # Should invoke _close_player logic and return to details
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "details")
        self.assertEqual(self.win.details_box.get_first_child(), mock_page)

    def test_empty_details_safety_prevents_blank_screen(self):
        """If details_box has no child and no movie data, _restore_nav_entry never sets 'details'."""
        # details_box is completely empty
        while child := self.win.details_box.get_first_child():
            self.win.details_box.remove(child)

        entry = {"main_page": "details"}  # No movie_data, no existing widget
        self.win._restore_nav_entry(entry)

        # Must NOT switch to "details" (which would be blank), must fall back to "library"
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "library")

    def test_empty_person_safety_prevents_blank_screen(self):
        """If person_box has no child and no person data, _restore_nav_entry never sets 'person'."""
        while child := self.win.person_box.get_first_child():
            self.win.person_box.remove(child)

        entry = {"main_page": "person"}  # No person_data, no existing widget
        self.win._restore_nav_entry(entry)

        # Must NOT switch to "person" (which would be blank), must fall back to "library"
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "library")

    def test_all_streams_exhausted_returns_gracefully(self):
        """When streams fail/exhaust, _handle_all_streams_exhausted restores view without blank screen."""
        self.win.main_stack.set_visible_child_name("library")
        self.win._push_current_nav_state()

        movie_data = {"id": "tt7777", "title": "Failing Movie"}
        mock_page = MagicMock()
        mock_page.movie_stub = movie_data
        mock_page._destroyed = False
        self.win.details_box.append(mock_page)
        self.win.main_stack.set_visible_child_name("details")

        self.win._show_player_loading_ui("Fetching...", "Failing Movie")
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "player")

        self.win._handle_all_streams_exhausted()

        # Returned cleanly to details
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "details")
        self.win._show_toast.assert_called()

    def test_close_player_disarms_background_autoplay(self):
        """Closing player disarms _auto_play_on_streams_loaded so late addon responses don't hijack UI."""
        mock_page = MagicMock()
        mock_page._auto_play_on_streams_loaded = True
        mock_page._auto_play_next = True
        mock_page.movie_stub = {"id": "tt111", "title": "Late Addon"}
        mock_page._destroyed = False
        self.win.details_box.append(mock_page)

        self.win.main_stack.set_visible_child_name("player")
        self.win.nav_stack = [{"main_page": "details", "movie_data": mock_page.movie_stub}]

        self.win._close_player(remove_torrent=True)

        self.assertFalse(mock_page._auto_play_on_streams_loaded)
        self.assertFalse(mock_page._auto_play_next)

    def test_active_player_to_downloads_and_back_returns_to_player(self):
        """When a video is playing and user opens downloads from menu, clicking back returns to player."""
        # 1. Video is playing
        movie_data = {"id": "tt12345", "title": "Playing Movie"}
        mock_page = MagicMock()
        mock_page.movie_stub = movie_data
        mock_page._destroyed = False
        self.win.details_box.append(mock_page)
        self.win.main_stack.set_visible_child_name("player")
        self.win._current_playing_item = movie_data
        self.win.mpv = MagicMock()
        self.win.mpv.idle_active = False
        self.win.nav_stack = [{"main_page": "details", "movie_data": movie_data}]

        # 2. User goes to downloads from menu
        self.win._open_local_page("downloads")
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "downloads")
        # Ensure player state was pushed to nav_stack
        self.assertEqual(self.win.nav_stack[-1], {"main_page": "player"})

        # 3. User clicks back button on downloads page
        self.win._go_back()
        # Must return to player!
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "player")

        # 4. In player, user closes player -> should return to details
        self.win._close_player(remove_torrent=True)
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "details")

    def test_compute_video_window_size_respects_current_window(self):
        from src.window_player_input import compute_video_window_size
        # 16:9 inside default 1136x710 library window -> shrinks height to remove black bars
        self.assertEqual(compute_video_window_size(1920, 1080, 1136, 710), (1136, 639))
        # 21:9 ultrawide inside 1136x710 -> shrinks height
        self.assertEqual(compute_video_window_size(1920, 800, 1136, 710), (1136, 473))
        # 4:3 inside 1136x710 -> shrinks width
        self.assertEqual(compute_video_window_size(1440, 1080, 1136, 710), (947, 710))
        # 9:16 vertical inside 1136x710 -> shrinks width
        self.assertEqual(compute_video_window_size(1080, 1920, 1136, 710), (399, 710))
        # Scales proportionally to larger or smaller user window sizes
        self.assertEqual(compute_video_window_size(1920, 1080, 1600, 1000), (1600, 900))
        self.assertEqual(compute_video_window_size(1920, 1080, 800, 500), (800, 450))
        # Enforces minimum window dimensions
        self.assertEqual(compute_video_window_size(2560, 400, 400, 300), (400, 187))

    def test_video_playback_resizes_and_restores_with_animation(self):
        """Playback resizes window to video aspect ratio relative to current window, and Back animates back."""
        sizes = []
        anim_calls = []
        cur_size = [1400, 900]
        is_fs = [False]

        self.win.get_width = lambda: cur_size[0]
        self.win.get_height = lambda: cur_size[1]
        self.win.get_default_size = lambda: tuple(cur_size)
        self.win.get_mapped = lambda: True
        self.win.is_fullscreen = lambda: is_fs[0]
        self.win.is_maximized = lambda: False
        self.win.set_default_size = lambda w, h: (cur_size.__setitem__(0, w), cur_size.__setitem__(1, h), sizes.append((w, h)))
        self.win._animate_window_size = lambda w, h, duration_ms=220, on_done=None: (
            anim_calls.append((w, h)),
            cur_size.__setitem__(0, w),
            cur_size.__setitem__(1, h),
            on_done() if callable(on_done) else None,
        )

        # 1. Start loading from details (captures 1400x900)
        self.win.main_stack.set_visible_child_name("details")
        self.win._show_player_loading_ui("Loading...", "Movie")
        self.assertEqual(self.win._pre_playback_window_size, (1400, 900))

        # 2. Video loads at 1920x1080 -> resizes to 1400x788 with animation
        self.win.mpv = MagicMock()
        self.win.mpv.__getitem__ = lambda _s, k: False if k == "fullscreen" else None
        props = {"vid": 1, "video-params/dw": 1920, "video-params/dh": 1080}
        self.win.mpv._get_property = lambda k: props.get(k)
        # Not while the loading screen shows: it would move the spinner.
        self.win.is_loading_stream = True
        self.win._fit_window_to_video()
        self.assertEqual(anim_calls, [])
        self.win.is_loading_stream = False
        self.win._fit_window_to_video()
        self.assertEqual(anim_calls[-1], (1400, 788))
        self.assertEqual(tuple(cur_size), (1400, 788))

        # 3. Same-aspect reconfig (e.g. 720p adaptive switch) does not re-animate
        count_before = len(anim_calls)
        props["video-params/dw"], props["video-params/dh"] = 1280, 720
        self.win._fit_window_to_video()
        self.assertEqual(len(anim_calls), count_before)

        # 4. Fullscreen playback does not resize
        is_fs[0] = True
        props["video-params/dw"], props["video-params/dh"] = 1440, 1080
        self.win._fit_window_to_video(force=True)
        self.assertEqual(len(anim_calls), count_before)
        is_fs[0] = False

        # 5. Next episode with 4:3 aspect still scales relative to original 1400x900
        props["video-params/dw"], props["video-params/dh"] = 1440, 1080
        self.win._fit_window_to_video()
        self.assertEqual(anim_calls[-1], (1200, 900))
        self.assertEqual(self.win._pre_playback_window_size, (1400, 900))

        # 6. Closing player animates back to 1400x900 and clears state
        self.win.nav_stack = [{"main_page": "details"}]
        self.win._close_player(remove_torrent=True)
        self.assertEqual(anim_calls[-1], (1400, 900))
        self.assertEqual(tuple(cur_size), (1400, 900))
        self.assertIsNone(self.win._pre_playback_window_size)

    def test_fullscreen_check_does_not_ask_mpv(self):
        """mpv's fullscreen flag is mirrored into is_fs; asking mpv waited
        for its core on the UI thread while a file loaded."""
        from src.window import PopcornBoxWindow
        win = MagicMock()
        win._safe_window_call = lambda name, default: False
        win.mpv.__getitem__.side_effect = AssertionError("asked mpv")
        win.is_fs = False
        self.assertFalse(PopcornBoxWindow._is_window_fullscreen_or_maximized(win))
        win.is_fs = True
        self.assertTrue(PopcornBoxWindow._is_window_fullscreen_or_maximized(win))
        win._safe_window_call = lambda name, default: name == "is_maximized"
        win.is_fs = False
        self.assertTrue(PopcornBoxWindow._is_window_fullscreen_or_maximized(win))

    def test_animate_window_size_uses_timed_animation_when_mapped(self):
        from gi.repository import Adw
        from src.window import PopcornBoxWindow

        win = Adw.ApplicationWindow()
        self.addCleanup(win.destroy)
        cur_size = [1136, 710]
        applied = []
        created_anims = []
        win.get_width = lambda: cur_size[0]
        win.get_height = lambda: cur_size[1]
        win.get_default_size = lambda: tuple(cur_size)
        win.get_mapped = lambda: True
        win.is_fullscreen = lambda: False
        win.is_maximized = lambda: False
        win.set_default_size = lambda w, h: applied.append((w, h))
        win._safe_window_call = PopcornBoxWindow._safe_window_call.__get__(win, Adw.ApplicationWindow)
        win._is_window_fullscreen_or_maximized = PopcornBoxWindow._is_window_fullscreen_or_maximized.__get__(win, Adw.ApplicationWindow)
        win._current_or_default_window_size = PopcornBoxWindow._current_or_default_window_size.__get__(win, Adw.ApplicationWindow)

        orig_new = Adw.TimedAnimation.new

        def _spy_new(*args, **kwargs):
            anim = orig_new(*args, **kwargs)
            created_anims.append(anim)
            return anim

        with patch.object(Adw.TimedAnimation, "new", side_effect=_spy_new):
            PopcornBoxWindow._animate_window_size(win, 1136, 639, duration_ms=150)

        self.assertEqual(len(created_anims), 1)
        self.assertIsInstance(created_anims[0], Adw.TimedAnimation)
        self.assertEqual(created_anims[0].get_easing(), Adw.Easing.EASE_OUT_CUBIC)
        self.assertFalse(win._window_resize_animating)
        self.assertEqual(applied[-1], (1136, 639))


if __name__ == "__main__":
    unittest.main()
