# main_thread.py
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Hands callbacks from worker threads to the thread the user interface runs on.

The engine modules (catalogs, search, streams, plugins) also run without GTK:
on Android, or behind engine_server. They call post() instead of
GLib.idle_add, and whoever hosts the engine says where callbacks go."""

import logging

logger = logging.getLogger("PopcornBox.MainThread")

_dispatcher = None


def set_dispatcher(dispatcher):
    """Use dispatcher(callback, *args) for every later post(); None for the default."""
    global _dispatcher
    _dispatcher = dispatcher


def post(callback, *args):
    """Run callback(*args) on the interface's thread: through the dispatcher
    if one is set, else GLib's main loop, else (no GLib) right here."""
    if _dispatcher is not None:
        _dispatcher(callback, *args)
        return
    try:
        from gi.repository import GLib
    except ImportError:
        try:
            callback(*args)
        except Exception:
            logger.exception("Callback failed")
        return
    GLib.idle_add(callback, *args)


def on_main_loop() -> bool:
    """Whether the caller runs inside GLib's main loop, and so must not wait."""
    try:
        from gi.repository import GLib
    except ImportError:
        return False
    return GLib.main_depth() > 0
