# appearance.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Theme colour, AMOLED black and poster card style.

The values live in ``app_prefs`` (page "appearance"). ``install()`` adds one
CSS provider to the display, above ``style.css``, and rewrites it whenever one
of those preferences changes, so open windows restyle immediately. Card sizes
are read by the card widgets when they are built (``card_metrics()``).
"""

import re
from gettext import gettext as _

from . import app_prefs

# (id, label, accent hex, foreground on the accent). "default" keeps the stock
# look and "custom" uses appearance_custom_color, so neither has a fixed hex.
THEMES = (
    ("default", _("Default"), None, None),
    ("custom", _("Custom"), None, None),
    ("white", _("White"), "#F5F5F5", "#111111"),
    ("crimson", _("Crimson"), "#E53935", "#FFFFFF"),
    ("ocean", _("Ocean"), "#1E88E5", "#FFFFFF"),
    ("violet", _("Violet"), "#8E24AA", "#FFFFFF"),
    ("emerald", _("Emerald"), "#43A047", "#FFFFFF"),
    ("amber", _("Amber"), "#FB8C00", "#FFFFFF"),
    ("rose", _("Rose"), "#D81B60", "#FFFFFF"),
)
_THEME_BY_ID = {t[0]: t for t in THEMES}

# Stock accent used by the default theme's swatch and as a Custom fallback.
DEFAULT_ACCENT = "#3584E4"

# (label, px). Balanced is the size cards always had.
WIDTH_PRESETS = (
    (_("Compact"), 104),
    (_("Dense"), 112),
    (_("Standard"), 120),
    (_("Balanced"), 130),
    (_("Comfort"), 140),
    (_("Large"), 150),
    (_("Extra Large"), 180),
)
RADIUS_PRESETS = (
    (_("Sharp"), 0),
    (_("Subtle"), 4),
    (_("Classic"), 8),
    (_("Rounded"), 12),
    (_("Pill"), 16),
)

# Home layout: inset from the window's left/right edges and the gap below
# the hero and below Continue Watching. style.css uses the same 8px for
# .discover-section-header margins and .discover-row-box padding.
EDGE_INSET = 8

# Frosted floating headers (hero_header.py, floating_header.py): blur radius and dark tint.
FROST_BLUR = 8
FROST_TINT = 0.7
# Gap between cards in a Home row; the same as the grid views'
# FlowBox column-spacing (window.blp).
CARD_GAP = 10

# Room under the poster for the title and the year/rating line.
LABELS_HEIGHT = 45
# Landscape cards are wider than portrait ones (same ratio as Nuvio).
LANDSCAPE_WIDTH_SCALE = 180 / 110

APPEARANCE_KEYS = (
    "appearance_theme",
    "appearance_custom_color",
    "appearance_amoled",
    "poster_card_radius",
    "poster_depth_effect",
)
CARD_LAYOUT_KEYS = (
    "poster_card_auto",
    "poster_card_width",
    "poster_landscape",
    "continue_watching_landscape",
    "live_tv_landscape",
    "poster_hide_labels",
)

LIVE_TV_MEDIA_TYPES = frozenset({
    "tv", "channel", "channels", "tvchannel", "tvchannels",
    "live", "livetv", "iptv",
    "music", "radio", "radios", "podcast", "podcasts", "audio",
})

AUTO_MIN_WIDTH = 96
AUTO_MAX_WIDTH = 200

_viewport_width = 0


def set_viewport_width(width):
    """Record the active library viewport width (px) for Auto card sizing.

    Returns ``True`` when the recorded width changes.
    """
    global _viewport_width
    w = max(0, int(width or 0))
    if w == _viewport_width:
        return False
    _viewport_width = w
    return True


def get_viewport_width():
    """Return the last recorded library viewport width (px), or ``0`` if unset."""
    return _viewport_width

_HEX_RE = re.compile(r"^#?([0-9A-Fa-f]{6})$")


def normalize_hex(value):
    """``#RRGGBB`` (upper case) for a 6-digit hex colour, else ``None``."""
    m = _HEX_RE.match(str(value or "").strip())
    return f"#{m.group(1).upper()}" if m else None


def _readable_fg(hex_color):
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    # Relative luminance with sRGB weights; light accents get dark text.
    return "#111111" if (0.2126 * r + 0.7152 * g + 0.0722 * b) > 160 else "#FFFFFF"


def accent():
    """``(bg, fg)`` hex pair for the current theme, or ``None`` for the default."""
    theme = app_prefs.get("appearance_theme")
    if theme == "custom":
        color = normalize_hex(app_prefs.get("appearance_custom_color")) or DEFAULT_ACCENT
        return color, _readable_fg(color)
    entry = _THEME_BY_ID.get(theme)
    if not entry or entry[2] is None:
        return None
    return entry[2], entry[3]


def swatch_color(theme_id):
    """Colour drawn for a theme's swatch in Preferences."""
    if theme_id == "custom":
        return normalize_hex(app_prefs.get("appearance_custom_color")) or DEFAULT_ACCENT
    if theme_id == "default":
        return DEFAULT_ACCENT
    return _THEME_BY_ID[theme_id][2]


