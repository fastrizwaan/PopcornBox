import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())


def _stream(title, url, **extra):
    return dict({"stream_title": title, "title": title, "url": url, "is_http": True,
                 "quality": "1080p", "addon_name": "NetGlass", "addon_names": ["NetGlass"]}, **extra)


ENGLISH = _stream("NetGlass 1080p (English) Gajab Raat 1080p | English | 1.76 GB",
                  "https://cdn.example/resource/aaa.mp4?sign=1&t=1")
HINDI = _stream("NetGlass 1080p (Hindi) Gajab Raat 1080p | Hindi | 1.76 GB",
                "https://cdn.example/resource/bbb.mp4?sign=2&t=2")


class _DbTestCase(unittest.TestCase):
    def setUp(self):
        from src import database
        self.temp_dir = tempfile.TemporaryDirectory()
        db_dir = Path(self.temp_dir.name) / "popcorn-box" / "config"
        db_dir.mkdir(parents=True, exist_ok=True)
        self.patchers = [patch("src.database.DB_FILE", db_dir / "data.json"),
                         patch("src.database.CONFIG_DIR", db_dir)]
        for p in self.patchers:
            p.start()
        database.close_cache_db()
        database._json_cache_valid = False
        database._json_cache = None

    def tearDown(self):
        from src import database
        database.reset_json_cache()
        database.close_cache_db()
        for p in self.patchers:
            p.stop()
        self.temp_dir.cleanup()


class StreamHistoryStoreTests(_DbTestCase):
    def test_played_streams_kept_newest_first(self):
        from src import database
        database.save_working_stream("tt39631280", None, None, ENGLISH)
        database.save_playback_preferences("tt39631280", None, None, HINDI, {})
        history = database.get_stream_history(["tt39631280"])
        self.assertEqual([h["url"] for h in history], [HINDI["url"], ENGLISH["url"]])
        # The working stream is the last one; the English one is not lost.
        self.assertEqual(database.get_working_stream("tt39631280")["url"], HINDI["url"])

    def test_fresh_link_of_same_file_replaces_entry(self):
        from src import database
        database.save_working_stream("tt1", None, None, ENGLISH)
        database.save_working_stream("tt1", None, None, HINDI)
        fresh = dict(ENGLISH, url="https://cdn.example/resource/aaa.mp4?sign=9&t=9")
        database.save_working_stream("tt1", None, None, fresh)
        history = database.get_stream_history("tt1")
        self.assertEqual([h["url"] for h in history], [fresh["url"], HINDI["url"]])

    def test_proxied_links_to_different_files_are_different(self):
        from src import database
        proxy = "https://proxy.example/?url={}&exp=1&sig=x"
        a = _stream("A", proxy.format("https%3A%2F%2Fcdn.example%2Fa.mp4"))
        b = _stream("B", proxy.format("https%3A%2F%2Fcdn.example%2Fb.mp4"))
        database.save_working_stream("tt1", None, None, a)
        database.save_working_stream("tt1", None, None, b)
        self.assertEqual(len(database.get_stream_history("tt1")), 2)

    def test_history_is_per_episode_and_capped(self):
        from src import database
        for i in range(database.STREAM_HISTORY_PER_ITEM + 3):
            database.save_working_stream("tt2", 1, 2, _stream(f"S{i}", f"https://cdn.example/{i}.mp4"))
        self.assertEqual(len(database.get_stream_history("tt2", 1, 2)), database.STREAM_HISTORY_PER_ITEM)
        self.assertEqual(database.get_stream_history("tt2", 1, 3), [])
        self.assertEqual(database.get_stream_history("tt2"), [])

    def test_merges_history_saved_under_other_ids(self):
        from src import database
        route = "netglass:https://netglass.live/watch/gajab-raat"
        database.save_working_stream(route, None, None, ENGLISH)
        database.save_working_stream("tt39631280", None, None, HINDI)
        history = database.get_stream_history([route, "tt39631280"])
        self.assertEqual([h["url"] for h in history], [HINDI["url"], ENGLISH["url"]])

    def test_failure_forgets_only_a_stream_that_never_worked(self):
        from src import database
        database.save_working_stream("tt3", None, None, ENGLISH)
        database.save_working_stream("tt3", None, None, HINDI)
        # The English one played days ago; its link expires now.
        settings = database._read_db()["settings"]
        for e in settings["stream_history_tt3__"]:
            if e["url"] == ENGLISH["url"]:
                e["first_played_at"] = time.time() - 3 * 86400
        database._write_db(database._read_db())
        database.clear_working_stream("tt3", None, None, failed_stream=ENGLISH)
        database.clear_working_stream("tt3", None, None, failed_stream=HINDI)
        self.assertEqual([h["url"] for h in database.get_stream_history("tt3")], [ENGLISH["url"]])


