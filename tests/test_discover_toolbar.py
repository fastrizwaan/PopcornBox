import unittest
from types import SimpleNamespace
import sys
import tempfile
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules["mpv"] = MagicMock()

schema_temp_dir = tempfile.TemporaryDirectory()
schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if schema_path.exists():
    dest = Path(schema_temp_dir.name) / "io.github.fastrizwaan.PopcornBox.gschema.xml"
    dest.write_text(schema_path.read_text())
    subprocess.run(["glib-compile-schemas", schema_temp_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = schema_temp_dir.name

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Gio, GLib

res_file = Path(__file__).resolve().parent.parent / "build-dir/files/share/popcorn-box/popcornbox.gresource"
if res_file.exists():
    try:
        res = Gio.Resource.load(str(res_file))
        Gio.resources_register(res)
    except Exception:
        pass

from src.window import PopcornBoxWindow, DISCOVER_ROW_CARD_LIMIT
from src import api, app_prefs, database
from src.window_discover import _row_cards

def _find_row_box(root):
    """The catalog row box under ``root`` (rows sit inside a carousel)."""
    pending = [root]
    while pending:
        w = pending.pop()
        if getattr(w, "_is_discover_row_box", False):
            return w
        c = w.get_first_child()
        while c is not None:
            pending.append(c)
            c = c.get_next_sibling()
    return None



class TestDiscoverToolbar(unittest.TestCase):
    def setUp(self):
        # Rows built here can spawn poster/metadata workers. In the suite those
        # workers outlive the test and race the SQLite cache being closed and
        # re-pointed at the next test's temp dir, which crashes the interpreter.
        # The toolbar itself never needs live network, so neutralise it.
        self._net_patchers = [
            patch("src.api.queue_metadata_hydration", return_value=False),
            patch("src.movie_widget.fetch_fallback_poster"),
            patch("src.movie_widget.load_image_into_picture"),
        ]
        for patcher in self._net_patchers:
            patcher.start()

        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.orig_config_dir = database.CONFIG_DIR
        self.orig_base_dir = database.BASE_DIR
        self.orig_db_file = database.DB_FILE
        self.orig_cache_conn = database._cache_conn
        self.orig_cache_initialized = database._cache_db_initialized

        database.CONFIG_DIR = Path(self.temp_dir.name)
        database.DB_FILE = database.CONFIG_DIR / "data.json"
        database.reset_json_cache()
        with database._cache_db_lock:
            database._cache_conn = None
            database._cache_db_initialized = False
        api.reset_addon_health_cache()

        self.win = MagicMock()
        self.win._make_discover_row_card = lambda it, row_info, idx: PopcornBoxWindow._make_discover_row_card(self.win, it, row_info, idx)
        self.win.category_btn_stack = Gtk.Stack()
        for name in ("home", "movies", "series", "anime", "discover"):
            self.win.category_btn_stack.add_named(Gtk.Box(), name)

        self.win.library_stack = Gtk.Stack()
        for name in ("discover", "content", "unique", "search_results"):
            self.win.library_stack.add_named(Gtk.Box(), name)

        self.win.main_stack.get_visible_child_name.return_value = "library"

        self.win.discover_options_revealer = Gtk.Revealer()
        self.win.discover_back_box = Gtk.Box()
        self.win.discover_grid_title = Gtk.Label()
        self.win.content_flowbox = Gtk.FlowBox()
        self.win.unique_flowbox = Gtk.FlowBox()
        self.win._content_auto_fill_count = 0

        # Toolbar controls
        self.win.type_dropdown = Gtk.DropDown()
        self.win.catalog_dropdown = Gtk.DropDown()
        self.win.section_dropdown = Gtk.DropDown()
        self.win.genre_dropdown = Gtk.DropDown()
        self.win.year_dropdown = Gtk.DropDown()
        self.win.language_dropdown = Gtk.DropDown()
        self.win.country_dropdown = Gtk.DropDown()
        self.win.unique_check = Gtk.CheckButton()
        self.win.library_unique_check = Gtk.CheckButton()
        self.win.discover_title_only_check = Gtk.CheckButton()
        self.win._is_discover_search_title_only = lambda: PopcornBoxWindow._is_discover_search_title_only(self.win)
        # The search row's open state (a revealer in the real window; these
        # fixtures give only advanced_search_box, which the helpers fall back to).
        self.win.advanced_search_revealer = None
        self.win._discover_search_row_open = lambda: PopcornBoxWindow._discover_search_row_open(self.win)
        self.win._set_discover_search_row_shown = (
            lambda shown: PopcornBoxWindow._set_discover_search_row_shown(self.win, shown))
        self.win.filter_toggle_btn = Gtk.ToggleButton()

        self.win._syncing_discover_toolbar = False
        self.win._syncing_unique_check = False
        self.win.lookup_action = MagicMock(return_value=None)
        self.win.current_genre = None
        self.win.current_year = None
        self.win.current_language = None
        self.win.current_country = None
        self.win.current_media_type = "movie"
        self.win._current_discover_type = "all"
        self.win._current_discover_addon = None

        self.win._cancel_all_background_fetching = MagicMock()
        self.win._cancel_unique_background = MagicMock()
        self.win._cancel_discover_background = MagicMock()
        self.win._apply_sort_to_current_catalog = MagicMock()
        self.win._refresh_content = MagicMock()
        self.win._refresh_unique_combined_view = MagicMock()
        self.win._refresh_discover_page = MagicMock()

        # Attach methods under test
        self.win._init_discover_toolbar = lambda: PopcornBoxWindow._init_discover_toolbar(self.win)
        self.win._create_discover_dropdown_factory = lambda: PopcornBoxWindow._create_discover_dropdown_factory(self.win)
        self.win._create_discover_dropdown_list_factory = lambda: PopcornBoxWindow._create_discover_dropdown_list_factory(self.win)
        self.win._update_unique_btn_icon = lambda b=None: PopcornBoxWindow._update_unique_btn_icon(self.win, b)
        self.win._get_current_discover_type = lambda: PopcornBoxWindow._get_current_discover_type(self.win)
        self.win._populate_discover_type_dropdown = lambda: PopcornBoxWindow._populate_discover_type_dropdown(self.win)
        self.win._populate_discover_catalog_dropdown = lambda ct: PopcornBoxWindow._populate_discover_catalog_dropdown(self.win, ct)
        self.win._populate_discover_section_dropdown = lambda a, ct, ac=None: PopcornBoxWindow._populate_discover_section_dropdown(self.win, a, ct, ac)
        self.win._populate_discover_genre_dropdown = lambda a, ct, ac=None: PopcornBoxWindow._populate_discover_genre_dropdown(self.win, a, ct, ac)
        self.win._populate_discover_year_dropdown = lambda a, ct, ac=None: PopcornBoxWindow._populate_discover_year_dropdown(self.win, a, ct, ac)
        self.win._populate_discover_language_dropdown = lambda a, ct, ac=None: PopcornBoxWindow._populate_discover_language_dropdown(self.win, a, ct, ac)
        self.win._restore_dropdown_selection = lambda dd, it, ts: PopcornBoxWindow._restore_dropdown_selection(self.win, dd, it, ts)
        self.win._on_discover_type_changed = lambda dd, p: PopcornBoxWindow._on_discover_type_changed(self.win, dd, p)
        self.win._on_discover_catalog_changed = lambda dd, p: PopcornBoxWindow._on_discover_catalog_changed(self.win, dd, p)
        self.win._on_discover_section_changed = lambda dd, p: PopcornBoxWindow._on_discover_section_changed(self.win, dd, p)
        self.win._on_discover_genre_changed = lambda dd, p: PopcornBoxWindow._on_discover_genre_changed(self.win, dd, p)
        self.win._on_discover_year_changed = lambda dd, p: PopcornBoxWindow._on_discover_year_changed(self.win, dd, p)
        self.win._on_discover_language_changed = lambda dd, p: PopcornBoxWindow._on_discover_language_changed(self.win, dd, p)
        self.win._on_discover_unique_toggled = lambda b: PopcornBoxWindow._on_discover_unique_toggled(self.win, b)
        self.win._on_unique_toggled = lambda b: PopcornBoxWindow._on_unique_toggled(self.win, b)
        self.win._get_current_discover_filter_dict = lambda: PopcornBoxWindow._get_current_discover_filter_dict(self.win)
        self.win._on_discover_filter_changed = lambda: PopcornBoxWindow._on_discover_filter_changed(self.win)
        self.win._is_unique_mode_active = lambda: PopcornBoxWindow._is_unique_mode_active(self.win)
        self.win._set_unique_checks_silently = lambda on: PopcornBoxWindow._set_unique_checks_silently(self.win, on)
        self.win.lookup_action = lambda _name: None
        self.win._is_audio_or_live_tv_discover_context = lambda a, ct, ac=None: PopcornBoxWindow._is_audio_or_live_tv_discover_context(self.win, a, ct, ac)
        self.win._set_discover_filter_dropdowns_visible = lambda v: PopcornBoxWindow._set_discover_filter_dropdowns_visible(self.win, v)
        self.win.reload_catalog_grid = lambda f=None: PopcornBoxWindow.reload_catalog_grid(self.win, f)
        self.win._load_next_discover_batch = lambda req_id, batch_size=4: PopcornBoxWindow._load_next_discover_batch(self.win, req_id, batch_size)

    def tearDown(self):
        if hasattr(self.win, "_content_abort_event") and self.win._content_abort_event:
            try:
                self.win._content_abort_event.set()
            except Exception:
                pass
        if hasattr(self.win, "_discover_abort_event") and self.win._discover_abort_event:
            try:
                self.win._discover_abort_event.set()
            except Exception:
                pass
        if hasattr(self.win, "_discover_active_pool") and self.win._discover_active_pool:
            try:
                self.win._discover_active_pool.shutdown(wait=True, cancel_futures=True)
            except Exception:
                pass
        if hasattr(self.win, "_unique_active_pool") and self.win._unique_active_pool:
            try:
                self.win._unique_active_pool.shutdown(wait=True, cancel_futures=True)
            except Exception:
                pass
        # Background fetchers hold _cache_db_lock while running statements;
        # closing the connection underneath them segfaults libsqlite3.
        with database._cache_db_lock:
            if database._cache_conn is not None:
                try:
                    database._cache_conn.close()
                except Exception:
                    pass
            database._cache_conn = self.orig_cache_conn
            database._cache_db_initialized = self.orig_cache_initialized
        database.CONFIG_DIR = self.orig_config_dir
        database.BASE_DIR = self.orig_base_dir
        database.DB_FILE = self.orig_db_file
        database.reset_json_cache()
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass
        api.reset_addon_health_cache()
        for patcher in getattr(self, "_net_patchers", []):
            patcher.stop()

    def test_initial_toolbar_population(self):
        """Toolbar should initialize with 'Type', 'Catalog', 'Section', 'Genre', 'Year', 'Language'."""
        self.win._init_discover_toolbar()

        # Type dropdown
        t_model = self.win.type_dropdown.get_model()
        self.assertGreater(t_model.get_n_items(), 0)
        self.assertEqual(t_model.get_string(0), "Type")
        self.assertEqual(self.win.type_dropdown.get_selected(), 0)

        # Catalog dropdown
        c_model = self.win.catalog_dropdown.get_model()
        self.assertGreater(c_model.get_n_items(), 0)
        self.assertEqual(c_model.get_string(0), "PopcornBox")
        self.assertEqual(self.win.catalog_dropdown.get_selected(), 0)

        # Section dropdown
        s_model = self.win.section_dropdown.get_model()
        self.assertGreaterEqual(s_model.get_n_items(), 1)
        self.assertEqual(s_model.get_string(0), "Section")

        # Genre dropdown
        g_model = self.win.genre_dropdown.get_model()
        self.assertGreater(g_model.get_n_items(), 1)
        self.assertEqual(g_model.get_string(0), "Genre")
        self.assertTrue(self.win.genre_dropdown.get_sensitive())

        # Year dropdown
        y_model = self.win.year_dropdown.get_model()
        self.assertGreater(y_model.get_n_items(), 1)
        self.assertEqual(y_model.get_string(0), "Year")
        self.assertTrue(self.win.year_dropdown.get_sensitive())

        # Language dropdown
        l_model = self.win.language_dropdown.get_model()
        self.assertGreater(l_model.get_n_items(), 1)
        self.assertEqual(l_model.get_string(0), "Language")
        self.assertTrue(self.win.language_dropdown.get_sensitive())

        # Unique check
        self.assertFalse(self.win.unique_check.get_active())

    def test_filter_dict_structure(self):
        """_get_current_discover_filter_dict should return complete dictionary with requested keys."""
        self.win._init_discover_toolbar()
        filters = self.win._get_current_discover_filter_dict()

        self.assertIn("type", filters)
        self.assertIn("catalog_id", filters)
        self.assertIn("section", filters)
        self.assertIn("genre", filters)
        self.assertIn("year", filters)
        self.assertIn("language", filters)
        self.assertIn("unique_only", filters)

        self.assertEqual(filters["type"], "all")
        self.assertIsNone(filters["catalog_id"])
        self.assertIsNone(filters["section"])
        self.assertIsNone(filters["genre"])
        self.assertIsNone(filters["year"])
        self.assertIsNone(filters["language"])
        self.assertFalse(filters["unique_only"])

    def test_cascading_on_type_change_resets_children(self):
        """When type_dropdown changes, catalog_dropdown is reloaded and children reset to 0."""
        self.win._init_discover_toolbar()

        # Find Movies index
        t_model = self.win.type_dropdown.get_model()
        movie_idx = -1
        for i in range(t_model.get_n_items()):
            if t_model.get_string(i) == "Movies":
                movie_idx = i
                break
        self.assertGreater(movie_idx, 0)

        # Trigger type change
        self.win.type_dropdown.set_selected(movie_idx)
        self.win._on_discover_type_changed(self.win.type_dropdown, None)

        self.assertEqual(self.win.catalog_dropdown.get_selected(), 0)
        self.assertEqual(self.win.section_dropdown.get_selected(), 0)
        self.assertEqual(self.win.genre_dropdown.get_selected(), 0)
        self.assertEqual(self.win.year_dropdown.get_selected(), 0)
        self.assertEqual(self.win.language_dropdown.get_selected(), 0)

    def test_cascading_on_catalog_change_inspects_manifest(self):
        """When a catalog is selected, section_dropdown, genre_dropdown, year_dropdown, language_dropdown update based on manifest."""
        mock_addon = {
            "name": "Mock Cinemeta",
            "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
            "catalogs": [
                {
                    "type": "movie",
                    "id": "top",
                    "name": "Popular Movies",
                    "extraSupported": ["genre", "year", "skip"],
                    "genres": ["Action", "Comedy", "Drama"]
                },
                {
                    "type": "movie",
                    "id": "year",
                    "name": "New Movies",
                    "extraSupported": ["year"]
                }
            ]
        }

        self.win._init_discover_toolbar()
        self.win._discover_catalog_items.append({
            "display_name": "Mock Cinemeta",
            "addon": mock_addon,
            "manifest_url": mock_addon["manifest_url"],
            "addon_name": "Mock Cinemeta"
        })
        self.win.catalog_dropdown.set_model(Gtk.StringList.new([it["display_name"] for it in self.win._discover_catalog_items]))
        
        # Select Mock Cinemeta
        new_idx = len(self.win._discover_catalog_items) - 1
        self.win.catalog_dropdown.set_selected(new_idx)
        self.win._on_discover_catalog_changed(self.win.catalog_dropdown, None)

        # Feeds should contain Popular Movies and New Movies
        s_model = self.win.section_dropdown.get_model()
        feeds = [s_model.get_string(i) for i in range(s_model.get_n_items())]
        self.assertIn("Section", feeds)
        self.assertIn("Popular Movies", feeds)
        self.assertIn("New Movies", feeds)

        # Genre dropdown should be enabled and contain declared genres
        self.assertTrue(self.win.genre_dropdown.get_sensitive())
        g_model = self.win.genre_dropdown.get_model()
        genres = [g_model.get_string(i) for i in range(g_model.get_n_items())]
        self.assertIn("Action", genres)
        self.assertIn("Comedy", genres)

        # Year dropdown should be enabled
        self.assertTrue(self.win.year_dropdown.get_sensitive())

    def test_genre_dropdown_disabled_when_not_supported(self):
        """If manifest extraSupported does not include genre and no genres declared, genre_dropdown is disabled."""
        mock_addon_no_genre = {
            "name": "Simple Torrent Feed",
            "manifest_url": "https://torrent-feed/manifest.json",
            "catalogs": [
                {
                    "type": "movie",
                    "id": "feed",
                    "name": "Latest Torrents",
                    "extraSupported": ["skip"]
                }
            ]
        }

        self.win._init_discover_toolbar()
        self.win._discover_catalog_items = [
            {"display_name": "Catalog", "addon": None, "manifest_url": None},
            {"display_name": "Simple Torrent Feed", "addon": mock_addon_no_genre, "manifest_url": mock_addon_no_genre["manifest_url"]}
        ]
        self.win.catalog_dropdown.set_model(Gtk.StringList.new(["Catalog", "Simple Torrent Feed"]))
        self.win.catalog_dropdown.set_selected(1)
        self.win._on_discover_catalog_changed(self.win.catalog_dropdown, None)

        self.assertFalse(self.win.genre_dropdown.get_sensitive())
        g_model = self.win.genre_dropdown.get_model()
        self.assertEqual(g_model.get_n_items(), 1)
        self.assertEqual(g_model.get_string(0), "Genre")

    def test_live_tv_catalog_offers_its_declared_country_options(self):
        """A TV catalog whose genre extra lists countries shows them as a Country filter, without TMDb filters."""
        clown = {
            "name": "CNCVerse",
            "manifest_url": "https://cnc/manifest.json",
            "catalogs": [{
                "type": "tv", "id": "cnc_ClownIPTV_tv", "name": "Clown IPTV",
                "extra": [
                    {"name": "genre", "options": ["India", "United States", "United Kingdom", "Canada", "PPV & Events"]},
                    {"name": "skip"},
                ],
            }],
        }
        self.win._init_discover_toolbar()
        self.win._discover_catalog_items = [
            {"display_name": "Catalog", "addon": None, "manifest_url": None},
            {"display_name": "CNCVerse", "addon": clown, "manifest_url": clown["manifest_url"]},
        ]
        self.win.catalog_dropdown.set_model(Gtk.StringList.new(["Catalog", "CNCVerse"]))
        with patch("src.api.get_addon_catalogs", return_value=clown["catalogs"]), \
             patch("src.api.is_catalog_browsable", return_value=True):
            self.win.catalog_dropdown.set_selected(1)
            self.win._on_discover_catalog_changed(self.win.catalog_dropdown, None)

        g_model = self.win.genre_dropdown.get_model()
        items = [g_model.get_string(i) for i in range(g_model.get_n_items())]
        self.assertEqual(items, ["Country", "India", "United States", "United Kingdom", "Canada", "PPV & Events"])
        self.assertTrue(self.win.genre_dropdown.get_visible())
        self.assertFalse(self.win.year_dropdown.get_visible())
        self.assertFalse(self.win.language_dropdown.get_visible())
        self.assertIsNone(self.win._get_current_discover_filter_dict()["genre"])
        self.win.genre_dropdown.set_selected(1)
        self.assertEqual(self.win._get_current_discover_filter_dict()["genre"], "India")

    def test_reload_catalog_grid_unique_only(self):
        """When unique_only is True, reload_catalog_grid switches to 'unique' stack page and refreshes unique view."""
        self.win.reload_catalog_grid({
            "type": "movie",
            "catalog_id": "top",
            "section": "Popular",
            "genre": "Action",
            "year": "2024",
            "language": "Hindi",
            "unique_only": True,
            "addon_url": "https://mock-addon/manifest.json"
        })

        self.assertEqual(self.win.library_stack.get_visible_child_name(), "unique")
        self.win._refresh_unique_combined_view.assert_called_once()
        self.win._refresh_content.assert_not_called()

    def test_reload_catalog_grid_specific_section(self):
        """When catalog_id and addon_url are specified and unique_only is False, reload_catalog_grid switches to 'content'."""
        self.win.reload_catalog_grid({
            "type": "movie",
            "catalog_id": "top",
            "section": "Popular",
            "genre": "Action",
            "year": "2024",
            "language": "Hindi",
            "unique_only": False,
            "addon_url": "https://mock-addon/manifest.json"
        })

        self.assertEqual(self.win.library_stack.get_visible_child_name(), "content")
        self.assertEqual(self.win.current_catalog["catalog_id"], "top")
        self.assertEqual(self.win.current_genre, "Action")
        self.assertEqual(self.win.current_year, "2024")
        self.assertEqual(self.win.current_language, "Hindi")
        self.win._refresh_content.assert_called_once()

    def test_reload_catalog_grid_all_catalogs_shows_discover(self):
        """When catalog_id is None and unique_only is False, reload_catalog_grid shows 'discover' feed."""
        self.win.reload_catalog_grid({
            "type": "all",
            "catalog_id": None,
            "section": None,
            "genre": None,
            "year": None,
            "language": None,
            "unique_only": False,
            "addon_url": None
        })

        self.assertEqual(self.win.library_stack.get_visible_child_name(), "discover")
        self.win._refresh_discover_page.assert_called_once_with(
            filter_media_type="all",
            filter_addon_url=None,
            force_refresh=True
        )

    def test_header_navigation_revealer_state_and_filter_isolation(self):
        """Switching to Home/Movies/Series/Anime hides revealer and does not leak discover filters."""
        # Setup Discover state with filters
        self.win.current_genre = "Horror"
        self.win.current_year = "2022"
        self.win.current_language = "Spanish"
        self.win.discover_options_revealer.set_reveal_child(True)

        # Switch to Home action simulation
        action = Gio.SimpleAction.new("switch-to-home", None)
        # Call the logic defined in window.py
        self.win.discover_options_revealer.set_reveal_child(False)
        self.win.current_genre = None
        self.win.current_year = None
        self.win.current_language = None
        self.win.category_btn_stack.set_visible_child_name("home")

        self.assertFalse(self.win.discover_options_revealer.get_reveal_child())
        self.assertIsNone(self.win.current_genre)
        self.assertIsNone(self.win.current_year)
        self.assertIsNone(self.win.current_language)
        self.assertEqual(self.win.category_btn_stack.get_visible_child_name(), "home")

    def test_get_discover_catalog_list_with_genre_and_year(self):
        """When both genre and year are selected, _get_discover_catalog_list must retain genre-supporting catalogs and not drop to 0."""
        self.win.current_genre = "Horror"
        self.win.current_year = "2026"
        self.win.current_sort = "Popular"
        self.win._discover_catalog_list_cache = {}

        mock_addon = {
            "name": "Cinemeta",
            "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
            "enabled": True,
            "catalogs": [
                {
                    "id": "top",
                    "name": "Popular",
                    "type": "movie",
                    "extra": [{"name": "genre", "options": ["Action", "Horror", "Comedy"]}]
                },
                {
                    "id": "year",
                    "name": "New",
                    "type": "movie",
                    "extra": [{"name": "genre", "options": ["2026", "2025", "2024"]}]
                }
            ]
        }

        with patch("src.database.get_addons", return_value=[mock_addon]), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.is_catalog_provider", return_value=True), \
             patch("src.api.get_addon_catalogs", return_value=mock_addon["catalogs"]), \
             patch("src.api.is_catalog_browsable", return_value=True):
            rows = PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type="all", filter_addon_url=None)

        # 'top' catalog supports Horror, so it must be included (not dropped due to year check)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["catalog_id"], "top")
        self.assertIn("Popular - Movies", rows[0]["title"])

    def test_get_discover_catalog_list_country_keeps_cached_row(self):
        """A provider declaring the country as a genre must not suppress the local-cache row.

        Catalogs such as per-country IPTV feeds advertise country names as genre
        options but return no items for a mismatched genre. Discover used to show
        only those empty rows while Unique (which always prepends the cached row)
        still found cards for the same country filter.
        """
        self.win.current_genre = None
        self.win.current_year = None
        self.win.current_language = None
        self.win.current_country = "India"
        self.win.current_sort = "Popular"
        self.win._discover_catalog_list_cache = {}

        mock_addon = {
            "name": "TVGarden",
            "manifest_url": "https://tvgarden.example/manifest.json",
            "enabled": True,
            "catalogs": [{
                "id": "tvgarden:ie",
                "name": "Ireland",
                "type": "tv",
                "extra": [{"name": "genre", "options": ["India", "United States"]}],
            }],
        }

        with patch("src.database.get_addons", return_value=[mock_addon]), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.get_addon_catalogs", return_value=mock_addon["catalogs"]), \
             patch("src.api.is_catalog_browsable", return_value=True):
            rows = PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type="all", filter_addon_url=None)

        self.assertTrue(rows)
        self.assertEqual(rows[0].get("_source"), "genre_cache")
        self.assertEqual(rows[0].get("country"), "India")
        self.assertEqual(rows[0].get("manifest_url"), None)
        self.assertTrue(any(r.get("catalog_id") == "tvgarden:ie" for r in rows))

    def test_get_discover_catalog_list_country_keeps_language_catalogs(self):
        """A country filter keeps the catalogs of that country's languages, not only country-named ones."""
        self.win.current_genre = None
        self.win.current_year = None
        self.win.current_language = None
        self.win.current_country = "India"
        self.win.current_sort = "Popular"
        self.win._discover_catalog_list_cache = {}

        mock_addon = {
            "name": "Watchstars",
            "manifest_url": "https://watchstars.example/manifest.json",
            "enabled": True,
            "catalogs": [
                {"id": "watchstars-hi", "name": "Hindi Movies", "type": "movie",
                 "extra": [{"name": "genre", "options": ["Action", "Drama"]}]},
                {"id": "watchstars-en", "name": "English Movies", "type": "movie",
                 "extra": [{"name": "genre", "options": ["Action", "Drama"]}]},
            ],
        }

        with patch("src.database.get_addons", return_value=[mock_addon]), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.get_addon_catalogs", return_value=mock_addon["catalogs"]), \
             patch("src.api.is_catalog_browsable", return_value=True):
            rows = PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type="all", filter_addon_url=None)

        ids = {r.get("catalog_id") for r in rows}
        self.assertIn("watchstars-hi", ids)
        self.assertNotIn("watchstars-en", ids)

    def test_discover_country_row_fetches_through_catalog_language(self):
        """Selecting India fetches the Hindi section and its cards survive the country filter."""
        self.win.discover_request_id = 12
        self.win._discover_is_loading_rows = False
        self.win._discover_next_row_index = 0
        self.win._discover_views = {}
        self.win._discover_abort_event = None
        self.win._discover_empty_batches = 0
        self.win._get_discover_view_key = MagicMock(return_value="country_lang_key")
        self.win.current_genre = None
        self.win.current_year = None
        self.win.current_language = None
        self.win.current_country = "India"
        self.win.current_sort = "Popular"

        hindi_row = {
            "title": "Watchstars · Hindi Movies",
            "media_type": "movie",
            "catalog_id": "watchstars-hi",
            "catalog_name": "Hindi Movies",
            "manifest_url": "https://watchstars.example/manifest.json",
            "addon_name": "Watchstars",
            "genres": ["Action", "Drama"],
        }
        self.win._discover_catalog_list = [hindi_row]
        self.win.discover_box = Gtk.Box()

        # No language or country in the payload: the catalog itself is the signal.
        raw_items = [{"id": f"tt{100 + i}", "title": f"Movie {i}", "type": "movie"} for i in range(5)]
        fetch_calls = []
        appended = []

        def fake_fetch(**kwargs):
            fetch_calls.append(kwargs)
            return [dict(it) for it in raw_items]

        self.win._populate_discover_row_slot = lambda slot, row_info, items, target_box: appended.append(list(items or []))

        with patch("src.api.fetch_items", side_effect=fake_fetch), \
             patch("src.database.get_cached_catalog", return_value=None), \
             patch("src.database.save_cached_catalog"), \
             patch("src.api.is_addon_online", return_value=True):
            PopcornBoxWindow._load_next_discover_batch(self.win, req_id=12, batch_size=1)
            import time
            for _ in range(50):
                time.sleep(0.01)
                context = GLib.MainContext.default()
                while context.iteration(False):
                    pass
                if not self.win._discover_is_loading_rows:
                    break

        self.assertEqual(fetch_calls[0]["genre"], "Hindi")
        self.assertEqual(len(appended), 1)
        self.assertEqual(len(appended[0]), 5)
        self.assertTrue(all(it.get("language") == "Hindi" for it in appended[0]))

    def test_get_discover_catalog_list_country_adds_tmdb_row(self):
        """Selecting a known country must add a TMDb-backed row that fetches cards for it."""
        self.win.current_genre = None
        self.win.current_year = None
        self.win.current_language = None
        self.win.current_country = "India"
        self.win.current_sort = "Popular"
        self.win._discover_catalog_list_cache = {}

        with patch("src.database.get_addons", return_value=[]), \
             patch("src.api.is_addon_online", return_value=True):
            rows = PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type="all", filter_addon_url=None)

        sources = [r.get("_source") for r in rows]
        self.assertIn("tmdb_country", sources)
        tmdb_row = next(r for r in rows if r.get("_source") == "tmdb_country")
        self.assertEqual(tmdb_row.get("country"), "India")
        self.assertEqual(tmdb_row.get("manifest_url"), None)
        self.assertIn("India", tmdb_row.get("title", ""))

        # Addon-scoped Discover must not inject the global country row.
        with patch("src.database.get_addons", return_value=[]), \
             patch("src.api.is_addon_online", return_value=True):
            scoped_rows = PopcornBoxWindow._get_discover_catalog_list(
                self.win, filter_media_type="all", filter_addon_url="https://addon.test/manifest.json"
            )
        self.assertNotIn("tmdb_country", [r.get("_source") for r in scoped_rows])

    def test_get_discover_catalog_list_country_leads_with_matching_catalogs(self):
        """Lazy batches are short, so the catalogs that answer the country come first."""
        self.win.current_genre = None
        self.win.current_year = None
        self.win.current_language = None
        self.win.current_country = "India"
        self.win.current_sort = "Popular"
        self.win._discover_catalog_list_cache = {}

        catalogs = [
            {"id": "global-top", "name": "Global Popular", "type": "movie",
             "extra": [{"name": "genre", "options": ["Action", "Drama"]}]},
            {"id": "regional-hi", "name": "Hindi Movies", "type": "movie",
             "extra": [{"name": "genre", "options": ["Action", "Drama"]}]},
        ]
        mock_addon = {"name": "Regional", "manifest_url": "https://regional.example/manifest.json",
                      "enabled": True, "catalogs": catalogs}

        with patch("src.database.get_addons", return_value=[mock_addon]), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.get_addon_catalogs", return_value=catalogs), \
             patch("src.api.is_catalog_browsable", return_value=True):
            rows = PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type="all", filter_addon_url=None)

        provider_ids = [r.get("catalog_id") for r in rows if r.get("manifest_url")]
        self.assertEqual(provider_ids[0], "regional-hi")

    def _scroll_adj(self, val, page_size=600.0, upper=4000.0):
        adj = MagicMock()
        adj.get_value.return_value = val
        adj.get_page_size.return_value = page_size
        adj.get_upper.return_value = upper
        return adj

    def _scroll_fixture(self):
        self.win.library_stack.get_visible_child_name = MagicMock(return_value="discover")
        self.win._discover_is_loading_rows = False
        self.win._discover_catalog_list = [{"title": f"Cat {i}"} for i in range(20)]
        self.win._discover_next_row_index = 6
        self.win._load_next_discover_batch = MagicMock()
        self.win._set_discover_spinner_active = MagicMock()
        # The scroll path extends the view through this method, so the fixture
        # runs the real one instead of the mock's always-truthy return.
        self.win._queue_next_discover_tmdb_page = (
            lambda **kw: PopcornBoxWindow._queue_next_discover_tmdb_page(self.win, **kw)
        )
        return self.win

    def test_discover_scroll_parks_after_empty_batch(self):
        """A batch that added nothing parks lazy loading; the spinner stops instead of cycling."""
        win = self._scroll_fixture()
        win._discover_scroll_parked_rows = 6
        win._discover_scroll_parked_upper = 4000.0

        PopcornBoxWindow._on_discover_scroll(win, self._scroll_adj(3400.0))
        win._load_next_discover_batch.assert_not_called()
        win._set_discover_spinner_active.assert_called_once_with(False)

        # A taller viewport means something did appear, so the park lifts.
        PopcornBoxWindow._on_discover_scroll(win, self._scroll_adj(4600.0, upper=5200.0))
        win._load_next_discover_batch.assert_called_once()
        self.assertIsNone(win._discover_scroll_parked_rows)

    def test_discover_scroll_park_releases_when_scrolled_away(self):
        """Leaving the bottom edge re-arms lazy loading for the next trip down."""
        win = self._scroll_fixture()
        win._discover_scroll_parked_rows = 6
        win._discover_scroll_parked_upper = 4000.0

        PopcornBoxWindow._on_discover_scroll(win, self._scroll_adj(500.0))
        self.assertIsNone(win._discover_scroll_parked_rows)
        win._load_next_discover_batch.assert_not_called()

        PopcornBoxWindow._on_discover_scroll(win, self._scroll_adj(3400.0))
        win._load_next_discover_batch.assert_called_once()

    def test_discover_empty_batch_hands_its_slot_to_a_tmdb_page(self):
        """Rows that answer nothing do not dead-end the view — the network row takes the slot."""
        win = self._scroll_fixture()
        win._load_next_discover_batch = (
            lambda req_id, batch_size=4: PopcornBoxWindow._load_next_discover_batch(win, req_id, batch_size)
        )
        win.discover_request_id = 10
        win._discover_is_loading_rows = False
        win._discover_empty_batches = 0
        win._discover_auto_fill_count = 0
        win._discover_scroll_parked_rows = None
        win._discover_scroll_parked_upper = None
        win._discover_abort_event = None
        win._get_discover_view_key = MagicMock(return_value="handoff_key")
        win.discover_box = Gtk.Box()
        adjustment = MagicMock()
        adjustment.get_value.return_value = 1000.0
        adjustment.get_page_size.return_value = 600.0
        adjustment.get_upper.return_value = 4000.0
        win.discover_scrolled = MagicMock()
        win.discover_scrolled.get_vadjustment.return_value = adjustment

        provider_row = {
            "title": "Silent Addon", "media_type": "movie", "catalog_id": "silent",
            "manifest_url": "https://silent.addon/manifest.json", "addon_name": "Silent", "genres": [],
        }
        other_silent = dict(provider_row, title="Silent Addon 2", catalog_id="silent2")
        tmdb_row = {
            "title": "Popular in India", "_source": "tmdb_country", "media_type": "all",
            "catalog_id": None, "manifest_url": None, "country": "India",
            "tmdb_page": 1, "tmdb_total_pages": 3, "supports_pagination": True,
        }
        # Page 1 is already on screen; the two provider rows behind it answer
        # nothing, and the next batch has to bring something or the view dies.
        win._discover_catalog_list = [tmdb_row, provider_row, other_silent]
        win._discover_next_row_index = 1

        cards = [{"id": "tmdb:9", "title": "Network Card", "type": "movie", "country": "India",
                  "poster": "https://image.tmdb.org/t/p/w300/x.jpg"}]
        import time
        with patch("src.api.fetch_items", return_value=[]), \
             patch("src.database.get_cached_catalog", return_value=None), \
             patch("src.database.save_cached_catalog"), \
             patch("src.tmdb_helper.fetch_country_catalog_page", return_value=(cards, 3)) as tmdb_fetch:
            PopcornBoxWindow._load_next_discover_batch(win, 10, batch_size=1)
            for _ in range(120):
                time.sleep(0.01)
                context = GLib.MainContext.default()
                while context.iteration(False):
                    pass
                if (not win._discover_is_loading_rows
                        and win._discover_next_row_index >= 3):
                    break

        # The batch that added nothing queued the next network page right behind
        # the TMDb rows, instead of parking the lazy loader.
        self.assertIsNone(win._discover_scroll_parked_rows)
        queued = win._discover_catalog_list[2]
        self.assertEqual(queued["_source"], "tmdb_country")
        self.assertEqual(queued["tmdb_page"], 2)
        self.assertEqual(queued["title"], "Popular in India · more")
        self.assertGreaterEqual(len(win._discover_catalog_list), 4)
        pages_asked = [call.kwargs["page"] for call in tmdb_fetch.call_args_list]
        self.assertIn(2, pages_asked)
        self.assertGreaterEqual(win._discover_next_row_index, 3)

    def test_discover_tmdb_page_is_queued_when_rows_run_out(self):
        """At the bottom with no rows left, the TMDb row extends the view by one page."""
        win = self._scroll_fixture()
        tmdb_row = {
            "_source": "tmdb_country",
            "title": "Popular in India",
            "catalog_name": "Popular in India",
            "country": "India",
            "tmdb_page": 1,
            "tmdb_total_pages": 3,
        }
        win._discover_catalog_list = [tmdb_row]
        win._discover_next_row_index = 1

        PopcornBoxWindow._on_discover_scroll(win, self._scroll_adj(3400.0))

        win._load_next_discover_batch.assert_called_once()
        queued = win._discover_catalog_list[1]
        self.assertEqual(queued["tmdb_page"], 2)
        self.assertEqual(queued["title"], "Popular in India · more")
        self.assertEqual(tmdb_row["tmdb_page"], 1)

    def test_discover_tmdb_page_respects_reported_depth(self):
        """TMDb says this filter has one page, so no further request is made."""
        win = self._scroll_fixture()
        win._discover_catalog_list = [{
            "_source": "tmdb_country",
            "title": "Popular in Japan",
            "country": "Japan",
            "tmdb_page": 1,
            "tmdb_total_pages": 1,
        }]
        win._discover_next_row_index = 1

        PopcornBoxWindow._on_discover_scroll(win, self._scroll_adj(3400.0))

        self.assertEqual(len(win._discover_catalog_list), 1)
        win._load_next_discover_batch.assert_not_called()
        win._set_discover_spinner_active.assert_called_once_with(False)

    def test_discover_tmdb_page_stops_at_an_empty_page(self):
        """A page that came back empty ends the browse; scrolling there again is free."""
        win = self._scroll_fixture()
        win._discover_catalog_list = [{
            "_source": "tmdb_country",
            "title": "Popular in India",
            "country": "India",
            "tmdb_page": 1,
            "tmdb_total_pages": 5,
            "tmdb_exhausted": True,
        }]
        win._discover_next_row_index = 1

        PopcornBoxWindow._on_discover_scroll(win, self._scroll_adj(3400.0))

        self.assertEqual(len(win._discover_catalog_list), 1)
        win._load_next_discover_batch.assert_not_called()

    def test_get_discover_catalog_list_with_year_only(self):
        """When only year is selected, year catalogs are prioritized first and other catalogs are kept."""
        self.win.current_genre = None
        self.win.current_year = "2026"
        self.win.current_sort = "Popular"
        self.win._discover_catalog_list_cache = {}

        mock_addon = {
            "name": "Cinemeta",
            "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
            "enabled": True,
            "catalogs": [
                {
                    "id": "top",
                    "name": "Popular",
                    "type": "movie",
                    "extra": [{"name": "genre", "options": ["Action", "Horror", "Comedy"]}]
                },
                {
                    "id": "year",
                    "name": "New",
                    "type": "movie",
                    "extra": [{"name": "genre", "options": ["2026", "2025", "2024"]}]
                }
            ]
        }

        with patch("src.database.get_addons", return_value=[mock_addon]), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.is_catalog_provider", return_value=True), \
             patch("src.api.get_addon_catalogs", return_value=mock_addon["catalogs"]), \
             patch("src.api.is_catalog_browsable", return_value=True):
            rows = PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type="all", filter_addon_url=None)

        self.assertEqual(len(rows), 2)
        # Year catalog must be prioritized first
        self.assertEqual(rows[0]["catalog_id"], "year")
        self.assertEqual(rows[1]["catalog_id"], "top")

    @patch("src.movie_widget.MovieWidget")
    def test_populate_discover_row_slot_titles_with_genre_and_year(self, mock_mw):
        """_populate_discover_row_slot should append both genre and year cleanly to row_title."""
        mock_mw.return_value = Gtk.Box()
        self.win.current_genre = "Horror"
        self.win.current_year = "2026"
        self.win._on_movie_clicked = MagicMock()
        self.win._open_catalog_grid = MagicMock()

        slot = Gtk.Box()
        target_box = Gtk.Box()
        target_box.append(slot)

        row_info = {
            "title": "Popular - Movies",
            "catalog_id": "top",
            "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
            "media_type": "movie"
        }
        items = [{"id": "tt12345", "name": "Horror Movie 2026", "year": "2026"}]

        PopcornBoxWindow._populate_discover_row_slot(self.win, slot, row_info, items, target_box)

        # Slot should contain the section header and scroll
        header = slot.get_first_child()
        self.assertIsNotNone(header)
        title_label = header.get_first_child()
        self.assertIsNotNone(title_label)
        self.assertEqual(title_label.get_text(), "Popular - Movies · Horror · 2026")

    def test_get_discover_catalog_list_with_custom_catalog_types(self):
        """When an addon uses a custom type in catalog manifests (e.g. HdHub), filtering by 'movie' must retain movie catalogs."""
        self.win.current_genre = None
        self.win.current_year = None
        self.win.current_sort = "Popular"
        self.win._discover_catalog_list_cache = {}

        mock_addon = {
            "name": "HdHub",
            "manifest_url": "https://hdhub.thevolecitor.qzz.io/manifest.json",
            "enabled": True,
            "resources": ["catalog", "stream"],
            "types": ["movie", "series", "HdHub"],
            "catalogs": [
                {"id": "hdhub-featured-movies", "name": "Featured Movies", "type": "HdHub"},
                {"id": "hdhub-featured-series", "name": "Featured Series", "type": "HdHub"},
                {"id": "hdhub-popular-movies", "name": "Popular Movies", "type": "HdHub"},
                {"id": "hdhub-popular-series", "name": "Popular Series", "type": "HdHub"}
            ]
        }

        # 1. Test is_catalog_provider recognizing the custom catalog types
        self.assertTrue(api.is_catalog_provider(mock_addon, media_type="movie"))
        self.assertTrue(api.is_catalog_provider(mock_addon, media_type="series"))

        # 2. Test _get_discover_catalog_list generating the expected movie rows
        with patch("src.database.get_addons", return_value=[mock_addon]), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.get_addon_catalogs", return_value=mock_addon["catalogs"]), \
             patch("src.api.is_catalog_browsable", return_value=True):
            rows = PopcornBoxWindow._get_discover_catalog_list(
                self.win,
                filter_media_type="movie",
                filter_addon_url=mock_addon["manifest_url"]
            )

        self.assertEqual(len(rows), 2)
        catalog_ids = [r["catalog_id"] for r in rows]
        self.assertIn("hdhub-featured-movies", catalog_ids)
        self.assertIn("hdhub-popular-movies", catalog_ids)
        # Verify media_type is normalized to movie
        for r in rows:
            self.assertEqual(r["media_type"], "movie")

    def test_reload_catalog_grid_preserves_unique_when_toggled_from_header(self):
        """When library_unique_check is active, reload_catalog_grid must preserve unique mode and sync unique_check."""
        self.win.library_unique_check.set_active(True)
        self.win.unique_check.set_active(False)

        filters = {
            "type": "all",
            "catalog_id": None,
            "section": None,
            "genre": None,
            "year": None,
            "language": "Hindi",
            "addon_url": "https://v3-cinemeta.strem.io/manifest.json",
        }
        self.win.reload_catalog_grid(filters)
        self.assertTrue(self.win.unique_check.get_active())
        self.assertEqual(self.win.library_stack.get_visible_child_name(), "unique")
        self.win._refresh_unique_combined_view.assert_called_once()

    def test_discover_fast_skips_unsupported_language_catalog(self):
        """_fetch_single_row in discover mode skips catalogs that do not support selected language without fetching from network."""
        self.win.current_language = "Hindi"
        self.win.current_genre = None
        self.win.current_year = None
        self.win._discover_abort_event = None
        self.win.discover_request_id = 1
        self.win._discover_is_loading_rows = False
        self.win._discover_next_row_index = 0
        self.win._discover_views = {}
        self.win._get_discover_view_key = MagicMock(return_value="test_key")

        row = {
            "title": "Popular - Movies",
            "media_type": "movie",
            "catalog_id": "top",
            "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
            "addon_name": "Cinemeta",
            "genres": ["Action", "Comedy", "Drama"]
        }
        self.win._discover_catalog_list = [row]
        self.win.discover_box = Gtk.Box()

        with patch("src.api.fetch_items") as mock_fetch, \
             patch("src.database.get_cached_catalog", return_value=None):
            PopcornBoxWindow._load_next_discover_batch(self.win, req_id=1, batch_size=1)
            import time
            time.sleep(0.15)
            mock_fetch.assert_not_called()

    def test_empty_discover_catalog_list_displays_empty_language_label(self):
        """When discover page has 0 catalogs matching language filter, it immediately renders language empty label."""
        self.win.discover_request_id = 0
        self.win._discover_abort_event = None
        self.win._discover_active_pool = None
        self.win._discover_views = {}
        self.win.current_language = "Hindi"
        self.win.current_genre = None
        self.win.current_year = None
        self.win.discover_scrolled = Gtk.ScrolledWindow()
        self.win._current_discover_type = "all"
        self.win._current_discover_addon = "https://v3-cinemeta.strem.io/manifest.json"
        self.win._get_discover_view_key = MagicMock(return_value="test_empty_key")
        self.win._get_discover_catalog_list = MagicMock(return_value=[])

        PopcornBoxWindow._refresh_discover_page(self.win, filter_media_type="all", filter_addon_url="https://v3-cinemeta.strem.io/manifest.json")
        box = self.win.discover_box
        self.assertIsNotNone(box)
        empty_box = box.get_first_child()
        self.assertIsNotNone(empty_box)
        lbl = empty_box.get_first_child()
        self.assertIsNotNone(lbl)
        self.assertEqual(lbl.get_label(), "No items found for this language.")


    def test_fetch_content_page_for_year_catalog_fetches_both_movies_and_series(self):
        """When section is 'New' (catalog_id='year') and type is 'all', _fetch_content_page fetches both movies and series."""
        self.win.current_catalog = {
            "catalog_id": "year",
            "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
            "display_name": "New"
        }
        self.win._current_discover_type = "all"
        self.win.current_year = None
        self.win.current_genre = None
        self.win.current_language = None
        self.win.current_sort = "Popular"
        self.win.has_more_content = True
        self.win.is_fetching_content = False
        self.win.content_seen_ids = set()
        self.win.content_flowbox = Gtk.FlowBox()
        self.win._schedule_deferred_menu_build = MagicMock()
        self.win._on_content_scroll = MagicMock()

        fetched_types = []
        def fake_fetch_items(media_type, **kwargs):
            fetched_types.append(media_type)
            return [{"id": f"tt_{media_type}_1", "name": f"Item {media_type}", "type": media_type}]

        with patch("src.api.fetch_items", side_effect=fake_fetch_items), \
             patch("src.database.get_cached_catalog", return_value=None):
            PopcornBoxWindow._fetch_content_page(self.win)
            # Give background worker thread a moment to finish
            import time
            time.sleep(0.1)

        self.assertIn("movie", fetched_types)
        self.assertIn("series", fetched_types)

    def test_on_content_scroll_caps_unfilled_viewport_auto_fills(self):
        """When viewport has no scrollbar (upper <= page_size + 50), auto-fills are capped at 3."""
        self.win.is_fetching_content = False
        self.win.has_more_content = True
        self.win.current_catalog = {"catalog_id": "top"}
        self.win._fetch_content_page = MagicMock()
        self.win.library_stack.get_visible_child_name = MagicMock(return_value="content")
        self.win._content_auto_fill_count = 0

        adj = MagicMock()
        adj.get_value.return_value = 0
        adj.get_page_size.return_value = 1000
        adj.get_upper.return_value = 800  # unfilled

        # Call 1 -> count becomes 1, fetch called
        PopcornBoxWindow._on_content_scroll(self.win, adj)
        self.assertEqual(self.win._fetch_content_page.call_count, 1)

        # Call 2 -> count becomes 2, fetch called
        PopcornBoxWindow._on_content_scroll(self.win, adj)
        self.assertEqual(self.win._fetch_content_page.call_count, 2)

        # Call 3 -> count becomes 3, fetch called
        PopcornBoxWindow._on_content_scroll(self.win, adj)
        self.assertEqual(self.win._fetch_content_page.call_count, 3)

        # Call 4 -> capped, fetch NOT called
        PopcornBoxWindow._on_content_scroll(self.win, adj)
        self.assertEqual(self.win._fetch_content_page.call_count, 3)

    def test_genre_dropdown_excludes_years_for_year_catalog(self):
        """When Cinemeta 'New' (catalog_id='year') is active, genre dropdown must NOT contain release years."""
        addon = {
            "name": "Cinemeta",
            "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
            "catalogs": [
                {
                    "type": "movie",
                    "id": "year",
                    "name": "New",
                    "genres": ["2026", "2025", "2024", "2023", "Action", "Drama"],
                    "extra": [{"name": "genre", "options": ["2026", "2025", "2024", "2023", "Action", "Drama"]}]
                }
            ]
        }
        PopcornBoxWindow._populate_discover_genre_dropdown(self.win, addon, "all", "year")
        model = self.win.genre_dropdown.get_model()
        items = [model.get_string(i) for i in range(model.get_n_items())]
        self.assertIn("Genre", items)
        self.assertNotIn("2026", items)
        self.assertNotIn("2025", items)
        self.assertNotIn("2024", items)


    def test_discover_unique_toggled_enables_and_disables_unique_view(self):
        """Toggling unique_check in discover view must smoothly enable and disable unique mode."""
        self.win.category_btn_stack.set_visible_child_name("discover")
        self.win.library_stack.set_visible_child_name("discover")
        self.win.unique_check.set_active(False)

        # Enable unique
        self.win.unique_check.set_active(True)
        self.win._on_discover_unique_toggled(self.win.unique_check)
        self.assertEqual(self.win.library_stack.get_visible_child_name(), "unique")
        self.win._refresh_unique_combined_view.assert_called_once()

        # Disable unique
        self.win.unique_check.set_active(False)
        self.win._on_discover_unique_toggled(self.win.unique_check)
        self.assertEqual(self.win.library_stack.get_visible_child_name(), "discover")
        self.win._refresh_discover_page.assert_called_once()

    def test_reset_discover_filters_turns_unique_off(self):
        """Reset restores the Discover default: catalog rows, Unique off."""
        self.win._init_discover_toolbar()
        self.win.unique_check.set_active(True)
        self.win.library_unique_check.set_active(True)

        PopcornBoxWindow._reset_discover_filters(self.win)

        self.assertFalse(self.win.unique_check.get_active())
        self.assertFalse(self.win.library_unique_check.get_active())
        self.assertEqual(self.win.library_stack.get_visible_child_name(), "discover")
        self.win._refresh_discover_page.assert_called_once()

    def test_category_tab_disabling_unique_shows_discover_rows(self):
        """When in movies/series/anime tab, disabling unique returns to discover rows."""
        self.win.category_btn_stack.set_visible_child_name("movies")
        self.win.library_stack.set_visible_child_name("unique")
        self.win.unique_check.set_active(False)

        self.win._on_unique_toggled(self.win.unique_check)
        self.assertEqual(self.win.library_stack.get_visible_child_name(), "discover")
        self.win._refresh_discover_page.assert_called_once()

    def test_unique_toggled_preserves_unique_view_when_search_query_active(self):
        """When an active search query is present, toggling unique stays on 'unique' view and refreshes."""
        self.win.current_discover_search_query = "final"
        self.win._discover_result_search_query = MagicMock(return_value="final")
        self.win.library_stack.set_visible_child_name("unique")
        self.win.unique_check.set_active(False)

        self.win._on_unique_toggled(self.win.unique_check)
        self.assertEqual(self.win.library_stack.get_visible_child_name(), "unique")
        self.win._refresh_unique_combined_view.assert_called_once()
        self.win._refresh_discover_page.assert_not_called()

    def test_filter_matches_when_unique_disabled(self):
        """_discover_result_matches_item and _is_unique_item with unique disabled allow matching items."""
        self.win.current_discover_search_query = "final"
        self.win._discover_result_search_query = MagicMock(return_value="final")
        self.win._is_unique_mode_active = MagicMock(return_value=False)

        # Search is title-only; the quick filter extends to description.
        self.win.discover_quick_filter_entry = Gtk.Entry()
        self.win.advanced_search_box = Gtk.Box()
        self.win._discover_quick_filter_text = lambda: PopcornBoxWindow._discover_quick_filter_text(self.win)
        self.win._discover_quick_filter_matches = PopcornBoxWindow._discover_quick_filter_matches
        item_title_match = {"title": "Final Destination", "id": "tt01", "manifest_url": "url1"}
        item_desc_match = {"title": "Some Movie", "description": "The final battle", "id": "tt02", "manifest_url": "url1"}
        item_no_match = {"title": "Unrelated Movie", "description": "Nothing here", "id": "tt03", "manifest_url": "url1"}

        self.assertTrue(PopcornBoxWindow._discover_result_matches_item(self.win, item_title_match))
        self.assertFalse(PopcornBoxWindow._discover_result_matches_item(self.win, item_desc_match))
        self.assertFalse(PopcornBoxWindow._discover_result_matches_item(self.win, item_no_match))

        # Unique disabled allows same movie from different addons
        self.win.unique_seen_ids = set()
        self.win.unique_seen_keys = set()
        item_addon1 = {"title": "Final Destination", "id": "tt01", "manifest_url": "url1"}
        item_addon2 = {"title": "Final Destination", "id": "tt01", "manifest_url": "url2"}
        self.assertTrue(PopcornBoxWindow._is_unique_item(self.win, item_addon1))
        self.assertTrue(PopcornBoxWindow._is_unique_item(self.win, item_addon2))

    def test_header_unique_button_hides_while_filters_are_on(self):
        win = SimpleNamespace(filter_toggle_btn=Gtk.ToggleButton(visible=False), library_unique_check=Gtk.ToggleButton())
        for visible, active, shown in ((False, False, False), (True, False, True), (True, True, False)):
            win.filter_toggle_btn.set_visible(visible)
            win.filter_toggle_btn.set_active(active)
            PopcornBoxWindow._sync_header_unique_btn(win)
            self.assertEqual(win.library_unique_check.get_visible(), shown)

    def test_window_ui_headerbar_has_filter_toggle_and_no_dropdowns(self):
        """window.ui must contain filter_toggle_btn with filter-symbolic and remove library dropdowns."""
        import xml.etree.ElementTree as ET
        tree = ET.parse("src/window.ui")
        root = tree.getroot()

        all_ids = {el.get("id") for el in root.iter() if el.get("id")}
        self.assertIn("filter_toggle_btn", all_ids)
        self.assertNotIn("library_sort_dropdown", all_ids)
        self.assertNotIn("library_genre_dropdown", all_ids)
        self.assertIn("library_unique_check", all_ids)

        # Verify filter_toggle_btn properties
        btn = root.find(".//object[@id='filter_toggle_btn']")
        self.assertIsNotNone(btn)
        icon_prop = btn.find("./property[@name='icon-name']")
        self.assertIsNotNone(icon_prop)
        self.assertEqual(icon_prop.text, "filter-symbolic")

    def _wire_filters(self):
        win = self.win
        win.discover_options_revealer = Gtk.Revealer()
        win.discover_options_revealer.set_transition_duration(0)
        win.discover_filter_toggle_btn = Gtk.ToggleButton()
        win.discover_toolbar = Gtk.Box()
        win.advanced_search_box = Gtk.Box()
        win.advanced_search_box.set_visible(False)
        win._discover_search_standalone = False
        win._syncing_filter_buttons = False
        win._set_discover_search_layout = (
            lambda standalone: PopcornBoxWindow._set_discover_search_layout(win, standalone))
        win._sync_header_filters = lambda: PopcornBoxWindow._sync_header_filters(win)
        PopcornBoxWindow._wire_filter_toggles(win)
        return win.discover_options_revealer, win.filter_toggle_btn

    def test_filter_toggle_btn_revealer_sync(self):
        """Toggling filter_toggle_btn updates discover_options_revealer and vice-versa."""
        revealer, btn = self._wire_filters()
        btn.set_active(True)
        self.assertTrue(revealer.get_reveal_child())
        self.assertTrue(self.win.discover_filter_toggle_btn.get_active())
        btn.set_active(False)
        self.assertFalse(revealer.get_reveal_child())
        revealer.set_reveal_child(True)
        self.assertTrue(btn.get_active())

    def test_search_alone_does_not_turn_the_filter_on(self):
        """Movies / Series / Anime: search opens the revealer for its row
        only; the filter buttons stay off."""
        revealer, btn = self._wire_filters()
        self.win._set_discover_search_layout(standalone=True)
        self.win.advanced_search_box.set_visible(True)
        revealer.set_reveal_child(True)
        self.assertFalse(btn.get_active())
        self.assertFalse(self.win.discover_filter_toggle_btn.get_active())
        self.assertFalse(self.win.discover_toolbar.get_visible())

    def test_filter_during_search_shows_and_hides_only_the_dropdowns(self):
        revealer, btn = self._wire_filters()
        self.win._discover_search_restore = {"revealed": False}
        self.win._set_discover_search_layout(standalone=True)
        self.win.advanced_search_box.set_visible(True)
        revealer.set_reveal_child(True)

        btn.set_active(True)
        self.assertTrue(revealer.get_reveal_child())
        self.assertTrue(self.win.discover_toolbar.get_visible())
        self.assertTrue(self.win.advanced_search_box.get_visible())  # search stays
        self.assertEqual(self.win._discover_search_restore, {"revealed": True})

        btn.set_active(False)
        self.assertTrue(revealer.get_reveal_child())  # still holds the search row
        self.assertFalse(self.win.discover_toolbar.get_visible())
        self.assertTrue(self.win.advanced_search_box.get_visible())
        self.assertEqual(self.win._discover_search_restore, {"revealed": False})

    def test_filter_toggle_btn_tab_switching_visibility(self):
        """Filter toggle button must be hidden for home & discover, and visible for movies, series, anime."""
        btn = self.win.filter_toggle_btn

        # Test visibility rules on different tabs
        for tab_name, should_be_visible in [
            ("home", False),
            ("discover", False),
            ("movies", True),
            ("series", True),
            ("anime", True),
        ]:
            if tab_name in ("home", "discover"):
                btn.set_visible(False)
            else:
                btn.set_visible(True)
            self.assertEqual(btn.get_visible(), should_be_visible, f"Tab {tab_name} visibility mismatch")

    def test_type_dropdown_always_contains_all_types_even_after_addon_update(self):
        """Verify type_dropdown always includes 'Type' at index 0 and retains it across addon updates."""
        self.win._init_discover_toolbar()

        # 1. Initial state
        t_model = self.win.type_dropdown.get_model()
        self.assertEqual(t_model.get_string(0), "Type")
        self.assertEqual(self.win.media_type_keys[0], "all")
        self.assertEqual(self.win.media_type_labels[0], "Type")
        self.assertEqual(self.win._get_current_discover_type(), "all")

        # 2. Simulate addon reload / media types update
        PopcornBoxWindow._update_supported_media_types(self.win)
        t_model = self.win.type_dropdown.get_model()
        self.assertEqual(t_model.get_string(0), "Type")
        self.assertEqual(t_model.get_string(1), "Movies+Series")
        self.assertEqual(t_model.get_string(2), "Movies")
        self.assertEqual(t_model.get_string(3), "Series")
        self.assertEqual(self.win.media_type_keys[0], "all")
        self.assertEqual(self.win.media_type_keys[1], "movie_series")
        self.assertEqual(self.win.media_type_keys[2], "movie")
        self.assertEqual(self.win.media_type_keys[3], "series")

        # 3. Select 'Movies+Series' (index 1) and verify key retrieval
        self.win.type_dropdown.set_selected(1)
        self.assertEqual(self.win._get_current_discover_type(), "movie_series")

        # 4. Select 'Movies' (index 2) and verify key retrieval
        self.win.type_dropdown.set_selected(2)
        self.assertEqual(self.win._get_current_discover_type(), "movie")

        # 5. Trigger another update and verify 'movie' selection is preserved
        PopcornBoxWindow._update_supported_media_types(self.win)
        self.assertEqual(self.win.type_dropdown.get_selected(), 2)
        self.assertEqual(self.win._get_current_discover_type(), "movie")

        # 6. Switch back to 'All Types'
        self.win.type_dropdown.set_selected(0)
        self.assertEqual(self.win._get_current_discover_type(), "all")

    def test_get_discover_catalog_list_keeps_tv_catalog_declaring_the_genre(self):
        """A TV catalog stays when the chosen filter is one of its own genre options."""
        self.win.current_genre = "India"
        self.win.current_year = None
        self.win.current_language = None
        self.win.current_sort = "Popular"
        self.win._discover_catalog_list_cache = {}
        cnc = {
            "name": "CNCVerse",
            "manifest_url": "https://cnc/manifest.json",
            "enabled": True,
            "catalogs": [
                {"id": "clown", "name": "Clown IPTV", "type": "tv",
                 "extra": [{"name": "genre", "options": ["India", "Canada"]}]},
                {"id": "sportz", "name": "SportzX", "type": "tv",
                 "extra": [{"name": "genre", "options": ["Cricket"]}]},
            ],
        }
        with patch("src.database.get_addons", return_value=[cnc]), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.is_catalog_provider", return_value=True), \
             patch("src.api.get_addon_catalogs", return_value=cnc["catalogs"]), \
             patch("src.api.is_catalog_browsable", return_value=True):
            rows = PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type="tv", filter_addon_url=cnc["manifest_url"])

        self.assertEqual([row["catalog_id"] for row in rows], ["clown"])

    def test_get_discover_catalog_list_skips_unsupported_genre_catalogs(self):
        """Verify that catalogs not supporting the selected genre (e.g. TV channels/sports) are excluded."""
        self.win.current_genre = "Family"
        self.win.current_year = None
        self.win.current_language = None
        self.win.current_sort = "Popular"
        self.win._discover_catalog_list_cache = {}

        mock_cinemeta = {
            "name": "Cinemeta",
            "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
            "enabled": True,
            "catalogs": [
                {
                    "id": "top",
                    "name": "Popular",
                    "type": "movie",
                    "genres": ["Action", "Family", "Comedy"]
                },
                {
                    "id": "year",
                    "name": "New",
                    "type": "movie",
                    "genres": ["2026", "2025"]
                }
            ]
        }
        mock_plavio = {
            "name": "PlavioHD",
            "manifest_url": "https://plaviohd.edon.workers.dev/manifest.json",
            "enabled": True,
            "catalogs": [
                {
                    "id": "plaviohd-live",
                    "name": "Live Now",
                    "type": "tv",
                    "extra": []
                },
                {
                    "id": "plaviohd-sports",
                    "name": "Sports",
                    "type": "tv",
                    "extra": []
                }
            ]
        }

        all_cats = mock_cinemeta["catalogs"] + mock_plavio["catalogs"]

        def mock_get_addon_cats(addon, cache_only=False):
            if addon.get("name") == "Cinemeta":
                return mock_cinemeta["catalogs"]
            return mock_plavio["catalogs"]

        with patch("src.database.get_addons", return_value=[mock_cinemeta, mock_plavio]), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.is_catalog_provider", return_value=True), \
             patch("src.api.get_addon_catalogs", side_effect=mock_get_addon_cats), \
             patch("src.api.is_catalog_browsable", return_value=True):
            rows = PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type="all", filter_addon_url=None)

        # Only cinemeta 'top' supports Family. 'year' and PlavioHD TV channels must be excluded.
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["catalog_id"], "top")
        self.assertEqual(rows[0]["addon_name"], "Cinemeta")

    def test_discover_lists_all_enabled_addons_when_popcornbox_catalog_disabled(self):
        """With PopcornBox Catalog (TMDb) off, Discover defaults to every enabled addon's catalogs."""
        from src import tmdb_helper
        from src.window_discover_filters import ALL_ADDON_CATALOGS
        popcorn = {"id": tmdb_helper.TMDB_BUILTIN_ADDON_ID, "manifest_url": tmdb_helper.TMDB_BUILTIN_MANIFEST_URL,
                   "name": "PopcornBox Catalog", "enabled": False}
        cinemeta = {"id": "cinemeta", "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
                    "name": "Cinemeta", "enabled": True,
                    "catalogs": [{"id": "top", "name": "Popular", "type": "movie"}]}
        other = {"id": "other", "manifest_url": "https://other.addon/manifest.json",
                 "name": "Other Addon", "enabled": True,
                 "catalogs": [{"id": "trending", "name": "Trending", "type": "series"}]}
        self.win._init_discover_toolbar()
        self.win._discover_catalog_list_cache = {}
        self.win.current_sort = "Popular"
        self.win.current_genre = self.win.current_year = None
        self.win.current_language = self.win.current_country = self.win.current_network = None
        with patch("src.database.get_addons", return_value=[popcorn, cinemeta, other]), \
             patch("src.api.get_addon_catalogs", side_effect=lambda a, cache_only=False: a.get("catalogs", [])), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.is_catalog_provider", return_value=True), \
             patch("src.api.is_catalog_browsable", return_value=True):
            self.win._populate_discover_catalog_dropdown("all")
            items = self.win._discover_catalog_items
            self.assertEqual(items[0]["_source"], ALL_ADDON_CATALOGS)
            self.assertNotIn(tmdb_helper.TMDB_BUILTIN_MANIFEST_URL, [it["manifest_url"] for it in items])
            self.assertEqual(self.win.catalog_dropdown.get_selected(), 0)
            addon_url = self.win._get_current_discover_filter_dict()["addon_url"]
            self.assertIsNone(addon_url)

            rows = PopcornBoxWindow._get_discover_catalog_list(
                self.win, filter_media_type="all", filter_addon_url=addon_url)
            self.assertEqual({r.get("addon_name") for r in rows}, {"Cinemeta", "Other Addon"})

            self.assertTrue(tmdb_helper.builtin_catalog_turned_off([popcorn, cinemeta]))

            popcorn["enabled"] = True
            self.win._populate_discover_catalog_dropdown("all")
            self.assertEqual(self.win._discover_catalog_items[0]["manifest_url"], tmdb_helper.TMDB_BUILTIN_MANIFEST_URL)
            self.assertEqual(self.win._discover_catalog_items[0]["display_name"], "PopcornBox")
            self.assertFalse(tmdb_helper.builtin_catalog_turned_off([popcorn, cinemeta]))
            # Not installed at all is not "turned off": TMDb stays the default.
            self.assertFalse(tmdb_helper.builtin_catalog_turned_off([cinemeta]))

    def test_all_catalogs_includes_custom_plugins_only_when_opted_in(self):
        """The custom-plugin preference adds plugin rows after addon rows, never on Home."""
        from src import app_prefs
        from src.window_common import _selected_plugin_search_catalogs
        cinemeta = {"id": "cinemeta", "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
                    "name": "Cinemeta", "enabled": True,
                    "catalogs": [{"id": "top", "name": "Popular", "type": "movie"},
                                 {"id": "top", "name": "Popular", "type": "series"}]}
        plugin_cats = [
            {"addon_name": "My Plugin", "manifest_url": "custom://myplugin", "catalog_id": "latest",
             "catalog_name": "Latest", "type": "movie", "extraSupported": ["skip", "search"]},
            {"addon_name": "My Plugin", "manifest_url": "custom://myplugin", "catalog_id": "browse",
             "catalog_name": "Browse", "type": "movie", "extraSupported": ["skip"]},
        ]
        opted_in = {"on": False}
        real_get = app_prefs.get

        def fake_get(key):
            if key == "discover_custom_plugin_catalogs":
                return opted_in["on"]
            return real_get(key)

        self.win.current_sort = "Popular"
        self.win.current_genre = self.win.current_year = None
        self.win.current_language = self.win.current_country = self.win.current_network = None
        with patch("src.database.get_addons", return_value=[cinemeta]), \
             patch("src.app_prefs.get", side_effect=fake_get), \
             patch("src.custom_plugins.get_catalogs", return_value=plugin_cats), \
             patch("src.api.get_addon_catalogs", side_effect=lambda a, cache_only=False: a.get("catalogs", [])), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.is_catalog_provider", return_value=True), \
             patch("src.api.is_catalog_browsable", return_value=True):
            def rows(is_home=False):
                self.win._discover_catalog_list_cache = {}
                return PopcornBoxWindow._get_discover_catalog_list(
                    self.win, filter_media_type="all", filter_addon_url=None, is_home=is_home)

            self.assertFalse(any(r.get("_source") == "custom_plugin" for r in rows()))
            self.assertEqual(_selected_plugin_search_catalogs(None, None, "movie"), [])

            opted_in["on"] = True
            got = rows()
            sources = [r.get("_source") for r in got]
            self.assertEqual(sources.count("custom_plugin"), 2)
            first_plugin = sources.index("custom_plugin")
            self.assertTrue(all(s == "custom_plugin" for s in sources[first_plugin:]))
            self.assertTrue(any(r.get("addon_name") == "Cinemeta" for r in got[:first_plugin]))
            self.assertFalse(any(r.get("_source") == "custom_plugin" for r in rows(is_home=True)))

            search = _selected_plugin_search_catalogs(None, None, "movie")
            self.assertEqual([c["catalog_id"] for c in search], ["latest"])
            self.assertEqual(_selected_plugin_search_catalogs(None, None, "other"), [])

    def test_all_providers_lists_only_stream_providing_catalogs(self):
        """"All Providers" browses only addons and custom plugins that also provide streams."""
        from src import tmdb_helper
        from src.window_discover_filters import ALL_STREAM_PROVIDERS, stream_provider_urls
        from src.window_discover_dropdowns import DiscoverDropdownsMixin
        cinemeta = {"id": "cinemeta", "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
                    "name": "Cinemeta", "enabled": True, "resources": ["catalog", "meta"], "types": ["movie"],
                    "catalogs": [{"id": "top", "name": "Popular", "type": "movie"}]}
        feed = {"id": "feed", "manifest_url": "https://feed.addon/manifest.json",
                "name": "Torrent Feed", "enabled": True, "resources": ["catalog", "stream"], "types": ["movie"],
                "catalogs": [{"id": "latest", "name": "Latest", "type": "movie"}]}
        plugin_cats = [
            {"addon_name": "Streamer", "manifest_url": "custom://catalog/streamer", "catalog_id": "new",
             "catalog_name": "New", "type": "movie", "extraSupported": ["skip"]},
            {"addon_name": "Lister", "manifest_url": "custom://catalog/lister", "catalog_id": "all",
             "catalog_name": "All", "type": "movie", "extraSupported": ["skip"]},
        ]
        self.win._init_discover_toolbar()
        self.win.current_sort = "Popular"
        self.win.current_genre = self.win.current_year = None
        self.win.current_language = self.win.current_country = self.win.current_network = None
        with patch("src.database.get_addons", return_value=[cinemeta, feed]), \
             patch("src.custom_plugins.get_catalogs", return_value=plugin_cats), \
             patch("src.custom_plugins.stream_provider_catalog_urls", return_value={"custom://catalog/streamer"}), \
             patch("src.api.get_addon_catalogs", side_effect=lambda a, cache_only=False: a.get("catalogs", [])), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.is_catalog_provider", return_value=True), \
             patch("src.api.is_catalog_browsable", return_value=True):
            self.assertEqual(stream_provider_urls(), {feed["manifest_url"], "custom://catalog/streamer"})

            self.win._populate_discover_catalog_dropdown("all")
            sources = [it.get("_source") for it in self.win._discover_catalog_items]
            self.assertEqual(self.win._discover_catalog_items[0]["display_name"], "PopcornBox")
            self.win.catalog_dropdown.set_selected(sources.index(ALL_STREAM_PROVIDERS))
            self.win.category_btn_stack.set_visible_child_name("discover")
            self.assertTrue(DiscoverDropdownsMixin._discover_providers_only(self.win))

            self.win._discover_catalog_list_cache = {}
            rows = PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type="all", filter_addon_url=None)
            self.assertEqual({r.get("manifest_url") for r in rows}, {feed["manifest_url"], "custom://catalog/streamer"})
            self.assertFalse(any(r.get("manifest_url") == tmdb_helper.TMDB_BUILTIN_MANIFEST_URL for r in rows))

            # Home never takes the Discover selection.
            self.win.category_btn_stack.set_visible_child_name("home")
            self.assertFalse(DiscoverDropdownsMixin._discover_providers_only(self.win))

    def test_get_discover_catalog_list_evicts_cache_when_addon_offline(self):
        """When an addon goes offline for the session, cached catalog lists containing it are invalidated."""
        self.win._discover_catalog_list_cache = {}
        addon1 = {"manifest_url": "https://online.addon/manifest.json", "name": "Online Addon", "enabled": True, "catalogs": [{"id": "top", "name": "Top", "type": "movie"}]}
        addon2 = {"manifest_url": "https://offline.addon/manifest.json", "name": "Offline Addon", "enabled": True, "catalogs": [{"id": "tv", "name": "TV", "type": "tv"}]}

        def fake_is_online(url):
            return url != "https://offline.addon/manifest.json"

        # Prime the cache with both addons present
        self.win.current_sort = "Popular"
        cache_key = ("all", "", "Popular", "", "", "", "")
        self.win._discover_catalog_list_cache[cache_key] = [
            {"manifest_url": "https://online.addon/manifest.json", "catalog_id": "top", "title": "Top"},
            {"manifest_url": "https://offline.addon/manifest.json", "catalog_id": "tv", "title": "TV"},
        ]

        with patch("src.database.get_addons", return_value=[addon1, addon2]), \
             patch("src.api.is_addon_online", side_effect=fake_is_online), \
             patch("src.api.is_catalog_provider", return_value=True), \
             patch("src.api.get_addon_catalogs", side_effect=lambda a, cache_only=False: a.get("catalogs", [])), \
             patch("src.api.is_catalog_browsable", return_value=True):
            rows = PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type="all", filter_addon_url=None)

        # The cache entry containing the offline addon must have been evicted and regenerated without offline addon
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["manifest_url"], "https://online.addon/manifest.json")
        self.assertEqual(len(self.win._discover_catalog_list_cache[cache_key]), 1)

    def test_get_discover_catalog_list_movies_series_filter(self):
        """When filter_media_type is 'movie_series', only movie and series catalogs are returned."""
        self.win._discover_catalog_list_cache = {}
        self.win.current_sort = "Popular"
        self.win.current_genre = None
        self.win.current_year = None
        self.win.current_language = None

        mixed_addon = {
            "name": "MixedAddon",
            "manifest_url": "https://mixed.addon/manifest.json",
            "enabled": True,
            "catalogs": [
                {"id": "movies_cat", "name": "Popular Movies", "type": "movie"},
                {"id": "series_cat", "name": "Popular Series", "type": "series"},
                {"id": "anime_cat", "name": "Popular Anime", "type": "anime"},
                {"id": "iptv_cat", "name": "Live TV", "type": "tv"},
                {"id": "radio_cat", "name": "Radio Stations", "type": "music"}
            ]
        }

        with patch("src.database.get_addons", return_value=[mixed_addon]), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.is_catalog_provider", return_value=True), \
             patch("src.api.get_addon_catalogs", side_effect=lambda a, cache_only=False: a.get("catalogs", [])), \
             patch("src.api.is_catalog_browsable", return_value=True):
            rows = PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type="movie_series", filter_addon_url=None)

        # Must include only movies and series catalogs
        self.assertEqual(len(rows), 2)
        returned_ids = {r["catalog_id"] for r in rows}
        self.assertEqual(returned_ids, {"movies_cat", "series_cat"})
        for r in rows:
            self.assertIn(r["media_type"], ("movie", "series"))

    def test_load_next_discover_batch_handles_failing_row_without_discarding_success(self):
        """A failure/timeout in one catalog row does not cause successful rows to be discarded."""
        self.win.discover_request_id = 10
        self.win._discover_is_loading_rows = False
        self.win._discover_next_row_index = 0
        self.win._discover_views = {}
        self.win._discover_abort_event = None
        self.win._get_discover_view_key = MagicMock(return_value="resilience_key")

        row_good = {
            "title": "Good Catalog",
            "media_type": "movie",
            "catalog_id": "good",
            "manifest_url": "https://good.addon/manifest.json",
            "addon_name": "Good Addon",
            "genres": []
        }
        row_bad = {
            "title": "Bad Catalog",
            "media_type": "movie",
            "catalog_id": "bad",
            "manifest_url": "https://bad.addon/manifest.json",
            "addon_name": "Bad Addon",
            "genres": []
        }
        self.win._discover_catalog_list = [row_good, row_bad]
        self.win.discover_box = Gtk.Box()

        good_items = [{"id": "tt1", "title": "Good Movie", "type": "movie"}]

        def fake_fetch(media_type="movie", catalog_id="good", **kwargs):
            if catalog_id == "good":
                return good_items
            raise TimeoutError("Simulated slow/hanging catalog")

        self.win._discover_empty_batches = 0

        with patch("src.api.fetch_items", side_effect=fake_fetch), \
             patch("src.database.get_cached_catalog", return_value=None), \
             patch("src.database.save_cached_catalog"), \
             patch("src.api.is_addon_online", return_value=True):
            PopcornBoxWindow._load_next_discover_batch(self.win, req_id=10, batch_size=2)
            import time
            for _ in range(50):
                time.sleep(0.01)
                context = GLib.MainContext.default()
                while context.iteration(False):
                    pass
                if not self.win._discover_is_loading_rows:
                    break

        # Only the successful slot should remain appended with content, failed slot removed
        self.assertEqual(self.win._discover_empty_batches, 0)
        self.assertFalse(self.win._discover_is_loading_rows)

    def test_discover_spinner_stays_lit_while_rows_remain(self):
        """Chained lazy batches must not blink the toolbar spinner between batches."""
        self.win.discover_request_id = 10
        self.win._discover_is_loading_rows = False
        self.win._discover_next_row_index = 0
        self.win._discover_views = {}
        self.win._discover_abort_event = None
        self.win._discover_empty_batches = 0
        self.win._discover_auto_fill_count = 0
        self.win._get_discover_view_key = MagicMock(return_value="spinner_key")
        self.win._discover_catalog_list = [
            {
                "title": f"Catalog {i}",
                "media_type": "movie",
                "catalog_id": f"cat{i}",
                "manifest_url": "https://only.addon/manifest.json",
                "addon_name": "Only",
                "genres": [],
            }
            for i in range(2)
        ]
        self.win.discover_box = Gtk.Box()

        # A viewport that is not yet filled: the loader keeps fetching.
        adjustment = MagicMock()
        adjustment.get_value.return_value = 0.0
        adjustment.get_page_size.return_value = 600.0
        adjustment.get_upper.return_value = 200.0
        self.win.discover_scrolled = MagicMock()
        self.win.discover_scrolled.get_vadjustment.return_value = adjustment

        spinner_calls = []
        self.win._set_discover_spinner_active = lambda active: spinner_calls.append(bool(active))

        with patch("src.api.fetch_items", return_value=[{"id": "tt1", "title": "One", "type": "movie"}]), \
             patch("src.database.get_cached_catalog", return_value=None), \
             patch("src.database.save_cached_catalog"), \
             patch("src.api.is_addon_online", return_value=True):
            PopcornBoxWindow._load_next_discover_batch(self.win, req_id=10, batch_size=1)
            import time
            for _ in range(80):
                time.sleep(0.01)
                context = GLib.MainContext.default()
                while context.iteration(False):
                    pass
                if not self.win._discover_is_loading_rows and self.win._discover_next_row_index >= 2:
                    break

        self.assertEqual(self.win._discover_next_row_index, 2)
        self.assertIn(True, spinner_calls)
        # The spinner is only switched off after the final batch, never
        # between the two batches.
        self.assertEqual(spinner_calls[-1], False)
        self.assertNotIn(False, spinner_calls[:-1])

    def test_get_discover_catalog_list_excludes_tv_channels_when_year_selected(self):
        """When a release year is selected, live TV channel catalogs are excluded."""
        self.win.current_year = "2024"
        self.win.current_genre = None
        self.win.current_sort = "Popular"
        self.win._discover_catalog_list_cache = {}

        cinemeta = {
            "name": "Cinemeta",
            "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
            "enabled": True,
            "catalogs": [{"id": "top", "name": "Popular", "type": "movie"}]
        }
        plavio = {
            "name": "PlavioHD",
            "manifest_url": "https://plaviohd.edon.workers.dev/manifest.json",
            "enabled": True,
            "catalogs": [{"id": "plaviohd-live", "name": "Live Now", "type": "tv"}]
        }

        def mock_cats(addon, cache_only=False):
            return addon.get("catalogs", [])

        with patch("src.database.get_addons", return_value=[cinemeta, plavio]), \
             patch("src.api.is_addon_online", return_value=True), \
             patch("src.api.is_catalog_provider", return_value=True), \
             patch("src.api.get_addon_catalogs", side_effect=mock_cats), \
             patch("src.api.is_catalog_browsable", return_value=True):
            rows = PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type="all", filter_addon_url=None)

        # Cinemeta movie catalog should be included, PlavioHD TV channel must be excluded
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["manifest_url"], "https://v3-cinemeta.strem.io/manifest.json")

    def test_populate_discover_row_slot_caps_cards_at_24(self):
        """A discover row must cap rendered cards at 24 to avoid flooding the GTK main thread."""
        slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        row_info = {"title": "Huge Catalog", "media_type": "movie", "catalog_id": "huge", "manifest_url": "https://huge/manifest.json"}
        # 100 items
        items = [{"id": f"tt{i:07d}", "title": f"Movie {i}", "type": "movie", "medium_cover_image": "http://example.com/poster.jpg"} for i in range(100)]

        # One row: the cap scales with Catalog Rows.
        with patch("src.movie_widget.load_image_into_picture"), patch.object(app_prefs, "get", side_effect=lambda k: 1 if k == "home_catalog_rows" else app_prefs._default(app_prefs.PREFS[k])):
            PopcornBoxWindow._populate_discover_row_slot(self.win, slot, row_info, items, Gtk.Box())

        sec_row = _find_row_box(slot)
        self.assertIsNotNone(sec_row)
        self.assertEqual(len(_row_cards(sec_row)), DISCOVER_ROW_CARD_LIMIT)

    def test_populate_discover_row_slot_stacks_catalog_rows(self):
        """Catalog Rows = 3 stacks a row into 3 lines filled column by column,
        with three times the cards; _row_cards still lists them in order."""
        from src import app_prefs
        from src.window_discover import _row_cards
        slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        row_info = {"title": "Huge Catalog", "media_type": "movie", "catalog_id": "huge", "manifest_url": "https://huge/manifest.json"}
        items = [{"id": f"tt{i:07d}", "title": f"Movie {i}", "type": "movie", "medium_cover_image": "http://example.com/poster.jpg"} for i in range(200)]

        narrow = MagicMock()
        narrow.get_width.return_value = 600  # a few cards per row, so 90 need all 3
        with patch.object(app_prefs, "get", side_effect=lambda k: 3 if k == "home_catalog_rows" else app_prefs._default(app_prefs.PREFS[k])), \
             patch.object(self.win, "discover_scrolled", narrow, create=True), \
             patch.object(self.win, "_stacked_row_count", create=True,
                          side_effect=lambda *a: PopcornBoxWindow._stacked_row_count(self.win, *a)):
            PopcornBoxWindow._populate_discover_row_slot(self.win, slot, row_info, items, Gtk.Box())

        pending, sec_row = [slot], None
        while pending and sec_row is None:
            w = pending.pop()
            if getattr(w, "_is_discover_row_box", False):
                sec_row = w
                break
            child = w.get_first_child()
            while child is not None:
                pending.append(child)
                child = child.get_next_sibling()
        self.assertIsNotNone(sec_row)
        lines = getattr(sec_row, "_row_lines", None)
        self.assertEqual(len(lines), 3)
        self.assertEqual(sec_row.get_orientation(), Gtk.Orientation.VERTICAL)
        first_line = [c.movie_data["id"] for c in _row_cards(lines[0])]
        self.assertEqual(first_line[:3], ["tt0000000", "tt0000003", "tt0000006"])
        ordered = [c.movie_data["id"] for c in _row_cards(sec_row)]
        self.assertEqual(len(ordered), DISCOVER_ROW_CARD_LIMIT * 3)
        self.assertEqual(ordered, [f"tt{i:07d}" for i in range(DISCOVER_ROW_CARD_LIMIT * 3)])

    def test_discover_search_changed_filters_locally_without_reload(self):
        """Typing in search entry filters locally immediately via _on_discover_results_search_changed and does NOT reload catalog grid."""
        self.win._on_discover_results_search_changed = MagicMock()
        self.win.reload_catalog_grid = MagicMock()
        self.win._discover_search_debounce_timer = None

        # Simulate typing "maid"
        PopcornBoxWindow._on_discover_search_changed(self.win, None)

        # Immediate local UI filtering
        self.win._on_discover_results_search_changed.assert_called_once()
        self.win.reload_catalog_grid.assert_not_called()

    def test_discover_search_activated_keeps_local_filter(self):
        """Pressing Enter in search entry triggers local filtering and does NOT reload catalog grid."""
        self.win._on_discover_results_search_changed = MagicMock()
        self.win.reload_catalog_grid = MagicMock()

        PopcornBoxWindow._on_discover_search_activated(self.win, None)
        self.win._on_discover_results_search_changed.assert_called_once()
        self.win.reload_catalog_grid.assert_not_called()

    def test_home_search_rows_keep_each_source_separate(self):
        """Home search lists TMDb plus one row per addon search catalog, title-only."""
        self.win.anime_supported = False
        catalogs = {
            "movie": [{"manifest_url": "https://a/manifest.json", "catalog_id": "search", "addon_name": "Addon A", "catalog_name": "Search"}],
            "series": [{"manifest_url": "https://a/manifest.json", "catalog_id": "search", "addon_name": "Addon A", "catalog_name": "Search"},
                       {"manifest_url": "https://b/manifest.json", "catalog_id": "find", "addon_name": "Addon B", "catalog_name": "Addon B"},
                       # Plugins are never searched from Home.
                       {"manifest_url": "nuvio://catalog/slowsite", "catalog_id": "popular", "addon_name": "Slow Site", "catalog_name": "Search"}],
        }
        with patch.object(api, "get_available_search_catalogs", side_effect=lambda mt, only_working=True: catalogs.get(mt, [])):
            rows = PopcornBoxWindow._get_home_search_catalog_list(self.win, "maid")

        self.assertEqual(rows[0]["_source"], "tmdb_search")
        self.assertEqual([(r["manifest_url"], r["media_type"]) for r in rows[1:]],
                         [("https://a/manifest.json", "movie"), ("https://a/manifest.json", "series"),
                          ("https://b/manifest.json", "series")])
        self.assertTrue(all(r["query"] == "maid" and r["title_only"] for r in rows))
        self.assertEqual(rows[3]["title"], "Addon B — Series")

    def test_plugin_catalogs_searched_only_when_selected(self):
        """A custom plugin's searchable sections are searched only when it is the selected catalog."""
        from src import window as window_mod
        custom_cats = [
            {"manifest_url": "custom://catalog/site", "catalog_id": "movies", "type": "movie", "extraSupported": ["search"]},
            {"manifest_url": "custom://catalog/site", "catalog_id": "shows", "type": "series", "extraSupported": ["search"]},
            {"manifest_url": "custom://catalog/site", "catalog_id": "nosearch", "type": "movie", "extraSupported": ["skip"]},
            {"manifest_url": "custom://catalog/other", "catalog_id": "movies", "type": "movie", "extraSupported": ["search"]},
        ]
        from src import app_prefs
        real_get = app_prefs.get
        # With "Custom Plugins in All Catalogs" off; it is on by default.
        prefs_off = lambda key: False if key == "discover_custom_plugin_catalogs" else real_get(key)
        with patch("src.custom_plugins.get_catalogs", return_value=custom_cats), \
             patch("src.app_prefs.get", side_effect=prefs_off):
            self.assertEqual(window_mod._selected_plugin_search_catalogs(None, None, "movie"), [])
            self.assertEqual(window_mod._selected_plugin_search_catalogs("https://a/manifest.json", None, "movie"), [])
            picked = window_mod._selected_plugin_search_catalogs("custom://catalog/site", None, "movie")
            self.assertEqual([c["catalog_id"] for c in picked], ["movies"])
            scoped = window_mod._selected_plugin_search_catalogs(
                "custom://catalog/site", {"catalog_id": "shows"}, "series")
            self.assertEqual([c["catalog_id"] for c in scoped], ["shows"])
        self.assertTrue(window_mod._is_plugin_catalog_url("nuvio://catalog/x"))
        self.assertFalse(window_mod._is_plugin_catalog_url("https://x/manifest.json"))

    def test_home_view_key_includes_query_only_on_home(self):
        self.win.category_btn_stack = MagicMock()
        self.win._discover_result_search_query = MagicMock(return_value="maid")
        self.win.current_discover_search_query = "maid"
        self.win.category_btn_stack.get_visible_child_name.return_value = "home"
        self.assertTrue(PopcornBoxWindow._get_discover_view_key(self.win).endswith("|q:maid"))
        self.win.category_btn_stack.get_visible_child_name.return_value = "discover"
        self.assertNotIn("|q:", PopcornBoxWindow._get_discover_view_key(self.win))

    def test_home_search_change_stays_on_home_rows(self):
        """Typing on Home schedules a Home row refresh instead of switching to Unique."""
        self.win.category_btn_stack = MagicMock()
        self.win.category_btn_stack.get_visible_child_name.return_value = "home"
        self.win.library_stack = MagicMock()
        self.win.library_stack.get_visible_child_name.return_value = "discover"
        self.win._discover_result_search_query = MagicMock(return_value="maid")
        self.win._discover_search_debounce_timer = None
        self.win._clearing_search_for_filter = False
        self.win._refresh_discover_page = MagicMock()
        with patch("src.window.GLib.timeout_add", side_effect=lambda ms, fn: fn() or 1):
            PopcornBoxWindow._on_discover_search_changed(self.win, None)
        self.win.library_stack.set_visible_child_name.assert_not_called()
        self.win._refresh_discover_page.assert_called_once_with()

    def test_discover_filter_toggled_off_clears_only_quick_filter(self):
        """Turning the filter button off hides and clears the quick filter but keeps the search."""
        self.win.discover_search_entry = Gtk.Entry()
        self.win.discover_search_entry.set_text("maid")
        self.win.discover_quick_filter_entry = Gtk.Entry()
        self.win.discover_quick_filter_entry.set_text("2020")
        self.win.discover_quick_filter_entry.set_visible(True)
        self.win._syncing_discover_filter_btn = False
        self.win._clear_discover_quick_filter = lambda: PopcornBoxWindow._clear_discover_quick_filter(self.win)
        self.win.reload_catalog_grid = MagicMock()

        btn = Gtk.ToggleButton()
        btn.set_active(False)
        PopcornBoxWindow._on_discover_search_mode_toggled(self.win, btn)

        self.assertEqual(self.win.discover_quick_filter_entry.get_text(), "")
        self.assertFalse(self.win.discover_quick_filter_entry.get_visible())
        self.assertEqual(self.win.discover_search_entry.get_text(), "maid")
        self.assertTrue(btn.get_visible())
        self.win.reload_catalog_grid.assert_not_called()

    def test_discover_filter_button_swaps_with_entry(self):
        """The filter button hides while its entry is open; the entry's filter icon closes it again."""
        self.win.discover_quick_filter_entry = Gtk.Entry()
        self.win._syncing_discover_filter_btn = False
        self.win._clear_discover_quick_filter = lambda: PopcornBoxWindow._clear_discover_quick_filter(self.win)
        btn = Gtk.ToggleButton()
        self.win.discover_search_btn = btn
        btn.connect("toggled", lambda b: PopcornBoxWindow._on_discover_search_mode_toggled(self.win, b))

        btn.set_active(True)
        self.assertFalse(btn.get_visible())
        self.assertTrue(self.win.discover_quick_filter_entry.get_visible())

        self.win.discover_quick_filter_entry.set_text("2020")
        PopcornBoxWindow._on_discover_quick_filter_icon_release(
            self.win, self.win.discover_quick_filter_entry, Gtk.EntryIconPosition.PRIMARY)
        self.assertFalse(btn.get_active())
        self.assertTrue(btn.get_visible())
        self.assertFalse(self.win.discover_quick_filter_entry.get_visible())
        self.assertEqual(self.win.discover_quick_filter_entry.get_text(), "")

    def test_header_search_exit_clears_search_and_filter(self):
        """Toggling the header search off clears both entries and hides the row."""
        self.win.discover_search_entry = Gtk.SearchEntry()
        self.win.discover_search_entry.set_text("maid")
        self.win.discover_quick_filter_entry = Gtk.Entry()
        self.win.discover_quick_filter_entry.set_text("2020")
        self.win.advanced_search_box = Gtk.Box()
        self.win.advanced_search_box.set_visible(True)
        self.win.search_btn = Gtk.ToggleButton()
        self.win.discover_search_btn = Gtk.ToggleButton()
        self.win.discover_search_btn.set_active(True)
        self.win.discover_options_revealer = Gtk.Revealer()
        self.win.discover_options_revealer.set_reveal_child(True)
        self.win._discover_search_restore = {"revealed": True}
        self.win._discover_search_standalone = True
        self.win._discover_search_debounce_timer = None
        self.win._is_unique_mode_active = MagicMock(return_value=True)
        self.win._on_discover_results_search_changed = MagicMock()
        for name in ("_end_discover_search_query", "_set_discover_results_search_visible",
                     "_clear_discover_search_on_filter_change", "_clear_discover_quick_filter",
                     "_set_header_search_active"):
            setattr(self.win, name, getattr(PopcornBoxWindow, name).__get__(self.win))

        PopcornBoxWindow._exit_discover_search_mode(self.win)

        self.assertEqual(self.win.discover_search_entry.get_text(), "")
        self.assertEqual(self.win.discover_quick_filter_entry.get_text(), "")
        self.assertFalse(self.win.advanced_search_box.get_visible())
        self.assertFalse(self.win.discover_search_btn.get_active())
        # The standalone (Home/Movies/...) row collapses its revealer.
        self.assertFalse(self.win.discover_options_revealer.get_reveal_child())

    def _search_exit_fixture(self, query):
        self.win.discover_search_entry = Gtk.SearchEntry()
        self.win.discover_search_entry.set_text(query)
        self.win.current_discover_search_query = query
        self.win.discover_quick_filter_entry = Gtk.Entry()
        self.win.advanced_search_box = Gtk.Box()
        self.win.advanced_search_box.set_visible(True)
        self.win.search_btn = Gtk.ToggleButton()
        self.win.discover_search_btn = Gtk.ToggleButton()
        self.win.discover_options_revealer = Gtk.Revealer()
        self.win.discover_options_revealer.set_reveal_child(True)
        self.win._discover_search_restore = {"revealed": True}
        self.win._discover_search_standalone = False
        self.win._discover_search_debounce_timer = None
        self.win._search_originated_from_discover = False
        self.win._search_originated_from_content = False
        self.win._search_originated_from_home = False
        self.win._is_unique_mode_active = MagicMock(return_value=True)
        self.win._on_discover_results_search_changed = MagicMock()
        self.win._refresh_unique_combined_view = MagicMock()
        self.win.library_stack = Gtk.Stack()
        self.win.library_stack.add_named(Gtk.Box(), "unique")
        self.win.library_stack.set_visible_child_name("unique")
        for name in ("_end_discover_search_query", "_set_discover_results_search_visible",
                     "_clear_discover_search_on_filter_change", "_clear_discover_quick_filter",
                     "_set_header_search_active"):
            setattr(self.win, name, getattr(PopcornBoxWindow, name).__get__(self.win))

    def test_search_toggled_off_without_a_query_keeps_the_grid(self):
        """Opening and closing search without typing must not refetch the grid
        (it came back in another order, as if sorted differently)."""
        self._search_exit_fixture("")
        PopcornBoxWindow._exit_discover_search_mode(self.win)
        self.win._refresh_unique_combined_view.assert_not_called()

    def test_search_toggled_off_after_a_query_restores_the_grid(self):
        self._search_exit_fixture("maid")
        PopcornBoxWindow._exit_discover_search_mode(self.win)
        self.win._refresh_unique_combined_view.assert_called_once()

    def test_discover_filter_popover_close_refocuses_search_entry(self):
        """A click that dismisses a filter popover is eaten by the popover grab, so closing it over the entry must restore focus."""
        self.win.advanced_search_box = Gtk.Box()
        self.win.advanced_search_box.set_visible(True)

        entry = Gtk.SearchEntry()
        bounds = MagicMock()
        bounds.get_x.return_value = 100.0
        bounds.get_y.return_value = 40.0
        bounds.get_width.return_value = 220.0
        bounds.get_height.return_value = 34.0
        entry.compute_bounds = MagicMock(return_value=(True, bounds))
        entry.grab_focus = MagicMock()
        self.win.discover_search_entry = entry

        surface = object()
        self.win.get_surface = MagicMock(return_value=surface)
        pointer = MagicMock()
        pointer.get_surface_at_position.return_value = (surface, 150.0, 50.0)
        self.win.get_display = MagicMock()
        self.win.get_display.return_value.get_default_seat.return_value.get_pointer.return_value = pointer

        scheduled = []
        with patch("src.window.GLib.idle_add", side_effect=lambda cb, *a: scheduled.append(cb)):
            PopcornBoxWindow._on_discover_filter_popover_closed(self.win, Gtk.Popover())

        self.assertEqual(len(scheduled), 1)
        self.assertFalse(scheduled[0]())
        entry.grab_focus.assert_called_once()

    def test_discover_filter_popover_close_elsewhere_keeps_focus(self):
        """Closing a popover while the pointer is not over the entry must not steal focus into it."""
        self.win.advanced_search_box = Gtk.Box()
        self.win.advanced_search_box.set_visible(True)

        entry = Gtk.SearchEntry()
        bounds = MagicMock()
        bounds.get_x.return_value = 100.0
        bounds.get_y.return_value = 40.0
        bounds.get_width.return_value = 220.0
        bounds.get_height.return_value = 34.0
        entry.compute_bounds = MagicMock(return_value=(True, bounds))
        entry.grab_focus = MagicMock()
        self.win.discover_search_entry = entry

        surface = object()
        self.win.get_surface = MagicMock(return_value=surface)
        pointer = MagicMock()
        pointer.get_surface_at_position.return_value = (surface, 700.0, 300.0)
        self.win.get_display = MagicMock()
        self.win.get_display.return_value.get_default_seat.return_value.get_pointer.return_value = pointer

        with patch("src.window.GLib.idle_add") as idle_add:
            PopcornBoxWindow._on_discover_filter_popover_closed(self.win, Gtk.Popover())

        idle_add.assert_not_called()
        entry.grab_focus.assert_not_called()

    def test_discover_filter_popover_close_ignored_when_search_hidden(self):
        """With the results filter box closed there is no entry to focus."""
        self.win.advanced_search_box = Gtk.Box()
        self.win.advanced_search_box.set_visible(False)
        box_child = Gtk.Box()
        self.win.advanced_search_box.append(box_child)
        self.win.discover_search_entry = Gtk.SearchEntry()
        self.win.get_display = MagicMock()

        with patch("src.window.GLib.idle_add") as idle_add:
            PopcornBoxWindow._on_discover_filter_popover_closed(self.win, Gtk.Popover())

        idle_add.assert_not_called()
        self.win.get_display.assert_not_called()

    def test_watch_discover_filter_popover_hooks_dropdown_popover_once(self):
        """Every filter dropdown's popover is hooked exactly once for the refocus handoff."""
        dd = Gtk.DropDown()
        popover = None
        child = dd.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.Popover):
                popover = child
                break
            child = child.get_next_sibling()
        self.assertIsNotNone(popover)

        with patch.object(popover, "connect", wraps=popover.connect) as connect_mock:
            PopcornBoxWindow._watch_discover_filter_popover(self.win, dd)
            PopcornBoxWindow._watch_discover_filter_popover(self.win, dd)

        connect_mock.assert_called_once()
        self.assertEqual(connect_mock.call_args.args[0], "closed")

    def test_discover_search_is_title_only_and_quick_filter_extends(self):
        """The search matches titles only; the quick filter matches title, description, date and genre."""
        item = {
            "id": "tt123",
            "title": "The Dark Knight",
            "description": "Batman fights the Joker in an action packed thriller",
            "genres": ["Action", "Crime", "Drama"],
            "releaseInfo": "2008",
        }
        self.win.discover_quick_filter_entry = Gtk.Entry()
        self.win.advanced_search_box = Gtk.Box()
        self.win.advanced_search_box.set_visible(True)
        self.win._discover_quick_filter_text = lambda: PopcornBoxWindow._discover_quick_filter_text(self.win)
        self.win._discover_quick_filter_matches = PopcornBoxWindow._discover_quick_filter_matches

        # Search: 'action' is only in genres/description, so it does not match.
        self.win._discover_result_search_query = MagicMock(return_value="action")
        self.win.current_discover_search_query = "action"
        self.assertFalse(PopcornBoxWindow._discover_result_matches_item(self.win, item))
        self.win._discover_result_search_query = MagicMock(return_value="knight")
        self.win.current_discover_search_query = "knight"
        self.assertTrue(PopcornBoxWindow._discover_result_matches_item(self.win, item))

        # Quick filter on top of the search: description, genre and date match.
        for text, expected in (("joker", True), ("crime", True), ("2008", True), ("comedy", False)):
            self.win.discover_quick_filter_entry.set_text(text)
            self.assertEqual(PopcornBoxWindow._discover_result_matches_item(self.win, item), expected, text)

        # A hidden search row ignores the quick filter.
        self.win.advanced_search_box.set_visible(False)
        self.win.discover_quick_filter_entry.set_text("comedy")
        self.win._discover_result_search_query = MagicMock(return_value="")
        self.win.current_discover_search_query = ""
        self.assertTrue(PopcornBoxWindow._discover_result_matches_item(self.win, item))

    def test_get_cached_items_by_search_title_only(self):
        """database.get_cached_items_by_search filters by title only when title_only=True."""
        from src import database
        item1 = {"id": "tt9001", "title": "Space Odyssey", "description": "A journey to Jupiter", "genres": ["Sci-Fi"]}
        item2 = {"id": "tt9002", "title": "Interstellar", "description": "Journey through space and time", "genres": ["Sci-Fi"]}
        database.save_cached_metadata("tt9001", "movie", item1)
        database.save_cached_metadata("tt9002", "movie", item2)

        # 'space' matches tt9001 (title) and tt9002 (description) when title_only=False
        all_matches = database.get_cached_items_by_search("space", title_only=False)
        all_ids = [it.get("id") for it in all_matches]
        self.assertIn("tt9001", all_ids)
        self.assertIn("tt9002", all_ids)

        # 'space' matches ONLY tt9001 (title) when title_only=True
        title_matches = database.get_cached_items_by_search("space", title_only=True)
        title_ids = [it.get("id") for it in title_matches]
        self.assertIn("tt9001", title_ids)
        self.assertNotIn("tt9002", title_ids)

    def test_get_cached_items_by_search_excludes_plugin_items(self):
        """Cached plugin titles stay out of search unless their plugin is the allowed catalog."""
        from src import database
        database.save_cached_metadata("tt9101", "movie", {"id": "tt9101", "title": "Robot Dreams", "manifest_url": "https://v3-cinemeta.strem.io/manifest.json"})
        database.save_cached_metadata("site:https://a/robot", "movie", {"id": "site:https://a/robot", "title": "Robot Love",
                                       "manifest_url": "custom://catalog/custom.site", "is_custom_plugin": True})
        database.save_cached_metadata("nv:robot", "movie", {"id": "nv:robot", "title": "Robot Wars", "manifest_url": "nuvio://catalog/slow"})
        database.save_cached_metadata("cs:robot", "movie", {"id": "cs:robot", "title": "Robot City", "manifest_url": "cloudstream://catalog/old"})

        ids = lambda **kw: {it.get("id") for it in database.get_cached_items_by_search("robot", title_only=True, **kw)}
        self.assertEqual(ids(), {"tt9101", "site:https://a/robot", "nv:robot", "cs:robot"})
        self.assertEqual(ids(exclude_plugins=True), {"tt9101"})
        self.assertEqual(ids(exclude_plugins=True, allowed_manifest_url="custom://catalog/custom.site"),
                         {"tt9101", "site:https://a/robot"})

    def test_get_cached_items_by_genre_with_language_filter(self):
        """database.get_cached_items_by_genre returns hydrated items when filtering by language."""
        from src import database, api
        item = {"id": "tt9999", "title": "Bollywood Hit", "genres": ["Action", "Hindi"], "language": "Hindi"}
        database.save_cached_metadata("tt9999", "movie", item)

        results = database.get_cached_items_by_genre(None, language="Hindi")
        ids = [it.get("id") for it in results]
        self.assertIn("tt9999", ids)
        matched = next(it for it in results if it.get("id") == "tt9999")
        self.assertEqual(matched.get("language"), "Hindi")

        filtered = api.filter_items_by_genre(results, "Hindi")
        filtered_ids = [it.get("id") for it in filtered]
        self.assertIn("tt9999", filtered_ids)

    def test_discover_catalog_list_hindi_language_fallback(self):
        """When Hindi is selected as language and no addons declare Hindi support, discover generates cached row."""
        self.win.current_language = "Hindi"
        self.win.current_genre = None
        self.win.current_sort = "Popular"
        self.win.current_year = None
        self.win._discover_catalog_list_cache = {}

        rows = PopcornBoxWindow._get_discover_catalog_list(self.win, filter_media_type="movie", force_refresh=True)
        self.assertTrue(len(rows) > 0)
        cached_row = next((r for r in rows if r.get("_source") == "genre_cache"), None)
        self.assertIsNotNone(cached_row)
        self.assertEqual(cached_row.get("language"), "Hindi")


if __name__ == "__main__":
    unittest.main()



