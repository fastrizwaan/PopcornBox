# live_menu.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Update a menu button's menu, also while it is popped up.

Giving an open MenuButton a new model closes or blanks its popover, but GTK
follows changes inside the model it already has. An open menu is therefore
edited in place, touching only the items that differ, so the rest (and an
open submenu) stays as it is.
"""

from gi.repository import Gio

_LINKS = (Gio.MENU_LINK_SECTION, Gio.MENU_LINK_SUBMENU)


def _attributes(model, index):
    attrs = {}
    it = model.iterate_item_attributes(index)
    while it.next():
        attrs[it.get_name()] = it.get_value().print_(True)
    return attrs


def _links(model, index):
    return {name: link for name in _LINKS
            if (link := model.get_item_link(index, name)) is not None}


def _same_entry(old, i, new, j):
    """The same item, whatever its section or submenu now contains."""
    if _attributes(old, i) != _attributes(new, j):
        return False
    old_links, new_links = _links(old, i), _links(new, j)
    return (old_links.keys() == new_links.keys()
            and all(isinstance(link, Gio.Menu) for link in old_links.values()))


def sync_menu(live, new):
    """Make the Gio.Menu ``live`` read like ``new``, changing only what differs."""
    n_old, n_new = live.get_n_items(), new.get_n_items()
    head = 0
    while head < min(n_old, n_new) and _same_entry(live, head, new, head):
        head += 1
    tail = 0
    while (tail < min(n_old, n_new) - head
           and _same_entry(live, n_old - 1 - tail, new, n_new - 1 - tail)):
        tail += 1

    kept = [(i, i) for i in range(head)]
    kept += [(n_old - 1 - t, n_new - 1 - t) for t in range(tail)]
    for i, j in kept:
        new_links = _links(new, j)
        for name, link in _links(live, i).items():
            if link is not new_links[name]:
                sync_menu(link, new_links[name])

    for _ in range(n_old - head - tail):
        live.remove(head)
    for j in range(head, n_new - tail):
        live.insert_item(j, Gio.MenuItem.new_from_model(new, j))


def update_menu_button(button, model):
    """Show ``model`` on ``button`` now, even while its menu is open.
    Returns the model the button ends up with."""
    if button.get_active():
        live = button.get_menu_model()
        if isinstance(live, Gio.Menu):
            if live is not model:
                sync_menu(live, model)
            return live
    button.set_menu_model(model)
    return model
