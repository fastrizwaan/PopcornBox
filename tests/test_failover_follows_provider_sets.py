"""Failover stays within the provider sets and recovers signed CDN links.

"Operation Kabul": every IdPlay 1080p Hindi link (cdn.signed.example, sent
with player.example's Referer, which the CDN answers with 429) failed; the
refresh of IdPlay then asked every provider at once, and a 720p link
played.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.modules["mpv"] = MagicMock()

schema_temp_dir = tempfile.TemporaryDirectory()
schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if schema_path.exists():
    dest = Path(schema_temp_dir.name) / "io.github.fastrizwaan.PopcornBox.gschema.xml"
    dest.write_text(schema_path.read_text())
    subprocess.run(["glib-compile-schemas", schema_temp_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = schema_temp_dir.name

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio  # noqa: E402

res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if res_file.exists():
    try:
        Gio.resources_register(Gio.Resource.load(str(res_file)))
    except Exception:
        pass

from src import api  # noqa: E402
from src.window import PopcornBoxWindow as W  # noqa: E402

COPIED_REFERER = {
    "User-Agent": "Mozilla/5.0 Test",
    "Referer": "https://player.example/",
    "Origin": "https://player.example",
}


class Host:
    _try_next_stream_in_queue = W._try_next_stream_in_queue
    _handle_streams_exhausted_or_discover = W._handle_streams_exhausted_or_discover

    def __init__(self, queue):
        self.stream_queue = list(queue)
        self.stream_queue_index = 0
        self.stream_request_id = 7
        self.stream_queue_title = "Operation Kabul"
        self._current_playing_item = {"id": "tt34375721", "type": "movie"}
        self._last_stream_error = "http error 429 too many requests"
        self._play_stream = MagicMock()
        self._start_stream_loading_watchdog = MagicMock()
        self._start_stream_waiting_watchdog = MagicMock()
        self._advance_to_next_stream_in_queue = MagicMock()
        self._handle_all_streams_exhausted = MagicMock()
        self.show_player_loading = MagicMock()
        self._show_toast = MagicMock()
        self._is_page_for_current_item = MagicMock(return_value=True)
        self.details_box = MagicMock()
        self.details_box.get_first_child.return_value = None


def _signed_stream():
    return {
        "url": "https://cdn.signed.example/films/x.mp4?sign=s",
        "is_http": True,
        "headers": dict(COPIED_REFERER),
        "addon_names": ["IdPlay"],
        "_refreshed": True,
    }


class TestSignedCdnRetry(unittest.TestCase):
    def test_failed_signed_link_is_retried_without_its_referer(self):
        st = _signed_stream()
        host = Host([st])
        with patch("src.database.clear_working_stream"):
            host._try_next_stream_in_queue()
        host._play_stream.assert_called_once()
        url = host._play_stream.call_args.args[0]
        headers = host._play_stream.call_args.kwargs["headers"]
        self.assertEqual(url, st["url"])
        self.assertNotIn("Referer", headers)
        self.assertEqual(headers.get("User-Agent"), "Mozilla/5.0 Test")
        self.assertEqual(headers.get("Origin"), "https://player.example")

    def test_retry_without_a_referer_does_not_turn_into_a_browser(self):
        # Asked for as the player before; the CDN refuses a browser (403).
        st = {"url": "https://cdn.example/play/x", "is_http": True, "headers": {"Referer": "https://site.example"},
              "addon_names": ["IdPlay"], "_refreshed": True}
        host = Host([st])
        host._last_stream_error = "http error 403 forbidden"
        with patch("src.database.clear_working_stream"):
            host._try_next_stream_in_queue()
        self.assertEqual(host._play_stream.call_args.kwargs["headers"], {"User-Agent": "libmpv"})

    def test_a_slow_stream_is_not_started_again_with_other_headers(self):
        host = Host([_signed_stream()])
        host._last_stream_error, host._last_stream_cause = "stream timed out after 30s", "timed out"
        with patch("src.database.clear_working_stream"):
            host._try_next_stream_in_queue()
        host._play_stream.assert_not_called()
        host._advance_to_next_stream_in_queue.assert_called_once()

    def test_refused_browser_user_agent_is_retried_with_the_players(self):
        st = {"url": "https://cdn.refusing.example/x.mp4", "is_http": True, "addon_names": ["IdPlay"],
              "_refreshed": True}
        host = Host([st])
        host._last_stream_error = "http error 428 precondition required"
        with patch("src.database.clear_working_stream"):
            host._try_next_stream_in_queue()
        host._play_stream.assert_called_once()
        self.assertEqual(host._play_stream.call_args.kwargs["headers"], {"User-Agent": "libmpv"})
        self.assertEqual(host._player_user_agent_trial, st["url"])  # remembered once it opens
        with patch("src.database.clear_working_stream"):
            host._try_next_stream_in_queue()  # it did not
        self.assertIsNone(host._player_user_agent_trial)
        host._advance_to_next_stream_in_queue.assert_called_once()

    def test_retry_happens_once_per_link(self):
        st = _signed_stream()
        host = Host([st])
        with patch("src.database.clear_working_stream"):
            host._try_next_stream_in_queue()
            host._play_stream.reset_mock()
            host._try_next_stream_in_queue()
        host._play_stream.assert_not_called()
        host._advance_to_next_stream_in_queue.assert_called_once()


class TestExhaustedQueueAsksNextSets(unittest.TestCase):
    def _host_with_page(self, more_started):
        host = Host([])
        page = SimpleNamespace(
            _fetching_streams=False,
            _tier_state={"plan": [["A"], ["B"]], "searched_to": 1},
            has_unsearched_provider_sets=lambda: True,
            search_more_for_player=MagicMock(return_value=more_started),
        )
        host.details_box.get_first_child.return_value = page
        return host, page

    def test_next_provider_sets_are_asked(self):
        host, page = self._host_with_page(more_started=True)
        host._handle_streams_exhausted_or_discover(7)
        page.search_more_for_player.assert_called_once()
        self.assertTrue(host._waiting_for_more_streams)
        host._handle_all_streams_exhausted.assert_not_called()

    def test_every_set_asked_ends_without_asking_everyone(self):
        host, page = self._host_with_page(more_started=False)
        with patch("src.api.get_torrents_streamed") as everyone:
            host._handle_streams_exhausted_or_discover(7)
        everyone.assert_not_called()
        host._handle_all_streams_exhausted.assert_called_once()


class TestRefreshAsksOnlyTheFailedProvider(unittest.TestCase):
    def test_no_search_of_every_provider(self):
        api._REFRESH_RESULT_CACHE.clear()
        with patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch.object(api, "get_torrents", return_value=[]) as get_torrents:
            api.refresh_stream("tt34375721", old_stream=_signed_stream(), provider="IdPlay")
        get_torrents.assert_called_once()
        self.assertEqual(get_torrents.call_args.kwargs.get("provider"), "IdPlay")


if __name__ == "__main__":
    unittest.main()
