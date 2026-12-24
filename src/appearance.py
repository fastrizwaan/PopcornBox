# appearance.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Theme colour, AMOLED black and poster card style.

The values live in ``app_prefs`` (page "appearance"). ``install()`` adds one
CSS provider to the display, above ``style.css``, and rewrites it whenever one
of those preferences changes, so open windows restyle immediately. Card sizes
are read by the card widgets when they are built (``card_metrics()``).
"""

import functools
import math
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
    (_("Huge"), 200),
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

# Frosted floating headers (hero_header.py, floating_header.py): opacity of
# the window colour behind them. The blur radius is appearance_blur_radius.
FROST_TINT = 0.7
# Header tint with blur effects off: denser, so busy artwork does not show
# through sharp behind the title and buttons.
FROST_TINT_NO_BLUR = 0.9
# Entries (search) in the floating bars: solid, the window colour lifted this
# far toward white, so posters and artwork never show through the text.
ENTRY_LIFT = "10%"
# Menus (popovers), dialogs and see-through pages with blur effects on: the
# theme's own colour at this opacity, so the blur behind shows through.
BLUR_POPOVER_ALPHA = 0.78
BLUR_DIALOG_ALPHA = 0.8
# Smallest CSS blur GTK 4.24 asks the compositor for (see blur_css).
COMPOSITOR_BLUR_MIN_PX = 10
# A picture inside a dialog: soft enough that text over it reads easily.
ARTWORK_BLUR_MIN_PX = 24
# Window on see-through pages (window_backdrop.py): opaque enough for text
# over a bright wallpaper, clear enough to show the blurred desktop.
SEE_THROUGH_ALPHA = 0.66

# PopcornBox's own near-black palette. Only with blur effects on: blur off
# means the standard GNOME (dark) colours.
DARK_PALETTE_CSS = """
@define-color window_bg_color rgb(5, 5, 6);
@define-color window_fg_color #e5e5e5;
@define-color headerbar_bg_color rgb(5, 5, 6);
@define-color card_bg_color rgba(60, 60, 62, 0.66);
@define-color popover_bg_color rgba(25, 25, 27, 0.975);
@define-color dialog_bg_color rgb(5, 5, 6);
window {
  --window-bg-color: rgb(5, 5, 6);
  --window-fg-color: #e5e5e5;
  --headerbar-bg-color: rgb(5, 5, 6);
  --card-bg-color: rgba(60, 60, 62, 0.66);
  --popover-bg-color: rgba(25, 25, 27, 0.975);
  --popover-fg-color: #e5e5e5;
  --dialog-bg-color: rgb(5, 5, 6);
}"""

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
    "appearance_blur",
    "appearance_blur_radius",
    "poster_card_radius",
    "poster_depth_effect",
    "poster_hover_effect",
)
CARD_LAYOUT_KEYS = (
    "poster_card_auto",
    "poster_card_width",
    "poster_landscape",
    "continue_watching_landscape",
    "live_tv_landscape",
    "poster_labels_movie",
    "poster_labels_series",
    "poster_labels_anime",
    "poster_labels_live",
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


# Auto mode: how far a preset's cards may drift from its target (as a ratio)
# and how much drift is worth paying to avoid matching a neighbouring preset.
AUTO_PRESET_STRETCH = 1.3
AUTO_DUPLICATE_PENALTY = 0.12


def _auto_pick(usable, scaled_target, min_w, max_w, gap):
    """``(card_width, columns)`` nearest ``scaled_target`` that fills ``usable``."""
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


@functools.lru_cache(maxsize=64)
def _auto_preset_columns(usable, targets, min_w, gap):
    """Column count for each preset target (ascending) in one ``usable`` width.

    Each preset gets the count whose card width is nearest its own target,
    bigger presets never get smaller cards, and two presets share a size only
    when telling them apart would cost more than ``AUTO_DUPLICATE_PENALTY``.
    Without this, close presets (Extra Large and Huge) often rounded to the
    same column count and looked identical.
    """
    max_n = max(1, (usable + gap) // (min_w + gap))
    min_count = 2 if usable >= (2 * min_w + gap) else 1
    counts = range(min_count, max(min_count, max_n) + 1)
    width = {n: (usable - (n - 1) * gap) // n for n in counts}
    limit = math.log(AUTO_PRESET_STRETCH)

    def cost(target, n):
        w = width[n]
        if w < 1:
            return 1e6
        err = abs(math.log(w / target))
        return err + (10 if err > limit or w < min_w else 0)

    # best[n] = (total cost, chosen counts) with the latest preset on n columns.
    best = {n: (cost(targets[0], n), (n,)) for n in counts}
    for target in targets[1:]:
        nxt = {}
        for n in counts:
            options = []
            for prev, (total, path) in best.items():
                if n > prev:
                    continue  # more columns would mean smaller cards
                options.append((total + (AUTO_DUPLICATE_PENALTY if n == prev else 0), path))
            if options:
                total, path = min(options)
                nxt[n] = (total + cost(target, n), path + (n,))
        best = nxt
    _total, path = min(best.values())
    return tuple((width[n], n) for n in path)


def auto_card_metrics(viewport_width=None, target_width=None, landscape=False):
    """Compute ``(card_width, columns)`` so ``columns`` cards fit ``viewport_width`` fully.

    Uses ``target_width`` (defaults to ``poster_card_width``) as the preferred
    portrait width, scaled by ``LANDSCAPE_WIDTH_SCALE`` when ``landscape`` is
    True. Falls back to the scaled target width when ``viewport_width`` is <= 0.
    A width preset is placed among the other presets (``_auto_preset_columns``)
    so neighbouring presets stay apart where the window allows.
    """
    if target_width is None:
        target_width = app_prefs.get("poster_card_width")
    scale = LANDSCAPE_WIDTH_SCALE if landscape else 1
    scaled_target = int(round(target_width * scale))
    vp_w = _viewport_width if viewport_width is None else max(0, int(viewport_width or 0))
    if vp_w <= 0:
        return scaled_target, 1

    gap = CARD_GAP
    usable = max(1, vp_w - 2 * EDGE_INSET)
    min_w = int(round(AUTO_MIN_WIDTH * scale))
    max_w = int(round(AUTO_MAX_WIDTH * scale))

    presets = sorted(px for _name, px in WIDTH_PRESETS)
    if int(target_width) not in presets:
        return _auto_pick(usable, scaled_target, min_w, max_w, gap)
    targets = tuple(int(round(px * scale)) for px in presets)
    picks = _auto_preset_columns(usable, targets, min_w, gap)
    return picks[presets.index(int(target_width))]


_ANIME_ID_PREFIXES = ("kitsu:", "mal:", "anilist:", "anidb:")
_SERIES_TYPES = frozenset({"series", "show", "shows", "tvshow", "tvshows", "tv_series"})


# Japanese and Chinese animation: anime and donghua. An English or French
# animated film (Pixar, Ghibli dubs aside) stays a movie.
_ANIME_LANGUAGES = frozenset({"ja", "zh", "japanese", "chinese"})


def is_anime_item(item):
    """True for anime whatever its type says. Kitsu and other anime catalogs
    type their titles "series" or "movie" and the app swaps their ids for
    IMDb ids, so the catalog they came from counts, as do an "Anime" genre and
    TMDb's "Animation" genre on a Japanese or Chinese title."""
    if not isinstance(item, dict):
        return False
    for key in ("id", "imdb_id"):
        if str(item.get(key) or "").lower().startswith(_ANIME_ID_PREFIXES):
            return True
    source = " ".join(str(item.get(k) or "") for k in ("manifest_url", "catalog_url", "catalog_id", "addon_name")).lower()
    if "kitsu" in source or "anime" in source:
        return True
    genres = {str(g).strip().lower() for g in (item.get("genres") or []) if g}
    if "anime" in genres:
        return True
    if "animation" in genres:
        lang = str(item.get("original_language") or item.get("language") or "").strip().lower()
        if lang in _ANIME_LANGUAGES:
            return True
    return False


