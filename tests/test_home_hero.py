"""Home hero banner (src/home_hero.py) and its place in the Home feed."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

_schema_dir = tempfile.TemporaryDirectory()
_schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if _schema_path.exists():
    _dest = Path(_schema_dir.name) / _schema_path.name
    _dest.write_text(_schema_path.read_text())
    subprocess.run(["glib-compile-schemas", _schema_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = _schema_dir.name

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gdk, Gio, Gtk

from src import app_prefs, database, home_hero, window_card_layout, window_discover, window_discover_rows, window_home_hero


# Banner art must not be downloaded: Python waits for such downloads at exit.
_offline = patch("urllib.request.urlopen", side_effect=OSError("offline"))


def setUpModule():
    _offline.start()


def tearDownModule():
    _offline.stop()


class TestPickHeroItems(unittest.TestCase):
    def test_needs_backdrop_dedupes_and_limits(self):
        items = [
            {"id": "a", "title": "A", "poster": "https://x/p.jpg"},
            {"id": "b", "title": "B", "background": "https://x/b.jpg"},
            {"id": "b", "title": "B again", "background": "https://x/b2.jpg"},
            {"id": "c", "title": "C", "backdrop": "//x/c.jpg"},
            "junk",
        ] + [{"id": f"n{i}", "background": f"https://x/{i}.jpg"} for i in range(10)]
        picked = home_hero.pick_hero_items(items)
        self.assertEqual([p["id"] for p in picked[:2]], ["b", "c"])
        self.assertEqual(len(picked), home_hero.HERO_MAX_ITEMS)

    def test_tmdb_backdrop_upgraded(self):
        url = home_hero.hero_backdrop_url({"background": "https://image.tmdb.org/t/p/w780/abc.jpg"})
        self.assertEqual(url, "https://image.tmdb.org/t/p/w1280/abc.jpg")
        self.assertEqual(home_hero.hero_backdrop_url({"poster": "https://x/p.jpg"}), "")

    def test_logo_url_sized_for_decode_width(self):
        from src import title_logos
        url = "https://image.tmdb.org/t/p/w500/l.png"
        self.assertEqual(title_logos.sized_logo_url(url, 360), url)
        self.assertEqual(title_logos.sized_logo_url(url, 1120), "https://image.tmdb.org/t/p/original/l.png")
        other = "https://images.metahub.space/logo/medium/tt1/img"
        self.assertEqual(title_logos.sized_logo_url(other, 1120), other)

    def test_metahub_backdrop_upgraded(self):
        url = home_hero.hero_backdrop_url({"background": "https://images.metahub.space/background/medium/tt1/img"})
        self.assertEqual(url, "https://images.metahub.space/background/large/tt1/img")

    def test_title_without_release_words(self):
        post = "Some Show (Season 21) Hindi TV-Show 1080p | 720p WEB-DL [E19 Added]"
        for kind in ("series", "movie", None):
            self.assertEqual(home_hero.display_title({"title": post, "type": kind}), "Some Show", kind)
        for title in ("Blade Runner 2049", "The Truman Show", "The TV Show", ""):
            self.assertEqual(home_hero.display_title({"name": title, "type": "movie"}), title)

    def test_meta_line(self):
        line = home_hero._meta_line({"year": "2024", "rating": 7.46, "genres": ["Drama", "War", "History", "X"]})
        self.assertEqual(line, "2024  •  ★ 7.5  •  Drama, War, History")


class TestHeroSources(unittest.TestCase):
    def test_source_rows(self):
        key = home_hero.hero_source_key
        self.assertEqual(key("movie", "popular"), ("movie", "popular"))
        self.assertEqual(key("series", "new-on-streaming"), ("series", "new-on-streaming"))
        self.assertEqual(key("series", "x", "New on streaming"), ("series", "new-on-streaming"))
        self.assertIsNone(key("movie", "top-rated", "Top Rated"))
        self.assertIsNone(key("anime", "popular"))

    def test_mix_takes_from_every_group_randomly(self):
        import random
        groups = [[{"id": f"{g}{i}", "background": f"https://x/{g}{i}.jpg"} for i in range(10)]
                  for g in ("mp", "mn", "sp", "sn")]
        groups[0].append({"id": "noart", "poster": "p"})
        groups[1].append(dict(groups[0][0]))  # duplicate across rows
        picked = home_hero.mix_hero_items(groups, rng=random.Random(1))
        self.assertEqual(len(picked), home_hero.HERO_MAX_ITEMS)
        ids = [p["id"] for p in picked]
        self.assertEqual(len(set(ids)), len(ids))
        self.assertNotIn("noart", ids)
        self.assertEqual({i[:2] for i in ids}, {"mp", "mn", "sp", "sn"})
        other = home_hero.mix_hero_items(groups, rng=random.Random(2))
        self.assertNotEqual(ids, [p["id"] for p in other])
        self.assertEqual(home_hero.mix_hero_items([[], None]), [])


class TestHomeFeedPlacement(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.patch_db = patch.object(database, "DB_FILE", Path(self.temp_dir) / "data.json")
        self.patch_db.start()
        database._json_cache = None
        database._json_cache_valid = False
        database._ensure_db()

    def tearDown(self):
        self.patch_db.stop()
        database.reset_json_cache()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _feed(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box._is_home_feed = True
        row = Gtk.Box()
        box.append(row)
        return box, row

    def _host(self):
        host = MagicMock()
        host._discover_quick_filter_text = lambda: ""
        host.HOME_HERO_IMAGE_WAIT_SECONDS = window_home_hero.HomeHeroMixin.HOME_HERO_IMAGE_WAIT_SECONDS
        host.HOME_HERO_MIN = window_home_hero.HomeHeroMixin.HOME_HERO_MIN
        host.HOME_HERO_MAX = window_home_hero.HomeHeroMixin.HOME_HERO_MAX
        host._attach_home_hero = lambda box, hero: window_home_hero.HomeHeroMixin._attach_home_hero(host, box, hero)
        return host

    def _seed_host(self, rows, cached_pages):
        host = self._host()
        host._discover_catalog_list = rows
        host._fetch_tmdb_catalog_row_page = lambda row, page, *a, **k: (
            cached_pages.get((row["catalog_id"], row["media_type"])), 0)
        return host

    def test_later_launch_puts_cached_banner_up_first(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box._is_home_feed = True
        rows = [{"_source": "tmdb_catalog", "catalog_id": "popular", "media_type": "movie",
                 "catalog_name": "Popular"}]
        items = [{"id": f"m{i}", "title": f"M{i}", "background": f"https://x/{i}.jpg"} for i in range(8)]
        host = self._seed_host(rows, {("popular", "movie"): items})
        with patch("src.database.get_setting", return_value=True), \
             patch("src.movie_widget.image_is_cached", side_effect=lambda url: url == "https://x/5.jpg"), \
             patch.object(home_hero.HomeHero, "paint_first_slide_from_cache", return_value=True), \
             patch.object(window_home_hero, "_extract_active_discover_query", return_value=""):
            window_home_hero.HomeHeroMixin._seed_home_hero_from_cache(host, box)
        hero = box.get_first_child()
        self.assertIsInstance(hero, home_hero.HomeHero)
        self.assertIs(box._home_hero, hero)
        # The slide whose backdrop is on disk comes first.
        self.assertEqual(hero.current_item()["id"], "m5")

    def test_no_cached_banner_on_first_launch_or_empty_cache(self):
        rows = [{"_source": "tmdb_catalog", "catalog_id": "popular", "media_type": "movie",
                 "catalog_name": "Popular"}]
        items = [{"id": "m1", "title": "M1", "background": "https://x/1.jpg"}]
        for first_launch, pages in ((True, {("popular", "movie"): items}), (False, {})):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            box._is_home_feed = True
            host = self._seed_host(rows, pages)
            with patch("src.database.get_setting", return_value=not first_launch):
                window_home_hero.HomeHeroMixin._seed_home_hero_from_cache(host, box)
            self.assertIsNone(box.get_first_child())

    def test_banner_starts_at_last_height_and_keeps_it_for_the_window_size(self):
        box, row = self._feed()
        hero = Gtk.Box()
        heights = []
        hero.set_hero_height = heights.append
        frames = []
        hero.set_backdrop_frame = frames.append
        host = self._host()
        with patch("src.database.get_setting", side_effect=lambda k, d=None: 480 if k == "home_hero_height" else d), \
             patch.object(window_home_hero, "_extract_active_discover_query", return_value=""):
            window_home_hero.HomeHeroMixin._attach_home_hero(host, box, hero)
        self.assertEqual(heights, [480])
        self.assertEqual(len(frames), 1)  # its artwork lines up with the window backdrop

        scrolled = MagicMock()
        scrolled.get_vadjustment.return_value.get_page_size.return_value = 900
        host.discover_box, host.discover_scrolled = box, scrolled
        host.HOME_HERO_BOTTOM_PAD = 0
        with patch.object(window_home_hero, "home_hero_target_height", side_effect=[500, 520, 540]), \
             patch("src.database.get_setting", return_value=0), patch("src.database.set_setting"):
            window_home_hero.HomeHeroMixin._fit_home_hero(host)   # first fit at 900
            window_home_hero.HomeHeroMixin._fit_home_hero(host)   # a row landed: kept
            scrolled.get_vadjustment.return_value.get_page_size.return_value = 800
            window_home_hero.HomeHeroMixin._fit_home_hero(host)   # window resized: refit
        self.assertEqual(heights, [480, 500, 540])

    def _build(self, cards, **patches):
        box, _row = self._feed()
        box._hero_pool = {("source", "movie", "all"): cards}
        host = self._host()
        mixin = window_home_hero.HomeHeroMixin
        host._home_hero_candidates = lambda *a: mixin._home_hero_candidates(host, *a)
        host._improve_home_hero = lambda *a: mixin._improve_home_hero(host, *a)
        host._drop_home_hero = lambda *a: mixin._drop_home_hero(host, *a)
        hero = MagicMock()
        added = []

        def add(target_box, items):
            added.extend(items)
            hero._items = list(items)
            target_box._pending_hero = hero

        host._maybe_add_home_hero = add
        with patch("src.hero_details.improve_async") as improve, \
                patch("src.hero_details.saved_version", return_value=None):
            mixin._build_home_hero_from_pool(host, box)
        return box, hero, added, improve

    def test_banner_goes_up_at_once_and_improves_later(self):
        thumb = "https://site/x-185x278.jpg"
        cards = [{"id": f"abc:{n}", "type": "movie", "medium_cover_image": thumb, "background": thumb} for n in range(9)]
        box, hero, added, improve = self._build(cards)
        self.assertEqual(len(added), 6)  # up before any lookup
        shown, spares, on_result = improve.call_args.args
        self.assertEqual((len(shown), len(spares)), (6, 3))
        better = {**shown[0], "background": "https://x/art.jpg"}
        on_result(shown[0], better)
        hero.replace_item.assert_called_once_with(shown[0], better)
        hero.remove_item.return_value = False  # the last title turned out filtered
        on_result(shown[1], None)
        self.assertIsNone(box._pending_hero)

    def test_poster_only_catalog_starts_from_its_posters(self):
        poster = "https://site/p.jpg"
        _box, _hero, added, improve = self._build([{"id": "abc:1", "type": "movie", "poster": poster}])
        self.assertEqual(added[0]["background"], poster)
        improve.assert_called_once()

    def test_hiding_continue_watching_refits_the_banner(self):
        """The row under it is another one then: no window resize is needed,
        and the old row's saved height is not used while the new one loads."""
        box, row = self._feed()
        hero = Gtk.Box()
        box.prepend(hero)
        box._home_hero = hero
        heights = []
        hero.set_hero_height = heights.append
        host = self._host()
        scrolled = MagicMock()
        scrolled.get_vadjustment.return_value.get_page_size.return_value = 900
        host.discover_box, host.discover_scrolled, host.HOME_HERO_BOTTOM_PAD = box, scrolled, 0
        saved, prefs, fallbacks = {}, {"home_cw_rows": 1}, []
        targets = [500, None, None, 460, 460]

        def target_height(*_a, fallback_below=0):
            fallbacks.append(fallback_below)
            return targets.pop(0)

        real_get = app_prefs.get
        with patch.object(window_home_hero, "home_hero_target_height", side_effect=target_height), \
             patch("src.database.get_setting", side_effect=lambda k, d=None: saved.get(k, d)), \
             patch("src.database.set_setting", side_effect=saved.__setitem__), \
             patch.object(app_prefs, "get", side_effect=lambda k: prefs[k] if k in prefs else real_get(k)):
            fit = window_home_hero.HomeHeroMixin._fit_home_hero
            fit(host)
            self.assertEqual(saved["home_hero_below_height"], 400)
            prefs["home_cw_rows"] = 0
            fit(host)  # the catalog row is not built yet
            self.assertEqual(fallbacks[-1], 0)
            fit(host)  # it landed
            fit(host)
        self.assertEqual(heights, [500, 460])
        # Home filled from one source leaves the section out: another row too.
        self.assertNotEqual(window_home_hero.hero_fit_prefs(one_source=True), window_home_hero.hero_fit_prefs())

    def test_hero_waits_off_page_for_its_first_image(self):
        box, row = self._feed()
        items = [{"id": "a", "title": "A", "background": "https://x/a.jpg"}]
        with patch.object(window_home_hero, "_extract_active_discover_query", return_value=""), \
             patch.object(home_hero.HomeHero, "first_image_ready", return_value=False), \
             patch.object(window_home_hero.GLib, "timeout_add") as timeout_add:
            window_home_hero.HomeHeroMixin._maybe_add_home_hero(self._host(), box, items)
        self.assertIs(box.get_first_child(), row)
        self.assertIsInstance(box._pending_hero, home_hero.HomeHero)
        timeout_add.assert_called_once()

    def test_hero_prepended_once_and_skipped_as_first_child(self):
        self.assertTrue(app_prefs.get("home_show_hero"))
        box, row = self._feed()
        items = [{"id": "a", "title": "A", "background": "https://x/a.jpg"}]
        with patch.object(window_home_hero, "_extract_active_discover_query", return_value=""), \
             patch.object(home_hero.HomeHero, "first_image_ready", return_value=True):
            host = self._host()
            window_home_hero.HomeHeroMixin._maybe_add_home_hero(host, box, items)
            hero = box.get_first_child()
            self.assertIsInstance(hero, home_hero.HomeHero)
            self.assertIs(box._home_hero, hero)
            self.assertIs(window_discover._first_feed_child(box), row)
            window_home_hero.HomeHeroMixin._maybe_add_home_hero(host, box, items)
        self.assertIs(box.get_first_child().get_next_sibling(), row)

    def test_no_hero_when_off_outside_home_or_without_backdrops(self):
        items = [{"id": "a", "title": "A", "background": "https://x/a.jpg"}]
        with patch.object(window_home_hero, "_extract_active_discover_query", return_value=""):
            box, row = self._feed()
            window_home_hero.HomeHeroMixin._maybe_add_home_hero(self._host(), box, [{"id": "a", "poster": "p"}])
            self.assertIs(box.get_first_child(), row)

            box, row = self._feed()
            box._is_home_feed = False
            window_home_hero.HomeHeroMixin._maybe_add_home_hero(self._host(), box, items)
            self.assertIs(box.get_first_child(), row)

            app_prefs.set("home_show_hero", False)
            box, row = self._feed()
            window_home_hero.HomeHeroMixin._maybe_add_home_hero(self._host(), box, items)
            self.assertIs(box.get_first_child(), row)



