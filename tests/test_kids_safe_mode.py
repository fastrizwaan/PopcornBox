import threading
import unittest
import os
import sys
import tempfile
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

schema_temp_dir = tempfile.TemporaryDirectory()
schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if schema_path.exists():
    dest = Path(schema_temp_dir.name) / "io.github.fastrizwaan.PopcornBox.gschema.xml"
    dest.write_text(schema_path.read_text())
    subprocess.run(["glib-compile-schemas", schema_temp_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = schema_temp_dir.name

# Ensure src is in path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "src")))

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Gio, GLib

res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if res_file.exists():
    try:
        res = Gio.Resource.load(str(res_file))
        Gio.resources_register(res)
    except Exception:
        pass

from src import database, api, tmdb_helper


class TestKidsSafeMode(unittest.TestCase):
    def setUp(self):
        # Save original settings
        self.orig_kids_mode = database.is_kids_safe_mode()
        self.orig_adult_hidden = database.get_setting("hide_adult_content", True)

    def tearDown(self):
        # Restore original settings
        database.set_kids_safe_mode(self.orig_kids_mode)
        database.set_adult_content_hidden(self.orig_adult_hidden)

    def test_mature_certifications_classification(self):
        # Mature certifications (should return True)
        mature_certs = [
            "R", "NC-17", "NC17", "X", "XXX", "TV-MA", "TVMA",
            "16", "16+", "18", "18+", "21+", "FSK 16", "FSK 18",
            "FSK-16", "FSK-18", "MA 15+", "MA15+", "R18+", "R 18+",
            "15", "15+", "M18", "R21", "Cat III", "Adults Only",
            "AO", "Age 16+", "Age 18+", "Rated R for violence"
        ]
        for cert in mature_certs:
            self.assertTrue(
                api.is_mature_certification(cert),
                f"Expected '{cert}' to be classified as mature certification"
            )

        # Safe certifications for kids / under 16 (should return False)
        safe_certs = [
            "G", "PG", "PG-13", "PG13", "TV-Y", "TV-Y7", "TV-G",
            "TV-PG", "TV-14", "TV14", "U", "UA", "UA 13+", "12",
            "12+", "12A", "FSK 6", "FSK 12", "FSK-12", "6+", "7+",
            "10+", "13+", "14+", "General", "Passed", "Approved"
        ]
        for cert in safe_certs:
            self.assertFalse(
                api.is_mature_certification(cert),
                f"Expected '{cert}' to be classified as safe certification"
            )

    def test_database_kids_safe_mode_toggle(self):
        # Enable Kids Safe Mode
        database.set_kids_safe_mode(True)
        self.assertTrue(database.is_kids_safe_mode())
        # Adult content must also automatically report as hidden
        self.assertTrue(database.is_adult_content_hidden())

        # Disable Kids Safe Mode
        database.set_kids_safe_mode(False)
        self.assertFalse(database.is_kids_safe_mode())

    def test_is_mature_item(self):
        # Item with mature certification
        r_movie = {"id": "tt1234567", "title": "Deadpool", "certification": "R"}
        self.assertTrue(api.is_mature_item(r_movie, check_cache=False))

        # Item with TV-MA certification
        ma_show = {"id": "tt2345678", "title": "Game of Thrones", "contentRating": "TV-MA"}
        self.assertTrue(api.is_mature_item(ma_show, check_cache=False))

        # Item with mature genre
        ecchi_anime = {"id": "tt3456789", "title": "Anime Show", "genres": ["Action", "Ecchi"]}
        self.assertTrue(api.is_mature_item(ecchi_anime, check_cache=False))

        # Item with adult flag
        adult_item = {"id": "tt4567890", "title": "Some Film", "adult": True}
        self.assertTrue(api.is_mature_item(adult_item, check_cache=False))

        # Item with PG-13 certification (Safe for under 16)
        pg13_movie = {"id": "tt5678901", "title": "Avengers: Endgame", "certification": "PG-13"}
        self.assertFalse(api.is_mature_item(pg13_movie, check_cache=False))

        # Item with TV-14 certification (Safe for under 16)
        tv14_show = {"id": "tt6789012", "title": "Stranger Things", "certification": "TV-14"}
        self.assertFalse(api.is_mature_item(tv14_show, check_cache=False))

        # Item with G / TV-Y certification (Kids safe)
        kids_movie = {"id": "tt7890123", "title": "Finding Nemo", "certification": "G"}
        self.assertFalse(api.is_mature_item(kids_movie, check_cache=False))

    def test_is_adult_item_delegation_in_kids_mode(self):
        r_item = {"id": "tt9999999", "title": "Gladiator", "certification": "R"}

        # When Kids Safe Mode is OFF, standard R-rated movie is not considered adult (porn)
        database.set_kids_safe_mode(False)
        self.assertFalse(api.is_adult_item(r_item, check_cache=False))

        # When Kids Safe Mode is ON, standard R-rated movie IS filtered
        database.set_kids_safe_mode(True)
        self.assertTrue(api.is_adult_item(r_item, check_cache=False))

        # PG-13 item remains accessible even in Kids Safe Mode
        pg13_item = {"id": "tt8888888", "title": "Spider-Man", "certification": "PG-13"}
        self.assertFalse(api.is_adult_item(pg13_item, check_cache=False))

    def test_extract_tmdb_certification(self):
        # Kids mode judges a movie by the user's region, else the US, not by
        # the strictest rating anywhere: US PG-13 stays PG-13 even though
        # Argentina (+16) and the UK (15) rate it older.
        batman_tmdb = {
            "release_dates": {
                "results": [
                    {"iso_3166_1": "US", "release_dates": [{"certification": "PG-13"}]},
                    {"iso_3166_1": "AR", "release_dates": [{"certification": "+16"}]},
                    {"iso_3166_1": "GB", "release_dates": [{"certification": "15"}]}
                ]
            }
        }
        with patch.object(tmdb_helper, "get_user_country_code", return_value="US"):
            cert = tmdb_helper.extract_tmdb_certification(batman_tmdb, c_type="movie")
        self.assertEqual(cert, "PG-13")
        self.assertEqual(batman_tmdb["certification_country"], "US")

        # Movie release dates structure
        movie_tmdb = {
            "release_dates": {
                "results": [
                    {"iso_3166_1": "FR", "release_dates": [{"certification": "12"}]},
                    {"iso_3166_1": "US", "release_dates": [{"certification": "R"}]}
                ]
            }
        }
        self.assertEqual(tmdb_helper.extract_tmdb_certification(movie_tmdb, c_type="movie"), "R")

        # TV content ratings structure
        tv_tmdb = {
            "content_ratings": {
                "results": [
                    {"iso_3166_1": "GB", "rating": "15"},
                    {"iso_3166_1": "US", "rating": "TV-MA"}
                ]
            }
        }
        # TV is judged by US ratings.
        self.assertEqual(tmdb_helper.extract_tmdb_certification(tv_tmdb, c_type="tv"), "TV-MA")

        # Family / Safe TV content rating
        family_tv = {
            "content_ratings": {
                "results": [
                    {"iso_3166_1": "US", "rating": "TV-Y"}
                ]
            }
        }
        self.assertEqual(tmdb_helper.extract_tmdb_certification(family_tv, c_type="tv"), "TV-Y")

        # Kids animated movie (Swapped 2026) with Macau 'A', India 'U/A 7+', and US 'PG'
        swapped_tmdb = {
            "release_dates": {
                "results": [
                    {"iso_3166_1": "AR", "release_dates": [{"certification": "ATP"}]},
                    {"iso_3166_1": "IN", "release_dates": [{"certification": "U/A 7+"}]},
                    {"iso_3166_1": "MO", "release_dates": [{"certification": "A"}]},
                    {"iso_3166_1": "US", "release_dates": [{"certification": "PG"}]},
                    {"iso_3166_1": "GB", "release_dates": [{"certification": "PG"}]}
                ]
            }
        }
        # India user preference: should return U/A 7+, not Macau's 'A'
        self.assertEqual(tmdb_helper.extract_tmdb_certification(swapped_tmdb, c_type="movie", preferred_country="IN"), "U/A 7+")
        # US user preference: should return PG, not Macau's 'A'
        self.assertEqual(tmdb_helper.extract_tmdb_certification(swapped_tmdb, c_type="movie", preferred_country="US"), "PG")

    def test_cbfc_and_latin_ratings_safety(self):
        # Indian CBFC kids safe ratings
        self.assertTrue(api.is_kids_safe_certification("U/A 7+"))
        self.assertTrue(api.is_kids_safe_certification("U/A 13+"))
        self.assertTrue(api.is_kids_safe_certification("U/A"))
        self.assertTrue(api.is_kids_safe_certification("UA"))
        self.assertTrue(api.is_kids_safe_certification("U"))
        self.assertFalse(api.is_mature_certification("U/A 7+"))
        self.assertFalse(api.is_mature_certification("U/A"))
        self.assertFalse(api.is_mature_certification("UA"))

        # Bare 'A' (Apto in Spain/Mexico/Macau) is not an adult or mature rating by default
        self.assertFalse(api.is_mature_certification("A"))
        self.assertNotIn("A", api.ADULT_RATINGS)

        # Kids animated movie with 'A' or 'U/A 7+' is never adult or mature
        swapped_movie = {
            "id": "tt29552248",
            "title": "Swapped",
            "genres": ["Adventure", "Animation", "Family", "Fantasy"],
            "certification": "U/A 7+"
        }
        self.assertFalse(api.is_adult_item(swapped_movie, check_cache=False))
        self.assertFalse(api.is_mature_item(swapped_movie, check_cache=False))

        swapped_legacy_a = {
            "id": "tt29552248",
            "title": "Swapped",
            "genres": ["Adventure", "Animation", "Family", "Fantasy"],
            "certification": "A"
        }
        self.assertFalse(api.is_adult_item(swapped_legacy_a, check_cache=False))
        self.assertFalse(api.is_mature_item(swapped_legacy_a, check_cache=False))

        # Indian mature movie with CBFC 'A' and action/crime (non-kids) genres IS mature
        indian_adult_film = {
            "id": "tt781732",
            "title": "Animal",
            "country": "India",
            "language": "Hindi",
            "genres": ["Action", "Crime", "Drama"],
            "certification": "A"
        }
        self.assertTrue(api.is_mature_item(indian_adult_film, check_cache=False))

    def test_nr_unrated_adult_handling(self):
        # 1. NR, NOT RATED, UNRATED are present in ADULT_RATINGS
        self.assertIn("NR", api.ADULT_RATINGS)
        self.assertIn("NOT RATED", api.ADULT_RATINGS)
        self.assertIn("UNRATED", api.ADULT_RATINGS)

        # 2. Certification "NR" alone is not marked as mature certification
        self.assertFalse(api.is_mature_certification("NR"))

        # 3. Bare NR item (unclassified) is treated as adult
        self.assertTrue(api.is_adult_item({"certification": "NR"}, check_cache=False))

        # 4. Unrated sex comedies / erotic films (like Eating Out: Drama Camp) are adult & mature
        eating_out_drama_camp = {
            "id": "tt1833845",
            "title": "Eating Out: Drama Camp",
            "certification": "NR",
            "genres": ["Comedy"],
            "overview": "Zack and Casey's relationship is in a slump, but things are about to change at Dick Dickey's Drama Camp. Zack meets gorgeous Benji, and when they get cast as lovers in a sexed-up version of The Taming of the Shrew, their self-restraint is put to the test."
        }
        self.assertTrue(api.is_adult_item(eating_out_drama_camp, check_cache=False))
        self.assertTrue(api.is_mature_item(eating_out_drama_camp, check_cache=False))

        # 5. Non-adult unrated genres (documentaries, music, musicals, animation) are NOT adult
        winter_k2 = {
            "id": "tt39150288",
            "title": "The Last First: Winter K2",
            "certification": "NR",
            "genres": ["Documentary"],
            "overview": "A mountain climbing documentary."
        }
        self.assertFalse(api.is_adult_item(winter_k2, check_cache=False))

        yanni_concert = {
            "id": "tt2268653",
            "title": "Yanni: Live at El Morro",
            "certification": "NR",
            "genres": ["Music"],
            "overview": "Live music concert."
        }
        self.assertFalse(api.is_adult_item(yanni_concert, check_cache=False))

        hadestown = {
            "id": "tt36307021",
            "title": "Hadestown: The Musical",
            "certification": "NR",
            "genres": ["Musical", "Drama"]
        }
        self.assertFalse(api.is_adult_item(hadestown, check_cache=False))

        spiderman_doc = {
            "id": "tt33049792",
            "title": "Spider-Man: Across the Spider-Verse - Creating the Ultimate Spider-Man Movie",
            "certification": "NR",
            "genres": ["Documentary"]
        }
        self.assertFalse(api.is_adult_item(spiderman_doc, check_cache=False))

    def test_cinemeta_fallback_and_type_auto_correction(self):
        from unittest.mock import patch

        # 1. Test Cinemeta fallback when TMDB returns None (must NOT raise UnboundLocalError)
        with patch("src.api.fetch_tmdb_standalone_metadata", return_value=None):
            try:
                res = api.fetch_movie_details(
                    "tt8421566", media_type="movie", title="Japani Toy", prefer_tmdb=True, use_cache=False, expected_year="2018"
                )
            except UnboundLocalError as e:
                self.fail(f"fetch_movie_details raised UnboundLocalError: {e}")

        # 2. Test TMDb standalone metadata auto-corrects media_type from movie to series for TV series IMDb ID
        meta = tmdb_helper.fetch_tmdb_standalone_metadata(
            "tt8421566", media_type="movie", title="Japani Toy", year="2018"
        )
        self.assertIsNotNone(meta)
        self.assertEqual(meta.get("type"), "series")
        self.assertEqual(meta.get("title"), "Japani Toy")
        self.assertGreater(len(meta.get("videos", [])), 0)

    def test_database_hydrate_certifications(self):
        database.set_kids_safe_mode(True)
        database.save_cached_metadata("tt_test_hydrate", "movie", {
            "title": "Hydrate Test",
            "certification": "R",
            "contentRating": "TV-MA",
            "year": "2024"
        })
        items = [{"id": "tt_test_hydrate", "title": "Hydrate Test"}]
        count = database.hydrate_items_from_metadata(items)
        self.assertEqual(count, 1)
        self.assertEqual(items[0].get("certification"), "R")
        self.assertEqual(items[0].get("contentRating"), "TV-MA")

    def test_movie_widget_mature_filtering_on_init(self):
        from src.movie_widget import MovieWidget
        database.set_kids_safe_mode(True)

        # Mature item should be hidden on init
        mature_card = MovieWidget({"id": "tt1111111", "title": "Deadpool", "certification": "R"}, lambda x: None)
        self.assertFalse(mature_card.get_visible())

        # Safe item should remain visible
        safe_card = MovieWidget({"id": "tt2222222", "title": "Finding Nemo", "certification": "G"}, lambda x: None)
        self.assertTrue(safe_card.get_visible())

        # Item with mature rating in SQLite cache should be hidden even if init dict is shallow
        database.save_cached_metadata("tt_sqlite_mature", "movie", {
            "title": "Mature Film",
            "certification": "18+"
        })
        cached_mature_card = MovieWidget({"id": "tt_sqlite_mature", "title": "Shallow Title"}, lambda x: None)
        self.assertFalse(cached_mature_card.get_visible())

    def test_blocked_title_hides_its_cards(self):
        """Details found a card's title filtered: every card showing it goes,
        matched by any of its IDs; other cards stay."""
        from gi.repository import Gtk
        from src.movie_widget import MovieWidget, hide_cards_for_item
        database.set_adult_content_hidden(False)
        flow = Gtk.FlowBox()
        blocked = MovieWidget({"id": "tmdb:518244", "title": "Scandalous Sex"}, lambda x: None)
        other = MovieWidget({"id": "tt2222222", "title": "Finding Nemo"}, lambda x: None)
        flow.append(blocked)
        flow.append(other)
        self.assertEqual(hide_cards_for_item(flow, {"id": "tt0783580", "tmdb_id": "518244"}), 1)
        self.assertFalse(blocked.get_visible())
        self.assertFalse(blocked.get_parent().get_visible())
        self.assertTrue(other.get_visible())

    def test_movie_widget_hydration_hiding(self):
        from src.movie_widget import MovieWidget
        database.set_kids_safe_mode(True)

        # Shallow item initially visible
        card = MovieWidget({"id": "tt3333333", "title": "Unknown Rating"}, lambda x: None)
        self.assertTrue(card.get_visible())

        # Applying resolved metadata marked as adult hides the card
        card._apply_resolved_meta("Unknown Rating", "2025", None, is_adult=True)
        self.assertFalse(card.get_visible())

    def test_details_page_lockdown_when_filtered(self):
        from src.window import MovieDetailsPage
        database.set_kids_safe_mode(True)

        page = MovieDetailsPage(
            {"id": "tt_locked_mature", "title": "Mature Movie", "certification": "R", "type": "movie"},
            on_back=lambda: None
        )

        # Verify page entered filtered mode
        self.assertTrue(getattr(page, "_is_content_filtered", False))

        # Verify playback buttons and backdrop are hidden
        self.assertFalse(page.continue_btn.get_visible())
        self.assertFalse(page.continue_btn.get_sensitive())
        self.assertFalse(page.trailer_btn.get_visible())
        self.assertFalse(page.backdrop_pic.get_visible())

        # Verify streams are empty and blocked
        self.assertEqual(len(page.torrents), 0)
        self.assertEqual(len(page.current_t_list), 0)

        # Calling fetch_torrents_async must immediately return without fetching
        page.fetch_torrents_async(force=True)
        self.assertEqual(len(page.torrents), 0)

        # Calling on_watch_clicked must not initiate playback
        page.on_watch_clicked()
        self.assertEqual(len(page.torrents), 0)

    def test_prefilter_kids_safe_items(self):
        database.set_kids_safe_mode(True)
        items = [
            {"id": "tt1", "title": "Deadpool", "certification": "R"},
            {"id": "tt2", "title": "Frozen", "certification": "PG"},
            {"id": "tt3", "title": "Stranger Things", "certification": "TV-14"},
            {"id": "tt4", "title": "MobLand", "contentRating": "TV-MA"},
            {"id": "tt5", "title": "Unrated Horror", "genres": ["Horror", "Mystery"]},
            {"id": "tt6", "title": "Finding Dory", "certification": "G"}
        ]
        filtered = api.prefilter_kids_safe_items(items, media_type="movie")
        titles = [it["title"] for it in filtered]
        self.assertIn("Frozen", titles)
        self.assertIn("Stranger Things", titles)
        self.assertIn("Finding Dory", titles)
        self.assertNotIn("Deadpool", titles)
        self.assertNotIn("MobLand", titles)
        self.assertNotIn("Unrated Horror", titles)

    def _samsara(self, page_imdb, cached=None, **card):
        """Kids mode on a plugin card named like a PG and an NC-17 film of its year."""
        from src import api
        search = {"results": [
            {"id": 1, "title": "Samsara", "release_date": "2026-01-30"},
            {"id": 2, "title": "Samsara", "release_date": "2024-12-05"},
            {"id": 3, "title": "Samsara", "release_date": "2026-11-28"}]}
        certs = {"1": "PG", "2": "R", "3": "NC-17", "tt3": "NC-17", "tt1": "PG"}

        def rated(tid, media_type="movie", timeout=6.0):
            cert = certs[str(tid)]
            return {"certification": cert, "certification_country": "US", "us_certification": cert,
                    "all_certifications": [cert], "adult": False, "genres": [], "adult_plot": False}

        def verify():
            out.extend(api.prefilter_kids_safe_items([
                {"id": "bollyflix:https://x/samsara-2026/", "title": "Samsara", "year": "2026", "type": "movie", **card}]))

        out, saved = [], []
        with patch("src.database.is_kids_safe_mode", return_value=True), \
             patch("src.database.get_cached_metadata", return_value=cached), \
             patch("src.database.hydrate_items_from_metadata"), \
             patch("src.database.get_cached_item_ratings", side_effect=lambda keys: saved.extend(keys) or {}), \
             patch("src.database.save_item_ratings"), \
             patch("src.tmdb_helper.get_tmdb_api_key", return_value="k"), \
             patch("src.tmdb_helper._get_cached_request", return_value=search), \
             patch("src.tmdb_helper.fetch_tmdb_certification", side_effect=rated), \
             patch("src.api._verified_route_imdb", return_value=page_imdb) as page:
            worker = threading.Thread(target=verify)  # lookups never run on the UI thread
            worker.start()
            worker.join(10)
        return out, page, saved

    def _window_on_details(self, page, shown="details"):
        win = MagicMock()
        win.details_box.get_first_child.return_value = page
        win.main_stack.get_visible_child_name.return_value = shown
        return win

    def test_filtered_details_page_closes(self):
        from src.window_content import ContentGridMixin as Win
        page = MagicMock(_destroyed=False, _close_quietly=False)
        win = self._window_on_details(page)
        Win._close_filtered_details_page(win, page)
        win._go_back.assert_called_once()
        self.assertNotIn("Preferences", win._show_toast.call_args[0][0])
        # Behind Preferences or the player: it closes when it would show again.
        win = self._window_on_details(page, shown="preferences")
        Win._close_filtered_details_page(win, page)
        win._go_back.assert_not_called()
        # The user already left it for another title.
        win = self._window_on_details(MagicMock())
        Win._close_filtered_details_page(win, page)
        win._go_back.assert_not_called()

    def test_switching_to_kids_mode_closes_an_open_mature_title(self):
        from src.window import MovieDetailsPage
        from src.window_content import ContentGridMixin as Win
        with patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            database.set_kids_safe_mode(False)
            page = MovieDetailsPage({"id": "x:1", "title": "Quiet Name", "type": "movie"}, on_back=lambda: None)
            # Only the loaded details carry the rating, not the card.
            page.movie_details = {"title": "Quiet Name", "certification": "R"}
            win = self._window_on_details(page)
            with patch("src.window_content.MovieDetailsPage", MovieDetailsPage):
                database.set_kids_safe_mode(True)
                Win._rebuild_details_page_for_content_filter(win)
            self.assertTrue(page._is_content_filtered)
            self.assertTrue(page._close_quietly)
            win.details_box.remove.assert_not_called()

    def test_hidden_title_goes_back_to_the_page_under_it(self):
        from gi.repository import GLib, Gtk
        from src.window import MovieDetailsPage
        from src.window_content import ContentGridMixin
        from src.window_navigation import NavigationMixin

        class Win(ContentGridMixin, NavigationMixin):
            def __init__(self):
                self.main_stack, self.toasts = Gtk.Stack(), []
                self.details_box, self.person_box = Gtk.Box(), Gtk.Box()
                for name, child in (("library", Gtk.Box()), ("details", self.details_box), ("person", self.person_box)):
                    self.main_stack.add_named(child, name)
                cast = Gtk.Box()
                cast.person_id = 5
                self.person_box.append(cast)
                self.nav_stack = [{"main_page": "person", "person_data": {"id": 5}}]

            def _cancel_all_background_fetching(self):
                pass

            def _show_toast(self, label, **_k):
                self.toasts.append(label)

        with patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"), \
             patch("src.movie_widget.hide_cards_for_item"):
            database.set_kids_safe_mode(False)
            win = Win()
            page = MovieDetailsPage({"id": "x:1", "title": "Quiet Name", "type": "movie"}, on_back=lambda: None)
            page.window = win
            win.details_box.append(page)
            win.main_stack.set_visible_child_name("details")
            page.movie_details = {"title": "Quiet Name", "certification": "R"}
            database.set_kids_safe_mode(True)
            win._rebuild_details_page_for_content_filter()
            ctx = GLib.MainContext.default()
            for _i in range(200):
                if win.main_stack.get_visible_child_name() != "details" or not ctx.iteration(False):
                    break
        self.assertEqual(win.main_stack.get_visible_child_name(), "person")
        self.assertIsNone(win.details_box.get_first_child())
        self.assertEqual(win.nav_stack, [])
        self.assertEqual(win.toasts, [])  # Ctrl+L showed its own

    def test_card_named_like_a_mature_film_is_hidden(self):
        # Its page cannot say which film it is.
        self.assertEqual(self._samsara(None)[0], [])
        # Its page says it is the NC-17 one.
        self.assertEqual(self._samsara("tt3")[0], [])

    def test_card_whose_page_names_the_safe_film_is_shown(self):
        out, page, _keys = self._samsara("tt1")
        self.assertEqual([it["certification"] for it in out], ["PG"])
        page.assert_called_once()

    def test_rating_guessed_earlier_is_not_trusted(self):
        out, _page, keys = self._samsara(None, cached={"title": "Samsara", "certification": "PG"},
                                         certification="PG")
        self.assertEqual(out, [])
        self.assertFalse(any(k.startswith("movie:") for k in keys))  # nor the saved one
        # Its details page was opened before: that rating counts, with no lookup.
        out, page, _keys = self._samsara(None, cached={"imdb_id": "tt1", "certification": "PG", "match_source": "page"})
        self.assertEqual(len(out), 1)
        page.assert_not_called()
        # Details matched by name alone carry an IMDb id too: still a guess.
        for source in ({}, {"match_source": "search"}):
            guess = {"imdb_id": "tt1", "tmdb_id": "1", "certification": "PG", **source}
            self.assertEqual(self._samsara(None, cached=guess, imdb_id="tt1")[0], [])

    def test_plot_and_genres_from_the_lookup_count(self):
        from src.content_filters import _apply_rating, is_mature_item
        for extra in ({"adult_plot": True}, {"genres": ["Horror"]}):
            item = {"id": "x:1", "title": "Quiet Name", "type": "movie"}
            _apply_rating(item, {"certification": "PG", "certification_country": "US", **extra})
            self.assertTrue(is_mature_item(item, check_cache=False), extra)

    def test_person_page_makes_no_card_before_ratings_are_known(self):
        from src.person_page import PersonPage
        films = [{"id": "tmdb:1", "title": "Safe", "type": "movie"}, {"id": "tmdb:2", "title": "Mature", "type": "movie"}]
        page = MagicMock(_destroyed=False, _fetch_gen=1, person_id=5)
        queued = []
        with patch("src.person_page.fetch_person_details", return_value={"name": "A", "filmography": films}), \
             patch("src.database.rating_mode", return_value="kids"), \
             patch("src.api.prefilter_kids_safe_items", side_effect=lambda items, **k: items[:1]), \
             patch("src.person_page.GLib.idle_add", side_effect=lambda *a: queued.append(a)):
            PersonPage._fetch_details_thread(page, 1)
        self.assertEqual(queued[0][1]["filmography"], [])
        self.assertEqual([f["title"] for f in queued[1][1]], ["Safe"])

    def test_kids_safe_certification_helper(self):
        self.assertTrue(api.is_kids_safe_certification("G"))
        self.assertTrue(api.is_kids_safe_certification("PG"))
        self.assertTrue(api.is_kids_safe_certification("PG-13"))
        self.assertTrue(api.is_kids_safe_certification("TV-14"))
        self.assertTrue(api.is_kids_safe_certification("TV-PG"))
        self.assertTrue(api.is_kids_safe_certification("TV-Y"))
        self.assertFalse(api.is_kids_safe_certification("R"))
        self.assertFalse(api.is_kids_safe_certification("TV-MA"))
        self.assertFalse(api.is_kids_safe_certification("18+"))
        self.assertFalse(api.is_kids_safe_certification("16"))
        self.assertFalse(api.is_kids_safe_certification(""))


if __name__ == "__main__":
    unittest.main()
