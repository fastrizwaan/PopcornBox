# window_backdrop.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Blurred, dimmed artwork behind the window's plain pages.

Instead of a flat black window, pages without their own artwork (the
Movies/Series/Anime/Discover grids, search results, See All, Continue
Watching, Favorites, History, Watched, Downloads, Addons, Preferences) sit on a heavily
blurred, dark backdrop:

- Home search results use the hero's current image;
- every other view gets a random backdrop of its own, unique per view and
  kept for the session, drawn from titles already loaded on Home (cached,
  so nothing extra is downloaded).

Home has one too, behind its rows (the hero draws over it at the top).
Details pages and the player keep their own look.

Home's feed shows its hero's image sharp instead, placed like the details
page's artwork; the hero draws the same image in the same place, undimmed.

The ``LOCAL_PAGES`` never show artwork: with blur effects on (Appearance)
the window turns see-through and GNOME 51 blurs the desktop behind it (the
``window.see-through`` rule in ``appearance.blur_css``); with them off they
are plain, in the standard GNOME colours.

The blur is cheap: the image is decoded at ``BLUR_SIZE`` and the picture
stretches it over the window (a linear upscale of a tiny image is a heavy
blur). A dark layer on top (style.css ``.window-backdrop-dim``) keeps it
reading as an atmosphere rather than a poster.
"""

import random
import weakref

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk

from . import app_prefs
from .home_hero import cover_rect, hero_backdrop_url
from .movie_widget import load_image_into_picture
from .movie_card_parts import _landscape_image_url

# Decode size: stretched over the window this is a heavy, smooth blur.
BLUR_SIZE = (128, 72)

# main_stack pages that get a backdrop of their own (besides "library").
LOCAL_PAGES = ("continue_watching", "favorites", "history", "watched", "downloads", "plugins", "preferences")


def backdrop_key(win):
    """Which backdrop the visible view wants: a view name, "hero" for Home
    search results, or None for views with their own artwork."""
    main = getattr(win, "main_stack", None)
    page = main.get_visible_child_name() if main is not None else "library"
    if page in LOCAL_PAGES:
        return page
    if page != "library":
        return None  # details, person, player
    lib = getattr(win, "library_stack", None)
    lib_page = lib.get_visible_child_name() if lib is not None else "discover"
    cats = getattr(win, "category_btn_stack", None)
    category = cats.get_visible_child_name() if cats is not None else "home"
    if category == "home":
        if lib_page == "discover":
            # Home's feed: the hero's current image behind the rows (the hero
            # draws over it at the top); its own backdrop without a hero.
            box = getattr(win, "discover_box", None)
            return "hero" if getattr(box, "_home_hero", None) is not None else "home"
        if getattr(win, "_search_originated_from_home", False):
            return "hero"
        return "home"
    return category or "home"


def shows_hero_sharp(win, key):
    """Whether the backdrop is the hero's image unblurred: under Home's feed,
    where the hero runs into it; not behind Home's search results."""
    lib = getattr(win, "library_stack", None)
    return key == "hero" and (lib is None or lib.get_visible_child_name() == "discover")


def see_through(key):
    """Whether the view ``key`` shows the blurred desktop instead of artwork."""
    return key in LOCAL_PAGES and bool(app_prefs.get("appearance_blur"))


def candidate_urls(win):
    """High-resolution backdrops for the blur: the hero's images; only when
    there are none, the backdrops of titles already on Home's rows (asked for
    at hero resolution too). No duplicates."""
    box = getattr(win, "discover_box", None)
    hero = getattr(box, "_home_hero", None)
    hero_urls = []
    for item in getattr(hero, "_items", []) or []:
        url = hero_backdrop_url(item)
        if url and url not in hero_urls:
            hero_urls.append(url)
    if hero_urls:
        return hero_urls
    urls, seen = [], set()
    views = getattr(win, "_discover_views", {}) or {}
    boxes = [v.get("box") for v in views.values() if isinstance(v, dict)]
    if box is not None:
        boxes.insert(0, box)
    for root in boxes:
        stack = [root] if root is not None else []
        while stack:
            w = stack.pop()
            data = getattr(w, "movie_data", None)
            if isinstance(data, dict):
                url = hero_backdrop_url(data) or _landscape_image_url(data)
                if url and url not in seen:
                    seen.add(url)
                    urls.append(url)
                continue
            c = w.get_first_child() if hasattr(w, "get_first_child") else None
            while c is not None:
                stack.append(c)
                c = c.get_next_sibling()
    return urls