class TestReplaceSlides(unittest.TestCase):
    """Real artwork takes a slide's place once it has downloaded."""

    def setUp(self):
        self.items = [{"id": n, "title": n, "type": "movie", "background": f"https://x/{n}.jpg"} for n in "abc"]
        for p in (patch.object(home_hero, "_has_stream_source", return_value=True),
                  patch("src.hero_details.fetch_all_async"),
                  patch.object(home_hero, "load_image_into_picture")):
            p.start()
            self.addCleanup(p.stop)
        self.hero = home_hero.HomeHero(self.items, lambda *_a, **_k: None)

    def replace(self, old, new):
        self.hero.replace_item(old, new)
        return self.hero._incoming[-1].hero_parts["backdrop"]

    def arrive(self, picture):
        picture.set_paintable(Gdk.Paintable.new_empty(16, 9))

    def test_shown_slide_changes_when_its_picture_is_in(self):
        hero, old = self.hero, self.items[0]
        hero.on_slide_changed, hero.on_item_replaced = MagicMock(), MagicMock()
        new = {**old, "background": "https://x/art.jpg", "description": "Story"}
        picture = self.replace(old, new)
        self.assertIs(hero.current_item(), old)  # not before it has downloaded
        self.arrive(picture)
        self.assertIs(hero.current_item(), new)
        self.assertIs(hero._stack.get_visible_child(), hero._slides[0])
        self.assertTrue(hero.first_image_ready())
        hero.on_slide_changed.assert_called_once()
        hero.on_item_replaced.assert_called_once_with(old, new)
        self.assertEqual((len(hero._backdrops), len(hero._title_slots), len(hero._play_buttons)), (3, 3, 3))

    def test_another_title_waits_until_the_slide_is_out_of_view(self):
        hero, old = self.hero, self.items[0]
        new = {"id": "z", "title": "z", "type": "movie", "background": "https://x/z.jpg"}
        self.arrive(self.replace(old, new))
        self.assertIs(hero.current_item(), old)
        hero._show(1)
        self.assertIs(hero._items[0], new)
        self.assertEqual(hero._dots[0].get_tooltip_text(), "z")

    def test_removing_titles(self):
        hero = self.hero
        hero._show(1)
        self.assertTrue(hero.remove_item(self.items[0]))
        self.assertIs(hero.current_item(), self.items[1])
        self.assertTrue(hero.remove_item(self.items[1]))
        self.assertIs(hero.current_item(), self.items[2])
        self.assertFalse(hero._controls.get_visible())
        self.assertFalse(hero.remove_item(self.items[2]))


