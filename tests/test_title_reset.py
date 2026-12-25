"""Reset This Title: nothing saved of it stays, and nothing of another goes."""
import sys
import threading
import types
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import database, window_content
from tests.test_stream_history import _DbTestCase

ROUTE = "custom.example:https://site.example/movies/14"
NEAR = "custom.example:https://site.example/movies/14_2"
EPISODE = ("working_stream_", "stream_history_", "preferred_audio_", "preferred_sub_", "saved_external_subtitle_")
ONCE = ("last_s_", "preferred_provider_", "preferred_direct_provider_", "quality_filter_")


def keys_of(i):
    return [f"{p}{i}_{e}" for p in EPISODE for e in ("_", "1_2", "2_10")] + [p + i for p in ONCE] + [f"last_ep_{i}_2"]


class TestResetTitle(_DbTestCase):
    def seed(self):
        mine = keys_of("tt123") + keys_of(ROUTE) + [
            f"{p}title_movie_{y}_gajab_raat__" for p in ("preferred_audio_", "preferred_sub_") for y in ("", "2015")]
        others = keys_of("tt1234") + keys_of(NEAR) + [
            "preferred_audio_title_movie_1999_gajab_raat__", "preferred_audio_title_movie__gajab_raat_2__",
            "preferred_audio_languages", "last_direct_provider"]
        for key in mine + others:
            database.set_setting(key, {"x": 1})
        database.set_setting("title_matches", {ROUTE: "own", NEAR: "movie:5"})
        for i, title in (("tt123", "Gajab Raat"), ("tt1234", "Other")):
            item = {"id": i, "title": title, "type": "movie"}
            database.save_continue_watching(dict(item, position=900.0, duration=6000.0, progress=0.15,
                                                 alias_ids=[i, ROUTE] if i == "tt123" else [i]))
            database.add_history(dict(item, position=900))
            database.add_favorite(item)
            database.add_watched(item)
            database.save_cached_metadata(i, "movie", dict(item, genres=["Drama"]))
            database.save_cached_subtitles(f"subs_{i}_movie_None_None_en_x", [{"id": 1}])
            with database._cache_db_lock:
                conn = database._get_cache_db()
                conn.execute("INSERT INTO stream_cache VALUES (?, '[1]', 1)", (f"{i}:movie",))
                conn.commit()
        return mine, others

    def rows(self, table, column):
        with database._cache_db_lock:
            return {r[0] for r in database._get_cache_db().execute(f"SELECT {column} FROM {table}")}

    def test_all_of_the_title_goes_and_nothing_else(self):
        mine, others = self.seed()
        # Asked by one id: the others come from the Continue Watching row.
        self.assertEqual(set(database.reset_title(["tt123"], ["Gajab Raat"], "2015")), {"tt123", ROUTE})
        self.assertEqual([k for k in mine if database.get_setting(k) is not None], [])
        self.assertEqual([k for k in others if database.get_setting(k) is None], [])
        self.assertEqual(database.get_setting("title_matches"), {NEAR: "movie:5"})
        self.assertIsNone(database.get_continue_watching_item(["tt123", ROUTE]))
        self.assertEqual([c["id"] for c in database.get_continue_watching()], ["tt1234"])
        self.assertEqual([h["id"] for h in database.get_history()], ["tt1234"])
        self.assertIsNone(database.get_working_stream(["tt123", ROUTE]))
        self.assertEqual(self.rows("metadata_cache", "id"), {"tt1234"})
        self.assertEqual(self.rows("stream_cache", "cache_key"), {"tt1234:movie"})
        self.assertEqual(self.rows("subtitle_cache", "cache_key"), {"subs_tt1234_movie_None_None_en_x"})
        self.assertTrue(database.is_favorite("tt123") and database.is_watched("tt123"))

    def test_playing_it_again_is_remembered(self):
        self.seed()
        database.reset_title(["tt123"])
        database.save_continue_watching({"id": "tt123", "title": "Gajab Raat", "position": 60.0, "duration": 6000.0})
        self.assertEqual(database.get_continue_watching_item("tt123")["position"], 60.0)


Content = next(c for c in vars(window_content).values()
               if isinstance(c, type) and c.__module__ == window_content.__name__ and "_reset_title" in vars(c))


class TestReopen(unittest.TestCase):
    CW = {"id": "tt123", "imdb_id": "tt123", "title": "Gajab Raat", "type": "movie", "poster": "p", "position": 900,
          "selected_torrent": {"url": "u"}, "stream_queue": [1], "audio_track_lang": "eng", "quality": "720p"}

    def page(self, route=None, **stub):
        return types.SimpleNamespace(
            movie_stub=dict(self.CW, **stub), movie_details={}, media_type="movie", _match_route=lambda _d: route,
            _playback_ids=lambda: ["tt123"], destroy_page=MagicMock(), set_sensitive=MagicMock())

    def test_the_card_holds_nothing_of_the_last_play(self):
        self.assertEqual(Content._first_open_card(self.page()), {
            "id": "tt123", "imdb_id": "tt123", "title": "Gajab Raat", "name": "Gajab Raat", "type": "movie", "poster": "p"})

    def test_a_plugins_card_opens_as_that_card(self):
        for page in (self.page(ROUTE), self.page(alias_ids=["tt123", ROUTE])):
            card = Content._first_open_card(page)
            self.assertEqual((card["id"], card.get("imdb_id")), (ROUTE, None))

    def reset(self, page, **effects):
        win = types.SimpleNamespace(
            details_box=MagicMock(), main_stack=MagicMock(), _on_movie_clicked=MagicMock(), _show_toast=MagicMock(),
            _first_open_card=Content._first_open_card, _current_playing_item=None)
        win.details_box.get_first_child.return_value = page
        win.main_stack.get_visible_child_name.return_value = effects.pop("shown", "details")
        order = []
        page.destroy_page.side_effect = lambda: order.append("stop")
        glib = types.SimpleNamespace(idle_add=lambda f, *a: f(*a))
        with patch.object(window_content, "GLib", glib), \
             patch("src.database.reset_title", side_effect=lambda *a: order.append("reset"), **effects) as db:
            Content._reset_title(win, page)
            for t in threading.enumerate():
                if t.name == "ResetTitle":
                    t.join(5)
        return win, order, db

    def test_stops_then_clears_then_opens(self):
        win, order, db = self.reset(self.page(ROUTE))
        self.assertEqual(order, ["stop", "reset"])
        self.assertIn(ROUTE, db.call_args.args[0])
        self.assertEqual(win._on_movie_clicked.call_args.args[0]["id"], ROUTE)
        self.assertEqual(win._on_movie_clicked.call_args.kwargs, {"push_history": False})

    def test_does_not_come_back_to_a_page_that_was_left(self):
        win, _order, _db = self.reset(self.page(), shown="library")
        win._on_movie_clicked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
