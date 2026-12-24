"""One answer to "which TMDb title is this plugin card": by the user, by its
page, by name only when one title clearly fits (src/title_identity.py)."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import api, custom_plugins, database, title_identity, tmdb_helper

ROUTE = "sitefilms:https://site.example/noah-2014/"


def film(tmdb_id, title="Noah", year="2014", votes=0, **more):
    return {"id": tmdb_id, "title": title, "release_date": f"{year}-03-01", "vote_count": votes, **more}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        root = Path(self.dir)
        self.patches = [patch.object(database, "DB_FILE", root / "data.json"),
                        patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k")]
        for p in self.patches:
            p.start()
        database.reset_json_cache()
        database.forget_title(ROUTE)

    def tearDown(self):
        database.forget_title(ROUTE)
        for p in reversed(self.patches):
            p.stop()
        database.reset_json_cache()
        shutil.rmtree(self.dir, ignore_errors=True)

    def details(self, results, page_imdb=None, page_tmdb=None, title="Noah", **kwargs):
        """fetch_movie_details with TMDb answering ``results``; and the ids whose details it asked for."""
        asked = []

        def meta(item_id, media_type="movie", title=None, poster=None, year=None, **_k):
            asked.append(item_id)
            if item_id is None and not results:
                return None
            tmdb_id = str(item_id or results[0]["id"]).replace("tmdb:", "")
            return {"id": tmdb_id, "tmdb_id": tmdb_id, "imdb_id": f"tt{int(re_digits(tmdb_id)):07d}", "title": "Noah",
                    "year": "2014", "type": media_type, "metadata_source": "tmdb", "description": "From TMDb.",
                    "medium_cover_image": "https://image.tmdb.org/t/p/w500/p.jpg", "genres": ["Drama"]}

        with patch.object(tmdb_helper, "fetch_tmdb_standalone_metadata", side_effect=meta), \
                patch.object(tmdb_helper, "_get_cached_request", return_value={"results": results}), \
                patch.object(api, "_verified_route_imdb", return_value=page_imdb), \
                patch.object(custom_plugins, "route_page_tmdb_id", return_value=page_tmdb), \
                patch.object(custom_plugins, "route_page_answered", return_value=True):
            return api.fetch_movie_details(ROUTE, "movie", title=title, expected_year="2014", **kwargs), asked


def re_digits(text):
    return "".join(c for c in str(text) if c.isdigit()) or "0"


class TestSameNames(unittest.TestCase):
    def won(self, results, **kwargs):
        res = title_identity.clear_winner(results, lambda r: r["title"] == "Noah", **kwargs)
        return res and res["id"]

    def test_only_a_clear_winner_is_taken(self):
        self.assertIsNone(self.won([film(1), film(2)]))
        self.assertIsNone(self.won([film(1, votes=60), film(2, votes=30)]))
        self.assertEqual(self.won([film(1, votes=2), film(2, votes=6000)]), 2)
        self.assertEqual(self.won([film(1, title="#Noah"), film(2)]), 2)
        self.assertEqual(self.won([film(1, votes=6000), film(2, genre_ids=[16])], anime=True), 2)
        self.assertEqual(self.won([film(1, original_language="en"), film(2, original_language="ko")],
                                  language_hints={"ko"}), 2)


class TestCardIdentity(Base):
    def test_unclear_name_shows_the_sites_own_details(self):
        meta, asked = self.details([film(1), film(2)])
        self.assertEqual(asked, [])
        self.assertEqual(meta["match_source"], title_identity.UNCLEAR)
        self.assertFalse(meta.get("imdb_id"))
        # Streams, logos and ratings ask the same way: no title either.
        with patch.object(tmdb_helper, "_get_cached_request", return_value={"results": [film(1), film(2)]}):
            self.assertIsNone(tmdb_helper.resolve_to_tmdb_id(ROUTE, "movie", "Noah", year="2014"))

    def test_page_id_wins_and_every_caller_gets_it(self):
        meta, asked = self.details([film(1), film(2)], page_imdb="tt0000002")
        self.assertEqual(asked, ["tt0000002"])
        self.assertEqual(meta["match_source"], title_identity.PAGE)
        meta, asked = self.details([film(1), film(2)], page_tmdb=("2", "movie"), use_cache=False)
        self.assertEqual(asked, ["tmdb:2"])
        with patch.object(tmdb_helper, "_get_cached_request", return_value={"results": [film(1)]}):
            self.assertEqual(tmdb_helper.resolve_tmdb_ref(ROUTE, "movie", "Noah")[0], "2")

    def test_known_id_is_never_swapped_for_a_name_search(self):
        with patch.object(tmdb_helper, "fetch_tmdb_standalone_metadata", return_value=None) as fetch, \
                patch.object(tmdb_helper, "_get_cached_request", return_value={"results": [film(1)]}), \
                patch.object(api, "_verified_route_imdb", return_value="tt0000002"):
            meta = api.fetch_movie_details(ROUTE, "movie", title="Noah", expected_year="2014")
        self.assertEqual([c.args[0] for c in fetch.call_args_list], ["tt0000002"])
        self.assertEqual((meta["imdb_id"], meta["match_source"]), ("tt0000002", ""))
        # TMDb answers the next time: its details are taken.
        self.assertEqual(self.details([film(1)], page_imdb="tt0000002")[0]["match_source"], title_identity.PAGE)

    def test_wrong_details_saved_earlier_are_replaced(self):
        old = {"id": ROUTE, "title": "Noah", "imdb_id": "tt0000001", "tmdb_id": "1", "type": "movie",
               "metadata_source": "tmdb", "certification": "PG", "description": "The other film.",
               "medium_cover_image": "https://image.tmdb.org/t/p/w500/old.jpg"}
        database.save_cached_metadata(ROUTE, "movie", dict(old))
        meta, _asked = self.details([film(1), film(2)], page_imdb="tt0000002")
        self.assertEqual(meta["imdb_id"], "tt0000002")
        self.assertNotEqual((database.get_cached_metadata("tt0000001") or {}).get("id"), ROUTE)
        # TMDb out of reach: the old ones stay.
        database.forget_title(ROUTE)
        database.save_cached_metadata(ROUTE, "movie", dict(old))
        meta, _asked = self.details([])
        self.assertEqual(meta["imdb_id"], "tt0000001")

    def test_users_choice_beats_the_page(self):
        title_identity.choose(ROUTE, "7", "movie")
        meta, asked = self.details([film(1), film(2)], page_imdb="tt0000002")
        self.assertEqual((asked, meta["match_source"]), (["tmdb:7"], title_identity.CHOSEN))
        self.assertEqual(self.details([film(1)])[1], [])  # saved: not asked again
        self.assertEqual(tmdb_helper.resolve_tmdb_ref(ROUTE, "movie", "Noah")[0], "7")
        title_identity.choose(ROUTE)  # the site's own details
        meta, asked = self.details([film(1)], page_imdb="tt0000002")
        self.assertEqual((asked, meta.get("imdb_id") or ""), ([], ""))
        self.assertIsNone(tmdb_helper.resolve_tmdb_ref(ROUTE, "movie", "Noah")[0])

    def test_anime_page_of_a_later_season_keeps_its_episodes(self):
        self.assertTrue(title_identity.is_later_season("Attack on Titan Season 3 Part 2"))
        self.assertTrue(title_identity.is_later_season("Show", {"season": 2}))
        self.assertFalse(title_identity.is_later_season("Attack on Titan", {"season": 1}))
        owner = {"name": "Attack on Titan Season 2", "anime": True, "own_episodes": True, "poster": "p.jpg",
                 "videos": [{"season": 1, "episode": n, "id": f"x:1:{n}"} for n in range(1, 13)]}
        with patch.object(api, "_route_owner_addon_meta", return_value=owner), \
                patch.object(api, "_route_owner_series_meta", return_value=owner):
            meta, asked = self.details([film(1)], page_imdb="tt0000002", title="Attack on Titan Season 2")
        self.assertEqual((asked, meta["title"], len(meta["videos"])), ([], "Attack on Titan Season 2", 12))

    def test_a_plugins_own_kind_of_id_asks_the_plugin(self):
        owner = MagicMock()
        owner.get_item_ids.return_value = {"tmdb_id": "55", "type": "movie"}
        with patch.object(database, "_is_testing", return_value=False), \
                patch.object(custom_plugins, "_route_owner", return_value=owner), \
                patch.object(tmdb_helper, "_tmdb_id_to_imdb", return_value=None):
            self.assertIsNone(custom_plugins.route_page_imdb_id("anisite:6a87bf"))
        self.assertEqual(custom_plugins.route_page_tmdb_id("anisite:6a87bf"), ("55", "movie"))


class TestWrongTitleButton(unittest.TestCase):
    def test_hidden_from_children(self):
        from src.details_page import MovieDetailsPage
        page = MagicMock(is_channel=False, movie_stub={"id": ROUTE})
        page._match_route = lambda d: MovieDetailsPage._match_route(page, d)
        for kids, shown in ((False, True), (True, False)):
            with patch.object(database, "is_kids_safe_mode", return_value=kids), \
                    patch.object(database, "is_restricted_content_hidden", return_value=False):
                MovieDetailsPage._update_match_button(page, {"title": "Noah"})
            page.match_btn.set_visible.assert_called_with(shown)

    def test_picking_saves_and_reloads(self):
        from src import title_identity_dialog as dialogs
        found = {"results": [{"id": 9, "media_type": "tv", "name": "Noah", "first_air_date": "2014-01-01"},
                             {"id": 3, "media_type": "person", "name": "Noah"}]}
        with patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"), \
                patch.object(tmdb_helper, "_get_cached_request", return_value=found):
            items = dialogs.search_titles("Noah")
        self.assertEqual([(i["tmdb_id"], i["kind"]) for i in items], [("9", "tv")])
        done = MagicMock()
        with patch("threading.Thread"), patch.object(title_identity, "choose") as choose:
            post = dialogs.TitleMatchDialog(ROUTE, "Noah's Boat (Season 2 \u2013 3) Site : Dual-Audio (Hindi) 720p x264", done)
            self.assertEqual(post.entry.get_text(), "Noah's Boat")
            dialog = dialogs.TitleMatchDialog(ROUTE, "Noah", done)
            self.assertEqual(dialog.entry.get_text(), "Noah")
            dialog._show(dialog._search_id, items)
            self.assertIsNotNone(dialog.list.get_first_child())
            dialog._pick(items[0])
        choose.assert_called_once_with(ROUTE, "9", "tv")
        done.assert_called_once()


if __name__ == "__main__":
    unittest.main()
