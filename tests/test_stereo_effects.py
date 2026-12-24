"""Stereo effects: the setting and the filter."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import settings_sync, stereo_effects as fx  # noqa: E402


class TestStereoEffects(unittest.TestCase):
    def setUp(self):
        store = {}
        for name, func in (("get_setting", lambda k, d=None: store.get(k, d)), ("set_setting", store.__setitem__)):
            p = patch(f"src.app_settings.database.{name}", side_effect=func)
            p.start()
            self.addCleanup(p.stop)

    def test_off_by_default_and_unknown_names_are_refused(self):
        self.assertEqual(fx.get_effect(), "off")
        fx.set_effect("nonsense")
        self.assertEqual(fx.get_effect(), "off")

    def test_every_effect_reaches_the_player(self):
        self.assertEqual({"off", *fx.GRAPHS}, {effect for effect, _label in fx.EFFECTS})
        for effect, _label in fx.EFFECTS:
            with self.subTest(effect=effect):
                fx.set_effect(effect)
                win = MagicMock(_destroyed=False)
                settings_sync._apply_stereo_effect(win)
                state = win.lookup_action.return_value.set_state.call_args[0][0]
                self.assertEqual(state.get_string(), effect)
                expected = (("af", "remove", fx.LABEL) if effect == "off"
                            else ("af", "add", f"{fx.LABEL}:lavfi=[{fx.GRAPHS[effect]}]"))
                self.assertEqual(win.mpv.command.call_args[0], expected)


if __name__ == "__main__":
    unittest.main()