def pick_url(assigned, key, candidates, rng=random):
    """The backdrop for ``key``: kept once chosen, else a random candidate
    not used by another view (any candidate if all are taken)."""
    if key in assigned:
        return assigned[key]
    if not candidates:
        return None
    used = set(assigned.values())
    free = [u for u in candidates if u not in used] or list(candidates)
    assigned[key] = rng.choice(free)
    return assigned[key]


def replace_assigned(win, old, new):
    """The hero's image ``old`` gave way to a better one: also on the pages
    that had picked it as their backdrop."""
    assigned = getattr(win, "_backdrop_assigned", None) or {}
    changed = [key for key, url in assigned.items() if url == old]
    for key in changed:
        assigned[key] = new
    if changed:
        queue_update(win)


def _hero_current_url(win):
    hero = getattr(getattr(win, "discover_box", None), "_home_hero", None)
    items = getattr(hero, "_items", None) or []
    if not items:
        return None
    return hero_backdrop_url(items[getattr(hero, "_index", 0) % len(items)])


# Same veil as .window-backdrop-dim in style.css: the window colour (light or
# dark style) at this opacity.
DIM_ALPHA = 0.76


def dim_color(widget):
    """The window colour at ``DIM_ALPHA``, as ``.window-backdrop-dim`` draws it."""
    color = Gdk.RGBA()
    try:
        found, color = widget.get_style_context().lookup_color("window_bg_color")
    except Exception:
        found = False
    if not found:
        color = Gdk.RGBA()
        color.parse("black")
    color.alpha = DIM_ALPHA
    return color


class BackdropSlice(Gtk.Widget):
    """The part of the window backdrop under this widget, drawn on it.

    With ``fade`` (a share of its height) only that bottom part is drawn,
    fading in from transparent to opaque: laid over a Home hero slide, the
    banner dissolves into exactly what the window shows below it, no seam.
    """

    def __init__(self, win, fade=0.0):
        super().__init__()
        self._win = win
        # Share of the height (from the bottom) the fade covers; 0 = no fade.
        self._fade = fade
        self._watch = None
        # Picture whose image is drawn instead of the window's (follow_picture).
        self._source = None
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self.set_can_target(False)
        # Repaint when the backdrop image changes, while on screen.
        self.connect("map", lambda *_a: self._follow(True))
        self.connect("unmap", lambda *_a: self._follow(False))

    def follow_picture(self, picture):
        """Draw ``picture``'s image, once it has one: a hero slide's fade then
        never shows the next slide's image during the crossfade."""
        self._source = picture

    def _follow(self, on):
        for obj, handler in self._watch or ():
            obj.disconnect(handler)
        self._watch = None
        if not on:
            return
        redraw = lambda *_a: self.queue_draw()
        self._watch = [
            (obj, obj.connect(signal, redraw))
            for obj, signal in (
                (getattr(self._win, "_backdrop_picture", None), "notify::paintable"),
                (getattr(self._win, "_backdrop_layer", None), "notify::visible"),
                (self._source, "notify::paintable"),
            )
            if obj is not None
        ]
        self.queue_draw()

    def do_snapshot(self, snapshot):
        win = self._win
        layer = getattr(win, "_backdrop_layer", None)
        picture = getattr(win, "_backdrop_picture", None)
        paintable = picture.get_paintable() if picture is not None else None
        if self._source is not None and self._source.get_paintable() is not None:
            paintable = self._source.get_paintable()
        w, h = self.get_width(), self.get_height()
        if paintable is None or layer is None or not layer.get_visible() or w <= 0 or h <= 0:
            return
        lw, lh = layer.get_width(), layer.get_height()
        iw, ih = paintable.get_intrinsic_width(), paintable.get_intrinsic_height()
        ok, origin = self.compute_point(layer, Graphene.Point().init(0, 0))
        if not ok or lw <= 0 or lh <= 0 or iw <= 0 or ih <= 0:
            return
        top = h * (1 - self._fade) if self._fade else 0
        bounds = Graphene.Rect().init(0, top, w, h - top)
        if self._fade:
            snapshot.push_mask(Gsk.MaskMode.ALPHA)
            snapshot.append_linear_gradient(
                bounds, Graphene.Point().init(0, top), Graphene.Point().init(0, h), fade_stops())
            snapshot.pop()
        snapshot.push_clip(bounds)
        # Same placement as the backdrop picture (cover, centred on the layer).
        x, y, dw, dh = cover_rect(iw, ih, lw, lh, origin.x, origin.y)
        snapshot.save()
        snapshot.translate(Graphene.Point().init(x, y))
        paintable.snapshot(snapshot, dw, dh)
        snapshot.restore()
        snapshot.append_color(dim_color(self), bounds)
        snapshot.pop()
        if self._fade:
            snapshot.pop()


# Mask for the hero's bottom fade: eased (smoothstep), so neither end of the
# fade shows a visible edge.
FADE_STEPS = 8


