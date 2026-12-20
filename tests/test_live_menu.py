"""Menus and the Streams popover follow new data while they are open."""
import sys
import unittest
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Gio, GLib, Gtk  # noqa: E402

from src import streams_dialog  # noqa: E402
from src.live_menu import sync_menu  # noqa: E402


def build(spec):
    """[label | (label or None, [children], "section" | "submenu")] -> Gio.Menu"""
    menu = Gio.Menu()
    for entry in spec:
        if isinstance(entry, str):
            item = Gio.MenuItem.new(entry, None)
            item.set_action_and_target_value("win.pick", GLib.Variant("s", entry))
            menu.append_item(item)
        else:
            label, children, kind = entry
            getattr(menu, f"append_{kind}")(label, build(children))
    return menu


def read(menu):
    out = []
    for i in range(menu.get_n_items()):
        label = menu.get_item_attribute_value(i, "label")
        label = label.get_string() if label else None
        for kind in ("section", "submenu"):
            link = menu.get_item_link(i, kind)
            if link is not None:
                out.append((label, read(link), kind))
                break
        else:
            out.append(label)
    return out


class TestSyncMenu(unittest.TestCase):
    def check(self, old, new):
        live = build(old)
        sync_menu(live, build(new))
        self.assertEqual(read(live), new)

    def test_ends_up_like_the_new_menu(self):
        cases = [
            [],
            ["None"],
            ["None", "English", "Hindi"],
            ["English", "Hindi", "None"],
            [(None, ["Add"], "section"), (None, ["None"], "section")],
            [(None, ["Add"], "section"), (None, ["None", "English", ("Other", ["French"], "submenu")], "section")],
            [(None, ["Add"], "section"), (None, ["None", ("Other", ["French", "German"], "submenu")], "section")],
        ]
        for old in cases:
            for new in cases:
                with self.subTest(old=old, new=new):
                    self.check(old, new)

    def test_only_what_differs_changes(self):
        live = build([(None, ["Add"], "section"), (None, ["None"], "section")])
        changes = []
        live.connect("items-changed", lambda *a: changes.append("top"))
        live.get_item_link(0, "section").connect("items-changed", lambda *a: changes.append("actions"))
        live.get_item_link(1, "section").connect(
            "items-changed", lambda _m, *a: changes.append(a))
        sync_menu(live, build([(None, ["Add"], "section"), (None, ["None", "English"], "section")]))
        self.assertEqual(changes, [(1, 0, 1)])


@unittest.skipUnless(Gtk.init_check(), "needs a display")
class TestStreamsPopoverUpdate(unittest.TestCase):
    def rows(self, pop):
        out, i = [], 0
        while (row := pop._list.get_row_at_index(i)) is not None:
            out.append(row.stream_index)
            i += 1
        return out

    def test_new_streams_keep_the_chosen_filter(self):
        a = {"title": "A 720p", "quality": "720p", "url": "http://x/a", "is_http": True, "addon_name": "One"}
        b = {"title": "B 1080p", "quality": "1080p", "url": "http://x/b", "is_http": True, "addon_name": "Two"}
        c = {"title": "C 720p", "quality": "720p", "url": "http://x/c", "is_http": True, "addon_name": "One"}
        picked = []
        pop = streams_dialog.StreamsPopover([a], 0, lambda s, i: picked.append(s[i]), view={"quality": "720p"})
        self.assertEqual(self.rows(pop), [0])
        pop.update_streams([b, a, c], 1)
        self.assertEqual(pop._selected_filters()[1], "720p")
        self.assertEqual(self.rows(pop), [1, 2])
        pop._on_row_activated(None, pop._list.get_row_at_index(1))
        self.assertEqual(picked, [c])


if __name__ == "__main__":
    unittest.main()
