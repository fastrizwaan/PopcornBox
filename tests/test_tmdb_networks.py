"""Discover's Network filter lists every TMDb network, each under a name of its own."""
import contextlib
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk

from src import api, database, tmdb_helper, tmdb_networks


def _mode(mode, country="US", languages=()):
    """The list as in a rating mode (database.rating_mode)."""
    stack = contextlib.ExitStack()
    stack.enter_context(patch.object(database, "rating_mode", return_value=mode))
    stack.enter_context(patch("src.preferred_order.languages", return_value=languages))
    stack.enter_context(patch("src.tmdb_ratings.kids_rating_country", return_value=country))
    return stack


class TestList(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(database, "is_adult_content_hidden", return_value=False), _mode("")):
            p.__enter__()
            self.addCleanup(p.__exit__, None, None, None)

    def _counts(self, names, media_type, mode, country="US"):
        nets = tmdb_networks._networks()
        return [tmdb_networks._cards(nets[n.casefold()], media_type, mode, country) for n in names[1:]]

    def test_most_titles_first_and_none_without_a_card(self):
        for mode in ("", "hide-18", "kids", "us-r", "us-r18", "us-18"):
            for media_type in ("all", "series", "movie"):
                with self.subTest(mode=mode, media_type=media_type), _mode("" if mode == "hide-18" else mode), \
                            patch.object(database, "is_adult_content_hidden", return_value=bool(mode)):
                    names = tmdb_networks.dropdown_options(media_type)
                    counts = self._counts(names, media_type, mode)
                    self.assertTrue(all(counts))
                    pinned = 0
                    while pinned < len(counts) and names[pinned + 1] in tmdb_networks.POPULAR and counts[pinned] >= tmdb_networks._ENOUGH:
                        pinned += 1
                    for part in (counts[:pinned], counts[pinned:]):
                        self.assertEqual(part, sorted(part, reverse=True))

    def test_the_users_languages_come_first(self):
        nets = tmdb_networks._networks()
        for wanted in (("hi", "en"), ("en", "hi"), ("ja", "ko", "en")):
            with self.subTest(wanted=wanted), _mode("", languages=wanted):
                names = tmdb_networks.dropdown_options()[1:]
                ranks = [min([wanted.index(c) for c in nets[n.casefold()].languages if c in wanted], default=len(wanted))
                         for n in names]
                pinned = 0
                while names[pinned] in tmdb_networks.POPULAR:
                    pinned += 1
                for part in (ranks[:pinned], ranks[pinned:]):
                    self.assertEqual(part, sorted(part))
                self.assertEqual(ranks[pinned], 0)
                if "hi" in wanted:
                    self.assertEqual(names.index("StarPlus") < names.index("BBC One"), wanted[0] == "hi")
                    self.assertLess(names.index("StarPlus"), names.index("Tencent Video"))
        with _mode("", languages=("ru", "zh")):  # no popular service has those
            names = tmdb_networks.dropdown_options()[1:]
            self.assertIn("ru", nets[names[0].casefold()].languages)
            self.assertGreater(names.index("Netflix"), names.index("Tencent Video"))
        with _mode("", languages=("bn",)):
            self.assertLess(tmdb_networks.dropdown_options().index("hoichoi"), 4)

    def test_movies_and_series_together_count_both(self):
        for mode, country in (("", "US"), ("kids", "IN"), ("us-r", "US")):
            with self.subTest(mode=mode), _mode(mode, country):
                names = tmdb_networks.dropdown_options("movie_series")
                self.assertIs(names, tmdb_networks.dropdown_options("all"))
                self.assertIn("aha", names)

    def test_kids_mode_has_its_own_list(self):
        self.assertIn("Chaupal", tmdb_networks.dropdown_options())
        with _mode("kids"):
            kids = tmdb_networks.dropdown_options()
        self.assertNotIn("Chaupal", kids)
        self.assertLess(kids.index("Netflix"), 26)
        self.assertGreater(kids.index("aha"), 100)  # four films by US ratings
        with _mode("kids", "IN"):
            self.assertLess(tmdb_networks.dropdown_options().index("aha"), 26)
        with patch.object(database, "is_adult_content_hidden", return_value=True):
            self.assertLess(len(tmdb_networks.dropdown_options()), len(tmdb_networks._networks()))
        with _mode("us-r18"):
            self.assertNotIn("Chaupal", tmdb_networks.dropdown_options())
        with _mode("us-r"):  # no series is rated R
            self.assertEqual(tmdb_networks.dropdown_options("series"), ["Network"])

    def test_names_are_unique_and_none_means_no_network(self):
        names = tmdb_networks.dropdown_options()
        folded = [n.casefold() for n in names]
        self.assertGreater(len(names), 4000)
        self.assertEqual(len(folded), len(set(folded)))
        self.assertFalse({"all", "all networks"} & set(folded))
        self.assertEqual(folded.count("network"), 1)
        self.assertLessEqual(set(tmdb_networks.POPULAR), set(names))
        self.assertIn(names[1], tmdb_networks.POPULAR)
        for name in ("Nickelodeon (United States)", "Hum TV", "BBC One", "Cartoon Network (United States)"):
            self.assertIn(name, names)
        for name in ("Prime Video", "Apple TV", "Netflix (International)"):
            self.assertNotIn(name, names)

    def test_countries_are_written_out(self):
        codes = [n.label for n in tmdb_networks._networks().values()
                 if n.label != n.name and n.label[len(n.name) + 2:-1] == n.country]
        self.assertEqual(codes, [])

    def test_same_name_in_two_countries_is_two_networks(self):
        us, tr = (tmdb_networks.find(f"FOX ({c})") for c in ("United States", "Turkey"))
        self.assertEqual((us.ids, tr.ids, tr.name), ("19", "303", "FOX"))

    def test_films_have_the_popular_ones(self):
        self.assertLessEqual(set(tmdb_networks.dropdown_options("movie")), {"Network", *tmdb_networks.POPULAR})
        self.assertIn("Netflix", tmdb_networks.dropdown_options("movie"))

    def test_adult_names_are_left_out_while_hidden(self):
        everything = tmdb_networks.dropdown_options()
        self.assertTrue(any("playboy" in n.casefold() for n in everything))
        with patch.object(database, "is_adult_content_hidden", return_value=True), \
                patch.object(database, "is_adults_only_mode", return_value=False):
            clean = tmdb_networks.dropdown_options()
        self.assertFalse(any("playboy" in n.casefold() for n in clean))
        self.assertIn("Hum TV", clean)