def card_label_kind(item_data=None, media_type=None):
    """Which "… Cards" label setting a card follows: movie, series, anime or
    live (TV, radio and music). Kitsu and other anime catalogs type their
    titles "series", so their ids mark them as anime too."""
    item = item_data if isinstance(item_data, dict) else {}
    if media_type is None:
        media_type = item.get("type") or item.get("media_type")
    mt = str(media_type or "").strip().lower()
    if is_live_tv_or_radio_type(mt):
        return "live"
    if mt == "anime" or is_anime_item(item):
        return "anime"
    if mt in _SERIES_TYPES:
        return "series"
    return "movie"


def card_label_style(kind="movie"):
    """The label style ("overlay", "artwork", "title_below", "full_below")
    chosen for a kind of card."""
    key = app_prefs.CARD_LABEL_KEYS.get(kind, app_prefs.CARD_LABEL_KEYS["movie"])
    return app_prefs.get(key)


def labels_under_card(style):
    return style in ("title_below", "full_below")


def card_metrics(landscape_ok=True, landscape=None, viewport_width=None, label_style=None):
    """Sizes for a poster card.

    Returns ``(card_width, poster_height, card_height, landscape, show_labels)``.
    ``landscape_ok=False`` forces a portrait card; ``landscape`` overrides the
    catalog setting (Continue Watching has its own, see ``cw_card_metrics``).
    ``label_style`` is the card's label style; the movie one by default.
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
    if label_style is None:
        label_style = card_label_style("movie")
    show_labels = labels_under_card(label_style)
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
        label_style=card_label_style("live"),
    )


def item_card_metrics(item_data=None, media_type=None, viewport_width=None):
    """``card_metrics`` for an item, honoring the Live TV & Radio switch and
    the label setting of its kind of card."""
    kind = card_label_kind(item_data, media_type)
    if kind == "live":
        return live_tv_card_metrics(viewport_width=viewport_width)
    return card_metrics(viewport_width=viewport_width, label_style=card_label_style(kind))


def _tint(var, alpha):
    """``var`` (a theme colour variable) at ``alpha`` opacity."""
    return f"rgb(from var({var}) r g b / {alpha})"


def blur_css():
    """Frosted glass for menus, dialogs and floating widgets, or ``""`` when
    blur is off.

    ``backdrop-filter`` blurs what the widget is drawn over. On a popup's own
    surface (menus, tooltips) and on the window itself, GTK 4.24 (GNOME 51)
    instead asks the compositor to blur the desktop behind it
    (ext-background-effect), and the compositor picks that radius; inside the
    window the radius is the preference. Tints use the theme's own colours.
    Not on the player's controls or its playlist: a backdrop filter over the
    video would cost it its graphics offload.
    """
    if not app_prefs.get("appearance_blur"):
        return ""
    px = int(app_prefs.get("appearance_blur_radius"))
    blur = f"backdrop-filter: blur({px}px);"
    # GTK hands a surface's backdrop blur to the compositor only from
    # blur(10px) on (gsk/gskblurutils.c: BACKGROUND_BLUR_THRESHOLD, radius
    # 20 = twice the CSS value); below that it blurs nothing behind the
    # surface, leaving the window and menus plainly see-through. The
    # compositor then blurs at its own radius, so the preference cannot
    # change it: those surfaces always ask for at least the threshold.
    desktop_blur = f"backdrop-filter: blur({max(px, COMPOSITOR_BLUR_MIN_PX)}px);"
    return "\n".join((
        # Plain pages (window_backdrop.LOCAL_PAGES): the desktop, blurred by
        # the compositor, shows through the window.
        f"window.see-through {{ background-color: {_tint('--window-bg-color', SEE_THROUGH_ALPHA)}; {desktop_blur} }}",
        f"popover > contents, popover > arrow {{ background-color: {_tint('--popover-bg-color', BLUR_POPOVER_ALPHA)}; }}",
        f"popover > contents, tooltip.background {{ {desktop_blur} }}",
        "tooltip.background { background-color: rgba(0, 0, 0, 0.6); }",
        f"toast {{ background-color: rgba(30, 30, 32, 0.72); {blur} }}",
        # Dialogs: a see-through sheet over the blurred app; what is inside
        # draws on the sheet instead of its own solid colour.
        f"dialog-host > dialog:not(#playlist) sheet {{"
        f" background-color: {_tint('--dialog-bg-color', BLUR_DIALOG_ALPHA)}; {blur} }}",
        "dialog-host > dialog:not(#playlist) sheet > * {"
        " --window-bg-color: transparent; --dialog-bg-color: transparent;"
        " --headerbar-bg-color: transparent; }",
        # A title list dialog's picture (backdrop_dialog.py), frosted like the sheet it lies on; a
        # little larger, so its soft edges stay outside.
        f".backdrop-dialog-artwork {{ filter: blur({max(px, ARTWORK_BLUR_MIN_PX)}px); transform: scale(1.12); }}",
        f".continue-play-circle, .card-remove-btn, .popcornbox-spinner, .cine-spinner {{ {blur} }}",
    ))


# Card artwork depth styles (poster_depth_effect). ``.pt-card-poster`` is the
# clipped artwork, so outer shadows sit around it; ``.pt-card-sheen`` is a
# layer drawn over the image (movie_widget._style_poster_overlay).
_ACCENT = "var(--accent-bg-color)"
DEPTH_EFFECTS = {
    "none": "",
    # A drop shadow and a lit top edge with a soft sheen.
    "lifted": (
        ".pt-card-poster { box-shadow: 0 6px 16px rgba(0, 0, 0, 0.45); }\n"
        ".pt-card-sheen {"
        " border-top: 1px solid rgba(255, 255, 255, 0.30);"
        " box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.06);"
        " background-image: linear-gradient(180deg, rgba(255, 255, 255, 0.12) 0%,"
        " rgba(255, 255, 255, 0.03) 35%, rgba(255, 255, 255, 0) 60%); }"
    ),
    # High off the page. On the near-black window a shadow cannot show, so
    # the card is lit from below instead: a faint rim and a soft pool of
    # light under it, with the shadow kept for light themes.
    "floating": (
        ".pt-card-poster { box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.10),"
        " 0 14px 22px -10px rgba(255, 255, 255, 0.28),"
        " 0 22px 40px rgba(0, 0, 0, 0.45); }\n"
        ".pt-card-sheen { background-image: linear-gradient(180deg,"
        " rgba(255, 255, 255, 0.08) 0%, rgba(255, 255, 255, 0) 30%); }"
    ),
    # A pane of glass: bright rim and a diagonal reflection.
    "glass": (
        ".pt-card-poster { box-shadow: 0 8px 24px rgba(0, 0, 0, 0.40); }\n"
        ".pt-card-sheen {"
        " box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.45),"
        " inset 1px 0 0 rgba(255, 255, 255, 0.18),"
        " inset 0 0 0 1px rgba(255, 255, 255, 0.12);"
        " background-image: linear-gradient(125deg, rgba(255, 255, 255, 0.22) 0%,"
        " rgba(255, 255, 255, 0.06) 28%, rgba(255, 255, 255, 0) 29%,"
        " rgba(255, 255, 255, 0) 70%, rgba(255, 255, 255, 0.05) 100%); }"
    ),
    # Raised tile: light catches the top edge, the bottom falls into shade.
    "bevel": (
        ".pt-card-poster { box-shadow: 0 3px 8px rgba(0, 0, 0, 0.45); }\n"
        ".pt-card-sheen {"
        " box-shadow: inset 0 3px 2px -1px rgba(255, 255, 255, 0.55),"
        " inset 0 -4px 3px -1px rgba(0, 0, 0, 0.60),"
        " inset 3px 0 2px -1px rgba(255, 255, 255, 0.22),"
        " inset -3px 0 2px -1px rgba(0, 0, 0, 0.40); }"
    ),
    # A thin light mat around the artwork, like a framed print.
    "framed": (
        ".pt-card-poster { box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.22),"
        " 0 6px 14px rgba(0, 0, 0, 0.50); }\n"
        ".pt-card-sheen { box-shadow: inset 0 0 0 3px rgba(0, 0, 0, 0.55),"
        " inset 0 0 0 4px rgba(255, 255, 255, 0.14); }"
    ),
    # Darkened edges that pull the eye to the middle of the artwork.
    "cinematic": (
        ".pt-card-poster { box-shadow: 0 6px 18px rgba(0, 0, 0, 0.55); }\n"
        ".pt-card-sheen { box-shadow: inset 0 0 24px rgba(0, 0, 0, 0.70); }"
    ),
    # A pool of light near the top, as from a lamp above.
    "spotlight": (
        ".pt-card-poster { box-shadow: 0 6px 16px rgba(0, 0, 0, 0.45); }\n"
        ".pt-card-sheen {"
        " background-image: radial-gradient(ellipse at 50% 0%, rgba(255, 255, 255, 0.22) 0%,"
        " rgba(255, 255, 255, 0.05) 45%, rgba(0, 0, 0, 0.25) 100%); }"
    ),
    # The theme colour bleeding out from behind the card.
    "glow": (
        f".pt-card-poster {{ box-shadow: 0 0 0 1px rgb(from {_ACCENT} r g b / 0.35),"
        f" 0 6px 24px 2px rgb(from {_ACCENT} r g b / 0.55); }}"
    ),
    # A crisp lit rim in the theme colour.
    "neon": (
        f".pt-card-poster {{ box-shadow: 0 0 0 1px rgb(from {_ACCENT} r g b / 0.9),"
        f" 0 0 10px rgb(from {_ACCENT} r g b / 0.55), 0 0 22px rgb(from {_ACCENT} r g b / 0.25); }}\n"
        f".pt-card-sheen {{ box-shadow: inset 0 0 8px rgb(from {_ACCENT} r g b / 0.35); }}"
    ),
}

# Hover effects (poster_hover_effect). These replace style.css's
# ``.pt-card:hover`` zoom, which "zoom" keeps (``None``: add nothing).
HOVER_EFFECTS = {
    "zoom": None,
    "none": ".pt-card:hover { transform: none; }",
    "rise": (
        ".pt-card:hover { transform: translateY(-8px); }\n"
        ".pt-card:hover .pt-card-poster { box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.14),"
        " 0 16px 22px -10px rgba(255, 255, 255, 0.30), 0 18px 28px rgba(0, 0, 0, 0.55); }"
    ),
    "pop": (
        ".pt-card { transition: transform 250ms cubic-bezier(0.34, 1.56, 0.64, 1); }\n"
        ".pt-card:hover { transform: translateY(-4px) scale(1.07); }\n"
        ".pt-card:hover .pt-card-poster { box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.18),"
        " 0 18px 26px -10px rgba(255, 255, 255, 0.32), 0 20px 36px rgba(0, 0, 0, 0.6); }"
    ),
    "tilt": (
        ".pt-card:hover { transform: perspective(700px) rotateX(6deg) rotateY(-8deg) scale(1.04); }\n"
        ".pt-card:hover .pt-card-sheen { background-image: linear-gradient(110deg,"
        " rgba(255, 255, 255, 0) 30%, rgba(255, 255, 255, 0.18) 50%, rgba(255, 255, 255, 0) 70%); }"
    ),
    "swing": ".pt-card:hover { transform: rotate(-2deg) scale(1.04); }",
    "brighten": (
        ".pt-card:hover { transform: none; }\n"
        ".pt-card-poster { transition: filter 200ms ease; }\n"
        ".pt-card:hover .pt-card-poster { filter: brightness(1.15) saturate(1.15); }"
    ),
    # The whole artwork darkens under a veil (the sheen layer, which sits
    # below the hover title and buttons, so they stay bright).
    "dim": (
        ".pt-card:hover { transform: scale(1.03); }\n"
        ".pt-card-sheen { transition: background-color 200ms ease; }\n"
        ".pt-card:hover .pt-card-sheen { background-color: rgba(0, 0, 0, 0.4); }\n"
        ".pt-card:hover .pt-card-poster { box-shadow: 0 8px 18px rgba(0, 0, 0, 0.5); }"
    ),
    # A thin light frame and a soft shadow, lifting the card a little.
    "outline": (
        ".pt-card:hover { transform: scale(1.03); }\n"
        ".pt-card:hover .pt-card-poster { box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.45),"
        " 0 8px 18px rgba(0, 0, 0, 0.55), 0 2px 6px rgba(0, 0, 0, 0.45); }"
    ),
    "glow": (
        ".pt-card:hover { transform: scale(1.03); }\n"
        f".pt-card:hover .pt-card-poster {{ box-shadow: 0 0 0 2px {_ACCENT},"
        f" 0 0 18px rgb(from {_ACCENT} r g b / 0.6); }}"
    ),
    # Cards not under the pointer sink back a little, the hovered one stays bright.
    "spotlight": (
        ".pt-card:hover { transform: scale(1.03); }\n"
        ".pt-card-poster { transition: filter 250ms ease; }\n"
        "flowbox:hover .pt-card .pt-card-poster,"
        " .discover-row-box:hover .pt-card .pt-card-poster { filter: brightness(0.6); }\n"
        "flowbox:hover .pt-card:hover .pt-card-poster,"
        " .discover-row-box:hover .pt-card:hover .pt-card-poster { filter: none; }"
    ),
}


def build_css():
    radius = int(app_prefs.get("poster_card_radius"))
    blur = bool(app_prefs.get("appearance_blur"))
    blur_px = int(app_prefs.get("appearance_blur_radius"))
    if blur:
        frost = (f"background-color: {_tint('--window-bg-color', FROST_TINT)}; background-image: none;"
                 f" backdrop-filter: blur({blur_px}px);")
    else:
        frost = (f"background-color: {_tint('--window-bg-color', FROST_TINT_NO_BLUR)};"
                 " background-image: none; backdrop-filter: none;")
    entry = (f"background-color: color-mix(in srgb, var(--window-bg-color), white {ENTRY_LIFT});"
             " backdrop-filter: none;")
    parts = [
        f".pt-card-poster, .pt-card-sheen {{ border-radius: {radius}px; }}",
        f".home-hero {{ border-radius: {min(radius * 2, 24)}px; }}",
        # Under the header bar the hero runs edge to edge (hero_header.py).
        ".home-hero.full-bleed { border-radius: 0; }",
        # Floating header bars turn to frosted glass once content is
        # under it: GTK's backdrop blur of whatever is beneath, heavily tinted.
        # Here rather than in style.css so it outranks the static stylesheet.
        f".library-topbar.floating.solid, headerbar.floating-header.solid {{ {frost} }}",
        # Search entries in those bars sit over the hero artwork and the
        # Discover grid: solid, as see-through ones showed the posters behind
        # the text (the stock faint tint left it unreadable).
        ".library-topbar.floating entry, headerbar.floating-header entry {"
        f" {entry} color: var(--window-fg-color); }}",
        section_spacing_css(),
    ]
    if blur:
        parts.insert(0, DARK_PALETTE_CSS)

    depth = DEPTH_EFFECTS.get(app_prefs.get("poster_depth_effect"))
    if depth:
        parts.append(depth)
    hover = HOVER_EFFECTS.get(app_prefs.get("poster_hover_effect"))
    if hover is not None:
        parts.append(hover)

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

    # After AMOLED, whose popover colour it makes see-through.
    if blur:
        parts.append(blur_css())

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
