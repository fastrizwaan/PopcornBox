"""Volume normalization levels: the setting, its old on/off form, the filter."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from src import settings_sync, volume_normalization as vn  # noqa: E402
from src.app_settings import settings  # noqa: E402


class TestVolumeNormalization(unittest.TestCase):
    def setUp(self):
        self.store = {}
        for name, func in (("get_setting", lambda k, d=None: self.store.get(k, d)),
                           ("set_setting", self.store.__setitem__)):
            p = patch(f"src.app_settings.database.{name}", side_effect=func)
            p.start()
            self.addCleanup(p.stop)

    def test_off_by_default_and_old_switch_means_even(self):
        self.assertEqual(vn.get_level(), "off")
        self.store["normalize_volume"] = True
        self.assertEqual(vn.get_level(), "even")
        vn.set_level("off")
        self.assertEqual(vn.get_level(), "off")
        vn.set_level("nonsense")
        self.assertEqual(vn.get_level(), "off")

    def test_every_level_reaches_the_player(self):
        for level, _label in vn.LEVELS:
            with self.subTest(level=level):
                vn.set_level(level)
                win = MagicMock(_destroyed=False)
                settings_sync._apply_normalize(win)
                state = win.lookup_action.return_value.set_state.call_args[0][0]
                self.assertEqual(state.get_string(), level)
                args = win.mpv.command.call_args[0]
                if level == "off":
                    self.assertEqual(args, ("af", "remove", vn.LABEL))
                else:
                    self.assertEqual(args, ("af", "add", f"{vn.LABEL}:lavfi=[{vn.GRAPHS[level]}]"))

    @unittest.skipUnless(Gtk.init_check(), "needs a display")
    def test_preferences_row(self):
        row = Adw.ComboRow()
        vn.bind_combo_row(row)
        self.assertEqual(row.get_selected_item().get_string(), "Off")
        row.set_selected(2)
        self.assertEqual(vn.get_level(), "dialogue")
        vn.set_level("night")  # from the player's menu
        self.assertEqual(row.get_selected_item().get_string(), "Night Mode")


if __name__ == "__main__":
    unittest.main()
