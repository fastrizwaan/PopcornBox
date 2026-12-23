"""A grid or person page left while loading carries on when it is shown again."""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, GLib, Gtk

schema_dir = tempfile.TemporaryDirectory()
schema = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
(Path(schema_dir.name) / schema.name).write_text(schema.read_text())
subprocess.run(["glib-compile-schemas", schema_dir.name], check=True)
os.environ["GSETTINGS_SCHEMA_DIR"] = schema_dir.name
res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if res_file.exists():
    Gio.resources_register(Gio.Resource.load(str(res_file)))

from src.window_catalogs import CatalogLoadingMixin
from src.window_content import ContentGridMixin
from src.window_grid_resume import GridResumeMixin
from src.window_unique_batches import UniqueBatchesMixin


class Host(GridResumeMixin, ContentGridMixin, UniqueBatchesMixin, CatalogLoadingMixin):
    def __init__(self):
        self.page = "library"
        self.main_stack = MagicMock()
        self.main_stack.get_visible_child_name.side_effect = lambda: self.page
        self.content_flowbox, self.unique_flowbox = Gtk.FlowBox(), Gtk.FlowBox()
        self.content_request_id = self.unique_request_id = 1
        self._content_abort_event, self._unique_abort_event = threading.Event(), threading.Event()
        self.is_fetching_content = self.is_fetching_unique = False
        self.content_seen_ids = set()
        self.content_page = 3
        self.current_catalog = {"catalog_id": "c"}
        self.current_media_type = "movie"
        self.details_box = None
        self._fetch_content_page = MagicMock()
        self._load_next_unique_batch = MagicMock()
        self._set_discover_spinner_active = MagicMock()
        self._cancel_discover_batch_timer = MagicMock()
        self._update_flowbox_empty_state = MagicMock(return_value=False)
        self._on_unique_scroll = MagicMock()

    def _on_movie_clicked(self, *_a):
        pass


def pump(seconds=0.1):
    ctx, end = GLib.MainContext.default(), time.monotonic() + seconds
    while time.monotonic() < end:
        ctx.iteration(False)


def titles(flowbox):
    out, child = [], flowbox.get_first_child()
    while child is not None:
        out.append(child.get_child().get_text())
        child = child.get_next_sibling()
    return out


class TestGridResume(unittest.TestCase):
    def setUp(self):
        for p in (patch("src.movie_widget.MovieWidget", side_effect=lambda it, *a, **k: Gtk.Label(label=it["title"])),
                  patch("src.database.hydrate_items_from_metadata"),
                  patch("src.database.is_adult_content_hidden", return_value=False),
                  patch("src.database.is_hidden_watched", return_value=False),
                  patch("src.api.is_hidden_unreleased", return_value=False),
                  patch("src.window_unique_batches._extract_active_discover_query", return_value="")):
            p.start()
            self.addCleanup(p.stop)
        self.host = Host()
        self.items = [{"id": f"tt{n}", "title": f"Film number {n}", "type": "movie", "year": str(1950 + n)}
                      for n in range(40)]
        self.names = [it["title"] for it in self.items]

    def leave(self):
        self.host._cancel_all_background_fetching()
        self.host.page = "details"

    def come_back(self, kind):
        self.host.page = "library"
        self.host._resume_interrupted_grid(kind)
        pump()

    def test_see_all_cards_cut_off_by_a_click_come_back(self):
        self.host._append_flowbox(self.host.content_flowbox, self.items, self.host.content_seen_ids)
        self.leave()
        self.host._cancel_all_background_fetching()  # Play cancels again
        pump()
        self.assertEqual(len(titles(self.host.content_flowbox)), 12)
        self.come_back("content")
        self.assertEqual(titles(self.host.content_flowbox), self.names)

    def test_page_being_fetched_is_fetched_again_once(self):
        self.host.is_fetching_content = self.host.is_fetching_unique = True
        self.leave()
        self.host._cancel_all_background_fetching()
        self.come_back("content")
        self.come_back("unique")
        self.host._fetch_content_page.assert_called_once_with()
        self.host._load_next_unique_batch.assert_called_once_with()
        self.come_back("unique")
        self.host._load_next_unique_batch.assert_called_once_with()

    def test_unique_cards_cut_off_come_back(self):
        self.host._append_unique_slice_to_ui(self.items[:30], 1)
        self.leave()
        self.host._append_unique_slice_to_ui(self.items[30:], 1)  # queued by the worker
        pump()
        self.assertEqual(titles(self.host.unique_flowbox), [])
        self.come_back("unique")
        self.assertEqual(sorted(titles(self.host.unique_flowbox)), sorted(self.names))

    def test_late_worker_cards_show_after_coming_back(self):
        self.leave()
        self.come_back("unique")
        self.host._append_unique_slice_to_ui(self.items, 1)
        pump()
        self.assertEqual(titles(self.host.unique_flowbox), self.names)

    def test_a_refreshed_grid_drops_the_old_cards(self):
        self.host._append_unique_slice_to_ui(self.items, 1)
        self.leave()
        pump()
        self.host._forget_interrupted_grid("unique")
        self.come_back("unique")
        self.host._append_unique_slice_to_ui(self.items, 1)
        pump()
        self.assertEqual(titles(self.host.unique_flowbox), [])

    def test_person_page_keeps_loading_when_left(self):
        person = MagicMock(_fetch_gen=4)
        person.get_next_sibling.return_value = None
        self.host.person_box = MagicMock()
        self.host.person_box.get_first_child.return_value = person
        self.leave()
        self.assertEqual(person._fetch_gen, 4)


if __name__ == "__main__":
    unittest.main()
