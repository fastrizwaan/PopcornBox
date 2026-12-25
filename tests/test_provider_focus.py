"""Providers are asked by what they are about (src/provider_focus.py)."""
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import provider_focus as pf  # noqa: E402
from src.api_stream_search_state import _StreamSearch  # noqa: E402


def site(name, *types):
    return SimpleNamespace(name=name, content_types=list(types), media_types=["movie", "series"])


FILMS = site("Films", "Movie", "TvSeries")
WIDE = site("Wide", "Movie", "TvSeries", "Anime")
ANIME = site("Ani One", "Anime", "AnimeMovie", "OVA")
ANIME_FILMS = site("Ani Two", "Anime", "Movie")
TOONS = site("Toon Place", "Anime", "Cartoon", "Movie")
MIXED = site("Ring", "Anime", "Cartoon", "Movie")
SONGS = site("Songs", "Movie", "Music")
BOOKS = site("Golden Audiobooks", "Others")
OPEN = site("Any", "Others")
PLAIN = SimpleNamespace(name="Drop-in", media_types=["movie"])
ALL = [FILMS, WIDE, ANIME, ANIME_FILMS, TOONS, MIXED, SONGS, BOOKS, OPEN, PLAIN]


def names(kind, always=()):
    return [[s.name for s in part] for part in pf.sort_out(ALL, kind, always)]


class TestFocus(unittest.TestCase):
    def test_read_from_all_types_together(self):
        self.assertEqual([pf.provider_focus(s) for s in ALL], [
            pf.GENERAL, pf.GENERAL, pf.ANIME, pf.ANIME, pf.ANIMATION, pf.GENERAL, pf.AUDIO, pf.AUDIO,
            pf.GENERAL, pf.GENERAL])

    def test_title_kind(self):
        def data(language, *genres):
            return {"original_language": language, "genres": [{"id": g} for g in genres]}
        self.assertEqual(pf.title_kind("movie", data("ja", 16, 18)), pf.ANIME)
        self.assertEqual(pf.title_kind("movie", data("en", 16)), pf.ANIMATION)
        self.assertEqual(pf.title_kind("series", data("ja", 18)), pf.LIVE_ACTION)
        self.assertEqual(pf.title_kind("anime"), pf.ANIME)
        self.assertEqual(pf.title_kind("movie", {}), "")
        self.assertEqual(pf.title_kind("movie", {"original_language": "ja", "genres": []}), "")

    def test_live_action_leaves_anime_sites_alone(self):
        first, later, skipped = names(pf.LIVE_ACTION)
        self.assertEqual(first, ["Films", "Wide", "Ring", "Any", "Drop-in"])
        self.assertEqual(later, [])
        self.assertEqual(skipped, ["Ani One", "Ani Two", "Toon Place", "Songs", "Golden Audiobooks"])

    def test_anime_asks_sites_with_anime_first(self):
        first, later, skipped = names(pf.ANIME)
        self.assertIn("Ani One", first)
        self.assertEqual(later, ["Films"])
        self.assertEqual(skipped, ["Songs", "Golden Audiobooks"])

    def test_other_animation(self):
        first, _later, skipped = names(pf.ANIMATION)
        self.assertIn("Toon Place", first)
        self.assertEqual(skipped[:2], ["Ani One", "Ani Two"])

    def test_not_known_asks_anime_sites_last(self):
        first, later, _skipped = names("")
        self.assertIn("Films", first)
        self.assertEqual(later, ["Ani One", "Ani Two", "Toon Place"])

    def test_the_opened_cards_provider_is_always_asked(self):
        self.assertIn("Ani One", names(pf.LIVE_ACTION, ["ani one", None])[0])


class TestSearchKind(unittest.TestCase):
    def kind(self, providers, data, **state):
        search = _StreamSearch()
        search.media_type, search.live_channel, search.imdb_id = "movie", False, "tt7654321"
        search.known_tmdb_id = search.catalog_scraper = None
        search.custom_plugins = MagicMock()
        search.custom_plugins.get_enabled_scrapers_for_type.return_value = providers
        for key, value in state.items():
            setattr(search, key, value)
        with patch("src.tmdb_helper.tmdb_data_for", return_value=data) as asked:
            return search._title_kind(), asked.call_count

    def test_looked_up_only_when_it_matters(self):
        live = {"original_language": "hi", "genres": [{"id": 18}]}
        self.assertEqual(self.kind([FILMS, ANIME], live), (pf.LIVE_ACTION, 1))
        self.assertEqual(self.kind([FILMS], live), ("", 0))
        self.assertEqual(self.kind([ANIME], live, imdb_id="site:https://x.example/1"), ("", 0))

    def test_card_of_an_anime_site(self):
        self.assertEqual(self.kind([ANIME], {}, catalog_scraper=ANIME)[0], pf.ANIME)


if __name__ == "__main__":
    unittest.main()