class TestLookup(unittest.TestCase):
    def _ids(self, name, results=(), **kwargs):
        with patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"), \
                patch.object(tmdb_helper, "_get_cached_request", return_value={"results": list(results)}) as asked:
            return tmdb_helper.network_filter_ids(name, **kwargs), asked.call_count

    def test_popular_ones_work_as_before(self):
        self.assertEqual(self._ids("Netflix"), ((213, 178464), 0))
        self.assertEqual(self._ids("ZEE5"), ((None, None), 0))

    def test_films_only_from_the_company_of_that_name_and_country(self):
        near = {"id": 1, "name": "Hum TV Films", "origin_country": "PK"}
        abroad = {"id": 2, "name": "Hum TV", "origin_country": "US"}
        self.assertEqual(self._ids("Hum TV", [near, abroad])[0], ("1204", None))
        self.assertEqual(self._ids("Hum TV", [near, abroad, dict(near, id=3, name="HUM TV")])[0], ("1204", 3))
        self.assertEqual(self._ids("Hum TV", films=False), (("1204", None), 0))

    def test_series_are_asked_by_network(self):
        with patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"), \
                patch.object(tmdb_helper, "_get_cached_request", return_value={"results": []}) as asked:
            tmdb_helper.fetch_network_catalog_page("FOX (Turkey)", media_type="series")
            tmdb_helper.fetch_default_tmdb_catalog_page("popular", media_type="series", network="FOX (Turkey)")
        urls = [c.args[0] for c in asked.call_args_list if "/discover/tv" in c.args[0]]
        self.assertEqual(len(urls), 2)
        self.assertTrue(all("with_networks=303&" in u + "&" for u in urls))

    def test_addon_titles_are_matched_by_id_or_whole_name(self):
        five = next(n for n in tmdb_networks._networks().values() if n.name == "5" and n.country == "GB")
        first_id = int(five.ids.split("|")[0])
        items = [{"id": "a", "networks": [{"id": 42, "name": "TV5"}]}, {"id": "b", "networks": ["Channel 5"]},
                 {"id": "c", "networks": [{"id": first_id, "name": "Five"}]}, {"id": "d", "networks": ["5"]}]
        with patch("src.api_addon_resources.hydrate_network_metadata"):
            kept = api.filter_items_by_network(items, five.label)
        self.assertEqual([it["id"] for it in kept], ["c", "d"])


class TestDropdown(unittest.TestCase):
    def test_long_list_is_built_once_and_choice_survives(self):
        from src.window_discover_dropdowns import DiscoverDropdownsMixin as Page
        win = MagicMock(_is_audio_or_live_tv_discover_context=MagicMock(return_value=False),
                        _catalog_supports_extra=MagicMock(return_value=(True, None)))
        win.network_dropdown = Gtk.DropDown()

        def fill(kind):
            Page._populate_discover_network_dropdown(win, None, kind, None)
            return win.network_dropdown.get_model()
        model = fill("all")
        self.assertIs(fill("all"), model)
        self.assertIsNot(fill("series"), model)  # sorted without the films
        Page._restore_dropdown_selection(win, win.network_dropdown, win._discover_network_items, "Hum TV")
        self.assertEqual(win.network_dropdown.get_selected_item().get_string(), "Hum TV")
        self.assertEqual(fill("movie").get_n_items(), len(tmdb_networks.dropdown_options("movie")))
        win._catalog_supports_extra.return_value = (True, ["Own A", "Own B"])  # an addon's own list
        self.assertEqual(fill("all").get_n_items(), 3)

    def test_adult_name_leaves_the_list_when_a_filter_hides_it(self):
        from src.window_discover_dropdowns import DiscoverDropdownsMixin as Page
        win = MagicMock(_get_current_discover_type=MagicMock(return_value="all"))
        win._restore_dropdown_selection = lambda *a: Page._restore_dropdown_selection(win, *a)
        win.network_dropdown = Gtk.DropDown()
        with patch.object(database, "is_adult_content_hidden", return_value=False):
            win._discover_network_items = items = tmdb_networks.dropdown_options()
        win.network_dropdown.set_model(Gtk.StringList.new(items))
        for name, kept in (("Hum TV", "Hum TV"), (next(n for n in items if "Playboy" in n), "Network")):
            win._discover_network_items, win.current_network = items, name
            win.network_dropdown.set_model(Gtk.StringList.new(items))
            win.network_dropdown.set_selected(items.index(name))
            with patch.object(database, "is_adult_content_hidden", return_value=True), \
                    patch.object(database, "is_adults_only_mode", return_value=False):
                Page._refresh_network_names(win)
            self.assertEqual(win.network_dropdown.get_selected_item().get_string(), kept)
            self.assertEqual(win.current_network, name if kept == name else None)
        win._discover_network_items = own = ["Network", "Own A"]
        Page._refresh_network_names(win)
        self.assertIs(win._discover_network_items, own)


if __name__ == "__main__":
    unittest.main()
