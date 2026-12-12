import unittest
import sys
import os
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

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
from gi.repository import Gtk, Gio

res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if res_file.exists():
    try:
        Gio.resources_register(Gio.Resource.load(str(res_file)))
    except Exception:
        pass

from src.window import PopcornBoxWindow
from src.window_discover import _first_feed_child


def _children(box):
    out = []
    c = box.get_first_child()
    while c is not None:
        out.append(c)
        c = c.get_next_sibling()
    return out


class TestDiscoverLoadingPlaceholder(unittest.TestCase):
    """A slow first fetch (empty cache on a new install) shows a spinner, and
    rows that arrive after the batch gave up still render."""

    def setUp(self):
        self.win = PopcornBoxWindow.__new__(PopcornBoxWindow)
        self.win._discover_views = {}
        self.win.current_language = None
        self.win.current_country = None
        self.win.current_year = None
        self.win.current_genre = None
        self.win._discover_catalog_list = [{"title": "Popular"}]
        self.win._discover_next_row_index = 1
        self.win._discover_is_loading_rows = False
        self.win.discover_request_id = 7
        self.win._get_discover_view_key = lambda: "home"
        self.win._set_discover_spinner_active = lambda active: None
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.win.discover_box = self.box

    def test_empty_page_gets_spinner_that_is_not_feed_content(self):
        self.win._show_discover_loading_placeholder(self.box)
        kids = _children(self.box)
        self.assertEqual(len(kids), 1)
        self.assertTrue(getattr(kids[0], "_is_loading_placeholder", False))
        self.assertIsNone(_first_feed_child(self.box))
        # Only one spinner however many batches start.
        self.win._show_discover_loading_placeholder(self.box)
        self.assertEqual(len(_children(self.box)), 1)

    def test_no_spinner_once_a_row_is_shown(self):
        row = Gtk.Box()
        row._is_catalog_row = True
        self.box.append(row)
        self.win._show_discover_loading_placeholder(self.box)
        self.assertEqual(_children(self.box), [row])

    def test_empty_state_replaces_spinner(self):
        self.win._show_discover_loading_placeholder(self.box)
        self.win._append_discover_empty_state(self.box)
        kids = _children(self.box)
        self.assertEqual(len(kids), 1)
        self.assertFalse(getattr(kids[0], "_is_loading_placeholder", False))
        self.assertTrue(self.box._has_empty_label)

    def test_late_rows_pending_keep_spinner(self):
        self.win._show_discover_loading_placeholder(self.box)
        slot = Gtk.Box()
        slot._awaiting_late_row = True
        self.box.append(slot)
        self.win._finish_discover_late_rows(self.box)
        self.assertFalse(getattr(self.box, "_has_empty_label", False))

    def test_last_late_row_failing_shows_empty_state(self):
        self.win._show_discover_loading_placeholder(self.box)
        self.win._finish_discover_late_rows(self.box)
        self.assertTrue(self.box._has_empty_label)
        self.assertIsNone(getattr(self.box, "_loading_placeholder", None))

    def test_late_row_check_waits_for_remaining_batches(self):
        self.win._discover_next_row_index = 0
        self.win._show_discover_loading_placeholder(self.box)
        self.win._finish_discover_late_rows(self.box)
        self.assertFalse(getattr(self.box, "_has_empty_label", False))

    def test_next_batch_starts_when_last_slow_row_lands(self):
        self.win._discover_next_row_index = 0
        self.win._discover_resume_after_late = 7
        calls = []
        self.win._load_next_discover_batch = lambda req_id, batch_size=4: calls.append((req_id, batch_size))
        slot = Gtk.Box()
        slot._awaiting_late_row = True
        self.box.append(slot)
        self.win._finish_discover_late_rows(self.box)
        self.assertEqual(calls, [])
        slot._awaiting_late_row = False
        self.win._finish_discover_late_rows(self.box)
        self.assertEqual(calls, [(7, 4)])
        self.assertIsNone(self.win._discover_resume_after_late)

    def test_superseded_request_does_not_resume(self):
        self.win._discover_next_row_index = 0
        self.win._discover_resume_after_late = 6
        calls = []
        self.win._load_next_discover_batch = lambda req_id, batch_size=4: calls.append(req_id)
        self.win._finish_discover_late_rows(self.box)
        self.assertEqual(calls, [])

    def test_status_text_names_the_row_being_loaded(self):
        self.win._discover_catalog_list = [
            {"title": "Popular - Movies", "catalog_id": "popular", "media_type": "movie"},
            {"title": "Some Addon", "catalog_id": "x", "media_type": "movie"},
        ]
        text = self.win._discover_loading_text
        self.assertEqual(text(["Popular - Movies"]), "Finding the most popular movies right now…")
        self.assertEqual(text(["Some Addon"]), "Loading Some Addon…")
        self.assertEqual(text([]), "Putting it all together…")
        self.assertEqual(text(["Popular - Movies"], hero_wait=True), "Setting the spotlight…")
        self.assertNotIn("rating", " ".join(text([t]) for t in ("Popular - Movies", "Some Addon")).lower())

