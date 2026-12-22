import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from src.filter_overflow import FilterOverflowBox, fitting_count


class TestFittingCount(unittest.TestCase):
    def test_everything_fits(self):
        self.assertEqual(fitting_count([50, 50, 50], 200, 6, (20, 30)), 3)

    def test_overflow_keeps_room_for_the_menu_button(self):
        # 180 - 20 pinned - 30 menu - 6: 124 left, two items of 50 (+6 each).
        self.assertEqual(fitting_count([50, 50, 50], 180, 6, (20, 30)), 2)
        self.assertEqual(fitting_count([50, 50, 50], 60, 6, (20, 30)), 0)


class TestFilterOverflowBox(unittest.TestCase):
    def setUp(self):
        self.row = FilterOverflowBox(spacing=6)
        self.items = [Gtk.DropDown.new_from_strings([f"Filter {i}"]) for i in range(4)]
        for item in self.items:
            self.row.add_item(item)
        self.trailing = Gtk.Button(icon_name="view-grid-symbolic")
        self.row.add_trailing(self.trailing)

    def test_items_start_in_the_row(self):
        self.assertEqual(self.row.overflow_items, [])
        for item in self.items:
            self.assertIs(item.get_parent(), self.row.group)
        self.assertTrue(self.row.group.has_css_class("linked"))

    def test_cut_moves_the_tail_into_the_menu_and_back_in_order(self):
        self.row.apply_cut(1)
        self.assertEqual(self.row.overflow_items, self.items[1:])
        self.assertTrue(self.row.more_button.get_child_visible())
        menu = self.items[1].get_parent()
        self.assertIsNot(menu, self.row.group)
        order = []
        child = menu.get_first_child()
        while child is not None:
            order.append(child)
            child = child.get_next_sibling()
        self.assertEqual(order, self.items[1:])

        self.row.apply_cut(4)
        self.assertEqual(self.row.overflow_items, [])
        self.assertFalse(self.row.more_button.get_child_visible())
        order = []
        child = self.row.group.get_first_child()
        while child is not None:
            order.append(child)
            child = child.get_next_sibling()
        self.assertEqual(order, self.items)

    def test_natural_width_does_not_depend_on_placement(self):
        before = self.row.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        self.row.apply_cut(0)
        self.assertEqual(self.row.measure(Gtk.Orientation.HORIZONTAL, -1)[1], before)

    def test_items_stay_compact_and_centred_when_some_overflow(self):
        """Room too small for the next filter widened the others."""
        window = Gtk.Window(child=self.row)
        self.addCleanup(window.destroy)
        window.realize()
        natural = self.row.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        for width in (natural - 5, natural + 60):
            height = self.row.measure(Gtk.Orientation.VERTICAL, -1)[1]
            self.row.apply_cut(self.row._wanted_cut(width))
            self.row.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.row.allocate(width, height, -1, None)
            shown = [w for w in self.items if w not in self.row.overflow_items]
            self.assertEqual(len(shown) < 4, width < natural)
            for item in shown:
                bounds = item.compute_bounds(self.row)[1]
                self.assertAlmostEqual(
                    bounds.get_width(), item.measure(Gtk.Orientation.HORIZONTAL, -1)[1], delta=1)
            left = shown[0].compute_bounds(self.row)[1].get_x()
            end = self.trailing.compute_bounds(self.row)[1]
            right = width - end.get_x() - end.get_width()
            self.assertGreater(left, 0)
            self.assertAlmostEqual(left, right, delta=2)

    def test_hidden_items_in_the_menu_do_not_show_the_button(self):
        self.row.apply_cut(3)
        self.items[3].set_visible(False)
        self.row.apply_cut(3)
        self.assertFalse(self.row.more_button.get_child_visible())


if __name__ == "__main__":
    unittest.main()
