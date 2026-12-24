# grid_shapes.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""One card shape per grid.

Live TV and radio cards have their own landscape switch, which suits their
rows and all-channel grids. A grid (Gtk.FlowBox) lines its children up in
columns as wide as its widest card, though: wide channel cards among
portrait posters left every poster in a cell almost twice its width. So in
a grid that mixes them, channel cards take the ordinary card shape.
"""

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from . import appearance


def _cards(flowbox):
    child = flowbox.get_first_child()
    while child is not None:
        card = child.get_child() if isinstance(child, Gtk.FlowBoxChild) else child
        if card is not None and hasattr(card, "apply_card_appearance") and isinstance(getattr(card, "movie_data", None), dict):
            yield card
        child = child.get_next_sibling()


def is_live_card(card):
    data = getattr(card, "movie_data", None) or {}
    return appearance.is_live_tv_or_radio_type(data.get("type") or data.get("media_type"))


def is_mixed(cards):
    """Live TV/radio cards together with other cards."""
    has_live = has_other = False
    for card in cards:
        if getattr(card, "_is_cw_card", False):
            continue
        if is_live_card(card):
            has_live = True
        else:
            has_other = True
        if has_live and has_other:
            return True
    return False


def set_shape(flowbox, live=False):
    """Every card of ``flowbox``, whatever its kind, gets one shape chosen
    before any is loaded: the live TV card's (``live``) or the poster card's.
    One that changed with what was loaded so far kept shifting."""
    flowbox._fixed_shape = "live" if live else "poster"


def is_live_selection(media_type, catalogs):
    """Whether a grid of ``media_type`` filled from ``catalogs`` can hold
    nothing but live TV and radio."""
    if appearance.is_live_tv_or_radio_type(media_type):
        return True
    return bool(catalogs) and all(
        appearance.is_live_tv_or_radio_type(cat.get("media_type")) for cat in catalogs)


def fixed_metrics(flowbox, card_metrics=None, live_metrics=None):
    """The metrics set_shape() gave every card of ``flowbox``, or None."""
    shape = getattr(flowbox, "_fixed_shape", None)
    if shape == "live":
        return live_metrics or appearance.live_tv_card_metrics()
    if shape == "poster":
        return card_metrics or appearance.card_metrics()
    return None


def adopt(flowbox, card):
    """Shape ``card`` for ``flowbox`` before it is put there."""
    metrics = fixed_metrics(flowbox)
    if metrics is not None and tuple(getattr(card, "_shape_metrics", ())) != tuple(metrics):
        card.apply_card_appearance(metrics)


def live_metrics_for(flowbox, card_metrics=None, live_metrics=None):
    """The metrics the live TV/radio cards of ``flowbox`` should use."""
    fixed = fixed_metrics(flowbox, card_metrics, live_metrics)
    if fixed is not None:
        return fixed
    if is_mixed(_cards(flowbox)):
        return card_metrics or appearance.card_metrics()
    return live_metrics or appearance.live_tv_card_metrics()


def unify(flowbox):
    """Give the live TV/radio cards of ``flowbox`` the grid's shape."""
    cards = list(_cards(flowbox))
    if not any(is_live_card(card) for card in cards):
        return
    target = live_metrics_for(flowbox)
    for card in cards:
        if is_live_card(card) and getattr(card, "_shape_metrics", None) != target:
            card.apply_card_appearance(target)


def queue(flowbox):
    """unify() once the current batch of cards is in."""
    if getattr(flowbox, "_shape_idle", 0):
        return

    def run():
        flowbox._shape_idle = 0
        unify(flowbox)
        return GLib.SOURCE_REMOVE

    flowbox._shape_idle = GLib.idle_add(run)


def watch_card(card):
    """Check the grid a card goes into: once the code that built it has
    appended it (an idle), and whenever it is mapped (a card added later,
    or a grid shown again). Coalesced per grid by queue().

    Not notify::parent: a Python handler there, run while GtkFlowBoxChild
    is still taking the card, crashed GTK."""

    def find(*_args):
        flowbox = card.get_ancestor(Gtk.FlowBox)
        if flowbox is not None:
            queue(flowbox)
        return GLib.SOURCE_REMOVE

    GLib.idle_add(find)
    card.connect("map", find)
