import unittest
from unittest import mock

from src import app_prefs, appearance


def _css(radius):
    values = {"appearance_blur": True, "appearance_blur_radius": radius}
    with mock.patch.object(app_prefs, "get", side_effect=lambda k: values[k]):
        return appearance.blur_css()


def _rule(css, selector):
    return next(line for line in css.splitlines() if line.startswith(selector))


class BlurCssTests(unittest.TestCase):
    def test_compositor_surfaces_never_drop_below_threshold(self):
        # Below blur(10px) GTK 4.24 does not ask the compositor to blur, and
        # the window and menus showed the desktop unblurred.
        css = _css(4)
        self.assertIn("blur(10px)", _rule(css, "window.see-through"))
        self.assertIn("blur(10px)", _rule(css, "popover > contents, tooltip.background"))

    def test_in_app_widgets_follow_the_preference(self):
        css = _css(4)
        self.assertIn("blur(4px)", _rule(css, "toast"))
        self.assertIn("blur(4px)", _rule(css, ".continue-play-circle"))
        self.assertIn("blur(25px)", _rule(_css(25), "window.see-through"))