class _UiTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._schema_dir = tempfile.TemporaryDirectory()
        schema = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
        if schema.exists():
            (Path(cls._schema_dir.name) / schema.name).write_text(schema.read_text())
            subprocess.run(["glib-compile-schemas", cls._schema_dir.name], check=True)
            os.environ["GSETTINGS_SCHEMA_DIR"] = cls._schema_dir.name
        from gi.repository import Gio
        res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
        if res_file.exists():
            try:
                Gio.resources_register(Gio.Resource.load(str(res_file)))
            except Exception:
                pass

    @classmethod
    def tearDownClass(cls):
        cls._schema_dir.cleanup()


class StreamHistoryLabelTests(_UiTestCase):
    def test_label_names_language_provider_quality_size_and_when(self):
        from src.details_page import stream_history_label
        now = time.time()
        entry = dict(ENGLISH, played_at=now - 3 * 86400)
        self.assertEqual(stream_history_label(entry, now), "English · NetGlass · 1080p · 1.76 GB — 3 days ago")
        self.assertTrue(stream_history_label(dict(HINDI, played_at=now), now).endswith("— today"))

    def test_label_prefers_audio_track_that_played(self):
        from src.details_page import stream_history_label
        entry = dict(HINDI, audio_track_lang="eng")
        self.assertTrue(stream_history_label(entry).startswith("English · NetGlass"))


class PlayedBeforeMenuTests(_DbTestCase, _UiTestCase):
    def test_dropdown_lists_played_streams_and_plays_the_pick(self):
        from src import database
        from src.window import MovieDetailsPage
        database.save_working_stream("tt39631280", None, None, ENGLISH)
        database.save_working_stream("tt39631280", None, None, HINDI)
        with patch.object(MovieDetailsPage, "load_details_async"), \
             patch.object(MovieDetailsPage, "fetch_torrents_async"):
            page = MovieDetailsPage({"id": "tt39631280", "title": "Gajab Raat", "type": "movie"},
                                    lambda: None, window=None)
        page._load_stream_history()
        self.assertEqual(len(page._stream_history), 2)
        menu = page._continue_menu
        section = None
        for i in range(menu.get_n_items()):
            link = menu.get_item_link(i, "section")
            if link is not None and menu.get_item_attribute_value(i, "label", None) is not None:
                section = link
        self.assertIsNotNone(section)
        self.assertEqual(section.get_n_items(), 2)
        self.assertTrue(page.continue_menu_btn.get_visible())

        with patch.object(MovieDetailsPage, "on_watch_clicked") as watch:
            page._on_play_history_clicked(1)
        watch.assert_called_once()
        self.assertEqual(page.remembered_working_stream["url"], ENGLISH["url"])
        self.assertEqual(page._play_mode, "remembered")

    def test_the_quality_that_played_does_not_filter_the_list(self):
        from src import database
        from src.window import MovieDetailsPage
        card = {"id": "tt39631280", "title": "Gajab Raat", "type": "movie", "quality": "1080p", "position": 60}
        with patch.object(MovieDetailsPage, "load_details_async"), \
             patch.object(MovieDetailsPage, "fetch_torrents_async"):
            self.assertEqual(MovieDetailsPage(dict(card), lambda: None, window=None).user_selected_quality, "All")
            database.set_setting("quality_filter_tt39631280", "720p")  # the user's own pick
            self.assertEqual(MovieDetailsPage(dict(card), lambda: None, window=None).user_selected_quality, "720p")


if __name__ == "__main__":
    unittest.main()
