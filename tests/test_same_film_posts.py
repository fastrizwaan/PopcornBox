"""One card for a film a plugin's site lists in several posts."""
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import same_film_posts as posts


def card(slug, title="Night Train", year="2026", kind="movie"):
    return {"id": f"site:https://site.example/{slug}/", "title": title, "year": year, "type": kind,
            "catalog_plugin_id": "custom.site"}


HINDI, TELUGU = "night-train-2026-hindi-clean-hdtc-full-movie", "night-train-2026-hdtc-telugu-full-movie"


class MergeTests(unittest.TestCase):
    def test_a_films_posts_share_the_first_card(self):
        merged = posts.merge_posts([card(HINDI), card("other-2026", "Other"), card(TELUGU)])
        self.assertEqual([c["title"] for c in merged], ["Night Train", "Other"])
        self.assertEqual(merged[0]["other_posts"], [card(TELUGU)["id"]])
        self.assertNotIn("other_posts", merged[1])

    def test_a_later_page_joins_the_card_already_shown(self):
        shown = {}
        first = posts.merge_posts([card(HINDI)], shown)
        self.assertEqual(posts.merge_posts([card(TELUGU)], shown), [])
        self.assertEqual(first[0]["other_posts"], [card(TELUGU)["id"]])

    def test_cards_that_are_not_one_film_stay_apart(self):
        for pair in (
            [card("night-train-1959", year="1959"), card(HINDI)],
            [card("night-train-season-1", kind="series"), card("night-train-season-2", kind="series")],
            [card("night-train-2026-12-18-hindi"), card("night-train-2026-12-11-hindi")],
            [card("night-train", year=""), card("night-train-hd", year="")],
            # Titled wrongly by the plugin: the address is another film's.
            [card("day-boat-2018-hindi-full-movie"), card(HINDI)],
            [dict(card(HINDI), id="tt0000001"), dict(card(TELUGU), id="tt0000002")],
        ):
            self.assertEqual(len(posts.merge_posts([dict(c) for c in pair])), 2, pair)

    def test_streams_say_which_post_they_are_from(self):
        self.assertEqual(posts.post_label(card(TELUGU)["id"], "Night Train", "2026"), "HDTC Telugu")
        self.assertEqual(posts.label_streams([{"title": "Site 480p"}], "HDTC Telugu"),
                         [{"title": "Site 480p · HDTC Telugu"}])
        self.assertEqual(posts.label_streams([{"title": "Site 480p"}], ""), [{"title": "Site 480p"}])


class LookupTests(unittest.TestCase):
    def _streams(self, answers, other_posts):
        from src import api_stream_search_state as state
        search = next(v for v in vars(state).values()
                      if isinstance(v, type) and hasattr(v, "_run_catalog_plugin"))
        s = search.__new__(search)
        s.__dict__.update(
            catalog_scraper=MagicMock(id="custom.site"), catalog_lookup_id=card(HINDI)["id"], media_type="movie",
            season=None, episode=None, catalog_title_for_lookup="Night Train", catalog_year_for_lookup="2026",
            catalog_tmdb_for_lookup=None, force_refresh=False, catalog_by_own_route=True,
            catalog_other_posts=other_posts, custom_plugins=MagicMock())
        asked, lock = [], threading.Lock()

        def run(_scraper, imdb_id, **_kw):
            with lock:
                asked.append(imdb_id)
            answer = answers.get(imdb_id, [])
            if isinstance(answer, Exception):
                raise answer
            return answer
        s.custom_plugins.execute_custom_scraper.side_effect = run
        with patch.object(search, "_save_catalog_result"):
            return s._run_catalog_plugin(), asked

    def test_all_posts_are_asked_and_a_shared_file_is_listed_once(self):
        a, b = card(HINDI)["id"], card(TELUGU)["id"]
        shared = {"title": "Night Train 480p", "url": "https://f.example/1"}
        streams, asked = self._streams(
            {a: [shared], b: [dict(shared), {"title": "Night Train 720p", "url": "https://f.example/2"}]}, [b])
        self.assertEqual(sorted(asked), sorted([a, b]))
        self.assertEqual([s["title"] for s in streams], ["Night Train 480p · Hindi Clean HDTC", "Night Train 720p · HDTC Telugu"])
        self.assertTrue(all(s["own_page"] for s in streams))

    def test_a_failing_other_post_leaves_the_cards_own_streams(self):
        a, b = card(HINDI)["id"], card(TELUGU)["id"]
        streams, _asked = self._streams({a: [{"title": "Night Train 480p", "url": "u"}], b: RuntimeError("down")}, [b])
        self.assertEqual([s["title"] for s in streams], ["Night Train 480p"])


if __name__ == "__main__":
    unittest.main()
