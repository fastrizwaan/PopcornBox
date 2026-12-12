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

    def test_status_text_follows_rows_and_rating_checks(self):
        text = PopcornBoxWindow._discover_loading_text
        self.assertEqual(text({"Popular - Movies": [0, 0]}), "Fetching Popular - Movies…")
        self.assertEqual(text({"Popular - Movies": [0, 0], "Trending - Movies": [0, 0]}),
                         "Fetching Popular - Movies and 1 more…")
        self.assertEqual(text({"Popular - Movies": [7, 18], "Trending - Movies": [5, 16]}),
                         "Checking age ratings: 12 of 34 titles")


if __name__ == "__main__":
    unittest.main()
