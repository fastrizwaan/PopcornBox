import os
import subprocess
import sys
import tempfile
import time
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

from gi.repository import Gio
res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if res_file.exists():
    try:
        Gio.resources_register(Gio.Resource.load(str(res_file)))
    except Exception:
        pass

from src import window
from src.details_page import MovieDetailsPage


class TestStartFromBeginning(unittest.TestCase):
    def make_win(self):
        win = MagicMock()
        win._consume_start_from_beginning = window.PopcornBoxWindow._consume_start_from_beginning.__get__(win, window.PopcornBoxWindow)
        return win

    def request(self, win, ids=("tt1",), season=1, episode=3, until=None):
        win._start_from_beginning = {"ids": list(ids), "season": season, "episode": episode,
                                     "until": until if until is not None else time.time() + 120}

    def test_matching_episode_consumed_once(self):
        win = self.make_win()
        self.request(win)
        self.assertTrue(win._consume_start_from_beginning(["tmdb:9", "tt1"], 1, 3))
        self.assertFalse(win._consume_start_from_beginning(["tt1"], 1, 3))

    def test_other_episode_or_title_does_not_consume(self):
        win = self.make_win()
        self.request(win)
        self.assertFalse(win._consume_start_from_beginning(["tt1"], 1, 4))
        self.assertFalse(win._consume_start_from_beginning(["tt2"], 1, 3))
        self.assertTrue(win._consume_start_from_beginning(["tt1"], "1", "3"))

    def test_movie(self):
        win = self.make_win()
        self.request(win, season=None, episode=None)
        self.assertTrue(win._consume_start_from_beginning(["tt1"], None, None))

    def test_expired_request_is_dropped(self):
        win = self.make_win()
        self.request(win, until=time.time() - 1)
        self.assertFalse(win._consume_start_from_beginning(["tt1"], 1, 3))
        self.assertIsNone(win._start_from_beginning)

    def test_restart_click_records_request_and_plays(self):
        page = MagicMock()
        page.media_type = "series"
        page.is_channel = False
        page.selected_season = 1
        page.selected_episode = 3
        page.movie_stub = {"id": "tmdb:9", "imdb_id": "tt1", "alias_ids": ["slug:x"]}
        page.movie_details = {"imdb_id": "tt1"}
        page.selected_video = None
        page._playback_ids = MovieDetailsPage._playback_ids.__get__(page, MovieDetailsPage)
        page._on_continue_clicked = MovieDetailsPage._on_continue_clicked.__get__(page, MovieDetailsPage)
        MovieDetailsPage._on_restart_clicked(page, None)
        req = page.window._start_from_beginning
        self.assertEqual(set(req["ids"]), {"tmdb:9", "tt1", "slug:x"})
        self.assertEqual((req["season"], req["episode"]), (1, 3))
        page.on_watch_clicked.assert_called_once()
        # From 0:00 on the same link Continue would use.
        self.assertEqual(page._play_mode, "remembered")


if __name__ == "__main__":
    unittest.main()