class TestFirstHomeReveal(unittest.TestCase):
    """The first Home is held behind the loading screen until every row has
    landed, then shown in one piece."""

    def setUp(self):
        self.win = PopcornBoxWindow.__new__(PopcornBoxWindow)
        self.win._discover_catalog_list = [{"title": "A"}, {"title": "B"}]
        self.win._discover_next_row_index = 2
        self.win._discover_is_loading_rows = False
        self.win.discover_request_id = 1
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.box._is_home_feed = True
        self.win.discover_box = self.box

    def _show(self, first_launch=True):
        with patch("src.database.get_setting", return_value=not first_launch), \
             patch("gi.repository.GLib.timeout_add_seconds"):
            self.win._show_discover_loading_placeholder(self.box)

    def _row(self, awaiting=False):
        row = Gtk.Box()
        row._is_populated = True
        row._is_catalog_row = True
        row._hidden_for_reveal = True
        row.set_visible(False)
        row._awaiting_late_row = awaiting
        self.box.append(row)
        return row

    def test_first_launch_holds_later_launches_do_not(self):
        self._show(first_launch=True)
        self.assertTrue(getattr(self.box, "_hold_reveal", False))
        other = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        other._is_home_feed = True
        with patch("src.database.get_setting", return_value=True):
            self.win._show_discover_loading_placeholder(other)
        self.assertFalse(getattr(other, "_hold_reveal", False))

    def test_waits_while_rows_remain_then_reveals_all(self):
        self._show()
        row = self._row()
        late = Gtk.Box()
        late._awaiting_late_row = True
        self.box.append(late)
        with patch("src.database.set_setting") as set_setting:
            self.win._maybe_reveal_discover_feed(self.box)
            self.assertTrue(self.box._hold_reveal)
            self.assertFalse(row.get_visible())
            late._awaiting_late_row = False
            self.win._discover_is_loading_rows = True
            self.win._maybe_reveal_discover_feed(self.box)
            self.assertTrue(self.box._hold_reveal)
            self.win._discover_is_loading_rows = False
            self.win._maybe_reveal_discover_feed(self.box)
        self.assertFalse(self.box._hold_reveal)
        self.assertTrue(row.get_visible())
        self.assertIsNone(getattr(self.box, "_loading_placeholder", None))
        set_setting.assert_called_with("home_loaded_once", True)

    def test_deferred_row_top_ups_start_at_reveal(self):
        self._show()
        self._row()
        started = []
        self.box._deferred_topups = [lambda: started.append(1)]
        with patch("src.database.set_setting"):
            self.win._reveal_discover_feed(self.box)
        self.assertEqual(started, [1])
        self.assertEqual(self.box._deferred_topups, [])

    def test_reveal_with_nothing_loaded_keeps_loading_screen(self):
        self._show()
        with patch("src.database.set_setting") as set_setting:
            self.win._reveal_discover_feed(self.box)
        self.assertIsNotNone(getattr(self.box, "_loading_placeholder", None))
        set_setting.assert_not_called()


if __name__ == "__main__":
    unittest.main()
