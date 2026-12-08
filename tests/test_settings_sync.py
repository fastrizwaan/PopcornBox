"""Settings apply live, wherever they are changed (src/settings_sync.py).

Handlers used to belong to the Preferences dialog and were disconnected when
it closed, so later changes (backup restore, other windows) went stale.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Never touch the user's dconf.
os.environ["GSETTINGS_BACKEND"] = "memory"
sys.modules.setdefault("mpv", MagicMock())

_schema_dir = tempfile.TemporaryDirectory()
_schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if _schema_path.exists():
    (Path(_schema_dir.name) / _schema_path.name).write_text(_schema_path.read_text())
    subprocess.run(["glib-compile-schemas", _schema_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = _schema_dir.name

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, GLib

_res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if _res_file.exists():
    try:
        Gio.resources_register(Gio.Resource.load(str(_res_file)))
    except Exception:
        pass

from src import app_prefs, database, settings_sync
from src.preferences import settings


def _drain_idle():
    ctx = GLib.MainContext.default()
    while ctx.iteration(False):
        pass


class _Case(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.patch_db = patch.object(database, "DB_FILE", Path(self.temp_dir) / "data.json")
        self.patch_db.start()
        database._json_cache = None
        database._json_cache_valid = False
        database._ensure_db()
        for key in ("hide-adult-content", "kids-safe-mode", "subtitle-color"):
            settings.reset(key)
        settings_sync.ensure_app_sync()
        self.windows = []
        self.patch_windows = patch.object(settings_sync, "_app_windows", lambda: list(self.windows))
        self.patch_windows.start()
        _drain_idle()

    def tearDown(self):
        _drain_idle()
        self.patch_windows.stop()
        for key in ("hide-adult-content", "kids-safe-mode", "subtitle-color"):
            settings.reset(key)
        _drain_idle()
        self.patch_db.stop()
        database.reset_json_cache()
        shutil.rmtree(self.temp_dir, ignore_errors=True)


class TestContentFilters(_Case):
    def test_showing_18plus_turns_kids_mode_off_everywhere(self):
        settings.set_boolean("kids-safe-mode", True)
        self.assertTrue(database.is_kids_safe_mode())
        self.assertTrue(settings.get_boolean("hide-adult-content"))

        settings.set_boolean("hide-adult-content", False)
        self.assertFalse(settings.get_boolean("kids-safe-mode"))
        self.assertFalse(database.is_kids_safe_mode())
        self.assertFalse(database.is_adult_content_hidden())

    def test_change_refreshes_every_window_once(self):
        win = MagicMock(_destroyed=False, _content_filter_refresh_pending=False)
        self.windows.append(win)
        settings.set_boolean("kids-safe-mode", True)  # also flips hide-adult
        _drain_idle()
        win._on_addons_changed.assert_called_once()
        win._reload_details_page_for_content_filter.assert_called_once()

    def test_restore_pushes_database_filters_into_switches(self):
        database.set_kids_safe_mode(True)
        settings_sync.after_restore()
        self.assertTrue(settings.get_boolean("kids-safe-mode"))
        self.assertTrue(settings.get_boolean("hide-adult-content"))

    def test_startup_sync_follows_the_switches(self):
        database.set_setting("hide_adult_content", False)
        settings.set_boolean("hide-adult-content", True)
        database.set_setting("hide_adult_content", False)  # diverged mirror
        settings_sync.sync_content_filters_to_database()
        self.assertTrue(database.is_adult_content_hidden())


class TestWindowSettings(_Case):
    def test_player_follows_settings_until_window_closes(self):
        win = MagicMock(_destroyed=False, _settings_sync_ids=None)
        settings_sync.connect_window(win)
        settings.set_string("subtitle-color", "#123456")
        win.mpv.__setitem__.assert_any_call("sub-color", "#123456")

        settings_sync.disconnect_window(win)
        win.mpv.reset_mock()
        settings.set_string("subtitle-color", "#654321")
        win.mpv.__setitem__.assert_not_called()


class TestStreamPrefs(_Case):
    def _window_with_details(self):
        page = MagicMock(_destroyed=False, _fetching_streams=False)
        page.torrents = [{"name": "a"}]
        win = MagicMock(_destroyed=False, _stream_rerank_pending=False, _stream_refetch_pending=False)
        win.details_box.get_first_child.return_value = page
        win.main_stack.get_visible_child_name.return_value = "details"
        self.windows.append(win)
        return win, page

    def test_ranking_change_reorders_open_details_page(self):
        _win, page = self._window_with_details()
        app_prefs.set("stream_quality_order", ["4K", "1080p", "720p", "More"])
        _drain_idle()
        page.update_quality_dropdown.assert_called_once()
        page.fetch_torrents_async.assert_not_called()

    def test_plugin_change_refetches_open_details_page(self):
        _win, page = self._window_with_details()
        settings_sync.stream_sources_changed()
        _drain_idle()
        page.handle_addons_changed.assert_called_once()
        page.fetch_torrents_async.assert_called_once_with(force=False)


if __name__ == "__main__":
    unittest.main()
