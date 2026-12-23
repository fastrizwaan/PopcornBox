"""Settings apply live, wherever they are changed (src/settings_sync.py).

Handlers used to belong to the Preferences dialog and were disconnected when
it closed, so later changes (backup restore, other windows) went stale.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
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

from gi.repository import GObject

from src import app_prefs, app_settings, backup, database, settings_sync
from src.app_settings import settings


def _drain_idle():
    # A filter change clears caches on a worker, then refreshes from idle.
    ctx = GLib.MainContext.default()
    for _ in range(3):
        while ctx.iteration(False):
            pass
        worker = settings_sync._content_filter_worker
        if worker is not None:
            worker.join(5)


class _Case(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.patch_db = patch.object(database, "DB_FILE", Path(self.temp_dir) / "data.json")
        self.patch_db.start()
        database._json_cache = None
        database._json_cache_valid = False
        database._ensure_db()
        for key in ("hide-adult-content", "hide-restricted-content", "kids-safe-mode", "adults-only-r", "adults-only-content", "adults-only-18", "subtitle-color"):
            settings.reset(key)
        settings_sync.ensure_app_sync()
        settings.reload()
        self.windows = []
        self.patch_windows = patch.object(settings_sync, "_app_windows", lambda: list(self.windows))
        self.patch_windows.start()
        _drain_idle()

    def tearDown(self):
        _drain_idle()
        self.patch_windows.stop()
        for key in ("hide-adult-content", "hide-restricted-content", "kids-safe-mode", "adults-only-r", "adults-only-content", "adults-only-18", "subtitle-color"):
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

    def test_a_new_profile_shows_everything(self):
        self.assertFalse(settings.get_default("hide-adult-content"))
        with patch.object(database, "get_setting", side_effect=lambda key, default=None: default):
            self.assertFalse(database.is_adult_content_hidden())
        settings.set_boolean("kids-safe-mode", True)  # the filters still work
        self.assertTrue(database.is_adult_content_hidden())

    def test_hide_restricted_hides_18plus_and_showing_18plus_clears_it(self):
        settings.set_boolean("hide-adult-content", False)
        settings.set_boolean("hide-restricted-content", True)
        self.assertTrue(settings.get_boolean("hide-adult-content"))
        self.assertTrue(database.is_restricted_content_hidden())
        self.assertTrue(database.is_adult_content_hidden())

        settings.set_boolean("hide-adult-content", False)
        self.assertFalse(settings.get_boolean("hide-restricted-content"))
        self.assertFalse(database.is_adult_content_hidden())

    def test_adults_only_turns_the_hiding_filters_off_and_back(self):
        settings.set_boolean("kids-safe-mode", True)
        settings.set_boolean("adults-only-content", True)
        for key in ("kids-safe-mode", "hide-restricted-content", "hide-adult-content"):
            self.assertFalse(settings.get_boolean(key), key)
        self.assertTrue(database.is_adults_only_mode())
        self.assertTrue(database.is_adult_content_hidden())  # the filters run

        settings.set_boolean("hide-restricted-content", True)  # turns Hide 18+ on
        self.assertFalse(settings.get_boolean("adults-only-content"))
        self.assertFalse(database.is_adults_only_mode())

    def test_18_only_and_r_and_18_only_exclude_each_other(self):
        settings.set_boolean("adults-only-content", True)
        settings.set_boolean("adults-only-18", True)
        self.assertFalse(settings.get_boolean("adults-only-content"))
        self.assertFalse(settings.get_boolean("hide-adult-content"))
        self.assertTrue(database.is_18_only_mode())
        self.assertTrue(database.is_adults_only_mode())
        settings.set_boolean("adults-only-content", True)
        self.assertFalse(settings.get_boolean("adults-only-18"))
        settings.set_boolean("adults-only-18", True)
        settings.set_boolean("kids-safe-mode", True)  # turns Hide 18+ on
        self.assertFalse(settings.get_boolean("adults-only-18"))
        self.assertFalse(database.is_adults_only_mode())

    def test_18_only_library_keeps_18_plus(self):
        from src.window_common import filter_hidden_library_items
        items = [{"id": "tt1", "type": "movie", "title": "Family Film", "certification": "PG"},
                 {"id": "tt2", "type": "movie", "title": "Thriller", "certification": "R"},
                 {"id": "tt3", "type": "series", "title": "Show", "certification": "TV-MA"},
                 {"id": "tt4", "type": "movie", "title": "Adult", "certification": "NC-17"}]
        with patch.object(database, "get_cached_metadata", return_value=None):
            settings.set_boolean("adults-only-18", True)
            self.assertEqual([it["title"] for it in filter_hidden_library_items(list(items))],
                             ["Show", "Adult"])

    def _window(self, player=False):
        from src.window import PopcornBoxWindow
        win = MagicMock(_on_player_page=MagicMock(return_value=player))
        win._pass_key_to_player = lambda key: PopcornBoxWindow._pass_key_to_player(win, key)
        return (win, lambda: PopcornBoxWindow._on_next_rating_filter_shortcut(win),
                lambda: PopcornBoxWindow._on_toggle_kids_mode_shortcut(win))

    def _on(self):
        return {k for k in ("hide-adult-content", "hide-restricted-content", "kids-safe-mode", "adults-only-r",
                            "adults-only-content", "adults-only-18") if settings.get_boolean(k)}

    def test_ctrl_l_steps_through_each_only_mode_and_all(self):
        _win, ctrl_l, _ctrl_k = self._window()
        for key, mode in (("adults-only-r", "us-r"), ("adults-only-content", "us-r18"), ("adults-only-18", "us-18")):
            ctrl_l()
            self.assertEqual((self._on(), database.rating_mode()), ({key}, mode))
        ctrl_l()
        self.assertEqual((self._on(), database.is_adult_content_hidden()), (set(), False))
        ctrl_l()
        self.assertEqual(self._on(), {"adults-only-r"})

    def test_ctrl_k_switches_kids_mode_and_ctrl_l_does_not_leave_it(self):
        _win, ctrl_l, ctrl_k = self._window()
        settings.set_boolean("adults-only-18", True)
        ctrl_k()
        self.assertEqual(self._on(), {"hide-adult-content", "kids-safe-mode"})
        ctrl_l()
        self.assertEqual(database.rating_mode(), "kids")
        ctrl_k()
        self.assertEqual(self._on(), {"hide-adult-content"})

    def test_player_keeps_both_keys(self):
        win, ctrl_l, ctrl_k = self._window(player=True)
        before = self._on()
        ctrl_l()
        ctrl_k()
        self.assertEqual([c.args for c in win.mpv.command_async.call_args_list],
                         [("keypress", "Ctrl+l"), ("keypress", "Ctrl+k")])
        self.assertEqual(self._on(), before)

    def test_one_cache_clear_per_change(self):
        win = MagicMock(_destroyed=False, _content_filter_refresh_pending=False)
        self.windows.append(win)
        settings.set_boolean("kids-safe-mode", True)
        _drain_idle()
        with patch.object(settings_sync, "_clear_catalog_caches") as clear:
            settings.set_boolean("adults-only-18", True)  # turns three switches off
            _drain_idle()
        clear.assert_called_once_with(streams=True)
        self.assertEqual(win._on_addons_changed.call_count, 2)

    def test_main_thread_cache_reads_do_not_wait_for_workers(self):
        import time
        database.save_cached_metadata("tt9001", "movie", {"title": "Held", "type": "movie"})
        held, release = threading.Event(), threading.Event()

        def worker():
            with database._cache_db_lock:
                held.set()
                release.wait(5)

        t = threading.Thread(target=worker)
        t.start()
        held.wait(5)
        try:
            started = time.monotonic()
            self.assertEqual((database.get_cached_metadata("tt9001") or {}).get("title"), "Held")
            self.assertLess(time.monotonic() - started, 1.0)
        finally:
            release.set()
            t.join()

    def test_adults_only_library_keeps_r_and_18_plus(self):
        from src.window_common import filter_hidden_library_items
        items = [{"id": "tt1", "type": "movie", "title": "Family Film", "certification": "PG"},
                 {"id": "tt2", "type": "movie", "title": "Thriller", "certification": "R"},
                 {"id": "tt3", "type": "movie", "title": "Blockbuster", "certification": "PG-13"},
                 {"id": "tt4", "type": "movie", "title": "Adult", "certification": "NC-17"}]
        with patch.object(database, "get_cached_metadata", return_value=None):
            settings.set_boolean("adults-only-content", True)
            self.assertEqual([it["title"] for it in filter_hidden_library_items(list(items))],
                             ["Thriller", "Adult"])

    def test_only_mode_library_needs_a_known_us_rating(self):
        from src import window_common
        item = lambda n, title, cert, **more: {"id": f"tt55500{n}", "type": "movie", "title": title,  # noqa: E731
                                               "certification": cert, "certification_country": "IN", **more}
        items = [item(1, "Mild", "U/A 13+"), item(2, "Saved R", "A"), item(3, "Not asked yet", "A"),
                 {"id": "tt555004", "type": "movie", "title": "No rating"}]
        database.save_item_ratings({"movie:tt555002": {"certification": "A", "certification_country": "IN",
                                                        "us_certification": "R"}})
        settings.set_boolean("adults-only-content", True)
        answers = {"tt555001": "PG-13", "tt555003": "R", "tt555004": "NR"}
        titles = lambda: [it["title"] for it in window_common.filter_hidden_library_items(list(items))]  # noqa: E731
        with patch("src.tmdb_helper.fetch_tmdb_rating_by_imdb", side_effect=lambda i, **k: {
                "certification": "A", "certification_country": "IN", "us_certification": answers[i]}) as asked, \
                patch.object(settings_sync, "refresh_saved_lists", return_value=False) as refresh:
            self.assertEqual(titles(), ["Saved R"])
            for t in threading.enumerate():
                if t.name == "saved-title-ratings":
                    t.join(10)
            _drain_idle()
            refresh.assert_called_once()
            self.assertEqual(asked.call_count, 3)
            self.assertEqual(titles(), ["Saved R", "Not asked yet"])
            self.assertEqual(asked.call_count, 3)  # every answer was kept
        self.assertFalse(window_common._saved_ratings_asked)

    def test_first_of_several_us_ratings_saved_earlier_is_forgotten(self):
        conn = database._get_cache_db()
        for iid, us in (("tt777001", "NR"), ("tt777002", "R")):
            database.save_cached_metadata(iid, "movie", {
                "title": "Film", "certification": us, "certification_country": "US", "us_certification": us})
        conn.execute("DELETE FROM cache_meta WHERE key = 'us_rating_rule_v1'")
        conn.commit()
        with patch.object(database, "_cache_conn", None):
            database._get_cache_db()
        self.assertNotIn("certification", database.get_cached_metadata("tt777001"))
        self.assertEqual(database.get_cached_metadata("tt777002")["us_certification"], "R")

    def test_change_refreshes_every_window_once(self):
        win = MagicMock(_destroyed=False, _content_filter_refresh_pending=False)
        win.person_box.get_first_child.return_value = MagicMock(_destroyed=False)
        self.windows.append(win)
        settings.set_boolean("kids-safe-mode", True)  # also flips hide-adult
        _drain_idle()
        win._on_addons_changed.assert_called_once()
        win._reload_details_page_for_content_filter.assert_called_once()
        # A cast page behind the open title is rebuilt too.
        win.person_box.get_first_child().reload_details.assert_called_once()

    def test_filters_read_the_switch_itself(self):
        settings.set_boolean("hide-adult-content", False)
        self.assertFalse(database.is_adult_content_hidden())
        settings.set_boolean("kids-safe-mode", True)
        self.assertTrue(database.is_kids_safe_mode())
        self.assertTrue(database.is_adult_content_hidden())

    def test_library_lists_follow_the_content_filters(self):
        from src.window_common import filter_hidden_library_items
        items = [{"id": "tt1", "type": "movie", "title": "Family Film", "certification": "PG"},
                 {"id": "tt2", "type": "movie", "title": "Thriller", "certification": "R"},
                 {"id": "tt3", "type": "series", "title": "Indie Sex", "certification": "NR",
                  "genres": ["Documentary"]},
                 {"id": "tt4", "type": "movie", "title": "Adult", "certification": "NC-17"}]
        titles = lambda out: [it["title"] for it in out]  # noqa: E731
        with patch.object(database, "get_cached_metadata", return_value=None):
            settings.set_boolean("hide-adult-content", False)
            self.assertEqual(len(filter_hidden_library_items(list(items))), 4)
            settings.set_boolean("hide-adult-content", True)
            self.assertEqual(titles(filter_hidden_library_items(list(items))),
                             ["Family Film", "Thriller", "Indie Sex"])
            settings.set_boolean("hide-restricted-content", True)
            self.assertEqual(titles(filter_hidden_library_items(list(items))), ["Family Film"])

    def test_filter_change_repopulates_an_open_library_page(self):
        win = MagicMock(_destroyed=False, _content_filter_refresh_pending=False)
        win.main_stack.get_visible_child_name.return_value = "favorites"
        self.windows.append(win)
        settings.set_boolean("hide-restricted-content", True)
        _drain_idle()
        win._populate_local_db_page.assert_called_once_with("favorites")

    def test_filter_changed_in_preferences_refreshes_on_return(self):
        win = MagicMock(_destroyed=False, _content_filter_refresh_pending=False,
                        _content_filter_return_handler=None)
        win.main_stack.get_visible_child_name.return_value = "preferences"
        self.windows.append(win)
        settings.set_boolean("hide-restricted-content", True)
        _drain_idle()
        win._populate_local_db_page.assert_not_called()
        signal, on_page_changed = win.main_stack.connect.call_args[0]
        self.assertEqual(signal, "notify::visible-child-name")

        win.main_stack.get_visible_child_name.return_value = "history"
        win._update_continue_watching_section.reset_mock()
        on_page_changed(win.main_stack, None)
        _drain_idle()
        win._populate_local_db_page.assert_called_once_with("history")
        win._update_continue_watching_section.assert_called_once()
        win.main_stack.disconnect.assert_called_once()
        self.assertIsNone(win._content_filter_return_handler)

    def test_restore_announces_changed_values(self):
        seen = []
        cid = settings.connect("changed::kids-safe-mode", lambda _s, key: seen.append(key))
        try:
            database.set_setting("kids_safe_mode", True)  # as a restore writes it
            settings_sync.after_restore()
        finally:
            settings.disconnect(cid)
        self.assertEqual(seen, ["kids-safe-mode"])
        self.assertTrue(settings.get_boolean("hide-adult-content"))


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


class _Row(GObject.Object):
    active = GObject.Property(type=bool, default=False)


class TestStorage(_Case):
    def test_values_live_in_the_database(self):
        settings.set_int("volume", 55)
        self.assertEqual(database.get_setting("volume"), 55)
        settings.reset("volume")
        self.assertEqual(settings.get_int("volume"), 100)
        with self.assertRaises(KeyError):
            settings.get_boolean("no-such-key")

    def test_bind_is_two_way_and_ends_with_the_widget(self):
        row = _Row()
        settings.bind("show-anime-button", row, "active")
        self.assertTrue(row.props.active)
        row.props.active = False
        self.assertFalse(settings.get_boolean("show-anime-button"))
        settings.set_boolean("show-anime-button", True)
        self.assertTrue(row.props.active)
        del row
        settings.set_boolean("show-anime-button", False)  # binding drops itself
        settings.reset("show-anime-button")

    def test_backup_includes_every_setting(self):
        settings.set_string("subtitle-color", "#112233")
        data = backup.create_backup_data()["settings"]
        self.assertEqual(data["subtitle_color"], "#112233")
        for key in app_settings.SCHEMA:
            self.assertIn(app_settings.db_key(key), data)
        self.assertNotIn(app_settings.MIGRATED_FLAG, data)

    def test_gsettings_values_are_migrated_once(self):
        gs = Gio.Settings.new(app_settings.SCHEMA_ID)
        gs.set_string("subtitle-font", "Serif 20")
        gs.set_boolean("kids-safe-mode", True)
        try:
            app_settings.migrate_from_gsettings()
            self.assertEqual(settings.get_string("subtitle-font"), "Serif 20")
            self.assertTrue(database.is_kids_safe_mode())
            database.set_setting("subtitle_font", "Sans 10")
            app_settings.migrate_from_gsettings()  # already done: no overwrite
            self.assertEqual(settings.get_string("subtitle-font"), "Sans 10")
        finally:
            gs.reset("subtitle-font")
            gs.reset("kids-safe-mode")


if __name__ == "__main__":
    unittest.main()
