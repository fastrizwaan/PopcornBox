# settings_store.py
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""The player and interface settings kept in the JSON database.

app_settings adds GTK's change signals and widget bindings; this part also
runs without GTK."""

from . import database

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


class SettingsStore:
    """GSettings-like reading and writing of the settings in the database."""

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

    def reload(self):
        """Announce keys whose stored value changed without going through
        this object (backup restore, database helpers)."""
        for key in SCHEMA:
            value = self.get_value(key)
            if key in self._known and self._known[key] != value:
                self._announce(key)
            else:
                self._known[key] = value


settings = SettingsStore()