class TestOpenWithSlideArt(unittest.TestCase):
    """The details page starts with what the slide already shows."""

    ITEM = {"id": "tt1234567", "title": "Ted", "type": "movie", "background": "https://x/ted.jpg"}

    def setUp(self):
        resource = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
        if not resource.exists():
            self.skipTest("needs the built resources")
        Gio.resources_register(Gio.Resource.load(str(resource)))
        from src.details_page import MovieDetailsPage
        self.loads = []
        for p in (patch.object(home_hero, "_has_stream_source", return_value=True),
                  patch("src.hero_details.fetch_all_async"),
                  patch.object(home_hero, "load_image_into_picture"),
                  patch.object(MovieDetailsPage, "load_details_async"),
                  patch("src.details_hero.load_image_into_picture", side_effect=lambda url, *a, **k: self.loads.append(url)),
                  patch("src.movie_widget.load_image_into_picture", side_effect=lambda url, *a, **k: self.loads.append(url))):
            p.start()
            self.addCleanup(p.stop)
        self.hero = home_hero.HomeHero([self.ITEM], lambda *_a, **_k: None)
        parts = self.hero._slides[0].hero_parts
        self.backdrop, self.logo = (Gdk.Paintable.new_empty(16, 9), Gdk.Paintable.new_empty(4, 1))
        parts["backdrop"].set_paintable(self.backdrop)
        parts["slot"]["logo"].set_paintable(self.logo)
        parts["facts"].update({"certification": "TV-MA", "imdb_id": "tt1234567"})
        self.page = MovieDetailsPage(dict(self.ITEM), lambda: None, window=None)

        def clicked(_item, auto_play=False):
            box.append(self.page)

        box = Gtk.Box()
        host = MagicMock(details_box=box, _on_movie_clicked=clicked)
        window_home_hero.HomeHeroMixin._open_from_hero(host, self.hero, dict(self.ITEM))

    def test_page_starts_with_the_slides_pictures_and_facts(self):
        page = self.page
        self.assertIs(page.backdrop_pic.get_paintable(), self.backdrop)
        self.assertIs(page.title_logo.get_paintable(), self.logo)
        self.assertTrue(page.title_logo.get_visible())
        self.assertFalse(page.title_hbox.get_visible())
        self.assertEqual(page.hero_facts._facts.get("certification"), "TV-MA")

    def test_pictures_are_not_loaded_again(self):
        self.loads.clear()
        self.page.build_ui({**self.ITEM, "imdb_id": "tt1234567", "background": "https://x/other.jpg", "logo": "https://x/l.png"})
        self.assertNotIn("https://x/other.jpg", self.loads)
        self.assertNotIn("https://x/l.png", self.loads)

    def test_another_titles_details_bring_their_own(self):
        self.loads.clear()
        self.page.build_ui({**self.ITEM, "imdb_id": "tt7654321", "background": "https://x/other.jpg", "logo": "https://x/l.png"})
        self.assertIn("https://x/other.jpg", self.loads)
        self.assertIn("https://x/l.png", self.loads)


