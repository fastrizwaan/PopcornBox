import os
import sys
import unittest
from unittest.mock import patch, MagicMock

# Mock mpv before importing window
sys.modules["mpv"] = MagicMock()

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk

import tempfile
import subprocess
from pathlib import Path

os.environ["POPCORN_NO_METADATA_PREFETCH"] = "1"
os.environ["POPCORN_TEST_MODE"] = "1"


class TestStreamProvidersWidgetVisibility(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema_temp_dir = tempfile.TemporaryDirectory()
        schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
        if schema_path.exists():
            dest = Path(cls.schema_temp_dir.name) / "io.github.fastrizwaan.PopcornBox.gschema.xml"
            dest.write_text(schema_path.read_text())
            subprocess.run(["glib-compile-schemas", cls.schema_temp_dir.name], check=True)
            os.environ["GSETTINGS_SCHEMA_DIR"] = cls.schema_temp_dir.name

        from gi.repository import Gio
        res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
        if res_file.exists():
            try:
                res = Gio.Resource.load(str(res_file))
                Gio.resources_register(res)
            except Exception:
                pass

    @classmethod
    def tearDownClass(cls):
        cls.schema_temp_dir.cleanup()

    def setUp(self):
        from src import database
        # Start each test with only catalog/metadata addons (no stream providers)
        self.catalog_addons = [
            {
                "id": "cinemeta",
                "name": "Cinemeta",
                "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
                "resources": ["catalog", "meta"],
                "types": ["movie", "series"],
                "enabled": True,
                "streams_enabled": False,
            },
            {
                "id": "popcornbox.catalog",
                "name": "PopcornBox Catalog",
                "manifest_url": "builtin://catalog",
                "resources": ["catalog"],
                "types": ["movie", "series"],
                "enabled": True,
                "streams_enabled": False,
            },
        ]
        self.stream_addon = {
            "id": "torrentflow",
            "name": "Torrentflow",
            "manifest_url": "https://torrentflow.strem.fun/manifest.json",
            "resources": ["stream"],
            "types": ["movie", "series"],
            "enabled": True,
            "streams_enabled": True,
        }

    def test_movie_details_hides_stream_providers_widget_when_no_stream_addons_installed(self):
        """When no stream addons or plugins are installed, the stream providers widget on the right is hidden."""
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tt0106179", "title": "Iron Man", "type": "movie"}
        with patch("src.database.get_addons", return_value=list(self.catalog_addons)), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=False), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async") as mock_fetch:
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)

            # Sidebar box (stream providers widget on movie details) should be hidden
            self.assertFalse(page.sidebar_box.get_visible())
            # Background stream fetching should not be triggered when no stream addons exist
            mock_fetch.assert_not_called()

    def test_movie_details_shows_stream_providers_widget_when_stream_addon_installed(self):
        """When stream addons are installed, the stream providers widget on the right is shown."""
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tt0106179", "title": "Iron Man", "type": "movie"}
        addons_with_stream = list(self.catalog_addons) + [self.stream_addon]
        with patch("src.database.get_addons", return_value=addons_with_stream), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=False), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async") as mock_fetch:
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)

            # Sidebar box should be visible
            self.assertTrue(page.sidebar_box.get_visible())
            # Stream fetching should be called
            mock_fetch.assert_called_once_with(force=False)

    def test_movie_details_shows_stream_providers_widget_when_custom_plugin_installed(self):
        """When custom scraper plugins are installed and enabled, the widget is shown."""
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tt0106179", "title": "Iron Man", "type": "movie"}
        with patch("src.database.get_addons", return_value=list(self.catalog_addons)), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=True), \
             patch("src.custom_plugins.get_enabled_scrapers_for_type", return_value=[MagicMock()]), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
            self.assertTrue(page.sidebar_box.get_visible())

    def test_movie_details_shows_stream_providers_widget_when_direct_stream_present(self):
        """When direct playable stream URL is present in stub, widget is shown even without addons."""
        from src.window import MovieDetailsPage

        movie_stub = {
            "id": "tt0106179",
            "title": "Iron Man",
            "type": "movie",
            "stream_url": "https://example.com/direct_video.mp4"
        }
        with patch("src.database.get_addons", return_value=list(self.catalog_addons)), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=False), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
            self.assertTrue(page.sidebar_box.get_visible())

    def test_sources_switched_off_hide_widget_and_play_despite_leftovers(self):
        """Every stream source switched off looks like none installed: cached
        streams, a remembered working stream and a Continue Watching queue from
        those sources do not bring the panel or the Play button back. A
        downloaded file still plays."""
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tt0106179", "title": "Iron Man", "type": "movie"}
        off_addon = dict(self.stream_addon, streams_enabled=False)
        remembered = {"url": "https://cdn.example/old.m3u8", "name": "Torrentflow 1080p"}
        resume = {"id": "tt0106179", "position": 120.0, "stream_queue": [remembered]}
        with patch("src.database.get_addons", return_value=list(self.catalog_addons) + [off_addon]), \
             patch("src.plugins.is_plugins_enabled", return_value=True), \
             patch("src.plugins.get_enabled_scrapers_for_type", return_value=[]), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=True), \
             patch("src.custom_plugins.get_enabled_scrapers_for_type", return_value=[]), \
             patch("src.database.get_working_stream", return_value=remembered), \
             patch("src.database.get_continue_watching_item", return_value=resume), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
            page.torrents = [{"name": "Torrentflow 1080p", "infoHash": "a" * 40}]  # cached cards
            page.update_sidebar_visibility()
            self.assertFalse(page.sidebar_box.get_visible())
            self.assertFalse(page._can_play_streams("tt0106179", {}, remembered, resume))
            # A downloaded file plays without any source.
            self.assertTrue(page._can_play_streams("tt0106179", {}, {"url": "/home/u/Downloads/iron.mkv"}, resume))

    def test_handle_addons_changed_toggles_widget_visibility(self):
        """Installing an addon dynamically updates the widget visibility."""
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tt0106179", "title": "Iron Man", "type": "movie"}
        current_addons = list(self.catalog_addons)

        with patch("src.database.get_addons", side_effect=lambda: current_addons), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=False), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
            self.assertFalse(page.sidebar_box.get_visible())

            # Simulate installing a stream addon
            current_addons.append(self.stream_addon)
            page.handle_addons_changed()
            self.assertTrue(page.sidebar_box.get_visible())

            # Simulate uninstalling the stream addon
            current_addons.pop()
            page.handle_addons_changed()
            self.assertFalse(page.sidebar_box.get_visible())

    def test_series_panel_lists_episodes_then_streams(self):
        """Stremio layout: the panel lists episodes; picking one shows its
        streams there and its details on the left; back restores both."""
        from src.window import MovieDetailsPage

        series_stub = {
            "id": "tt9906179",
            "title": "The X-Files",
            "type": "series",
            "videos": [
                {"id": "tt9906179:1:1", "season": 1, "episode": 1, "title": "Pilot",
                 "released": "1993-09-10T00:00:00.000Z", "overview": "Mulder and Scully meet."},
                {"id": "tt9906179:1:2", "season": 1, "episode": 2, "title": "Deep Throat"},
            ]
        }
        addons_with_stream = list(self.catalog_addons) + [self.stream_addon]
        with patch("src.database.get_addons", return_value=addons_with_stream), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=False), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(series_stub, on_back=lambda: None)
            page.sidebar_stack.set_transition_type(0)
            self.assertTrue(page.sidebar_box.get_visible())
            self.assertEqual(page.sidebar_stack.get_visible_child_name(), "episodes")
            self.assertFalse(page.ep_info_box.get_visible())

            page.current_episodes = series_stub["videos"]
            page.render_episodes_list()
            page.episodes_list_box.get_first_child().emit("clicked")
            self.assertEqual(page.sidebar_stack.get_visible_child_name(), "streams")
            self.assertEqual(page.selected_episode, 1)
            self.assertEqual(page.stream_ep_title_label.get_text(), "S1 E1 · Pilot")
            self.assertTrue(page.ep_info_box.get_visible())
            self.assertEqual(page.ep_info_title.get_text(), "Pilot")
            self.assertEqual(page.ep_info_meta.get_text(), "Sep 10, 1993")
            self.assertEqual(page.ep_info_overview.get_text(), "Mulder and Scully meet.")
            self.assertFalse(page.desc_label.get_visible())

            page.stream_back_btn.emit("clicked")
            self.assertEqual(page.sidebar_stack.get_visible_child_name(), "episodes")
            self.assertFalse(page.ep_info_box.get_visible())
            self.assertTrue(page.desc_label.get_visible())

    def test_stream_filter_dropdowns_follow_backing_toggles(self):
        """[Audio] [Resolution] [Providers] dropdowns drive and mirror the filters."""
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tt9911161", "title": "The Shawshank Redemption", "type": "movie"}
        streams = [
            {"url": "https://a.example/1.mkv", "is_http": True, "quality": "1080p", "addon_names": ["HdVault"],
             "stream_title": "The.Shawshank.Redemption.1994.1080p.BluRay.x264", "size": "2 GB"},
            {"url": "https://a.example/2.mkv", "is_http": True, "quality": "720p", "addon_names": ["Vega"],
             "stream_title": "The.Shawshank.Redemption.1994.720p.BluRay.x264", "size": "1 GB"},
            {"magnet": "magnet:?xt=urn:btih:" + "a" * 40, "is_http": False, "quality": "4K",
             "addon_names": ["FilmStream"], "stream_title": "The.Shawshank.Redemption.1994.2160p.UHD.BluRay.x265", "size": "9 GB", "seeders": 5},
        ]
        addons_with_stream = list(self.catalog_addons) + [self.stream_addon]
        with patch("src.database.get_addons", return_value=addons_with_stream), \
             patch("src.database.set_setting"), patch("src.database.set_settings_batch"), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=False), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
            page.user_selected_quality = "All"
            page.torrents = list(streams)
            page.update_quality_dropdown()

            def labels(dd):
                m = dd.get_model()
                return [m.get_string(i) for i in range(m.get_n_items())]

            self.assertEqual(labels(page.quality_dropdown), ["All Resolutions", "1080p", "720p", "4K"])
            # Not picked on this page: opens on the first Quality Priority one.
            self.assertEqual(page.quality_dropdown.get_selected(), 1)
            self.assertTrue(page.quality_buttons[1].get_active())
            self.assertEqual([t["quality"] for t in page.current_t_list], ["1080p"])
            self.assertEqual(page.user_selected_quality, "All")   # a view, not a pick

            page.quality_dropdown.set_selected(0)          # the user's pick wins
            self.assertEqual(len(page.current_t_list), 3)
            page.update_quality_dropdown()
            self.assertEqual(page.quality_dropdown.get_selected(), 0)

            # The audio dropdown: preferred languages first, then Original.
            page.torrents[1] = dict(page.torrents[1], stream_title=page.torrents[1]["stream_title"] + " Hindi")
            with patch("src.media_languages.preferred_audio_rank_sets",
                       return_value=[{"en", "eng", "english"}, {"hi", "hin", "hindi"}]), \
                 patch.object(page, "_title_audio_language", return_value=""):
                page.update_quality_dropdown()
                self.assertEqual(labels(page.audio_dropdown), ["All Languages", "Hindi", "Original"])
                # Opens on the first chosen language the streams have.
                self.assertEqual(page.audio_dropdown.get_selected(), 1)
                self.assertEqual(page.selected_audio_filter, "hindi")
                self.assertEqual([t["quality"] for t in page.current_t_list], ["720p"])
                page.audio_dropdown.set_selected(0)        # the user's pick wins
                self.assertIsNone(page.selected_audio_filter)
                self.assertEqual(len(page.current_t_list), 3)
                page.update_quality_dropdown()
                self.assertEqual(page.audio_dropdown.get_selected(), 0)
                # The player's Streams menu opens on what the list shows.
                page.quality_dropdown.set_selected(1)
                view = page.streams_menu_view()
                self.assertEqual((view["source"], view["audio"], view["quality"], view["provider"]),
                                 (page.source_idx, None, "1080p", None))
                ordered = sorted(page.torrents, key=view["sort_key"], reverse=True)
                self.assertEqual(len(ordered), 3)

    def test_compact_stream_card_counts_and_reveals_full_list(self):
        """Collapsed by default: Continue/Play sits in the card row beside the
        Direct/Torrents counts; a chip
        filters to its type and reveals the full list, clicking it again
        clears the filter. Counts ignore the hidden filters."""
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tt9911161", "title": "The Shawshank Redemption", "type": "movie"}
        streams = [
            {"url": "https://a.example/1.mkv", "is_http": True, "quality": "1080p", "addon_names": ["HdVault"],
             "stream_title": "The.Shawshank.Redemption.1994.1080p.BluRay.x264", "size": "2 GB"},
            {"url": "https://a.example/2.mkv", "is_http": True, "quality": "720p", "addon_names": ["Vega"],
             "stream_title": "The.Shawshank.Redemption.1994.720p.BluRay.x264", "size": "1 GB"},
            {"magnet": "magnet:?xt=urn:btih:" + "a" * 40, "is_http": False, "quality": "4K",
             "addon_names": ["FilmStream"], "stream_title": "The.Shawshank.Redemption.1994.2160p.UHD.BluRay.x265", "size": "9 GB", "seeders": 5},
        ]
        addons_with_stream = list(self.catalog_addons) + [self.stream_addon]
        settings = {"default_source_idx": 0}
        with patch("src.database.get_addons", return_value=addons_with_stream), \
             patch("src.database.get_setting", side_effect=lambda k, d=None: settings.get(k, d)), \
             patch("src.database.set_setting", side_effect=lambda k, v: settings.__setitem__(k, v)), \
             patch("src.database.set_settings_batch"), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=False), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"), \
             patch("src.window.MovieDetailsPage.on_watch_clicked") as mock_watch:
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
            self.assertFalse(page.stream_expand_btn.get_active())
            self.assertFalse(page.stream_full_revealer.get_reveal_child())

            page.user_selected_quality = "All"
            page.torrents = list(streams)
            page.update_quality_dropdown()
            self.assertEqual(page.stream_direct_chip._count_label.get_text(), "2")
            self.assertEqual(page.stream_torrent_chip._count_label.get_text(), "1")

            # Continue/Play stays in the hero action row, not the streams card.
            self.assertFalse(page.continue_split.is_ancestor(page.stream_summary_box))
            # ...after the Trailer button; the manual Check Direct button is gone.
            self.assertIs(page.trailer_btn.get_next_sibling(), page.continue_split)
            self.assertFalse(hasattr(page, "check_live_btn"))
            page.update_continue_btn()
            page.continue_btn.emit("clicked")
            mock_watch.assert_called_once()

            self.assertEqual(page.stream_all_chip._count_label.get_text(), "3")
            self.assertTrue(page.stream_all_chip.has_css_class("active"))

            page.stream_torrent_chip.emit("clicked")
            self.assertEqual(page.source_idx, 2)
            self.assertTrue(page.stream_full_revealer.get_reveal_child())
            self.assertTrue(settings["streams_panel_expanded"])
            self.assertTrue(page.stream_torrent_chip.has_css_class("active"))
            self.assertFalse(page.stream_all_chip.has_css_class("active"))
            # Hidden filters never change the counts.
            self.assertEqual(page.stream_direct_chip._count_label.get_text(), "2")

            page.stream_torrent_chip.emit("clicked")       # active chip stays selected
            self.assertEqual(page.source_idx, 2)

            # The list button only hides/shows; the type stays Torrents.
            page.stream_expand_btn.set_active(False)
            self.assertFalse(page.stream_full_revealer.get_reveal_child())
            self.assertFalse(settings["streams_panel_expanded"])
            page.stream_expand_btn.set_active(True)
            self.assertEqual(page.source_idx, 2)
            self.assertTrue(page.stream_full_revealer.get_reveal_child())

            page.stream_all_chip.emit("clicked")
            self.assertEqual(page.source_idx, 0)
            self.assertTrue(page.stream_all_chip.has_css_class("active"))
            self.assertFalse(page.stream_torrent_chip.has_css_class("active"))

    def test_remembered_720p_stream_does_not_filter_list_to_720p(self):
        """With no per-title choice the resolution filter opens on the first
        Quality Priority one found, not the remembered stream's 720p: Play
        takes the 1080p stream."""
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tt7000001", "title": "Quiet Harbour", "type": "movie"}
        s720 = {"url": "https://c.example/720/index.m3u8", "is_http": True, "quality": "720p",
                "addon_names": ["SiteCb"], "stream_title": "Quiet Harbour 720p"}
        s1080 = {"url": "https://s.example/1080.m3u8", "is_http": True, "quality": "1080p",
                 "addon_names": ["StreamIdx"], "stream_title": "Quiet Harbour 1080p"}
        addons_with_stream = list(self.catalog_addons) + [self.stream_addon]
        settings = {"default_source_idx": 1, "preferred_quality": "720p", "preferred_quality_tt7000001": "720p"}
        with patch("src.database.get_addons", return_value=addons_with_stream), \
             patch("src.database.get_setting", side_effect=lambda k, d=None: settings.get(k, d)), \
             patch("src.database.set_setting", side_effect=lambda k, v: settings.__setitem__(k, v)), \
             patch("src.database.set_settings_batch", side_effect=lambda d: settings.update(d)), \
             patch("src.database.get_working_stream", return_value=s720), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=False), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"), \
             patch("src.movie_widget.fetch_fallback_poster"):
            # A made-up title, and no poster lookup: the test stays offline and
            # never picks up a real title's rating (TV-MA counts as 18+).
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
            # Old automatic preferred_quality values are not a filter choice.
            self.assertEqual(page.user_selected_quality, "All")
            page.torrents = [s720, s1080]
            page.update_quality_dropdown()
            # Opens on the preferred 1080p, not the remembered stream's 720p.
            self.assertEqual({t["quality"] for t in page.current_t_list}, {"1080p"})
            with patch.object(page, "window", None):
                page.on_watch_clicked(None)
            self.assertEqual(page.selected_torrent["quality"], "1080p")
            self.assertEqual(settings["preferred_quality"], "720p")  # untouched by playing

    def test_more_like_this_respects_kids_safe_mode(self):
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tt0111161", "title": "The Shawshank Redemption", "type": "movie"}
        recs = [
            {"id": "tmdb:1", "title": "Family Film", "type": "movie", "poster": "", "certification": "PG", "certification": "G"},
            {"id": "tmdb:2", "title": "Grown-up Film", "type": "movie", "poster": "", "certification": "R"},
            {"id": "tmdb:3", "title": "Adult Film", "type": "movie", "poster": "", "adult": True},
        ]
        with patch("src.database.get_addons", return_value=list(self.catalog_addons)), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=False), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)

            def titles():
                # Home-style poster cards (MovieWidget) carry no tooltip; read
                # the title from the item each card shows.
                out, child = [], page.more_hbox.get_first_child()
                while child is not None:
                    out.append((getattr(child, "movie_data", None) or {}).get("title"))
                    child = child.get_next_sibling()
                return out

            with patch("src.database.is_kids_safe_mode", return_value=True):
                page.render_more_like_this(recs)
                self.assertEqual(titles(), ["Family Film"])
                # No card for a film whose rating is not known, until it was looked up.
                unrated = {"id": "tmdb:4", "title": "Unrated Film", "type": "movie", "poster": ""}
                with patch("src.details_credits.threading.Thread") as lookup:
                    page.render_more_like_this(recs + [unrated])
                lookup.assert_called_once()
                self.assertEqual(titles(), [])
            with patch("src.database.is_kids_safe_mode", return_value=False), \
                 patch("src.database.get_setting", side_effect=lambda k, d=None: True if k == "hide_adult_content" else d):
                page.render_more_like_this(recs)
                self.assertEqual(titles(), ["Family Film", "Grown-up Film"])

    def test_rating_badges(self):
        """IMDb and TMDB badges; a TMDB-sourced rating is never labelled IMDb."""
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tt0111161", "title": "The Shawshank Redemption", "type": "movie"}
        with patch("src.database.get_addons", return_value=list(self.catalog_addons)), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=False), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
            page.build_ui({"id": "tt0111161", "title": "The Shawshank Redemption", "type": "movie",
                           "imdbRating": "9.3", "tmdb_id": 278, "tmdb_rating": "8.7"})
            self.assertTrue(page.imdb_btn.get_visible())
            self.assertEqual(page.imdb_value_label.get_text(), "9.3")
            self.assertTrue(page.tmdb_btn.get_visible())
            self.assertEqual(page.tmdb_value_label.get_text(), "8.7")

            page2 = MovieDetailsPage(dict(movie_stub), on_back=lambda: None)
            page2.build_ui({"id": "tt0111161", "title": "The Shawshank Redemption", "type": "movie",
                            "imdbRating": "8.7", "tmdb_id": 278, "metadata_source": "tmdb"})
            self.assertFalse(page2.imdb_btn.get_visible())
            self.assertEqual(page2.tmdb_value_label.get_text(), "8.7")

            # Extras from TMDB/Cinemeta fill the IMDb badge and More Like This.
            page2._apply_tmdb_extras({"imdb_rating": "9.3", "tmdb_rating": "8.7", "tmdb_id": 278,
                                      "recommendations": [{"id": "tmdb:680", "title": "Pulp Fiction", "year": "1994",
                                                           "poster": "", "type": "movie"}]})
            self.assertEqual(page2.imdb_value_label.get_text(), "9.3")
            self.assertTrue(page2.more_section_box.get_visible())

    def test_details_fact_lines(self):
        """The Home banner's fact lines sit under the title; the rating links to IMDb."""
        from src.window import MovieDetailsPage

        def texts(widget):
            out, child = [], widget.get_first_child()
            while child is not None:
                if isinstance(child, Gtk.Label):
                    out.append(child.get_text())
                out.extend(texts(child))
                child = child.get_next_sibling()
            return out

        def links(widget):
            out, child = [], widget.get_first_child()
            while child is not None:
                if child.has_css_class("home-hero-rating-link"):
                    out.append(child.get_tooltip_text())
                out.extend(links(child))
                child = child.get_next_sibling()
            return out

        movie_stub = {"id": "tt0111161", "title": "The Shawshank Redemption", "type": "movie"}
        with patch("src.database.get_addons", return_value=list(self.catalog_addons)), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=False), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
            page.build_ui({"id": "tt0111161", "title": "The Shawshank Redemption", "type": "movie",
                           "year": "1994", "genres": ["Drama", "Crime"], "runtime": "2h 22m",
                           "certification": "R", "imdbRating": "9.3", "tmdb_id": 278})
            shown = texts(page.hero_facts)
            self.assertIn("Movie  •  Drama  •  2h 22m  •  1994", shown)
            self.assertIn("R", shown)
            self.assertIn("IMDb", shown)
            self.assertIn("9.3", shown)
            # TMDB goes with IMDb: a known TMDB id links even without a TMDB score.
            self.assertEqual(links(page.hero_facts), ["https://www.imdb.com/title/tt0111161/",
                                                      "https://www.themoviedb.org/movie/278"])
            self.assertIsNone(page.meta_hbox.get_parent())

    def test_details_fact_lines_follow_fresher_details(self):
        """A rating the refreshed details no longer carry is dropped, a bare
        runtime gets units, and a filtered title shows the notice instead."""
        from src.window import MovieDetailsPage

        def texts(widget):
            out, child = [], widget.get_first_child()
            while child is not None:
                if isinstance(child, Gtk.Label):
                    out.append(child.get_text())
                out.extend(texts(child))
                child = child.get_next_sibling()
            return out

        movie_stub = {"id": "tt0111161", "title": "The Shawshank Redemption", "type": "movie"}
        base = {"id": "tt0111161", "title": "The Shawshank Redemption", "type": "movie",
                "year": "1994", "genres": ["Drama"], "runtime": "142"}
        with patch("src.database.get_addons", return_value=list(self.catalog_addons)), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=False), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
            # The card's score, with no metadata source yet, is taken for IMDb's...
            page.build_ui(dict(base, rating="7.8"))
            self.assertIn("IMDb", texts(page.hero_facts))
            # ...and TMDB metadata says it is TMDB's: the IMDb label must go.
            page.build_ui(dict(base, imdbRating="7.8", tmdb_id=278, metadata_source="tmdb"))
            shown = texts(page.hero_facts)
            self.assertIn("TMDB", shown)
            self.assertNotIn("IMDb", shown)
            self.assertIn("Movie  •  Drama  •  2h 22m  •  1994", shown)

            import threading
            page.stream_abort_event = threading.Event()
            with patch("src.database.is_kids_safe_mode", return_value=True):
                page.window = MagicMock()
                with patch("src.details_page.GLib.idle_add") as idle, \
                     patch("src.movie_widget.hide_cards_for_item"):
                    page._lockdown_filtered_content(badge="R")
                    idle.assert_called_with(page.window._close_filtered_details_page, page)
                page.window = None
            # A stream search already running for the title is stopped.
            self.assertTrue(page.stream_abort_event.is_set())
            self.assertFalse(page.hero_facts.get_visible())
            # Nothing names the film, the filter or where it is switched off.
            self.assertEqual(page.title_label.get_text(), "This title is not available")
            self.assertEqual(page.desc_label.get_text(), "")
            self.assertIsNone(page.streams_list_box.get_first_child())

    def test_horizontal_carousel_hides_scrollbar_and_toggles_nav_arrows(self):
        """Horizontal carousels hide scrollbars, show > when scrollable, and toggle < with scroll position."""
        from gi.repository import Gtk
        from src.window import _wrap_horizontal_carousel

        sw = Gtk.ScrolledWindow()
        overlay = _wrap_horizontal_carousel(sw)
        h_policy, v_policy = sw.get_policy()
        self.assertEqual(h_policy, Gtk.PolicyType.EXTERNAL)
        self.assertEqual(v_policy, Gtk.PolicyType.NEVER)
        h_sb = sw.get_hscrollbar()
        if h_sb:
            self.assertFalse(h_sb.get_visible())

        left_btn = overlay._carousel_left_btn
        right_btn = overlay._carousel_right_btn
        self.assertFalse(left_btn.get_visible())
        self.assertFalse(right_btn.get_visible())

        hadj = sw.get_hadjustment()
        hadj.configure(0.0, 0.0, 1200.0, 20.0, 200.0, 400.0)
        self.assertFalse(left_btn.get_visible())
        self.assertTrue(right_btn.get_visible())

        # Scrolling right reveals <
        hadj.set_value(250.0)
        self.assertTrue(left_btn.get_visible())
        self.assertTrue(right_btn.get_visible())

        # Reaching the far right hides >
        hadj.set_value(800.0)
        self.assertTrue(left_btn.get_visible())
        self.assertFalse(right_btn.get_visible())

        # Returning to original position hides <
        hadj.set_value(0.0)
        self.assertFalse(left_btn.get_visible())
        self.assertTrue(right_btn.get_visible())

    def test_details_carousels_and_compact_provider_padding(self):
        """Details carousels wrap with nav arrows and reserve hover margins to prevent clipping."""
        from src.window import MovieDetailsPage

        movie_stub = {"id": "tt0106179", "title": "Iron Man", "type": "movie"}
        with patch("src.database.get_addons", return_value=list(self.catalog_addons)), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=False), \
             patch("src.window.MovieDetailsPage.load_details_async"), \
             patch("src.window.MovieDetailsPage.fetch_torrents_async"):
            page = MovieDetailsPage(movie_stub, on_back=lambda: None)
            self.assertIsNotNone(page.cast_carousel._carousel_right_btn)
            self.assertIsNotNone(page.crew_carousel._carousel_right_btn)
            self.assertIsNotNone(page.prod_carousel._carousel_right_btn)
            self.assertGreaterEqual(page.cast_hbox.get_margin_top(), 6)
            self.assertGreaterEqual(page.prod_hbox.get_margin_top(), 6)
            self.assertLessEqual(page.streams_list_box.get_margin_end(), 4)
            self.assertLessEqual(page.split_hbox.get_margin_end(), 16)


if __name__ == "__main__":
    unittest.main()
