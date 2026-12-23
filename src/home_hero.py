# home_hero.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""The hero banner at the top of Home.

A wide backdrop of a featured title with its logo (or name), year, rating,
genres and synopsis, plus Play and Details buttons. It rotates through a few
titles taken from the first Home catalog row that has backdrops. Titles whose
catalog sent only a poster are shown with it at once, and get their real
artwork when it has downloaded (replace_item). Shown when the "home_show_hero" preference is on.
"""

import math
import random
import re
from gettext import gettext as _

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, GLib, Graphene, Gtk, Pango

from . import i18n
from . import app_prefs
from .movie_widget import load_image_into_picture
from .movie_card_parts import _landscape_image_url, format_card_rating
from .stream_matching import display_title
from .title_logos import load_title_logo, make_logo_picture

HERO_MAX_ITEMS = 6
HERO_ROTATE_SECONDS = 8
HERO_HEIGHT = 360
# Largest box the title artwork is fitted into (keeps its aspect ratio).
HERO_LOGO_MAX = (440, 130)  # as on the details page

# The slides are laid out like the details page: the title in a slot of its own
# at the top left (HERO_LOGO_MAX high), the fact lines under it, the description
# and the buttons at the bottom. Between them is what the height leaves; a short
# banner gets a shorter description: (minimum banner height, description lines).
HERO_DESC_LINES = ((0, 0), (392, 1), (424, 2), (456, 3))
HERO_DESC_WIDTH = 70  # characters


def hero_desc_lines(height):
    """Description lines that fit a banner ``height`` pixels tall."""
    return max(lines for minimum, lines in HERO_DESC_LINES if height >= minimum)


_TMDB_SIZE_RE = re.compile(r"(image\.tmdb\.org/t/p/)w\d+/")
_METAHUB_SIZE_RE = re.compile(r"(images\.metahub\.space/background/)(?:small|medium)/")


def hero_backdrop_url(item):
    """Backdrop URL for the banner (TMDB images bumped to w1280, Metahub ones
    to their large size), or ``""``."""
    url = _landscape_image_url(item)
    if not url:
        return ""
    url = _TMDB_SIZE_RE.sub(r"\1w1280/", url)
    return _METAHUB_SIZE_RE.sub(r"\1large/", url)


def pick_hero_items(items, limit=HERO_MAX_ITEMS):
    """Up to ``limit`` items that have a backdrop, without duplicate ids."""
    picked, seen = [], set()
    for item in items or []:
        if not isinstance(item, dict) or not hero_backdrop_url(item):
            continue
        key = str(item.get("id") or item.get("imdb_id") or item.get("title") or "")
        if key in seen:
            continue
        seen.add(key)
        picked.append(item)
        if len(picked) >= limit:
            break
    return picked


# Home rows the banner draws from: Popular and New on streaming, for movies
# and for series (the built-in catalog's ids, or rows named like them).
HERO_SOURCE_TYPES = ("movie", "series")
HERO_SOURCE_IDS = ("popular", "new-on-streaming")
HERO_SOURCE_NAMES = ("popular", "new on streaming")
HERO_SOURCE_COUNT = len(HERO_SOURCE_TYPES) * len(HERO_SOURCE_IDS)


def hero_source_key(media_type, catalog_id, catalog_name=""):
    """(type, source) when a Home row feeds the banner, else None."""
    m_type = str(media_type or "").lower()
    if m_type not in HERO_SOURCE_TYPES:
        return None
    cid = str(catalog_id or "").lower()
    name = str(catalog_name or "").strip().lower()
    for source_id, source_name in zip(HERO_SOURCE_IDS, HERO_SOURCE_NAMES):
        if cid == source_id or name == source_name:
            return (m_type, source_id)
    return None


def mix_hero_items(groups, limit=HERO_MAX_ITEMS, rng=random):
    """Up to ``limit`` random items with backdrops, taken in turn from each
    group (so movies and series, popular and new all get a share), in random
    order, without duplicate ids."""
    pools = []
    for items in groups:
        pool = [it for it in (items or []) if isinstance(it, dict) and hero_backdrop_url(it)]
        rng.shuffle(pool)
        if pool:
            pools.append(pool)
    rng.shuffle(pools)
    picked, seen = [], set()
    while pools and len(picked) < limit:
        for pool in list(pools):
            while pool:
                item = pool.pop()
                key = str(item.get("id") or item.get("imdb_id") or item.get("title") or "")
                if key not in seen:
                    seen.add(key)
                    picked.append(item)
                    break
            if not pool:
                pools.remove(pool)
            if len(picked) >= limit:
                break
    rng.shuffle(picked)
    return picked


def _meta_line(item):
    parts = []
    year = str(item.get("year") or item.get("releaseInfo") or "").strip()
    if year:
        parts.append(year)
    rating = format_card_rating(item)
    if rating:
        parts.append(rating)
    genres = [g for g in (item.get("genres") or []) if isinstance(g, str) and g.strip()]
    if genres:
        parts.append(", ".join(i18n.genre_names(genres[:3])))
    return "  •  ".join(parts)


def rating_text(value):
    """A rating as shown ("7.8"), or "" for a missing or placeholder value
    (None, 0, "N/A", "None"...)."""
    if value in (None, "", 0, "0", "0.0", "N/A", "None"):
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    text = f"{number:.1f}" if math.isfinite(number) and number > 0 else ""
    return "" if text == "0.0" else text  # 0.04 is no rating either


def hero_meta(item, facts=None):
    """What the banner's two fact lines show, from the catalog item plus the
    looked-up ``facts`` (hero_details.fetch):

    line 1: Movie • Horror • 1h 49m • 2026
    line 2: [R | RELEASED] • IMDb 7.8 • EN

    Items that are neither films nor series (channels, radio, collections)
    get no Movie/Series word.
    """
    facts = facts or {}
    media = str(item.get("type") or item.get("media_type") or "movie").lower()
    if media in ("series", "tv", "tvshow"):
        kind = _("Series")
    elif media == "anime":
        kind = _("Anime")
    elif media == "movie":
        kind = _("Movie")
    else:
        kind = ""
    genres = [g for g in (item.get("genres") or []) if isinstance(g, str) and g.strip()]
    year = str(item.get("year") or item.get("releaseInfo") or "").strip()[:4]
    length = facts.get("seasons") if media in ("series", "tv", "tvshow", "anime") else facts.get("runtime")
    line1 = [p for p in (kind, genres[0] if genres else "", length or facts.get("runtime"), year) if p]

    # IMDb and TMDB side by side: TMDB always goes with IMDb when it has a score.
    ratings = []
    imdb = rating_text(facts.get("imdb_rating"))
    if imdb:
        ratings.append(("IMDb", imdb))
    elif str(facts.get("imdb_id") or "").startswith("tt"):
        ratings.append(("IMDb", ""))  # no score yet (a new title): still a link to its IMDb page
    # The looked-up TMDB score wins; a card's own rating may be IMDb's, so it
    # stands for TMDB only when no IMDb rating is shown.
    tmdb = rating_text(facts.get("tmdb_rating"))
    if not tmdb and not imdb:
        tmdb = rating_text(item.get("rating") or item.get("vote_average"))
    if tmdb:
        ratings.append(("TMDB", tmdb))
    elif str(facts.get("tmdb_id") or "").isdigit():
        ratings.append(("TMDB", ""))  # no score yet: still a link to the TMDB page
    rating_source, rating_value = next(((s, v) for s, v in ratings if v), ("", ""))
    language = str(facts.get("language") or item.get("original_language") or "").strip().upper()
    return {
        "line1": line1,
        "certification": str(facts.get("certification") or item.get("certification") or "").strip(),
        "status": str(facts.get("status") or "").strip().upper(),
        "rating_source": rating_source,
        "rating_value": rating_value,
        "ratings": ratings,
        "language": language if 0 < len(language) <= 3 else "",
    }


def _has_stream_source():
    """True when an enabled stream addon or stream plugin can serve a movie.

    Counts installed sources, not reachable ones: an addon that is briefly
    offline should not make Play flicker away.
    """
    try:
        from . import api
        return api.has_stream_addons(media_type="movie", only_working=False)
    except Exception:
        return True


def _dot():
    dot = Gtk.Label(label="•")
    dot.add_css_class("home-hero-dot-sep")
    return dot


class HeroFacts(Gtk.Box):
    """The banner's two fact lines; refilled when the details arrive. The
    details page shows them too: there ``rating_url(source)`` gives the
    page for the rating ("IMDb"/"TMDB") and ``open_url(url)`` opens it, so
    the rating is a link."""

    def __init__(self, item, rating_url=None, open_url=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        # Gaps above and between the lines come from style.css.
        self.add_css_class("home-hero-facts")
        self._item = item
        self._facts = {}
        self._rating_url = rating_url
        self._open_url = open_url
        self.update({})

    def set_item(self, item, facts=None):
        """Show another title (or the same one with fuller data)."""
        self._item = item
        self.update(facts if facts is not None else self._facts)

    def update(self, facts):
        self._facts = dict(facts or {})
        while (child := self.get_first_child()) is not None:
            self.remove(child)
        meta = hero_meta(self._item, self._facts)
        if meta["line1"]:
            line1 = Gtk.Label(label="  •  ".join(meta["line1"]), xalign=0)
            line1.add_css_class("home-hero-meta")
            self.append(line1)
        row = Gtk.Box(spacing=8)
        if meta["line1"]:
            row.add_css_class("home-hero-facts-second")
        pieces = []
        if meta["certification"] or meta["status"]:
            badge = Gtk.Box(spacing=0, valign=Gtk.Align.CENTER)
            badge.add_css_class("home-hero-cert")
            for i, text in enumerate(t for t in (meta["certification"], meta["status"]) if t):
                if i:
                    sep = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
                    badge.append(sep)
                lbl = Gtk.Label(label=text)
                lbl.add_css_class("home-hero-cert-text")
                badge.append(lbl)
            pieces.append(badge)
        for rating_source, rating_value in meta["ratings"]:
            url = self._rating_url(rating_source) if callable(self._rating_url) else None
            if not rating_value and not (url and callable(self._open_url)):
                continue  # a bare "TMDB" is only worth showing as a link
            rating = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
            src = Gtk.Label(label=rating_source)
            src.add_css_class("home-hero-rating-src")
            src.add_css_class("imdb" if rating_source == "IMDb" else "tmdb")
            rating.append(src)
            if rating_value:
                val = Gtk.Label(label=rating_value)
                val.add_css_class("home-hero-rating-value")
                rating.append(val)
            if url and callable(self._open_url):
                link = Gtk.Button(child=rating, valign=Gtk.Align.CENTER)
                link.add_css_class("flat")
                link.add_css_class("home-hero-rating-link")
                link.set_tooltip_text(url)
                link.connect("clicked", lambda *_a, u=url: self._open_url(u))
                rating = link
            pieces.append(rating)
        if meta["language"]:
            lang = Gtk.Label(label=meta["language"])
            lang.add_css_class("home-hero-meta")
            pieces.append(lang)
        for i, piece in enumerate(pieces):
            if i:
                row.append(_dot())
            row.append(piece)
        if pieces:
            self.append(row)


def cover_rect(image_w, image_h, frame_w, frame_h, left=0, top=0):
    """(x, y, width, height) of an image covering a frame, centred, seen from
    a widget whose corner is at (``left``, ``top``) in that frame."""
    scale = max(frame_w / image_w, frame_h / image_h)
    w, h = image_w * scale, image_h * scale
    return (frame_w - w) / 2 - left, (frame_h - h) / 2 - top, w, h


class TopCoverPicture(Gtk.Picture):
    """A picture that covers its area like ContentFit.COVER, but keeps the
    image's top edge instead of its centre.

    The banner is much wider than a backdrop is tall, so a centred cover cut
    the top of the picture, where faces and titles usually are (the details
    page, nearly as tall as the image, hardly crops). Trimming from the bottom
    only loses what the banner's fade and text cover anyway.

    With ``frame`` (Home's window backdrop layer) the image is placed as if
    it covered that whole layer, like the details page's artwork. The backdrop
    below the banner shows the same image in the same place, so it runs on
    without a break, also while the feed scrolls."""

    __gtype_name__ = "PopcornBoxTopCoverPicture"

    frame = None

    def do_snapshot(self, snapshot):
        paintable = self.get_paintable()
        w, h = self.get_width(), self.get_height()
        if paintable is None or w <= 0 or h <= 0:
            return
        iw, ih = paintable.get_intrinsic_width(), paintable.get_intrinsic_height()
        if iw <= 0 or ih <= 0:
            Gtk.Picture.do_snapshot(self, snapshot)
            return
        scale = max(w / iw, h / ih)
        dw, dh = iw * scale, ih * scale
        x, y = (w - dw) / 2, 0
        frame = self.frame
        if frame is not None and frame.get_visible() and frame.get_width() > 0 and frame.get_height() > 0:
            ok, origin = self.compute_point(frame, Graphene.Point().init(0, 0))
            if ok:
                x, y, dw, dh = cover_rect(iw, ih, frame.get_width(), frame.get_height(), origin.x, origin.y)
        snapshot.push_clip(Graphene.Rect().init(0, 0, w, h))
        snapshot.save()
        snapshot.translate(Graphene.Point().init(x, y))
        paintable.snapshot(snapshot, dw, dh)
        snapshot.restore()
        snapshot.pop()


class HomeHero(Gtk.Overlay):
    """Rotating featured-title banner. ``on_open(item, auto_play=False)``
    opens a title's details page (and starts playback with ``auto_play``)."""

    def __init__(self, items, on_open, bottom_fade=None):
        super().__init__()
        # Optional factory for a widget laid over each slide's bottom, between
        # the scrim and the text (window_backdrop.hero_fade).
        self._bottom_fade = bottom_fade
        self._items = list(items)
        # Runtime, age rating, IMDb rating...: looked up per title after the
        # banner is built (hero_details), filled in as they arrive.
        self._facts_widgets = {}
        # Description labels, shortened when the banner is short.
        self._descriptions = []
        # Per slide: {item, title, logo, missing, requested} for live title/logo toggling.
        self._title_slots = []
        self._desc_lines = hero_desc_lines(HERO_HEIGHT)
        self._on_open = on_open
        self._index = 0
        self._timer_id = 0
        self._hovered = False
        # Paused while scrolled out of view (hero_header.py), so the blurred
        # Home backdrop keeps the last image seen.
        self._paused = False
        # Called after the slide changes (window_backdrop follows it).
        self.on_slide_changed = None
        self._dots = []
        self._backdrops = []
        self._slides = []  # one per item
        self._incoming = []  # slides still waiting for their picture
        self._deferred = []  # other titles, waiting for their slide to be out of view
        self._frame = None
        # Called with (old item, new item) once a slide has been replaced.
        self.on_item_replaced = None
        self._is_home_hero = True

        self.add_css_class("home-hero")
        # Widget margins (not CSS) so Home's fit-to-window maths can read them.
        # Same inset at the sides and below. No top margin: the header bar
        # leaves enough room.
        from . import appearance
        self.set_margin_start(appearance.EDGE_INSET)
        self.set_margin_end(appearance.EDGE_INSET)
        self.set_margin_top(0)
        self.set_margin_bottom(appearance.EDGE_INSET)
        self.set_hexpand(True)
        self.set_size_request(-1, HERO_HEIGHT)
        self.set_overflow(Gtk.Overflow.HIDDEN)

        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.set_transition_duration(600)
        self._stack.set_hhomogeneous(True)
        self._stack.set_vhomogeneous(True)
        # Play needs somewhere to get a stream from: an enabled stream addon or
        # a Nuvio/custom stream plugin. Without one it could only fail, so the
        # slides offer Details alone. Re-read on every slide change, since a
        # cached Home view keeps this banner after an addon is installed.
        self._can_play = _has_stream_source()
        self._play_buttons = []
        for item in self._items:
            slide = self._build_slide(item)
            self._slides.append(slide)
            self._stack.add_child(slide)
        self.set_child(self._stack)
        from . import hero_details
        hero_details.fetch_all_async(self._items, self._on_facts)

        self._controls = None
        if len(self._items) > 1:
            # Together at the bottom right: at the sides the left arrow would
            # sit on the title.
            controls = Gtk.Box(spacing=8, halign=Gtk.Align.END, valign=Gtk.Align.END)
            controls.add_css_class("home-hero-controls")
            controls.append(self._build_nav_button("go-previous-symbolic", -1))
            controls.append(self._build_dots())
            controls.append(self._build_nav_button("go-next-symbolic", 1))
            self.add_overlay(controls)
            self._controls = controls

        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda *_a: self._set_hovered(True))
        motion.connect("leave", lambda *_a: self._set_hovered(False))
        self.add_controller(motion)

        # Rotate only while the banner is on screen; a hidden Home view or a
        # dropped one stops its timer instead of ticking in the background.
        self.connect("map", lambda *_a: self._start_timer())
        self.connect("unmap", lambda *_a: self._stop_timer())
        self.connect("destroy", lambda *_a: self._stop_timer())
        self._show(0, animate=False)

    def paint_first_slide_from_cache(self):
        """Paint the first slide's backdrop now if it is on disk (decoded on
        this thread, about 20 ms): the banner then has its picture from its
        first frame instead of after the background loader gets to it."""
        from .movie_widget import cached_texture
        if not self._slides or self.first_image_ready():
            return False
        texture = cached_texture(hero_backdrop_url(self._items[0]))
        if texture is None:
            return False
        self._slides[0].hero_parts["backdrop"].set_paintable(texture)
        return True

    def first_image_ready(self):
        """True once the first slide's backdrop is painted (Home's first
        launch waits for it, so the banner does not appear empty)."""
        return bool(self._slides) and self._slides[0].hero_parts["backdrop"].get_paintable() is not None

    def _on_facts(self, item, facts):
        for widget in self._facts_widgets.get(id(item), []):
            widget.update(facts)

    def set_hero_height(self, height):
        """Resize the banner (Home fits it to the window). The title and
        facts stay as they are, as on the details page."""
        if self.get_size_request()[1] != height:
            self.set_size_request(-1, height)
        self._desc_lines = hero_desc_lines(height)
        for desc in self._descriptions:
            self._set_desc_lines(desc, self._desc_lines)

    @staticmethod
    def _set_desc_lines(desc, lines):
        desc.set_visible(lines > 0)
        if lines > 0:
            desc.set_lines(lines)

    def set_backdrop_frame(self, frame):
        """Place the artwork as part of ``frame``'s (TopCoverPicture.frame)."""
        self._frame = frame
        for picture in self._backdrops:
            picture.frame = frame
            picture.queue_draw()

    def redraw_backdrop(self):
        """Redraw the shown slide's artwork: it stays put in the window while
        the banner scrolls (TopCoverPicture.frame)."""
        slide = self._stack.get_visible_child()
        child = slide.get_first_child() if slide is not None else None
        while child is not None:
            if isinstance(child, TopCoverPicture) or child.has_css_class("home-hero-fade"):
                child.queue_draw()
            child = child.get_next_sibling()

    # --- replacing slides -------------------------------------------------------

    def _index_of(self, item):
        return next((i for i, it in enumerate(self._items) if it is item), None)

    def replace_item(self, old, new):
        """Show ``new`` in ``old``'s place once its picture has downloaded;
        until then (or if it never does) the slide stays as it is."""
        if self._index_of(old) is None:
            return
        slide = self._build_slide(new)
        self._incoming.append(slide)
        from . import hero_details
        hero_details.fetch_all_async([new], self._on_facts)
        picture = slide.hero_parts["backdrop"]

        def arrived(*_a):
            if picture.get_paintable() is None or not any(s is slide for s in self._incoming):
                return
            self._incoming = [s for s in self._incoming if s is not slide]
            self._place(old, new, slide)

        picture.connect("notify::paintable", arrived)
        arrived()

    def _place(self, old, new, slide):
        i = self._index_of(old)
        if i is None:
            self._forget_slide(slide)
            return
        if i == self._index and len(self._items) > 1 and new.get("id") != old.get("id"):
            # Another title must not appear under the pointer.
            self._deferred.append((old, new, slide))
            return
        previous = self._slides[i]
        self._items[i], self._slides[i] = new, slide
        if i < len(self._dots):
            self._dots[i].set_tooltip_text(display_title(new))
        self._stack.add_child(slide)
        if i == self._index:
            self._stack.set_visible_child(slide)
        self._drop_slide(previous)
        if callable(self.on_item_replaced):
            self.on_item_replaced(old, new)
        if i == self._index and callable(self.on_slide_changed):
            self.on_slide_changed()

    def remove_item(self, item):
        """Take a title out. True while the banner has any left."""
        i = self._index_of(item)
        if i is None:
            return bool(self._items)
        current = self._index
        del self._items[i]
        slide = self._slides.pop(i)
        if self._dots:
            dot = self._dots.pop(i)
            dot.get_parent().remove(dot)
        if self._items:
            self._show(current - 1 if i < current else current)
            if len(self._items) < 2:
                self._stop_timer()
                if self._controls is not None:
                    self._controls.set_visible(False)
        self._drop_slide(slide)
        return bool(self._items)

    def _drop_slide(self, slide):
        """Remove a slide after the crossfade that may still show it."""
        self._forget_slide(slide)

        def remove():
            if slide.get_parent() is self._stack:
                self._stack.remove(slide)
            return False

        GLib.timeout_add(self._stack.get_transition_duration() + 100, remove)

    def _forget_slide(self, slide):
        parts = slide.hero_parts
        self._facts_widgets.pop(id(parts["item"]), None)
        self._backdrops = [p for p in self._backdrops if p is not parts["backdrop"]]
        self._title_slots = [s for s in self._title_slots if s is not parts["slot"]]
        self._descriptions = [d for d in self._descriptions if d is not parts["desc"]]
        self._play_buttons = [p for p in self._play_buttons if p is not parts["play"]]

    # --- building -------------------------------------------------------------

    def _build_slide(self, item):
        slide = Gtk.Overlay()

        backdrop = TopCoverPicture()
        backdrop.set_can_shrink(True)
        backdrop.set_content_fit(Gtk.ContentFit.COVER)
        backdrop.set_hexpand(True)
        backdrop.set_vexpand(True)
        backdrop.add_css_class("home-hero-backdrop")
        # Decoded at full size, like the details page: a 16:9 crop here would
        # be cropped again by the much wider banner and scaled up (blurry).
        load_image_into_picture(hero_backdrop_url(item), backdrop, is_priority=True)
        backdrop.frame = self._frame
        self._backdrops.append(backdrop)
        slide.set_child(backdrop)

        scrim = Gtk.Box()
        scrim.add_css_class("home-hero-scrim")
        scrim.set_can_target(False)
        slide.add_overlay(scrim)
        if callable(self._bottom_fade):
            fade = self._bottom_fade()
            if fade is not None:
                fade.follow_picture(backdrop)
                slide.add_overlay(fade)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        info.add_css_class("home-hero-info")
        info.set_halign(Gtk.Align.START)
        info.set_valign(Gtk.Align.FILL)

        title_text = display_title(item)
        title = Gtk.Label(label=title_text, xalign=0)
        title.add_css_class("home-hero-title")
        title.set_wrap(True)
        title.set_lines(2)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_max_width_chars(28)

        logo = make_logo_picture(*HERO_LOGO_MAX)
        logo.add_css_class("home-hero-logo")
        logo.set_alternative_text(title_text)
        # At the slot's bottom, so text or artwork of any height leaves the
        # facts where they are.
        title_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        title_area.set_size_request(-1, HERO_LOGO_MAX[1])
        title_area.set_vexpand(False)
        title_area.append(Gtk.Box(vexpand=True))
        title_area.append(logo)
        title_area.append(title)
        info.append(title_area)

        slot = {
            "item": item,
            "title": title,
            "logo": logo,
            "missing": False,
            "requested": False,
        }
        self._title_slots.append(slot)
        self._apply_title_slot(slot)

        facts = HeroFacts(item)
        self._facts_widgets.setdefault(id(item), []).append(facts)
        facts.add_css_class("details-hero-facts")
        # Takes the free height, which keeps the rest at the bottom.
        facts.set_vexpand(True)
        facts.set_valign(Gtk.Align.START)
        info.append(facts)

        # One paragraph: the 3-line limit counts each paragraph on its own, so
        # a multi-paragraph overview grew the banner and pushed the title out.
        desc = None
        overview = " ".join((item.get("description") or item.get("overview") or "").split())
        if overview:
            desc = Gtk.Label(label=overview, xalign=0)
            desc.add_css_class("home-hero-overview")
            desc.set_wrap(True)
            self._set_desc_lines(desc, self._desc_lines)
            desc.set_ellipsize(Pango.EllipsizeMode.END)
            desc.set_max_width_chars(HERO_DESC_WIDTH)
            self._descriptions.append(desc)

        buttons = Gtk.Box(spacing=10)
        buttons.add_css_class("home-hero-buttons")
        play = Gtk.Button()
        play.set_child(Adw.ButtonContent(icon_name="media-playback-start-symbolic", label=_("Play")))
        play.add_css_class("pill")
        play.add_css_class("home-hero-play")
        play.connect("clicked", lambda *_a, it=item: self._open(it, auto_play=True))
        details = Gtk.Button()
        details.set_child(Adw.ButtonContent(icon_name="help-about-symbolic", label=_("Details")))
        details.add_css_class("pill")
        details.add_css_class("home-hero-details")
        details.connect("clicked", lambda *_a, it=item: self._open(it))
        # A series has no episode picked yet, so it only offers Details.
        if str(item.get("type") or item.get("media_type") or "movie").lower() == "movie":
            play.set_visible(self._can_play)
            self._play_buttons.append(play)
            buttons.append(play)
        else:
            play = None
        buttons.append(details)
        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        if desc is not None:
            bottom.append(desc)
        bottom.append(buttons)
        info.append(bottom)

        slide.add_overlay(info)
        slide.hero_parts = {"item": item, "backdrop": backdrop, "slot": slot, "desc": desc, "play": play,
                            "facts": facts}
        return slide

    def _build_nav_button(self, icon, step):
        btn = Gtk.Button(icon_name=icon)
        btn.add_css_class("circular")
        btn.add_css_class("osd")
        btn.add_css_class("home-hero-nav")
        btn.set_valign(Gtk.Align.CENTER)
        btn.set_tooltip_text(_("Previous") if step < 0 else _("Next"))
        btn.connect("clicked", lambda *_a: self._step(step))
        return btn

    def _build_dots(self):
        box = Gtk.Box(spacing=6)
        box.add_css_class("home-hero-dots")
        box.set_valign(Gtk.Align.CENTER)
        for i in range(len(self._items)):
            dot = Gtk.Button()
            dot.add_css_class("home-hero-dot")
            dot.set_tooltip_text(display_title(self._items[i]))
            dot.connect("clicked", lambda d: (self._show(self._dots.index(d)), self._restart_timer()))
            box.append(dot)
            self._dots.append(dot)
        return box

    # --- behaviour --------------------------------------------------------------

    def _open(self, item, auto_play=False):
        if not callable(self._on_open):
            return
        if auto_play:
            self._on_open(dict(item), auto_play=True)
        else:
            self._on_open(dict(item))

    def _show(self, index, animate=True):
        if not self._items:
            return
        self._index = index % len(self._items)
        can_play = _has_stream_source()
        if can_play != self._can_play:
            self._can_play = can_play
            for play in self._play_buttons:
                play.set_visible(can_play)
        if not animate:
            self._stack.set_transition_type(Gtk.StackTransitionType.NONE)
        self._stack.set_visible_child(self._slides[self._index])
        if not animate:
            self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        for i, dot in enumerate(self._dots):
            if i == self._index:
                dot.add_css_class("active")
            else:
                dot.remove_css_class("active")
        if callable(self.on_slide_changed):
            self.on_slide_changed()
        waiting, self._deferred = self._deferred, []
        for old, new, slide in waiting:
            self._place(old, new, slide)

    def slide_art(self, item):
        """What ``item``'s slide already shows, for the details page it opens:
        {"backdrop", "real_backdrop", "logo", "facts"} (pictures as loaded)."""
        from . import hero_details
        slide = next((s for s in self._slides if s.hero_parts["item"].get("id") == item.get("id")), None)
        if slide is None:
            return {}
        parts = slide.hero_parts
        return {
            "backdrop": parts["backdrop"].get_paintable(),
            "real_backdrop": hero_details.has_backdrop(parts["item"]),
            "logo": parts["slot"]["logo"].get_paintable(),
            "facts": dict(parts["facts"]._facts),
        }

    def current_item(self):
        return self._items[self._index] if self._items else None

    def set_paused(self, paused):
        """Stop rotating (e.g. while scrolled out of view)."""
        self._paused = bool(paused)

    def _apply_title_slot(self, slot):
        use_image = bool(app_prefs.get("poster_title_image"))
        logo = slot["logo"]
        title = slot["title"]
        if not use_image:
            logo.set_visible(False)
            title.set_visible(True)
            return
        if slot["missing"]:
            logo.set_visible(False)
            title.set_visible(True)
            return
        logo.set_visible(True)
        title.set_visible(False)
        if not slot["requested"]:
            slot["requested"] = True

            def _on_missing(s=slot):
                s["missing"] = True
                s["logo"].set_visible(False)
                s["title"].set_visible(True)

            load_title_logo(slot["item"], logo, *HERO_LOGO_MAX, on_missing=_on_missing)

    def sync_title_image(self):
        """Apply the ``poster_title_image`` setting to existing hero slides."""
        for slot in self._title_slots:
            self._apply_title_slot(slot)

    def _step(self, delta):
        self._show(self._index + delta)
        self._restart_timer()

    def _set_hovered(self, hovered):
        self._hovered = hovered

    def _tick(self):
        if not self.get_mapped():
            self._timer_id = 0
            return GLib.SOURCE_REMOVE
        if not self._hovered and not self._paused:
            self._show(self._index + 1)
        return GLib.SOURCE_CONTINUE

    def _start_timer(self):
        if self._timer_id or len(self._items) < 2:
            return
        self._timer_id = GLib.timeout_add_seconds(HERO_ROTATE_SECONDS, self._tick)

    def _stop_timer(self):
        if self._timer_id:
            GLib.source_remove(self._timer_id)
            self._timer_id = 0

    def _restart_timer(self):
        self._stop_timer()
        if self.get_mapped():
            self._start_timer()

