"""Continue plays the remembered link; Play Best Stream uses the ranking rules;
clicking a picked stream again unpicks it."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio  # noqa: E402

from src import api  # noqa: E402
from src.details_page import MovieDetailsPage  # noqa: E402

REMEMBERED = {"url": "https://cdn.example/a.m3u8", "title": "Vavoo - CNN (Clean)", "is_http": True}
FRESH = dict(REMEMBERED, title="Vavoo - CNN (Clean)", fresh=True)
OTHER = {"url": "https://cdn.example/b.m3u8", "title": "NoFreeze - CNN", "is_http": True}


class Host:
    _remembered_stream_to_continue = MovieDetailsPage._remembered_stream_to_continue
    _refresh_continue_menu = MovieDetailsPage._refresh_continue_menu
    _set_restart_visible = MovieDetailsPage._set_restart_visible
    _set_best_stream_visible = MovieDetailsPage._set_best_stream_visible
    _on_continue_clicked = MovieDetailsPage._on_continue_clicked
    _on_play_best_clicked = MovieDetailsPage._on_play_best_clicked
    _unselect_stream_rows = MovieDetailsPage._unselect_stream_rows

    def __init__(self):
        self.remembered_working_stream = REMEMBERED
        self._continue_menu = Gio.Menu()
        self.continue_menu_btn = MagicMock()
        self.continue_split = MagicMock()
        self.on_watch_clicked = MagicMock()
        self._clear_stream_row_highlight = MagicMock()
        self.media_type = "movie"
        self.is_channel = False
        self._playback_ids = lambda: ["tt1"]


class TestContinueStream(unittest.TestCase):
    def test_prefers_the_fresh_copy_in_the_list(self):
        self.assertIs(Host()._remembered_stream_to_continue([OTHER, FRESH], []), FRESH)

    def test_finds_the_fresh_copy_outside_the_shown_quality_group(self):
        host = Host()
        host.torrents = [OTHER, FRESH]
        self.assertIs(host._remembered_stream_to_continue([OTHER], [OTHER]), FRESH)

    def test_saved_link_when_not_listed_yet(self):
        with patch.object(api, "is_stream_url_expired", return_value=False), \
             patch.object(api, "is_provider_in_cooldown", return_value=False):
            self.assertIs(Host()._remembered_stream_to_continue([OTHER], []), REMEMBERED)

    def test_expired_saved_link_falls_back_to_the_rules(self):
        with patch.object(api, "is_stream_url_expired", return_value=True), \
             patch.object(api, "is_provider_in_cooldown", return_value=False):
            self.assertIsNone(Host()._remembered_stream_to_continue([OTHER], []))

    def test_continue_and_best_set_the_play_mode(self):
        host = Host()
        host._on_continue_clicked(None)
        self.assertEqual(host._play_mode, "remembered")
        host._user_explicitly_selected_stream = True
        host.selected_torrent = OTHER
        host._on_play_best_clicked(None)
        self.assertEqual(host._play_mode, "rules")
        self.assertFalse(host._user_explicitly_selected_stream)
        self.assertIsNone(host.selected_torrent)
        self.assertEqual(host.on_watch_clicked.call_count, 2)


class TestContinueMenu(unittest.TestCase):
    def _labels(self, host):
        menu = host._continue_menu
        return [menu.get_item_attribute_value(i, "label", None).get_string() for i in range(menu.get_n_items())
                if menu.get_item_link(i, "section") is None]

    def test_entries_follow_what_applies(self):
        host = Host()
        host._set_restart_visible(False)
        host._set_best_stream_visible(False)
        self.assertEqual(self._labels(host), [])
        host.continue_menu_btn.set_visible.assert_called_with(True)  # Reset is always there
        reset = host._continue_menu.get_item_link(0, "section")
        self.assertEqual(reset.get_item_attribute_value(0, "action", None).get_string(), "details.reset-title")
        host.is_channel = True
        host._set_restart_visible(False)
        host.continue_menu_btn.set_visible.assert_called_with(False)
        host.is_channel = False
        host._set_best_stream_visible(True)
        self.assertEqual(self._labels(host), ["Play Best Stream"])
        host._set_restart_visible(True)
        self.assertEqual(self._labels(host), ["Play from Beginning", "Play Best Stream"])
        host.continue_menu_btn.set_visible.assert_called_with(True)


class TestUnselectStream(unittest.TestCase):
    def test_unpicking_restores_the_saved_link(self):
        host = Host()
        host._user_explicitly_selected_stream = True
        host.selected_torrent = OTHER
        host.remembered_working_stream = OTHER
        with patch("src.database.get_working_stream", return_value=REMEMBERED) as saved:
            host._unselect_stream_rows()
        saved.assert_called_once_with(["tt1"], None, None)
        self.assertFalse(host._user_explicitly_selected_stream)
        self.assertIsNone(host.selected_torrent)
        self.assertIs(host.remembered_working_stream, REMEMBERED)
        host._clear_stream_row_highlight.assert_called_once()


if __name__ == "__main__":
    unittest.main()
