# window_backdrop.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Blurred, dimmed artwork behind the window's plain pages.

Instead of a flat black window, pages without their own artwork (the
Movies/Series/Anime/Discover grids, search results, See All, Continue
Watching, Favorites, History, Watched, Downloads, Addons) sit on a heavily
blurred, dark backdrop:

- Home search results use the hero's current image;
- every other view gets a random backdrop of its own, unique per view and
  kept for the session, drawn from titles already loaded on Home (cached,
  so nothing extra is downloaded).

Home has one too, behind its rows (the hero draws over it at the top).
Details pages and the player keep their own look.

The blur is cheap: the image is decoded at ``BLUR_SIZE`` and the picture
stretches it over the window (a linear upscale of a tiny image is a heavy
blur). A dark layer on top (style.css ``.window-backdrop-dim``) keeps it
reading as an atmosphere rather than a poster.
"""

import random

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Graphene, Gtk

from .home_hero import hero_backdrop_url
from .movie_widget import _landscape_image_url, load_image_into_picture

# Decode size: stretched over the window this is a heavy, smooth blur.
BLUR_SIZE = (128, 72)

# main_stack pages that get a backdrop of their own (besides "library").
LOCAL_PAGES = ("continue_watching", "favorites", "history", "watched", "downloads", "plugins")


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


def _hero_current_url(win):
    hero = getattr(getattr(win, "discover_box", None), "_home_hero", None)
    items = getattr(hero, "_items", None) or []
    if not items:
        return None
    return hero_backdrop_url(items[getattr(hero, "_index", 0) % len(items)])


# Same darkening as .window-backdrop-dim in style.css.
DIM_ALPHA = 0.76


class BackdropSlice(Gtk.Widget):
    """The part of the window backdrop under this widget, drawn on it.

    For the floating Home header once content scrolls under it: it shows the
    same blurred, dimmed image the rest of the window shows there, so it
    looks see-through while hiding the rows beneath.
    """

    def __init__(self, win):
        super().__init__()
        self._win = win
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self.set_can_target(False)

    def do_snapshot(self, snapshot):
        win = self._win
        layer = getattr(win, "_backdrop_layer", None)
        picture = getattr(win, "_backdrop_picture", None)
        paintable = picture.get_paintable() if picture is not None else None
        w, h = self.get_width(), self.get_height()
        if paintable is None or layer is None or not layer.get_visible() or w <= 0 or h <= 0:
            return
        lw, lh = layer.get_width(), layer.get_height()
        iw, ih = paintable.get_intrinsic_width(), paintable.get_intrinsic_height()
        ok, origin = self.compute_point(layer, Graphene.Point().init(0, 0))
        if not ok or lw <= 0 or lh <= 0 or iw <= 0 or ih <= 0:
            return
        # Same placement as the backdrop picture (cover, centred on the layer).
        scale = max(lw / iw, lh / ih)
        dw, dh = iw * scale, ih * scale
        snapshot.save()
        snapshot.translate(Graphene.Point().init((lw - dw) / 2 - origin.x, (lh - dh) / 2 - origin.y))
        paintable.snapshot(snapshot, dw, dh)
        snapshot.restore()
        dim = Gdk.RGBA()
        dim.parse(f"rgba(0, 0, 0, {DIM_ALPHA})")
        snapshot.append_color(dim, Graphene.Rect().init(0, 0, w, h))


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
    # Slices (the floating Home header) repaint when the image changes.
    win._backdrop_slices = [s for s in (getattr(win, "_library_topbar_slice", None),) if s is not None]
    picture.connect("notify::paintable", lambda *_a: [s.queue_draw() for s in win._backdrop_slices])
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
    layer = win._backdrop_layer
    if key is None:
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
    if url != win._backdrop_shown_url:
        win._backdrop_shown_url = url
        load_image_into_picture(url, win._backdrop_picture, width=BLUR_SIZE[0],
                                height=BLUR_SIZE[1], is_priority=True)
    _show(win, True)


def _show(win, shown):
    """Show or hide the backdrop. While it shows, header bars are
    transparent (style.css .has-backdrop) so it runs behind them too."""
    win._backdrop_layer.set_visible(shown)
    if shown:
        win._backdrop_host.add_css_class("has-backdrop")
    else:
        win._backdrop_host.remove_css_class("has-backdrop")
