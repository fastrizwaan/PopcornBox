# volume_normalization.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Volume normalization levels (the player's audio menu and Preferences).

"light", "dialogue" and "night" are dynamic range compressors: they turn
loud moments down at once and let go within a fraction of a second. In
surround sound the centre channel, which carries a film's dialogue, has a
compressor of its own, so an explosion in the other channels does not duck
it, and it is mixed a little louder. Stereo and mono have no separate centre:
there the whole mix is compressed.

"even" is EBU R128 loudness normalization (loudnorm). It levels the average
loudness over several seconds, for quiet or uneven recordings; after a loud
scene it takes seconds to bring the dialogue back.
"""

from gettext import gettext as _

from .app_settings import settings
from .utils import logger

SETTING = "volume-normalization"
OLD_SETTING = "normalize-volume"  # on/off, up to 4.1: what is now "even"
LABEL = "@popcornbox_norm"

LEVELS = (
    ("off", _("Off")),
    ("light", _("Light")),
    ("dialogue", _("Clear Dialogue")),
    ("night", _("Night Mode")),
    ("even", _("Even Loudness")),
)
_IDS = tuple(level for level, _label in LEVELS)


def _compressor(centre, lfe, threshold, ratio, attack, release, makeup, centre_makeup, limit):
    """Everything is brought to 5.1 (stereo keeps an empty centre), split into
    the centre and the rest, compressed apart, then mixed and peak limited."""
    comp = (f"acompressor=threshold={threshold}:ratio={ratio}:attack={attack}:release={release}"
            ":knee=6:link=maximum:makeup=")
    return (
        "aformat=sample_fmts=fltp:channel_layouts=5.1,asplit[a][b];"
        f"[a]pan=5.1|c0=c0|c1=c1|c2=0*c2|c3={lfe}*c3|c4=c4|c5=c5,{comp}{makeup}[rest];"
        f"[b]pan=5.1|c0=0*c0|c1=0*c1|c2={centre}*c2|c3=0*c3|c4=0*c4|c5=0*c5,{comp}{centre_makeup}[centre];"
        f"[rest][centre]amix=inputs=2:normalize=0,alimiter=limit={limit}:level=false"
    )


GRAPHS = {
    "light": _compressor(1.2, 0.9, 0.08, 2.5, 10, 300, 2, 2, 0.8),
    "dialogue": _compressor(1.5, 0.7, 0.04, 4, 5, 250, 4, 4, 0.7),
    "night": _compressor(1.6, 0.4, 0.025, 8, 3, 200, 5, 6, 0.6),
    "even": "loudnorm=I=-20",
}


def get_level():
    level = settings.get_string(SETTING)
    if level in _IDS:
        return level
    return "even" if settings.get_boolean(OLD_SETTING) else "off"


def set_level(level):
    if level in _IDS:
        settings.set_string(SETTING, level)


def apply(mpv):
    """Put the chosen level's filter on the player (replacing the last one)."""
    graph = GRAPHS.get(get_level())
    try:
        if graph:
            mpv.command("af", "add", f"{LABEL}:lavfi=[{graph}]")
        else:
            mpv.command("af", "remove", LABEL)
    except Exception as e:
        logger.debug(f"Applying volume normalization failed: {e}")


def bind_combo_row(row):
    """Keep a Preferences combo row (one entry per level) and the setting in step."""
    import weakref
    from gi.repository import Gtk

    row.set_model(Gtk.StringList.new([label for _level, label in LEVELS]))
    row.set_selected(_IDS.index(get_level()))
    ref = weakref.ref(row)
    ids = []

    def on_setting(*_a):
        target = ref()
        if target is None:
            while ids:
                settings.disconnect(ids.pop())
            return
        target.set_selected(_IDS.index(get_level()))

    def on_selected(target, _pspec):
        index = target.get_selected()
        if index < len(_IDS) and _IDS[index] != get_level():
            set_level(_IDS[index])

    ids.append(settings.connect(f"changed::{SETTING}", on_setting))
    row.connect("notify::selected", on_selected)