class TestOpenFromCard(unittest.TestCase):
    """A poster card's page starts with what is remembered of the title."""

    CARD = {"id": "tt7654399", "title": "Known", "type": "movie", "background": "https://image.tmdb.org/t/p/w780/b.jpg"}
    LOGO = "https://image.tmdb.org/t/p/w500/l.png"

    def setUp(self):
        resource = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
        if not resource.exists():
            self.skipTest("needs the built resources")
        Gio.resources_register(Gio.Resource.load(str(resource)))
        from src.details_page import MovieDetailsPage
        self.Page = MovieDetailsPage
        self.loads, self.errors = [], {}

        def load(url, *_a, on_error=None, **_k):
            self.loads.append(url)
            self.errors[url] = on_error

        self.ready = {}
        for p in (patch.object(MovieDetailsPage, "load_details_async"),
                  patch("src.details_hero.load_image_into_picture", side_effect=load),
                  patch("src.movie_widget.load_image_into_picture", side_effect=load),
                  patch("src.movie_widget.texture_now", side_effect=lambda url, *a, **k: self.ready.get(url)),
                  patch("src.title_logos.cached_logo", side_effect=lambda key: self.LOGO if key == "movie:tt7654399" else None)):
            p.start()
            self.addCleanup(p.stop)

    def page(self, **more):
        return self.Page({**self.CARD, **more}, lambda: None, window=None)

    def test_artwork_on_disk_is_there_from_the_first_frame(self):
        big = "https://image.tmdb.org/t/p/original/l.png"
        art = Gdk.Paintable.new_empty(4, 1)
        self.ready = {big: art, "https://image.tmdb.org/t/p/w1280/b.jpg": Gdk.Paintable.new_empty(16, 9)}
        page = self.page()
        self.assertIs(page.title_logo.get_paintable(), art)
        self.assertFalse(page.title_hbox.get_visible())
        self.assertIsNotNone(page.backdrop_pic.get_paintable())
        self.assertEqual([u for u in self.loads if u.startswith("https://image.tmdb.org")], [])

    def test_backdrop_is_asked_for_once_at_full_size(self):
        page = self.page()
        page.build_ui({**self.CARD, "background": "https://image.tmdb.org/t/p/w1280/b.jpg"})
        self.assertEqual([u for u in self.loads if u.endswith("b.jpg")], ["https://image.tmdb.org/t/p/w1280/b.jpg"])

    def test_text_title_waits_for_known_artwork_and_returns_if_it_fails(self):
        page = self.page()
        self.assertEqual(page.title_hbox.get_opacity(), 0)
        page._set_title_logo("https://x/other.png")
        self.assertNotIn("https://x/other.png", self.loads)
        self.errors["https://image.tmdb.org/t/p/original/l.png"]()
        self.assertEqual(page.title_hbox.get_opacity(), 1)
        self.assertIn("https://x/other.png", self.loads)

    def test_filtered_title_shows_no_artwork(self):
        def lock(page, *_a, **_k):
            page._is_content_filtered = True
        with patch.object(self.Page, "build_ui", lock):
            page = self.page()
        self.assertIsNone(page._hero_art)
        self.assertEqual(self.loads, [])

    def test_same_cast_and_recommendations_are_built_once(self):
        page = self.page()
        credits = {"cast": [{"id": 1, "name": "A"}], "crew": []}
        with patch.object(page, "_build_person_card", side_effect=lambda *a, **k: Gtk.Box()) as person, \
                patch.object(page, "_build_more_card", side_effect=lambda *a: Gtk.Box()) as more:
            for _i in range(2):
                page.render_cast_and_production({"cast": [dict(c) for c in credits["cast"]], "crew": []})
                page.render_more_like_this([{"id": "tmdb:5", "title": "B", "type": "movie"}])
        self.assertEqual((person.call_count, more.call_count), (1, 1))