def fade_alphas(steps=FADE_STEPS):
    """(offset, alpha) pairs from transparent (top) to opaque (bottom)."""
    out = []
    for i in range(steps + 1):
        t = i / steps
        out.append((t, t * t * (3 - 2 * t)))
    return out


def fade_stops():
    stops = []
    for offset, alpha in fade_alphas():
        stop = Gsk.ColorStop()
        stop.offset = offset
        color = Gdk.RGBA()
        color.parse(f"rgba(0, 0, 0, {alpha:.4f})")
        stop.color = color
        stops.append(stop)
    return stops


# Share of the hero's height the bottom fade covers.
HERO_FADE_FRACTION = 0.4


def hero_fade(win):
    """The fade laid over each Home hero slide (above its scrim, below its
    text): the banner's bottom dissolves into the window backdrop."""
    fade = BackdropSlice(win, fade=HERO_FADE_FRACTION)
    fade.add_css_class("home-hero-fade")
    return fade


def install(win):
    stack = getattr(win, "main_stack", None)
    if stack is None or getattr(win, "_backdrop_installed", False):
        return
    parent = stack.get_parent()
    if not isinstance(parent, Gtk.WindowHandle):
        return
    win._backdrop_installed = True

    picture = Gtk.Picture()
    picture.set_content_fit(Gtk.ContentFit.COVER)
    picture.set_can_shrink(True)
    picture.add_css_class("window-backdrop")
    dim = Gtk.Box()
    dim.add_css_class("window-backdrop-dim")
    layer = Gtk.Overlay()
    layer.set_child(picture)
    layer.add_overlay(dim)
    layer.set_can_target(False)
    layer.set_visible(False)

    overlay = Gtk.Overlay()
    overlay.add_css_class("window-backdrop-host")
    parent.set_child(None)
    overlay.set_child(layer)
    overlay.add_overlay(stack)
    overlay.set_measure_overlay(stack, True)
    parent.set_child(overlay)

    win._backdrop_host = overlay
    win._backdrop_layer = layer
    win._backdrop_picture = picture
    win._backdrop_assigned = {}
    win._backdrop_shown_url = None

    def queue(*_a):
        queue_update(win)

    for attr in ("main_stack", "library_stack", "category_btn_stack"):
        obj = getattr(win, attr, None)
        if obj is not None:
            obj.connect("notify::visible-child-name", queue)
    if getattr(win, "discover_scrolled", None) is not None:
        win.discover_scrolled.connect("notify::child", queue)

    # Turning blur effects on or off swaps artwork and see-through window.
    ref = weakref.ref(win)

    def on_blur_changed(*_a):
        w = ref()
        if w is not None:
            queue_update(w)

    app_prefs.connect("appearance_blur", on_blur_changed)
    queue_update(win)


def queue_update(win):
    if not getattr(win, "_backdrop_installed", False) or getattr(win, "_backdrop_pending", False):
        return
    win._backdrop_pending = True

    def run():
        win._backdrop_pending = False
        update(win)
        return False

    GLib.idle_add(run)


def update(win):
    key = backdrop_key(win)
    clear = see_through(key)
    _set_see_through(win, clear)
    if clear:
        _show(win, True, image=False)
        return
    if key is None or key in LOCAL_PAGES:
        _show(win, False)
        return
    if key == "hero":
        url = _hero_current_url(win) or pick_url(win._backdrop_assigned, "home", candidate_urls(win))
    else:
        url = pick_url(win._backdrop_assigned, key, candidate_urls(win))
    if not url:
        # Nothing loaded yet (Home not built): stay black for now; the next
        # view change tries again.
        _show(win, False)
        return
    sharp = shows_hero_sharp(win, key)
    if (url, sharp) != win._backdrop_shown_url:
        win._backdrop_shown_url = (url, sharp)
        width, height = (None, None) if sharp else BLUR_SIZE
        load_image_into_picture(url, win._backdrop_picture, width=width, height=height, is_priority=True)
    _show(win, True)


def _set_see_through(win, on):
    """Make the window itself see-through (blurred desktop behind it)."""
    if on:
        win.add_css_class("see-through")
    else:
        win.remove_css_class("see-through")


def _show(win, shown, image=True):
    """Show or hide the backdrop. While it shows, header bars are
    transparent (style.css .has-backdrop) so it runs behind them too.
    ``image=False`` keeps them transparent without the artwork, so the
    see-through window shows instead."""
    win._backdrop_layer.set_visible(shown and image)
    if shown:
        win._backdrop_host.add_css_class("has-backdrop")
    else:
        win._backdrop_host.remove_css_class("has-backdrop")
