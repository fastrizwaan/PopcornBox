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
from .utils import logger

SCHEMA_ID = "io.github.fastrizwaan.PopcornBox"
MIGRATED_FLAG = "gsettings_migrated"

# key -> (type, default). Types follow GVariant: b bool, i int, d float, s str.
SCHEMA = {
    "open-new-windows": ("b", True),
    "normalize-volume": ("b", False),  # up to 4.1; read by volume_normalization
    "volume-normalization": ("s", ""),
    "stereo-effect": ("s", ""),
    "subtitle-font": ("s", "Adwaita Sans SemiBold"),
    "subtitle-scale": ("d", 1.0),
    "subtitle-languages": ("s", ""),
    "audio-languages": ("s", ""),
    "hwdec": ("b", False),
    "save-video-position": ("b", False),
    "subtitle-color": ("s", "#ebebeb"),
    "subtitle-bg": ("b", False),
    "subtitle-bg-color": ("s", "#97000000"),
    "volume": ("i", 100),
    "show-remaining": ("b", False),
    "thumbnail-preview": ("b", False),
    "is-maximized": ("b", False),
    "left-click": ("i", 2),
    "right-click": ("i", 0),
    "auto-play-next": ("b", True),
    "show-skip-segments": ("b", True),
    "stream-provider-timeout": ("d", 30.0),
    "stream-provider-retries": ("d", 1.0),
    "custom-plugin-timeout": ("d", 45.0),
    "hide-adult-content": ("b", False),
    "hide-restricted-content": ("b", False),
    "kids-safe-mode": ("b", False),
    "adults-only-r": ("b", False),
    "adults-only-content": ("b", False),
    "adults-only-18": ("b", False),
    "show-movies-button": ("b", True),
    "show-series-button": ("b", True),
    "show-anime-button": ("b", True),
}

_CAST = {"b": bool, "i": int, "d": float, "s": str}


def db_key(key):
    return key.replace("-", "_")


def _coerce(key, value):
    kind, default = SCHEMA[key]
    if value is None:
        return default
    try:
        if kind == "i":
            return int(round(float(value)))
        if kind == "b" and isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return _CAST[kind](value)
    except (TypeError, ValueError):
        return default


class AppSettings(GObject.Object):
    """GSettings-like access to the settings in the JSON database."""

    __gsignals__ = {
        "changed": (GObject.SignalFlags.RUN_LAST | GObject.SignalFlags.DETAILED, None, (str,)),
    }

    def __init__(self):
        super().__init__()
        # Last value each key was announced with, so reload() only reports
        # keys that really changed underneath (e.g. a backup restore).
        self._known = {}

    # --- reading ---------------------------------------------------------------

    def has_key(self, key):
        return key in SCHEMA

    def list_keys(self):
        return list(SCHEMA)

    def get_value(self, key):
        if key not in SCHEMA:
            raise KeyError(f"Unknown setting: {key}")
        return _coerce(key, database.get_setting(db_key(key), None))

    def get_default(self, key):
        return SCHEMA[key][1]

    get_boolean = get_value
    get_int = get_value
    get_double = get_value
    get_string = get_value

    # --- writing ---------------------------------------------------------------

    def set_value(self, key, value):
        value = _coerce(key, value)
        if self.get_value(key) == value and database.get_setting(db_key(key), None) is not None:
            return True
        database.set_setting(db_key(key), value)
        self._announce(key)
        return True

    set_boolean = set_value
    set_int = set_value
    set_double = set_value
    set_string = set_value

    def reset(self, key):
        self.set_value(key, SCHEMA[key][1])

    def _announce(self, key):
        self._known[key] = self.get_value(key)
        if threading.current_thread() is threading.main_thread():
            self.emit(f"changed::{key}", key)
        else:
            GLib.idle_add(lambda: (self.emit(f"changed::{key}", key), False)[1])

    def reload(self):
        """Announce keys whose stored value changed without going through
        this object (backup restore, database helpers)."""
        for key in SCHEMA:
            value = self.get_value(key)
            if key in self._known and self._known[key] != value:
                self._announce(key)
            else:
                self._known[key] = value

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