def auto_card_metrics(viewport_width=None, target_width=None, landscape=False):
    """Compute ``(card_width, columns)`` so ``columns`` cards fit ``viewport_width`` fully.

    Uses ``target_width`` (defaults to ``poster_card_width``) as the preferred
    portrait width, scaled by ``LANDSCAPE_WIDTH_SCALE`` when ``landscape`` is
    True. Falls back to the scaled target width when ``viewport_width`` is <= 0.
    """
    if target_width is None:
        target_width = app_prefs.get("poster_card_width")
    scaled_target = int(round(target_width * LANDSCAPE_WIDTH_SCALE)) if landscape else int(target_width)
    vp_w = _viewport_width if viewport_width is None else max(0, int(viewport_width or 0))
    if vp_w <= 0:
        return scaled_target, 1

    gap = CARD_GAP
    usable = max(1, vp_w - 2 * EDGE_INSET)
    min_w = int(round(AUTO_MIN_WIDTH * LANDSCAPE_WIDTH_SCALE)) if landscape else AUTO_MIN_WIDTH
    max_w = int(round(AUTO_MAX_WIDTH * LANDSCAPE_WIDTH_SCALE)) if landscape else AUTO_MAX_WIDTH
    min_count = 2 if usable >= (2 * min_w + gap) else 1
    n_lo = max(min_count, (usable + gap) // (scaled_target + gap))
    candidates = []
    for n in (n_lo, n_lo + 1):
        if n < min_count:
            continue
        w = (usable - (n - 1) * gap) // n
        if w >= 1:
            candidates.append((n, w))
    if not candidates:
        w = max(1, (usable - (min_count - 1) * gap) // min_count)
        return w, min_count
    valid = [(n, w) for n, w in candidates if min_w <= w <= max_w]
    pool = valid if valid else candidates
    best_n, best_w = min(pool, key=lambda nw: (abs(nw[1] - scaled_target), -nw[0]))
    return best_w, best_n


def card_metrics(landscape_ok=True, landscape=None, viewport_width=None):
    """Sizes for a poster card.

    Returns ``(card_width, poster_height, card_height, landscape, show_labels)``.
    ``landscape_ok=False`` forces a portrait card; ``landscape`` overrides the
    catalog setting (Continue Watching has its own, see ``cw_card_metrics``).
    """
    if landscape is None:
        landscape = landscape_ok and app_prefs.get("poster_landscape")
    if app_prefs.get("poster_card_auto"):
        width, _cols = auto_card_metrics(viewport_width=viewport_width, landscape=bool(landscape))
    else:
        width = app_prefs.get("poster_card_width")
        if landscape:
            width = int(round(width * LANDSCAPE_WIDTH_SCALE))
    if landscape:
        poster_h = int(round(width * 9 / 16))
    else:
        poster_h = int(round(width * 3 / 2))
    show_labels = not app_prefs.get("poster_hide_labels")
    card_h = poster_h + (LABELS_HEIGHT if show_labels else 0)
    return width, poster_h, card_h, landscape, show_labels


def section_spacing_css():
    """Row and section-header spacing scaled to the card size.

    At the default (Balanced, portrait, labels) this reproduces style.css;
    smaller or wide cards get a shorter row and a tighter header instead of
    the fixed 250px row and 16px gap that left holes between sections.
    """
    width, _poster_h, card_h, _landscape, _labels = card_metrics()
    base_w = (
        card_metrics(landscape_ok=False)[0]
        if app_prefs.get("poster_card_auto")
        else app_prefs.get("poster_card_width")
    )
    scale = max(0.7, min(1.0, base_w / 130))
    title_px = round(18 * scale)
    gap_px = round(16 * scale)
    see_all_px = max(11, round(13 * scale))
    cw_card_h = cw_card_metrics()[2]
    live_card_h = live_tv_card_metrics()[2]
    return (
        f".discover-row-scroll {{ min-height: {card_h + 10}px; }}\n"
        # Continue Watching has its own card shape (landscape switch).
        f".continue-watching-scroll .discover-row-scroll,"
        f" .continue-watching-scroll.discover-row-scroll {{ min-height: {cw_card_h + 10}px; }}\n"
        # Live TV & Radio rows have their own card shape (landscape switch).
        f".live-tv-scroll .discover-row-scroll,"
        f" .live-tv-scroll.discover-row-scroll {{ min-height: {live_card_h + 10}px; }}\n"
        f".discover-section-header {{ margin-top: {gap_px}px; margin-bottom: {round(4 * scale)}px; }}\n"
        ".discover-section-header:first-child,"
        " .discover-section-header.first-section-header { margin-top: 0px; }\n"
        f".discover-section-title {{ font-size: {title_px}px; }}\n"
        f".discover-see-all-btn {{ font-size: {see_all_px}px;"
        f" padding: {round(4 * scale)}px {round(10 * scale)}px; min-height: 0px; }}"
    )


def cw_card_metrics(viewport_width=None):
    """``card_metrics`` for Continue Watching, which has its own landscape switch."""
    return card_metrics(
        landscape=bool(app_prefs.get("continue_watching_landscape")),
        viewport_width=viewport_width,
    )


def is_live_tv_or_radio_type(media_type):
    """Return ``True`` when ``media_type`` is a Live TV, channel, or Radio/audio type."""
    return str(media_type or "").strip().lower() in LIVE_TV_MEDIA_TYPES


def live_tv_card_metrics(viewport_width=None):
    """``card_metrics`` for Live TV and Radio cards, which have their own landscape switch."""
    return card_metrics(
        landscape=bool(app_prefs.get("live_tv_landscape")),
        viewport_width=viewport_width,
    )


def item_card_metrics(item_data=None, media_type=None, viewport_width=None):
    """``card_metrics`` for an item, honoring the Live TV & Radio switch."""
    if media_type is None and isinstance(item_data, dict):
        media_type = item_data.get("type") or item_data.get("media_type")
    if is_live_tv_or_radio_type(media_type):
        return live_tv_card_metrics(viewport_width=viewport_width)
    return card_metrics(viewport_width=viewport_width)


def build_css():
    radius = int(app_prefs.get("poster_card_radius"))
    parts = [
        f".pt-card-poster, .pt-card-sheen {{ border-radius: {radius}px; }}",
        f".home-hero {{ border-radius: {min(radius * 2, 24)}px; }}",
        # Under the header bar the hero runs edge to edge (hero_header.py).
        ".home-hero.full-bleed { border-radius: 0; }",
        # Floating header bars turn to frosted glass once content is
        # under it: GTK's backdrop blur of whatever is beneath, heavily tinted.
        # Here rather than in style.css so it outranks the static stylesheet.
        ".library-topbar.floating.solid, headerbar.floating-header.solid {"
        f" background-color: rgba(0, 0, 0, {FROST_TINT}); background-image: none;"
        f" backdrop-filter: blur({FROST_BLUR}px); }}",
        section_spacing_css(),
    ]

    if app_prefs.get("poster_depth_effect"):
        parts.append(
            ".pt-card-poster { box-shadow: 0 6px 16px rgba(0, 0, 0, 0.45); }\n"
            ".pt-card-sheen {"
            " border-top: 1px solid rgba(255, 255, 255, 0.30);"
            " box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.06);"
            " background-image: linear-gradient(180deg, rgba(255, 255, 255, 0.12) 0%,"
            " rgba(255, 255, 255, 0.03) 35%, rgba(255, 255, 255, 0) 60%); }"
        )

    if app_prefs.get("appearance_amoled"):
        parts.append(
            "@define-color window_bg_color #000000;\n"
            "@define-color headerbar_bg_color #000000;\n"
            "@define-color dialog_bg_color #000000;\n"
            "@define-color popover_bg_color #0A0A0A;\n"
            ":root, window, dialog { --window-bg-color: #000000; --headerbar-bg-color: #000000;"
            " --dialog-bg-color: #000000; --popover-bg-color: rgba(10, 10, 10, 0.98); }\n"
            ".start-page { background: #000000; }"
        )

    pair = accent()
    if pair:
        bg, fg = pair
        parts.append(f"""
:root {{ --accent-bg-color: {bg}; --accent-fg-color: {fg}; --accent-color: {bg}; }}
dialog:not(#playlist) {{ --accent-color: {bg}; }}
.continue-progress-bar progress,
progressbar.loading-line > trough > progress {{ background-color: {bg}; }}
scale highlight {{ background-color: {bg}; }}
scale > trough > fill {{ background-color: hsl(from {bg} h s calc(l + 18%) / 0.6); }}
.pt-card .continue-play-circle:hover,
button.continue-play-btn:hover {{
  background-color: rgb(from {bg} r g b / 0.55); color: {fg};
}}
.ep-card-row.selected,
.stream-card-row.selected {{ background: rgb(from {bg} r g b / 0.16); }}
button.local-nav-btn:checked,
button.category-filter-btn:checked,
button.person-filter-btn:checked {{ background: rgb(from {bg} r g b / 0.30); color: #ffffff; }}
.discover-filter-toggle-btn:checked {{
  background-color: rgb(from {bg} r g b / 0.25); border-color: {bg};
}}
""")
    return "\n".join(parts)


_provider = None
_listening = False


def apply():
    """Rebuild the runtime stylesheet from the current preferences."""
    if _provider is None:
        return
    css = build_css()
    try:
        _provider.load_from_string(css)
    except AttributeError:  # GTK < 4.12
        _provider.load_from_data(css, -1)


def install():
    """Attach the appearance stylesheet to the default display (once)."""
    global _provider, _listening
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, Gtk

    display = Gdk.Display.get_default()
    if display is None:
        return
    if _provider is None:
        _provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(
            display, _provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1
        )
    if not _listening:
        # Card layout keys too: section spacing follows the card size.
        for key in APPEARANCE_KEYS + CARD_LAYOUT_KEYS:
            app_prefs.connect(key, lambda *_a: apply())
        _listening = True
    apply()
