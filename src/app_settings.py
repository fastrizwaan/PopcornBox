# app_settings.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Player and UI settings, stored in the JSON database with every other
setting.

They used to live in GSettings, a second store: backups left them out, and
the 18+/Kids switches had to be mirrored into the database for the content
filters. ``settings`` keeps the GSettings calls the code already makes
(``get_boolean``, ``set_string``, ``bind``, ``connect("changed::key")``,
``reset``), so callers did not change. Values saved in GSettings are copied
over once by ``migrate_from_gsettings``.

Keys are stored under their name with "-" replaced by "_" (``volume``,
``hide_adult_content``, ...), the names backups already use.
"""

import threading
import weakref

from gi.repository import GLib, GObject

from . import database
from .settings_store import MIGRATED_FLAG, SCHEMA, SettingsStore, _coerce, db_key
from .utils import logger

SCHEMA_ID = "io.github.fastrizwaan.PopcornBox"


class AppSettings(SettingsStore, GObject.Object):
    """SettingsStore with GObject's "changed" signal and widget bindings."""

    __gsignals__ = {
        "changed": (GObject.SignalFlags.RUN_LAST | GObject.SignalFlags.DETAILED, None, (str,)),
    }

    def _announce(self, key):
        self._known[key] = self.get_value(key)
        if threading.current_thread() is threading.main_thread():
            self.emit(f"changed::{key}", key)
        else:
            GLib.idle_add(lambda: (self.emit(f"changed::{key}", key), False)[1])

    # --- widget binding -------------------------------------------------------

    def bind(self, key, widget, prop, _flags=None):
        """Two-way bind ``key`` to ``widget.prop``, like Gio.Settings.bind.
        The binding ends when the widget goes away."""
        if key not in SCHEMA:
            raise KeyError(f"Unknown setting: {key}")
        state = {"updating": False}
        widget_ref = weakref.ref(widget)

        def to_widget(*_a):
            w = widget_ref()
            if w is None:
                self._drop_binding(state)
                return
            value = self.get_value(key)
            if w.get_property(prop) != value:
                state["updating"] = True
                try:
                    w.set_property(prop, value)
                finally:
                    state["updating"] = False

        def from_widget(w, _pspec):
            if not state["updating"]:
                self.set_value(key, w.get_property(prop))

        to_widget()
        state["settings_id"] = self.connect(f"changed::{key}", to_widget)
        widget.connect(f"notify::{prop}", from_widget)
        try:
            widget.connect("destroy", lambda *_a: self._drop_binding(state))
        except TypeError:
            pass

    def _drop_binding(self, state):
        cid = state.pop("settings_id", None)
        if cid:
            try:
                self.disconnect(cid)
            except Exception:
                pass


settings = AppSettings()


def migrate_from_gsettings():
    """Copy values the user set in GSettings into the database, once."""
    if database.get_setting(MIGRATED_FLAG, False):
        return
    values = {}
    try:
        from gi.repository import Gio
        source = Gio.SettingsSchemaSource.get_default()
        schema = source.lookup(SCHEMA_ID, True) if source else None
        if schema is not None:
            gsettings = Gio.Settings.new(SCHEMA_ID)
            for key in SCHEMA:
                if not schema.has_key(key):
                    continue
                user_value = gsettings.get_user_value(key)
                if user_value is not None:
                    values[db_key(key)] = _coerce(key, user_value.unpack())
    except Exception as e:
        logger.warning(f"Reading old GSettings values failed: {e}")
    values[MIGRATED_FLAG] = True
    database.set_settings_batch(values)
    if len(values) > 1:
        logger.info(f"Moved {len(values) - 1} settings from GSettings to the database")
