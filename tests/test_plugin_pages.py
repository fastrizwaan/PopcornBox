"""The plugin pages: Stremio Addons, Nuvio Plugins, CloudStream and Custom
(plugin_page_parts.py and the window mixins that build them)."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from src import cloudstream, custom_plugin_repos, custom_plugins, database, plugins  # noqa: E402
from src import plugin_page_parts as parts  # noqa: E402
from src.window_addons import AddonsMixin  # noqa: E402
from src.window_cloudstream import CloudStreamMixin  # noqa: E402
from src.window_plugins import PluginsMixin  # noqa: E402


def rows(listbox):
    out, i = [], 0
    while (row := listbox.get_row_at_index(i)) is not None:
        out.append(row)
        i += 1
    return out


def find(widget, kind):
    if isinstance(widget, kind):
        return widget
    child = widget.get_first_child()
    while child is not None:
        if (hit := find(child, kind)) is not None:
            return hit
        child = child.get_next_sibling()
    return None


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def menu_labels(button):
    button._build()
    box = button.get_popover().get_child()
    out, child = [], box.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.CheckButton):
            out.append(("check", child.get_label(), child.get_active()))
        elif isinstance(child, Gtk.Button):
            out.append(child.get_child().get_label())
        child = child.get_next_sibling()
    return out


@unittest.skipUnless(Gtk.init_check(), "needs a display")
class TestParts(unittest.TestCase):
    def test_media_types_are_named_once(self):
        self.assertEqual(parts.media_types_text(["movie", "tv", "series", "anime"]), "Movies · Series · Anime")
        self.assertEqual(parts.media_types_text(["TvSeries", "Live"]), "Series · Live")
        self.assertEqual(parts.media_types_text(None), "")

    def test_summary_keeps_the_facts_visible(self):
        text = parts.summary("word " * 60, "Movies", "", "Repo <1>")
        first, second = text.split("\n")
        self.assertLessEqual(len(first), parts.DESCRIPTION_LENGTH + 1)
        self.assertTrue(first.endswith("…"))
        self.assertEqual(second, "Movies · Repo &lt;1&gt;")
        self.assertEqual(parts.summary("", "Movies"), "Movies")

    def test_tile_initial_and_colour_follow_the_name(self):
        a, b = parts.tile("aurora"), parts.tile("aurora")
        self.assertEqual(a.get_child().get_label(), "A")
        self.assertEqual(a.get_css_classes(), b.get_css_classes())
        self.assertEqual(parts.tile("  ").get_child().get_label(), "?")

    def test_menu_is_built_when_opened(self):
        calls = []
        button = parts.MenuButton(lambda: [("Test", calls.append), None, ("On", calls.append, True),
                                           None, ("Delete", calls.append, "destructive")])
        self.assertEqual(menu_labels(button), ["Test", ("check", "On", True), "Delete"])
        box = button.get_popover().get_child()
        box.get_first_child().emit("clicked")
        self.assertEqual(len(calls), 1)
        self.assertTrue(box.get_last_child().has_css_class("plugin-menu-destructive"))

    def test_empty_list_says_what_to_do(self):
        box = parts.list_box("Nothing yet", "Add one above.")
        parts.finish(box)
        self.assertEqual(len(rows(box)), 1)
        self.assertTrue(rows(box)[0].has_css_class("plugin-empty"))
        parts.clear(box)
        box.append(Gtk.ListBoxRow())
        parts.finish(box)
        self.assertEqual(len(rows(box)), 1)

    def test_search_hides_the_empty_state_and_says_no_results(self):
        box = parts.list_box("Nothing yet", "Add one above.")
        entry = parts.search_entry(box, lambda row: "match" in getattr(row, "_filter_text", ""))
        parts.finish(box)
        self.assertIsNone(box.no_results.get_parent())
        entry.set_text("zzz")
        entry.emit("search-changed")
        self.assertFalse(box.get_row_at_index(0).get_child_visible())
        self.assertIs(box.no_results.get_parent(), box)
        self.assertEqual(box.no_results.get_label(), "No Results Found")
        entry.set_text("")
        entry.emit("search-changed")
        self.assertIsNone(box.no_results.get_parent())
        self.assertTrue(box.get_row_at_index(0).get_child_visible())

    def test_add_bar_button_follows_the_text_and_work(self):
        added = []
        bar = parts.AddBar("Paste", added.append)
        self.assertFalse(bar.button.get_sensitive())
        bar.entry.set_text("https://example.com")
        self.assertTrue(bar.button.get_sensitive())
        bar.button.emit("clicked")
        self.assertEqual(added, [bar.entry])
        bar.entry.set_sensitive(False)
        self.assertFalse(bar.button.get_sensitive())
        self.assertEqual(bar.button.get_child().get_visible_child_name(), "busy")


class Win(AddonsMixin, PluginsMixin, CloudStreamMixin):
    def __init__(self):
        self.plugins_sub_stack = Adw.ViewStack()
        self._show_toast = MagicMock()
        self._on_stream_sources_changed = MagicMock()
        self._on_addons_changed = MagicMock()
        self.clipboard = MagicMock()

    def get_clipboard(self):
        return self.clipboard


R1 = "https://example.com/a/manifest.json"
SCRAPERS = [dict(id="a1", name="Northlight", description="4K", repository_url=R1,
                 supported_types=["movie", "tv"], enabled=True, version="1.4.0"),
            dict(id="a2", name="Harbor", description="", repository_url=R1,
                 supported_types=["tv"], enabled=False, version="1.0.0")]
CUSTOM = [dict(id="custom.arc", name="Archive", version="1.0", description="Old films", media_types=["movie"],
               enabled=True, capabilities=["stream", "catalog"], stream_enabled=True, catalog_enabled=True,
               filename="archive.py", repo_url=None, repo_name=None)]


@unittest.skipUnless(Gtk.init_check(), "needs a display")
class TestPages(unittest.TestCase):
    def setUp(self):
        Adw.init()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = patch.object(database, "DB_FILE", Path(self.tmp.name) / "data.json")
        db.start()
        self.addCleanup(db.stop)
        database.reset_json_cache()
        self.addCleanup(database.reset_json_cache)
        database._ensure_db()
        stubs = [
            patch.object(plugins, "get_installed_repositories",
                         return_value=[dict(manifest_url=R1, name="Aurora", description="", scraper_count=2)]),
            patch.object(plugins, "get_all_scrapers", return_value=SCRAPERS),
            patch.object(plugins, "scraper_has_settings", side_effect=lambda s: s["id"] == "a1"),
            patch.object(custom_plugins, "get_all_custom_scrapers", return_value=CUSTOM),
            patch.object(custom_plugins, "add_load_listener"),
            patch.object(custom_plugin_repos, "get_repositories", return_value=[]),
            patch.object(cloudstream, "get_installed", return_value={}),
            patch.object(cloudstream, "add_providers_listener"),
            patch.object(cloudstream, "add_rows_listener"),
            patch.object(cloudstream.cloudstream_health, "add_listener"),
            patch.object(cloudstream, "get_repositories", return_value=[]),
            patch.object(cloudstream, "repository_plugins", return_value=[]),
            patch.object(cloudstream, "provider_rows", return_value=[]),
            patch.object(cloudstream, "load_errors", return_value=[]),
            patch.object(cloudstream, "runtime_status", return_value=(True, "ready")),
        ]
        for stub in stubs:
            stub.start()
            self.addCleanup(stub.stop)
        self.win = Win()
        with patch("src.api.check_addon_manifest_online", return_value=True):
            self.win._setup_addons_page()
            self.win._setup_plugins_page()
            self.win._setup_cloudstream_page()

    def test_tabs_in_order(self):
        pages = self.win.plugins_sub_stack.get_pages()
        names = [pages.get_item(i).get_name() for i in range(pages.get_n_items())]
        self.assertEqual(names, ["addons", "nuvio", "cloudstream", "custom"])

    def test_nuvio_rows_have_a_switch_and_a_menu(self):
        self.win._populate_plugins()
        providers = rows(self.win.plugin_providers_listbox)
        self.assertEqual([r.get_title() for r in providers], ["Northlight", "Harbor"])
        self.assertIn("Movies · Series · Aurora", providers[0].get_subtitle())
        self.assertFalse(find(providers[1], Gtk.Switch).get_active())
        self.assertEqual(menu_labels(find(providers[0], Gtk.MenuButton)),
                         ["Test", "Provider Settings", "Copy repository URL"])
        self.assertEqual(self.win.plugin_providers_count.get_label(), "2")

        with patch.object(plugins, "toggle_scraper") as toggle:
            find(providers[1], Gtk.Switch).set_active(True)
        toggle.assert_called_once_with("a2", True)

    def test_turning_plugins_off_fades_the_list(self):
        self.win._populate_plugins()
        with patch.object(plugins, "set_plugins_enabled") as set_enabled:
            self.win.plugin_enable_switch.set_active(False)
        set_enabled.assert_called_once_with(False)
        self.assertTrue(self.win._plugin_providers_block.has_css_class("plugin-unused"))

    def test_repositories_options_and_notice_come_before_providers(self):
        def above(block):
            found = []
            while (block := block.get_prev_sibling()) is not None:
                found.append(block)
            return found

        win = self.win
        options, repos = above(win._plugin_providers_block)[:2]
        self.assertTrue(win.plugin_group_by_repo_row.is_ancestor(options))
        self.assertTrue(win.plugin_repos_listbox.is_ancestor(repos))

        self.assertIs(win._cs_offline_block.get_prev_sibling(), win._cs_providers_block)
        notice, options, repos = above(win._cs_providers_block)[:3]
        self.assertTrue(notice.has_css_class("plugin-note"))
        self.assertTrue(win.cs_auto_update_row.is_ancestor(options))
        self.assertTrue(win.cs_repo_listbox.is_ancestor(repos))

        notice, repos = above(win._custom_plugins_block)[:2]
        self.assertTrue(notice.has_css_class("plugin-note"))
        self.assertIs(repos, win._custom_repos_block)

    def test_nuvio_repository_menu(self):
        self.win._populate_plugins()
        repo = rows(self.win.plugin_repos_listbox)[0]
        self.assertEqual(menu_labels(find(repo, Gtk.MenuButton)),
                         ["Refresh repository", "Copy repository URL", "Remove repository"])

    def test_empty_pages_explain_themselves(self):
        with patch.object(plugins, "get_installed_repositories", return_value=[]), \
                patch.object(plugins, "get_all_scrapers", return_value=[]):
            self.win._populate_plugins()
        self.assertTrue(rows(self.win.plugin_providers_listbox)[0].has_css_class("plugin-empty"))
        self.win._populate_cloudstream_page()
        self.assertTrue(rows(self.win.cs_provider_listbox)[0].has_css_class("plugin-empty"))

    def _cloudstream_rows(self, *infos, errors=()):
        with patch.object(cloudstream, "provider_rows", return_value=[{"enabled": True, **i} for i in infos]), \
                patch.object(cloudstream, "load_errors", return_value=list(errors)):
            self.win._populate_cloudstream_page()

    def test_cloudstream_types_are_named(self):
        self._cloudstream_rows(
            {"id": "cloudstream.a", "name": "Site A", "media_types": ["movie", "series"],
             "content_types": ["Anime", "AnimeMovie", "OVA"], "health": {"status": "online"}},
            {"id": "cloudstream.b", "name": "Site B", "media_types": ["tv"], "content_types": ["Live"]})
        first, second = rows(self.win.cs_provider_listbox)
        self.assertIn("Anime · Anime Movies · OVA", first.get_subtitle())
        self.assertIn("Live", second.get_subtitle())
        self.assertNotIn("Series", second.get_subtitle())
        self.assertFalse(self.win._cs_offline_block.get_visible())

    def test_cloudstream_offline_providers_are_apart(self):
        self._cloudstream_rows(
            {"id": "cloudstream.a", "name": "Site A", "health": {"status": "online"}},
            {"id": "cloudstream.b", "name": "Site B", "health": {"status": "offline", "error": "HTTP 500"}},
            {"id": "cloudstream.c", "name": "Site C", "health": {"status": "setup", "error": "Not logged in"}},
            {"id": "cloudstream.d", "name": "Site D", "health": {"status": ""}},
            errors=[{"file": "Bad.jar", "error": "NoClassDefFoundError: x"}])
        self.assertEqual([r.get_title() for r in rows(self.win.cs_provider_listbox)], ["Site A", "Site D"])
        self.assertEqual(self.win.cs_providers_count.get_label(), "2")
        offline = rows(self.win.cs_offline_listbox)
        self.assertEqual([r.get_title() for r in offline], ["Site B", "Site C", "Could not load Bad.jar"])
        self.assertIn("HTTP 500", offline[0].get_subtitle())
        self.assertIn("Test", menu_labels(find(offline[0], Gtk.MenuButton)))
        self.assertTrue(self.win._cs_offline_block.get_visible())

    def test_cloudstream_picker_hides_plugins_marked_as_down(self):
        plugin = {"description": "", "language": "en", "version": 1, "installed": False, "installed_version": None,
                  "update_available": False, "nsfw": False, "icon_url": ""}
        offered = [{**plugin, "key": "a", "name": "Up", "status": 1, "tv_types": ["AsianDrama", "TvSeries"]},
                   {**plugin, "key": "b", "name": "Down", "status": 0, "tv_types": ["Movie"]},
                   {**plugin, "key": "c", "name": "Mine", "status": 0, "tv_types": ["Movie"], "installed": True,
                    "installed_version": 1}]
        windows = []

        def window_alone(transient_for=None, modal=None, **props):
            windows.append(Adw.Window(**props))  # the test's main window is not a real one
            return windows[0]

        adw = MagicMock(wraps=Adw, Window=window_alone)
        with patch.object(cloudstream, "repository_plugins", return_value=offered), \
                patch("src.window_cloudstream.Adw", adw):
            self.win._open_cs_plugin_picker("https://r.example/repo.json")
        window = windows[0]
        self.addCleanup(window.destroy)
        listbox = find(window, Gtk.ListBox)

        def shown():
            return [r.get_title() for r in rows(listbox) if r.get_child_visible()]

        self.assertEqual(shown(), ["Up", "Mine"])
        self.assertIn("Asian Drama · Series", rows(listbox)[0].get_subtitle())
        toggle = next(w for w in walk(window) if isinstance(w, Gtk.CheckButton) and w.get_label())
        self.assertEqual(toggle.get_label(), "Show plugins marked as down (1)")
        toggle.set_active(True)
        self.assertEqual(shown(), ["Up", "Down", "Mine"])

    def test_provider_search(self):
        self.win._populate_plugins()
        entry = self.win.plugin_provider_search_entry
        entry.set_text("harbor")
        entry.emit("search-changed")
        shown = [r.get_title() for r in rows(self.win.plugin_providers_listbox) if r.get_child_visible()]
        self.assertEqual(shown, ["Harbor"])
        entry.set_text("nothing like this")
        entry.emit("search-changed")
        self.assertFalse(any(r.get_child_visible() for r in rows(self.win.plugin_providers_listbox)))
        listbox = self.win.plugin_providers_listbox
        self.assertIs(listbox.no_results.get_parent(), listbox)

    def test_custom_capabilities_live_in_the_menu(self):
        self.win._populate_custom_plugins()
        row = rows(self.win.custom_plugin_listbox)[0]
        labels = menu_labels(find(row, Gtk.MenuButton))
        self.assertEqual(labels[:2], [("check", "Enable Media / Streams", True), ("check", "Enable Catalogs", True)])
        self.assertIn("Delete plugin", labels)

    def test_custom_link_goes_to_plugins_or_repositories(self):
        self.win._on_custom_plugin_url_apply = MagicMock()
        self.win._on_custom_repo_add_apply = MagicMock()
        entry = self.win.custom_plugin_url_entry
        for url in ("https://example.com/x.py", "https://example.com/pack.zip?raw=1"):
            entry.set_text(url)
            self.win._on_custom_plugin_link_added(entry)
        entry.set_text("https://github.com/user/plugins")
        self.win._on_custom_plugin_link_added(entry)
        self.assertEqual(self.win._on_custom_plugin_url_apply.call_count, 2)
        self.win._on_custom_repo_add_apply.assert_called_once_with(entry)

    def test_addons_installed_and_discover(self):
        self.win._populate_installed_addons()
        installed = rows(self.win.addons_listbox)
        self.assertGreater(len(installed), 0)
        self.assertEqual(installed[0].get_title(), "PopcornBox Catalog")
        self.assertFalse(self.win.addon_type_dropdown.get_visible())

        with patch("src.api.fetch_addon_directory_catalog",
                   return_value=[dict(id="x", name="Films", description="Free films", types=["movie"],
                                      transport_url="https://f.example/manifest.json", version="1.0")]):
            self.win.addon_view_toggle.set_active_name("discover")
            ctx = GLib.MainContext.default()
            for _ in range(200):
                if rows(self.win.addons_listbox):
                    break
                ctx.iteration(True)
        found = rows(self.win.addons_listbox)
        self.assertEqual([r.get_title() for r in found], ["Films"])
        self.assertTrue(self.win.addon_type_dropdown.get_visible())
        self.assertIsNotNone(find(found[0], Gtk.Button))

        # Back on Installed, a directory that answers late adds nothing.
        self.win.addon_view_toggle.set_active_name("installed")
        self.assertEqual(rows(self.win.addons_listbox)[0].get_title(), "PopcornBox Catalog")

    def test_secondary_catalog_is_named_after_its_language(self):
        from src import database, tmdb_languages
        before = database.get_setting(tmdb_languages.SETTING_SECONDARY)
        self.addCleanup(database.set_setting, tmdb_languages.SETTING_SECONDARY, before)
        database.set_setting(tmdb_languages.SETTING_SECONDARY, "hi")
        self.win._on_addons_changed = MagicMock()
        self.win._populate_installed_addons()
        row = rows(self.win.addons_listbox)[1]
        self.assertEqual(row.get_title(), "PopcornBox Hindi")

        dropdown = find(row, Gtk.DropDown)
        names = [dropdown.get_model().get_string(i) for i in range(dropdown.get_model().get_n_items())]
        dropdown.set_selected(names.index("Tamil"))
        self.assertEqual(row.get_title(), "PopcornBox Tamil")
        self.win._on_addons_changed.assert_called_once()


if __name__ == "__main__":
    unittest.main()
