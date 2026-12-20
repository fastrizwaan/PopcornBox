# movie_card_parts.py
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Pieces shared by the poster cards: overlay styling, title-logo overlays, card size metrics, landscape and poster image URLs, the rating label, and calling back with only the keywords a callback accepts."""

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gtk, Pango


def _style_poster_overlay(overlay):
    """Clip a card's artwork to the themed corner radius and add the sheen layer.

    The radius and the depth effect come from the appearance stylesheet
    (``appearance.build_css``); without them both classes draw nothing.
    """
    overlay.add_css_class("pt-card-poster")
    overlay.set_overflow(Gtk.Overflow.HIDDEN)
    sheen = Gtk.Box()
    sheen.add_css_class("pt-card-sheen")
    sheen.set_can_target(False)
    sheen.set_can_focus(False)
    overlay.add_overlay(sheen)


def _sync_name_placeholder(card):
    """Name a card in its empty artwork space until the artwork is painted.

    Not when the card names itself anyway: a label under it, the title over
    the artwork, or the hover layer while the pointer is on it."""
    poster = getattr(card, "poster_image", None)
    if poster is None:
        return
    label = getattr(card, "_name_placeholder", None)
    if poster.get_paintable() is not None:
        if label is not None:
            card._name_placeholder = None
            card.overlay.remove_overlay(label)
        return

    if not getattr(card, "_name_placeholder_watch", None):
        card._name_placeholder_watch = poster.connect(
            "notify::paintable", lambda *_a: _sync_name_placeholder(card))

    item = getattr(card, "movie_data", None) or getattr(card, "item_data", None) or {}
    name = str(item.get("title") or item.get("name") or "").strip()
    below = getattr(card, "title_label", None)
    over = getattr(card, "_overlay_title_label", None)
    logo = getattr(card, "_landscape_logo", None)
    hover = getattr(card, "_hover_layer", None)
    named = (
        (below is not None and below.get_visible() and below.get_parent() is card)
        or getattr(card, "_poster_title_overlay", None) is not None
        or (over is not None and over.get_visible())
        or (logo is not None and logo.get_paintable() is not None)
        or (hover is not None and hover.get_visible())
    )
    shown = bool(name) and name != "Unknown" and not named
    if label is None:
        if not shown:
            return
        label = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                          lines=4, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1,
                          valign=Gtk.Align.END, can_target=False)
        label.add_css_class("pt-card-name-placeholder")
        card.overlay.add_overlay(label)
        # Right above the artwork: buttons and the other layers stay on top.
        label.insert_after(card.overlay, poster)
        card._name_placeholder = label
    label.set_label(name)
    label.set_visible(shown)


def _clear_title_logo_overlay(card):
    """Remove any title artwork, scrim, and text overlay added by ``_add_title_logo_overlay``."""
    handler = getattr(card, "_title_logo_map_handler", None)
    if handler:
        try:
            card.disconnect(handler)
        except Exception:
            pass
        card._title_logo_map_handler = None
    overlay = getattr(card, "overlay", None)
    for attr in ("_logo_scrim", "_overlay_title_label", "_landscape_logo"):
        widget = getattr(card, attr, None)
        if widget is not None and overlay is not None:
            try:
                if widget.get_parent() is overlay:
                    overlay.remove_overlay(widget)
            except Exception:
                pass
        setattr(card, attr, None)


def _add_title_logo_overlay(card, overlay, item, card_w, poster_h, show_text=True):
    """Title over a wide card's backdrop, bottom-left: the title artwork
    ("Use Image Title"), or the name as text ("Show Text Title") when there is
    no artwork or image titles are off. ``show_text=False`` (labels shown
    under the card) never adds the text. Returns the artwork picture or None."""
    from . import app_prefs
    from .title_logos import load_title_logo, make_logo_picture
    use_image = bool(app_prefs.get("poster_title_image"))
    show_text = show_text and bool(app_prefs.get("poster_text_title"))
    if not use_image and not show_text:
        return None

    scrim = Gtk.Box()
    scrim.add_css_class("pt-card-logo-scrim")
    scrim.set_can_target(False)
    overlay.add_overlay(scrim)
    card._logo_scrim = scrim

    text = Gtk.Label(label=item.get("title") or item.get("name") or "", xalign=0)
    text.add_css_class("pt-card-overlay-title")
    text.set_ellipsize(Pango.EllipsizeMode.END)
    text.set_lines(2)
    text.set_wrap(True)
    text.set_max_width_chars(1)
    text.set_size_request(int(card_w * 0.7), -1)
    text.set_halign(Gtk.Align.START)
    text.set_valign(Gtk.Align.END)
    text.set_margin_start(10)
    text.set_margin_bottom(10)
    text.set_can_target(False)
    text.set_visible(show_text and not use_image)
    text.connect("notify::visible", lambda *_a: _sync_name_placeholder(card))
    overlay.add_overlay(text)
    card._overlay_title_label = text

    if not use_image:
        return None

    max_w, max_h = int(card_w * 0.6), int(poster_h * 0.42)
    logo = make_logo_picture(max_w, max_h)
    logo.set_valign(Gtk.Align.END)
    logo.set_margin_start(10)
    logo.set_margin_bottom(10)
    logo.set_can_target(False)
    logo.connect("notify::paintable", lambda *_a: _sync_name_placeholder(card))
    overlay.add_overlay(logo)

    def on_missing():
        if show_text:
            text.set_visible(True)

    state = {"requested": False}

    def on_map(*_a):
        if not state["requested"]:
            state["requested"] = True
            load_title_logo(item, logo, max_w, max_h, on_missing=on_missing)

    if card.get_mapped():
        on_map()
    else:
        card._title_logo_map_handler = card.connect("map", on_map)
    return logo


def _apply_widget_card_metrics(card, metrics, force=False):
    """Resize an existing MovieWidget or ContinueWatchingWidget without rebuilding it."""
    card_w, poster_h, card_h, _landscape, _show_labels = metrics
    if not force and getattr(card, "_card_size", None) == (card_w, poster_h):
        return False
    card._card_size = (card_w, poster_h)
    card.set_size_request(card_w, card_h)
    poster = getattr(card, "poster_image", None)
    if poster is not None:
        poster.set_size_request(card_w, poster_h)
    overlay_lbl = getattr(card, "_overlay_title_label", None)
    if overlay_lbl is not None:
        overlay_lbl.set_size_request(int(card_w * 0.7), -1)
    logo = getattr(card, "_landscape_logo", None)
    if logo is not None and hasattr(logo, "max_w"):
        logo.max_w = int(card_w * 0.6)
        logo.max_h = int(poster_h * 0.42)
        logo.queue_resize()
    return True


def _landscape_image_url(m):
    """Backdrop URL for a wide card, or ``""`` when the item has none."""
    if not isinstance(m, dict):
        return ""
    for key in ("background", "backdrop", "banner"):
        url = m.get(key)
        if isinstance(url, str):
            url = url.strip()
            if url.startswith("//"):
                url = "https:" + url
            if url.startswith(("http://", "https://")):
                return url
    return ""


def extract_image_url(m):
    if not isinstance(m, dict):
        return ""
    candidates = [
        m.get("medium_cover_image"),
        m.get("poster"),
        m.get("logo"),
        m.get("icon"),
        m.get("thumbnail"),
        m.get("banner"),
        m.get("background"),
        m.get("image"),
        m.get("cover")
    ]
    for url in candidates:
        if isinstance(url, str):
            url = url.strip()
            if url.startswith("//"):
                return "https:" + url
            if url.startswith("http://") or url.startswith("https://"):
                return url
    return ""


def format_card_rating(movie_data):
    """Format rating value for display on movie cards (e.g., '★ 7.5')."""
    if not isinstance(movie_data, dict):
        return ""
    val = (
        movie_data.get("rating")
        or movie_data.get("imdbRating")
        or movie_data.get("vote_average")
        or movie_data.get("tmdb_rating")
    )
    if val is None:
        return ""
    val_str = str(val).strip()
    if not val_str or val_str.lower() in ("n/a", "none", "null", "0", "0.0"):
        return ""
    try:
        clean = val_str.replace("★", "").replace("⭐", "").strip()
        f_val = float(clean)
        if 0.0 < f_val <= 10.0:
            return f"★ {f_val:.1f}"
        if 10.0 < f_val <= 100.0:
            return f"★ {f_val / 10.0:.1f}"
    except (ValueError, TypeError):
        pass
    return ""


def _accepts_keyword(func, name):
    import inspect
    try:
        return name in inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False


def _dispatch_meta_resolved(callback, title, year, poster, is_adult=False, rating=None):
    """Safely invoke meta-resolved callbacks supporting varying argument counts."""
    if not callable(callback):
        return
    import inspect
    try:
        sig = inspect.signature(callback)
        param_count = len(sig.parameters)
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        if has_varargs or param_count >= 5:
            callback(title, year, poster, is_adult, rating)
        elif param_count == 4:
            callback(title, year, poster, is_adult)
        else:
            callback(title, year, poster)
    except Exception:
        try:
            callback(title, year, poster, is_adult, rating)
        except TypeError:
            try:
                callback(title, year, poster, is_adult)
            except TypeError:
                callback(title, year, poster)
