# stereo_effects.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stereo effects (the player's audio menu).

"Extra Stereo" is the effect of that name music players have long had: what
differs between left and right is made louder, what both share stays as it is.
Sound that is the same on both sides, mono, is not changed by it. The effects
work on two channels: surround sound is mixed down to stereo first.
"""

from gettext import gettext as _

from .app_settings import settings
from .utils import logger

SETTING = "stereo-effect"
LABEL = "@popcornbox_stereo"

EFFECTS = (
    ("off", _("Off")),
    ("extra-light", _("Extra Stereo (Light)")),
    ("extra", _("Extra Stereo")),
    ("extra-strong", _("Extra Stereo (Strong)")),
    ("wide", _("Wide Stereo")),
    ("crisp", _("Crystalizer")),
    ("headphones", _("Headphone Crossfeed")),
)
_IDS = tuple(effect for effect, _label in EFFECTS)


def _graph(effect):
    # The effects make peaks higher: the limiter keeps them from crackling.
    return f"aformat=sample_fmts=fltp:channel_layouts=stereo,{effect},alimiter=limit=0.95:level=false"


GRAPHS = {
    "extra-light": _graph("extrastereo=m=1.6:c=0"),
    "extra": _graph("extrastereo=m=2.5:c=0"),
    "extra-strong": _graph("extrastereo=m=4:c=0"),
    "wide": _graph("stereowiden=delay=20:feedback=0.3:crossfeed=0.3:drymix=0.8,volume=1.7"),
    "crisp": _graph("crystalizer=i=2:c=0"),
    "headphones": _graph("crossfeed=strength=0.4"),
}


def get_effect():
    effect = settings.get_string(SETTING)
    return effect if effect in _IDS else "off"


def set_effect(effect):
    if effect in _IDS:
        settings.set_string(SETTING, effect)


def apply(mpv):
    """Put the chosen effect's filter on the player (replacing the last one)."""
    graph = GRAPHS.get(get_effect())
    try:
        if graph:
            mpv.command("af", "add", f"{LABEL}:lavfi=[{graph}]")
        else:
            mpv.command("af", "remove", LABEL)
    except Exception as e:
        logger.debug(f"Applying a stereo effect failed: {e}")
