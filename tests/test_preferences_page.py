"""Preferences as a page of the main window (src/preferences_page.py)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

_schema_dir = tempfile.TemporaryDirectory()
_schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if _schema_path.exists():
    (Path(_schema_dir.name) / _schema_path.name).write_text(_schema_path.read_text())
    subprocess.run(["glib-compile-schemas", _schema_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = _schema_dir.name

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, Gtk  # noqa: E402

_res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if _res_file.exists():
    try:
        Gio.resources_register(Gio.Resource.load(str(_res_file)))
    except Exception:
        pass


@unittest.skipUnless(_res_file.exists(), "needs the built resources (Preferences template)")
class TestPreferencesPage(unittest.TestCase):
    def setUp(self):
        Adw.init()
        from src.preferences_page import PreferencesView, SECTION_ATTRS
        self.sections = SECTION_ATTRS
        self.win = MagicMock()
        self.view = PreferencesView(self.win)

    def _rows(self):
        rows, i = [], 0
        while (row := self.view.sidebar.get_row_at_index(i)) is not None:
            icon = row.get_child().get_first_child()
            rows.append((row._section, icon.get_icon_name(), icon.get_next_sibling().get_label()))
            i += 1
        return rows

    def test_every_section_is_listed_with_icon_and_title(self):
        rows = self._rows()
        self.assertEqual([r[0] for r in rows], list(self.sections))
        self.assertTrue(all(icon and title for _name, icon, title in rows))
        self.assertEqual(rows[0][2], "General")
        self.assertEqual(self.view.sections.get_visible_child_name(), "general_page")

    def test_sidebar_switches_section(self):
        self.view.show_section("downloads_page")
        self.assertEqual(self.view.sections.get_visible_child_name(), "downloads_page")

    def test_subpages_open_in_the_page_and_close_on_section_change(self):
        sub = Adw.NavigationPage(title="Provider Priority", child=Gtk.Label())
        self.view.prefs.push_subpage(sub)
        self.assertIs(self.view.nav.get_visible_page(), sub)
        self.view.show_section("general_page")
        self.assertIs(self.view.nav.get_visible_page(), self.view._root_page)

    def test_dialogs_open_on_the_main_window(self):
        self.assertIs(self.view.prefs._dialog_parent(), self.win)

    def test_leaving_applies_once(self):
        closed = []
        self.view.prefs.connect("closed", lambda *_a: closed.append(True))
        self.view.finish()
        self.view.finish()
        self.assertEqual(closed, [True])

    def test_auto_card_size_updates_preview_and_width_title(self):
        from unittest.mock import patch
        from src import app_prefs, appearance, database
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_db = Path(tmpdir) / "data.json"
            with patch.object(database, "DB_FILE", temp_db):
                database.reset_json_cache()
                database._ensure_db()
                appearance.set_viewport_width(800)
                self.addCleanup(database.reset_json_cache)
                self.addCleanup(appearance.set_viewport_width, 0)
                row = self.view.prefs._pref_rows["poster_card_auto"]
                self.assertTrue(app_prefs.get("poster_card_auto"))
                self.assertTrue(row.get_active())
                self.view.prefs._update_poster_preview()
                self.assertIn("(Auto)", self.view.prefs._poster_preview_size.get_label())
                row.set_active(False)
                self.assertFalse(app_prefs.get("poster_card_auto"))
                self.assertNotIn("(Auto)", self.view.prefs._poster_preview_size.get_label())
                row.set_active(True)
                self.assertTrue(app_prefs.get("poster_card_auto"))
                self.assertIn("(Auto)", self.view.prefs._poster_preview_size.get_label())

    def test_appearance_card_changes_sync_immediately_without_clearing_hosted_discover(self):
        from unittest.mock import patch
        from gi.repository import GLib
        from src import app_prefs, database
        from src.movie_widget import MovieWidget
        from src.window_discover import DiscoverFeedMixin
        from src.window_card_layout import CardLayoutMixin

        with tempfile.TemporaryDirectory() as tmpdir:
            temp_db = Path(tmpdir) / "data.json"
            with patch.object(database, "DB_FILE", temp_db):
                database.reset_json_cache()
                database._ensure_db()
                self.addCleanup(database.reset_json_cache)

                class HostWin(DiscoverFeedMixin, CardLayoutMixin):
                    pass

                win = HostWin()
                win.main_stack = Adw.ViewStack()
                win.main_stack.add_named(Gtk.Label(), "library")
                win.main_stack.add_named(Gtk.Label(), "preferences")
                win.main_stack.set_visible_child_name("preferences")
                win.library_stack = Adw.ViewStack()
                win.library_stack.add_named(Gtk.Label(), "discover")
                win.library_stack.set_visible_child_name("discover")

                card = MovieWidget({"id": "tt1234567", "title": "Demo", "type": "movie"}, lambda *_a: None)
                win.discover_box = Gtk.Box()
                win.discover_box.append(card)
                win._discover_views = {"home": {"box": win.discover_box}}
                win._refresh_discover_page = MagicMock()

                self.view.prefs.win = win
                self.assertIn("live_tv_landscape", self.view.prefs._pref_refreshers)

                self.view.prefs._on_pref_widget_changed("poster_landscape", True)
                # Flush the short restyle debounce and verify discover_box wasn't wiped.
                self.view.prefs._apply_live_card_restyle()
                self.assertTrue(card._landscape)
                win._refresh_discover_page.assert_not_called()

                # Continue Watching is updated in place on close, without a rebuild.
                win._update_continue_watching_section = MagicMock()
                self.view.prefs._on_pref_widget_changed("home_cw_rows", 0)
                self.assertFalse(self.view.prefs._discover_dirty)
                self.view.prefs._on_defaults_dialog_closed()
                while GLib.MainContext.default().pending():
                    GLib.MainContext.default().iteration(False)
                win._update_continue_watching_section.assert_called_once()
                win._refresh_discover_page.assert_not_called()

                # Structure change while Preferences page is open defers until close.
                self.view.prefs._on_pref_widget_changed("home_show_hero", False)
                self.assertTrue(self.view.prefs._discover_dirty)
                win._refresh_discover_page.assert_not_called()

                # Closing Preferences after returning to library applies the deferred rebuild.
                win.main_stack.set_visible_child_name("library")
                self.view.finish()
                ctx = GLib.MainContext.default()
                while ctx.pending():
                    ctx.iteration(False)
                win._refresh_discover_page.assert_called_once()


@unittest.skipUnless(_res_file.exists(), "needs the built resources (Preferences template)")
class TestPreferencesNavigation(unittest.TestCase):
    """Opening, leaving and returning, on a real stack with the window's
    navigation methods."""

    def setUp(self):
        Adw.init()
        from gi.repository import GLib
        from src.window_navigation import NavigationMixin
        self.GLib = GLib

        class Win(NavigationMixin):
            pass

        win = Win()
        win.mpv = MagicMock()
        win.main_stack = Adw.ViewStack()
        win.main_stack.add_named(Gtk.Label(), "library")
        win.main_stack.add_named(Gtk.Label(), "history")
        win.main_stack.set_visible_child_name("library")
        win.nav_stack = []
        win._push_current_nav_state = lambda: win.nav_stack.append(
            {"main_page": win.main_stack.get_visible_child_name()})
        self.win = win

    def _idle(self):
        ctx = self.GLib.MainContext.default()
        while ctx.pending():
            ctx.iteration(False)

    def test_open_shows_the_page_and_records_where_from(self):
        self.win._open_preferences()
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "preferences")
        self.assertEqual(self.win.nav_stack, [{"main_page": "library"}])
        self.win._open_preferences()  # already open: nothing more
        self.assertEqual(len(self.win.nav_stack), 1)

    def test_leaving_applies_and_drops_the_page(self):
        self.win._open_preferences()
        view = self.win._preferences_view
        closed = []
        view.prefs.connect("closed", lambda *_a: closed.append(True))
        self.win.main_stack.set_visible_child_name("history")
        self._idle()
        self.assertEqual(closed, [True])
        self.assertIsNone(view.get_parent())
        self.assertIsNone(self.win._preferences_view)

    def test_leaving_keeps_the_stack_page(self):
        """Removing a page during AdwViewStack's transition crashed the app,
        so only the page's contents are dropped."""
        self.win._open_preferences()
        host = self.win.main_stack.get_child_by_name("preferences")
        self.win.main_stack.set_visible_child_name("history")
        self._idle()
        self.assertIs(self.win.main_stack.get_child_by_name("preferences"), host)
        self.assertIsNone(host.get_first_child())
        self.win._open_preferences()
        self.assertIs(self.win._preferences_view.get_parent(), host)
        self.assertIs(host.get_first_child(), host.get_last_child())

    def test_back_from_another_page_reopens_it(self):
        self.win._open_preferences()
        first = self.win._preferences_view
        self.win.main_stack.set_visible_child_name("history")
        self._idle()
        self.win._restore_nav_entry({"main_page": "preferences"})
        self.assertEqual(self.win.main_stack.get_visible_child_name(), "preferences")
        self.assertIsNot(self.win._preferences_view, first)

    def test_back_reopens_the_section_that_was_open(self):
        self.win._open_preferences()
        self.win.main_stack.set_visible_child_name("history")
        self._idle()
        self.win._restore_nav_entry({"main_page": "preferences", "prefs_section": "addons_page"})
        self.assertEqual(self.win._preferences_view.current_section(), "addons_page")

    def test_plugins_row_keeps_preferences_in_history(self):
        """Opening Plugins from Preferences must not go Back first, or Back
        from Plugins can't return to Preferences."""
        self.win._open_preferences()
        prefs = self.win._preferences_view.prefs
        self.win._go_back = MagicMock()
        self.win._open_plugins = MagicMock()
        prefs.prefs_custom_plugins_row.emit("activated")
        self.win._go_back.assert_not_called()
        self.win._open_plugins.assert_called_once_with(initial_tab="custom")

    def test_a_row_for_every_plugins_tab(self):
        self.win._open_preferences()
        prefs = self.win._preferences_view.prefs
        self.win._open_plugins = MagicMock()
        for row, tab in ((prefs.prefs_stremio_addons_row, "addons"), (prefs.prefs_nuvio_plugins_row, "nuvio"),
                         (prefs.prefs_cs_plugins_row, "cloudstream"), (prefs.prefs_custom_plugins_row, "custom")):
            self.win._open_plugins.reset_mock()
            row.emit("activated")
            self.win._open_plugins.assert_called_once_with(initial_tab=tab)


if __name__ == "__main__":
    unittest.main()