class TestHeroPlayButton(unittest.TestCase):
    """Play only appears when an addon or plugin can actually serve a stream."""

    ITEMS = [
        {"id": "m", "title": "M", "type": "movie", "background": "https://x/m.jpg"},
        {"id": "s", "title": "S", "type": "series", "background": "https://x/s.jpg"},
    ]

    def _hero(self, can_play):
        with patch.object(home_hero, "_has_stream_source", return_value=can_play), \
                patch("src.hero_details.fetch_all_async"):
            return home_hero.HomeHero(self.ITEMS, lambda *_a, **_k: None)

    def test_play_shown_for_movies_with_a_stream_source(self):
        hero = self._hero(True)
        self.assertEqual(len(hero._play_buttons), 1)
        self.assertTrue(hero._play_buttons[0].get_visible())

    def test_play_hidden_without_stream_source(self):
        hero = self._hero(False)
        self.assertFalse(hero._play_buttons[0].get_visible())

    def test_play_follows_addons_installed_later(self):
        hero = self._hero(False)
        with patch.object(home_hero, "_has_stream_source", return_value=True):
            hero._show(1)
        self.assertTrue(hero._play_buttons[0].get_visible())

    def test_has_stream_source_counts_installed_not_reachable(self):
        from src import api
        with patch.object(api, "has_stream_addons", return_value=False) as has:
            self.assertFalse(home_hero._has_stream_source())
        has.assert_called_once_with(media_type="movie", only_working=False)


