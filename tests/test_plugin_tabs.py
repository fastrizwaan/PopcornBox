"""The plugin page's tabs: Stremio Addons, Nuvio Plugins, CloudStream, Custom."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from src import cloudstream  # noqa: E402
from src.window_cloudstream import CloudStreamMixin  # noqa: E402


@unittest.skipUnless(Gtk.init_check(), "needs a display")
class TestPluginTabs(unittest.TestCase):
    def test_custom_comes_after_cloudstream(self):
        win = CloudStreamMixin()
        stack = win.plugins_sub_stack = Adw.ViewStack()
        custom = Gtk.Box()
        stack.add_titled_with_icon(Gtk.Box(), "addons", "Stremio Addons", "a")
        stack.add_titled_with_icon(Gtk.Box(), "nuvio", "Nuvio Plugins", "b")
        stack.add_titled_with_icon(custom, "custom", "Custom", "c")
        with patch.object(cloudstream, "get_installed", return_value=[]), \
                patch.object(cloudstream, "add_providers_listener"), \
                patch.object(cloudstream, "add_rows_listener"):
            win._setup_cloudstream_page()
        pages = stack.get_pages()
        tabs = [(p.get_name(), p.get_title()) for p in (pages.get_item(i) for i in range(pages.get_n_items()))]
        self.assertEqual(tabs, [("addons", "Stremio Addons"), ("nuvio", "Nuvio Plugins"),
                                ("cloudstream", "CloudStream"), ("custom", "Custom")])
        self.assertIs(stack.get_child_by_name("custom"), custom)
        self.assertEqual(stack.get_page(custom).get_icon_name(), "c")
        self.assertEqual(stack.get_visible_child_name(), "addons")


if __name__ == "__main__":
    unittest.main()
