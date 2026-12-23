"""The Language, Country and Network lists open with the user's own."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk

from src import database, preferred_order


def _user(audio, region="IN", locale_region="US", default="en"):
    patches = (patch("src.media_languages.get_user_preferred_audio_languages", return_value=audio),
               patch("src.media_languages.default_audio_languages", return_value=default),
               patch("src.tmdb_helper.get_user_country_code", return_value=region),
               patch("src.i18n.locale_region", return_value=locale_region))
    for p in patches:
        p.start()
    return lambda: [p.stop() for p in patches]


class TestPreferredOrder(unittest.TestCase):
    def _as(self, *args, **kwargs):
        self.addCleanup(_user(*args, **kwargs))

    def test_languages_in_the_users_order_however_written(self):
        for audio in ("hi, en", "hin;eng", "Hindi, English", "hi-IN, en_US"):
            with self.subTest(audio=audio):
                stop = _user(audio)
                try:
                    self.assertEqual(preferred_order.languages(), ("hi", "en"))
                    self.assertEqual(database.get_available_languages()[:2], ["Hindi", "English"])
                finally:
                    stop()

    def test_locale_when_no_audio_language_is_set(self):
        self._as("", default="ru, en")
        self.assertEqual(database.get_available_languages()[:2], ["Russian", "English"])

    def test_countries_of_languages_then_region_and_locale(self):
        for audio, top in (("ru, zh", ["Russia", "China", "Taiwan", "Hong Kong", "India", "United States"]),
                           ("hi, en", ["India", "United States", "United Kingdom"]),
                           ("en,hi", ["United States", "United Kingdom", "India"])):
            with self.subTest(audio=audio):
                stop = _user(audio)
                try:
                    names = database.get_available_countries()
                finally:
                    stop()
                self.assertEqual(names[:len(top)], top)
                self.assertEqual(len(names), len(set(names)))

    def test_all_stays_on_top_and_the_rest_keeps_its_order(self):
        self._as("hi")
        self.assertEqual(preferred_order.languages_first(["All Languages", "Tamil", "Hindi", "Arabic"]),
                         ["All Languages", "Hindi", "Tamil", "Arabic"])

    def test_open_lists_follow_a_new_preference(self):
        from src.window_discover_dropdowns import DiscoverDropdownsMixin as Page
        self._as("hi, en")
        win = MagicMock(language_dropdown=Gtk.DropDown(), country_dropdown=None, _syncing_discover_toolbar=False)
        win._restore_dropdown_selection = lambda *a: Page._restore_dropdown_selection(win, *a)
        win._discover_language_items = ["Language", "English", "Tamil", "Hindi"]
        win.language_dropdown.set_model(Gtk.StringList.new(win._discover_language_items))
        win.language_dropdown.set_selected(2)
        Page._refresh_preferred_order(win)
        self.assertEqual(win._discover_language_items, ["Language", "Hindi", "English", "Tamil"])
        self.assertEqual(win.language_dropdown.get_selected_item().get_string(), "Tamil")
        win._refresh_network_names.assert_called_once()
        win._discover_language_items = ["Language", *database.get_available_languages()]
        self.addCleanup(_user("ru, zh"))
        Page._refresh_preferred_order(win)
        # Hindi is back in its place among the others.
        self.assertEqual(win._discover_language_items[1:5], ["Russian", "Chinese", "English", "Arabic"])
        self.assertFalse(win._syncing_discover_toolbar)


if __name__ == "__main__":
    unittest.main()