class TestHeroFitsWindow(unittest.TestCase):
    def _feed(self, below):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        hero = Gtk.Box()
        hero._is_home_hero = True
        hero.set_margin_bottom(6)
        box.append(hero)
        for w in below:
            box.append(w)
        return box, hero

    def _sized(self, h, **flags):
        w = Gtk.Box()
        w.set_size_request(-1, h)
        for k, v in flags.items():
            setattr(w, k, v)
        return w

    def test_hero_plus_continue_watching_fill_the_page(self):
        box, hero = self._feed([self._sized(40, _is_cw_header=True), self._sized(200), self._sized(300, _is_catalog_row=True)])
        # 800 page - (40 + 200) CW - 16 padding - 6 hero margin
        self.assertEqual(window_discover.home_hero_target_height(box, hero, 800, 300, 720, 16), 538)

    def test_stacked_continue_watching_rows_keep_the_one_row_hero_height(self):
        """With Continue Watching Rows above 1 the hero keeps its one-row
        height; the extra rows continue below the fold."""
        def _cw(rows):
            cw = window_discover._new_card_row(rows)
            for _i in range(rows * 3):
                window_discover._append_row_card(cw, self._sized(200))
            return cw

        one_box, one_hero = self._feed([self._sized(40, _is_cw_header=True), _cw(1)])
        three_box, three_hero = self._feed([self._sized(40, _is_cw_header=True), _cw(3)])
        one = window_discover.home_hero_target_height(one_box, one_hero, 800, 300, 720, 16)
        self.assertEqual(one, 538)
        self.assertEqual(window_discover.home_hero_target_height(three_box, three_hero, 800, 300, 720, 16), one)

    def test_stacked_rows_only_as_many_as_the_cards_need(self):
        """4 rows chosen is a maximum, and only rows the cards fill across
        the window are used: no row stops short with a gap on the right."""
        win = MagicMock()
        win.discover_scrolled.get_width.return_value = 1216  # 1200 usable: 5 cards of 230 + gaps
        rows = window_card_layout.CardLayoutMixin._stacked_row_count
        self.assertEqual(rows(win, 4, 18, 230), 3)   # 5 per row: 3 full rows, the rest scroll
        self.assertEqual(rows(win, 4, 25, 230), 4)
        self.assertEqual(rows(win, 4, 9, 230), 1)
        self.assertEqual(rows(win, 4, 4, 230), 1)
        self.assertEqual(rows(win, 2, 18, 230), 2)
        self.assertEqual(rows(win, 1, 18, 230), 1)
        win.discover_scrolled.get_width.return_value = 2560  # 10 per row
        self.assertEqual(rows(win, 4, 18, 230), 1)
        self.assertEqual(rows(win, 3, 39, 230), 3)

    def test_stacked_rows_reflow_when_the_window_width_changes(self):
        """Resizing re-lays the same cards over as many rows as now needed."""
        from src import appearance
        row = window_discover._new_card_row(4, 4)
        for i in range(18):
            card = Gtk.Box()
            card.movie_data = {"id": f"tt{i}", "type": "movie"}
            window_discover._append_row_card(row, card)
        feed = Gtk.Box()
        feed.append(row)
        win = MagicMock()
        win.discover_box = feed
        win._discover_views = {}
        win._stacked_row_count = lambda *a: window_card_layout.CardLayoutMixin._stacked_row_count(win, *a)
        card_w = appearance.item_card_metrics({"type": "movie"})[0]
        order = [f"tt{i}" for i in range(18)]

        win.discover_scrolled.get_width.return_value = 2 * appearance.EDGE_INSET + 10 * (card_w + appearance.CARD_GAP)
        window_card_layout.CardLayoutMixin._reflow_stacked_rows(win)
        self.assertEqual([l.get_visible() for l in row._row_lines], [True, False, False, False])
        self.assertEqual([c.movie_data["id"] for c in window_discover._row_cards(row)], order)

        win.discover_scrolled.get_width.return_value = 2 * appearance.EDGE_INSET + 4 * (card_w + appearance.CARD_GAP)
        window_card_layout.CardLayoutMixin._reflow_stacked_rows(win)
        self.assertEqual([l.get_visible() for l in row._row_lines], [True] * 4)
        self.assertEqual([c.movie_data["id"] for c in window_discover._row_cards(row)], order)

    def test_reflow_reaches_every_row_under_plain_containers(self):
        """Every stacked row is re-flowed, however deep under plain container
        widgets (whose Python wrappers come and go while walking)."""
        from src import appearance
        feed = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        rows = []
        for n in range(40):
            row = window_discover._new_card_row(4, 4)
            for i in range(40):
                card = Gtk.Box()
                card.movie_data = {"id": f"tt{n}-{i}", "type": "movie"}
                window_discover._append_row_card(row, card)
            rows.append(row)
            inner = Gtk.Box()
            inner.append(row)
            outer = Gtk.Box()
            outer.append(inner)
            slot = Gtk.Box()
            slot.append(Gtk.Label(label="title"))
            slot.append(outer)
            feed.append(slot)
        del inner, outer, slot, row
        win = MagicMock()
        win.discover_box = feed
        win._discover_views = {"home": {"box": feed}}
        win._stacked_row_count = lambda *a: window_card_layout.CardLayoutMixin._stacked_row_count(win, *a)
        card_w = appearance.item_card_metrics({"type": "movie"})[0]
        win.discover_scrolled.get_width.return_value = 2 * appearance.EDGE_INSET + 13 * (card_w + appearance.CARD_GAP)
        window_card_layout.CardLayoutMixin._reflow_stacked_rows(win)
        self.assertEqual([r._row_active for r in rows], [3] * 40)

    def test_stacked_row_fetches_more_pages_to_fill_its_rows(self):
        """A stacked Home row asks the catalog's next pages until it can fill
        its rows across the window, then stops."""
        from src import appearance, api
        row = window_discover._new_card_row(4, 1)
        window = Gtk.Window()
        window.set_child(row)

        def _card(it):
            card = Gtk.Box()
            card.movie_data = it
            return card

        for i in range(30):
            window_discover._append_row_card(row, _card({"id": f"tt{i}", "type": "movie"}))
        card_w = 150
        win = MagicMock()
        win.discover_request_id = 7
        for attr in ("current_genre", "current_year", "current_language", "current_country", "current_network"):
            setattr(win, attr, None)
        win.discover_scrolled.get_width.return_value = 2 * appearance.EDGE_INSET + 16 * (card_w + appearance.CARD_GAP)
        win.STACKED_ROW_MAX_EXTRA_PAGES = 4
        win._make_discover_row_card = lambda it, row_info, idx: _card(it)
        win._reflow_stacked_rows = lambda: False
        pages = []

        def _fetch(**kw):
            pages.append(kw["page"])
            start = (kw["page"] - 1) * 30
            # page 2 repeats one title the row already has
            return [{"id": "tt29", "type": "movie"}] + [{"id": f"tt{i}", "type": "movie"} for i in range(start, start + 30)]

        class _Now:
            def __init__(self, target, args=(), **_kw):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        with patch.object(api, "fetch_items", side_effect=_fetch), \
             patch.object(window_discover_rows.threading, "Thread", _Now), \
             patch.object(window_discover_rows.GLib, "idle_add", side_effect=lambda fn, *a: fn(*a)), \
             patch("src.database.hydrate_items_from_metadata"):
            window_discover_rows.DiscoverRowFillMixin._top_up_stacked_row(
                win, row, {"media_type": "movie", "catalog_id": "new", "manifest_url": "builtin://x"},
                30, card_w, 4)

        ids = [c.movie_data["id"] for c in window_discover._row_cards(row)]
        # 16 per row: 4 rows + one more row's worth = 80 titles, from pages 2 and 3
        self.assertEqual(pages, [2, 3])
        self.assertEqual(len(ids), 80)
        self.assertEqual(ids, [f"tt{i}" for i in range(80)])
        window.destroy()

    def test_first_catalog_row_when_no_continue_watching(self):
        box, hero = self._feed([self._sized(320, _is_catalog_row=True)])
        self.assertEqual(window_discover.home_hero_target_height(box, hero, 900, 300, 720, 16), 558)

    def test_clamped_and_waits_for_content(self):
        box, hero = self._feed([self._sized(40, _is_cw_header=True), self._sized(200)])
        self.assertEqual(window_discover.home_hero_target_height(box, hero, 400, 300, 720, 16), 300)
        self.assertEqual(window_discover.home_hero_target_height(box, hero, 2000, 300, 720, 16), 720)
        empty_slot, hero2 = self._feed([Gtk.Box()])
        self.assertIsNone(window_discover.home_hero_target_height(empty_slot, hero2, 800, 300, 720, 16))



class TestLogoPictureSize(unittest.TestCase):
    def test_logo_is_fitted_not_pixel_sized(self):
        from gi.repository import Gdk, GdkPixbuf
        from src import title_logos
        pic = title_logos.make_logo_picture(380, 120)
        self.assertEqual(pic.measure(Gtk.Orientation.HORIZONTAL, -1)[:2], (0, 0))
        # A wide logo decoded at 2x (760x240) fits the 380x120 box exactly.
        pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 760, 240)
        pic.set_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))
        self.assertEqual(pic.measure(Gtk.Orientation.HORIZONTAL, -1)[:2], (380, 380))
        self.assertEqual(pic.measure(Gtk.Orientation.VERTICAL, -1)[:2], (120, 120))
        self.assertTrue(pic.get_visible())
        # A tall one is limited by height instead.
        pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 200, 400)
        pic.set_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))
        self.assertEqual(pic.measure(Gtk.Orientation.HORIZONTAL, -1)[1], 60)
        self.assertEqual(pic.measure(Gtk.Orientation.VERTICAL, -1)[1], 120)


if __name__ == "__main__":
    unittest.main()
