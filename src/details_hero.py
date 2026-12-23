# details_hero.py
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

"""The details page's hero: rating badges, title artwork, fitting the hero to the first screen, and the facts line with its TMDB lookup."""

import re
from .utils import open_uri
import threading
from .movie_widget import load_image_into_picture
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk


class DetailsHeroMixin:
    """The details page's hero: rating badges, title artwork, fitting the hero to the first screen, and the facts line with its TMDB lookup."""

    @staticmethod
    def _build_rating_badge(source, css_class):
        """[IMDb 7.4]-style badge button; the value label is returned too."""
        btn = Gtk.Button()
        btn.add_css_class("rating-badge")
        btn.add_css_class(css_class)
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tag = Gtk.Label(label=source)
        tag.add_css_class("rating-badge-tag")
        value = Gtk.Label(label="")
        value.add_css_class("rating-badge-value")
        box.append(tag)
        box.append(value)
        btn.set_child(box)
        btn.set_visible(False)
        return btn, value

    def _set_rating_badge(self, btn, value_label, rating, url, hid_attr):
        old = getattr(self, hid_attr, None)
        if old:
            try:
                btn.disconnect(old)
            except Exception:
                pass
            setattr(self, hid_attr, None)
        text = ""
        if rating not in (None, "", 0, "0", "0.0", "N/A"):
            try:
                text = f"{float(rating):.1f}"
            except (TypeError, ValueError):
                text = str(rating)
        if not text:
            btn.set_visible(False)
            return
        value_label.set_text(text)
        btn.set_tooltip_text(url or "")
        btn.set_sensitive(bool(url))
        if url:
            setattr(self, hid_attr, btn.connect("clicked", lambda b: open_uri(url, self.window)))
        btn.set_visible(True)

    # What the page started with (the Home banner's slide, or title artwork
    # remembered for the title), while the page keeps it.
    _hero_art = None
    _other_logo_url = None  # the loaded details' own, if that one fails

    def adopt_hero_art(self, art):
        """Show the banner slide's pictures and facts from the first frame
        (HomeHero.slide_art) and keep the pictures when the page's own arrive."""
        if getattr(self, "_is_content_filtered", False):
            return
        self._hero_art = art
        details = getattr(self, "movie_details", None) or {}
        self._check_hero_art(details)
        if self._hero_art is None:
            return
        for name, picture in (("backdrop", self.backdrop_pic), ("logo", self.title_logo)):
            if art.get(name) is None:
                continue
            if name == "logo" or art.get("real_backdrop"):
                picture._popcornbox_image_url = ""  # a load still on its way is not wanted
            picture.set_paintable(art[name])
        if art.get("facts"):
            self._hero_lookup_facts = dict(art["facts"])
            self._refresh_hero_facts(details)

    # How long the text title is held back for artwork that is on its way.
    TITLE_LOGO_WAIT_MS = 700

    def _start_with_known_art(self):
        """Any card: the title artwork and facts remembered from before are
        asked for at once, not after the cast lookup."""
        if self.is_channel or self.is_collection or getattr(self, "_is_content_filtered", False):
            return
        from . import hero_details, title_logos
        item = hero_details.identified({**(self.movie_stub or {}), "type": self.media_type})
        facts = hero_details.known(item)
        if facts:
            self._hero_lookup_facts = dict(facts)
            self._refresh_hero_facts(getattr(self, "movie_details", None) or {})
        asked = self._title_logo_url  # the saved details name it
        # By the card's own id, or its match's.
        own = {**(self.movie_stub or {}), "type": self.media_type}
        url = asked or title_logos.cached_logo(title_logos.item_key(own)) \
            or title_logos.cached_logo(title_logos.item_key(item))
        if not url:
            return
        tmdb_id, _kind = hero_details._tmdb_ref(item)
        ids = {"imdb_id": title_logos._imdb_id(item), "tmdb_id": tmdb_id}
        self._hero_art = {"logo": url, "facts": {k: v for k, v in ids.items() if v}}
        if not asked:
            self._load_title_logo(url, on_error=self._on_known_logo_failed)
        if self.title_logo.get_paintable() is None:
            self.title_hbox.set_opacity(0)
            GLib.timeout_add(self.TITLE_LOGO_WAIT_MS, lambda: self.title_hbox.set_opacity(1) and False)

    def _on_known_logo_failed(self):
        self.title_hbox.set_opacity(1)
        self._hero_art = None
        self._title_logo_url = None
        other, self._other_logo_url = self._other_logo_url, None
        self._set_title_logo(other)
        return False

    def _load_backdrop(self, url):
        """The backdrop for ``url``, once: at full size (catalogs name TMDB's
        780px copy, the details the 1280px one), after what is on disk."""
        from .hero_details import hero_url
        from . import movie_widget
        full = hero_url({"background": url})
        if not full or full == self._backdrop_url:
            return
        self._backdrop_url = full
        ready = movie_widget.texture_now(full)
        if ready is None and self.backdrop_pic.get_paintable() is None and url != full:
            small = movie_widget.texture_now(url)
            if small is not None:
                self.backdrop_pic.set_paintable(small)
        if ready is not None:
            self.backdrop_pic._popcornbox_image_url = full
            self.backdrop_pic.set_paintable(ready)
            return

        def failed():
            if self._backdrop_url == full:
                self._backdrop_url = None  # asked for again with the next details
            return False

        movie_widget.load_image_into_picture(full, self.backdrop_pic, on_error=failed, is_priority=True)

    def _check_hero_art(self, details):
        """Let go of the pictures the page started with when the details turn
        out to be another title's (a provider's card matched anew)."""
        if not self._hero_art:
            return
        facts, ids = self._hero_art.get("facts") or {}, self._details_ids(details)
        if any(facts.get(k) and ids.get(k) and str(facts[k]) != str(ids[k]) for k in ("imdb_id", "tmdb_id")):
            self._hero_art = None
            self._title_logo_url = None
            self.title_logo._popcornbox_image_url = ""
            self.title_logo.set_paintable(None)
            self.title_hbox.set_opacity(1)

    def _keeps_hero(self, name):
        art = self._hero_art
        return bool(art and art.get(name) is not None and (name == "logo" or art.get("real_backdrop")))

    def _set_title_logo(self, url):
        if not url or url == self._title_logo_url:
            return
        if self._keeps_hero("logo"):
            self._other_logo_url = url
            return
        self._load_title_logo(url, on_error=self._on_known_logo_failed)

    def _load_title_logo(self, url, on_error=None):
        self._title_logo_url = url
        # Decoded at 2x the display box for HiDPI, from the largest artwork
        # (TMDB's original rather than its 500px copy), and only ever shrunk,
        # so it is resized once and stays crisp. LogoPicture shows it at the
        # box size.
        from .movie_widget import texture_now
        from .title_logos import sized_logo_url
        max_w, max_h = self.TITLE_LOGO_MAX
        sized = sized_logo_url(url, max_w * 2)
        fit = {"width": max_w * 2, "height": max_h * 2, "crop": False, "upscale": False}
        ready = texture_now(sized, max_bytes=150_000, **fit)
        if ready is not None:
            self.title_logo._popcornbox_image_url = sized
            self.title_logo.set_paintable(ready)
            return
        load_image_into_picture(sized, self.title_logo, on_error=on_error, is_priority=True, **fit)

    def _remember_title_logo(self):
        """For the title's next page and its cards."""
        from . import database, hero_details, title_logos
        if not self._title_logo_url or self.is_channel or self.is_collection or database._is_testing():
            return
        item = hero_details.identified({**(self.movie_stub or {}), "type": self.media_type})
        keys = {title_logos.item_key(item)}
        if str(self._start_id or "").startswith("tmdb:"):
            # The card names it by TMDB id, the loaded details by IMDb id.
            keys.add(title_logos.item_key({"id": self._start_id, "type": self.media_type}))
        for key in keys:
            title_logos.remember_logo(key, self._title_logo_url)

    # Gap between title + genres and the rest of the hero: it stretches so the
    # hero fills the first screen and the next section starts below the fold
    # (HERO_FOLD_SLACK past it, covering the section's own top spacing), but
    # never beyond HERO_GAP_MAX, so very tall screens do not get a huge hole.
    HERO_GAP_MIN = 32

    HERO_GAP_MIN_EPISODE = 8   # the picked episode's block is tall

    HERO_GAP_MAX = 360

    HERO_FOLD_SLACK = 0

    def _queue_hero_fit(self):
        if getattr(self, "_hero_fit_pending", False):
            return
        self._hero_fit_pending = True
        GLib.idle_add(self._fit_hero_to_view)

    def _fit_hero_to_view(self):
        """Pin the hero's bottom group (buttons, ratings, synopsis) to the
        bottom of the first screen: the hero is one screen tall (plus
        HERO_FOLD_SLACK) and the gap under the genres absorbs the rest, so
        content arriving above or below never moves the group. On very tall
        screens the gap stops at HERO_GAP_MAX."""
        self._hero_fit_pending = False
        if getattr(self, "_destroyed", False):
            return False
        page = int(self._left_vadjustment.get_page_size())
        if page <= 0:
            return False
        width = self.hero_detail_vbox.get_width() or 600
        _min, natural, _b1, _b2 = self.hero_detail_vbox.measure(Gtk.Orientation.VERTICAL, width)
        content = natural + self.hero_detail_vbox.get_margin_top() + self.hero_detail_vbox.get_margin_bottom()
        height = min(page + self.HERO_FOLD_SLACK, content + self.HERO_GAP_MAX)
        min_gap = self.HERO_GAP_MIN_EPISODE if self.ep_info_box.get_visible() else self.HERO_GAP_MIN
        height = max(height, content + min_gap)
        if height != getattr(self, "_hero_height", None):
            self._hero_height = height
            self.hero_box.set_size_request(-1, height)
        return False

    # Largest box the title artwork is fitted into (keeps its aspect ratio).
    TITLE_LOGO_MAX = (440, 130)

    def _on_title_logo_loaded(self, picture, _pspec):
        # Swap the text title for the artwork only once it has loaded.
        paintable = picture.get_paintable()
        loaded = paintable is not None
        if loaded:
            # LogoPicture measures itself from the new artwork.
            picture.queue_resize()
            self._remember_title_logo()
        picture.set_visible(loaded)
        self.title_hbox.set_visible(not loaded)
        self._queue_hero_fit()

    def _rating_links_dict(self):
        if not isinstance(getattr(self, "_rating_links", None), dict):
            self._rating_links = {}
        return self._rating_links

    def _tmdb_kind(self, details=None):
        """'movie' or 'tv' for TMDB links: TMDB's own kind when known (an IMDb
        id opened as a series may be a TMDB movie), else the page's type."""
        details = details or {}
        kind = str(details.get("tmdb_type") or "").lower()
        if kind in ("movie", "tv"):
            return kind
        media = details.get("type") or self.media_type
        return "tv" if media in ("series", "anime", "tv") else "movie"

    def _rating_page_url(self, source):
        url = self._rating_links_dict().get(source) or (getattr(self, "_cc_rating_links", None) or {}).get(source)
        facts = dict(getattr(self, "_hero_lookup_facts", None) or {})
        if not url:
            # Ids the loaded details already carry (a new title has no rating
            # links yet, but its IMDb / TMDB pages exist).
            for key, value in self._details_ids(getattr(self, "movie_details", None)).items():
                facts.setdefault(key, value)
        if not url and source == "IMDb":
            # The lookup found the IMDb id (TMDB external ids) the details lacked.
            tt = str(facts.get("imdb_id") or "")
            if tt.startswith("tt"):
                url = f"https://www.imdb.com/title/{tt.split(':')[0]}/"
        if not url and source == "TMDB":
            # The lookup resolved the TMDB title (and its kind) from the IMDb id.
            tmdb_id = str(facts.get("tmdb_id") or "")
            if tmdb_id.isdigit():
                kind = facts.get("tmdb_type") if facts.get("tmdb_type") in ("movie", "tv") else self._tmdb_kind()
                url = f"https://www.themoviedb.org/{kind}/{tmdb_id}"
        return url

    def _facts_item(self, details):
        """The catalog-style item HeroFacts reads: stub plus loaded details."""
        item = dict(self.movie_stub or {})
        item.update({k: v for k, v in (details or {}).items() if v not in (None, "", [])})
        # A channel (YouTube, live TV) is neither a Movie nor a Series.
        item["type"] = "channel" if self.is_channel else (self.media_type or item.get("type") or "movie")
        genres = item.get("genre") or item.get("genres") or []
        if isinstance(genres, str):
            genres = [g for g in re.split(r"\s*,\s*", genres) if g]
        item["genres"] = [str(g).strip() for g in genres if g and str(g).strip()]
        if not item.get("original_language"):
            # Details name the language ("Hindi"); the fact line shows its code.
            from . import database
            code = database.get_language_code(item.get("language"))
            if code:
                item["original_language"] = code
        return item

    @staticmethod
    def _fact_runtime(value):
        """'142', 142 or '142 min' -> '2h 22m', as the Home banner writes it;
        other text ('2h 22m', 'Live') as is."""
        from .hero_details import format_runtime
        text = str(value or "").strip()
        m = re.fullmatch(r"(\d+)\s*(?:m|min|mins|minutes)?\.?", text, re.IGNORECASE)
        return format_runtime(int(m.group(1))) if m else text

    def _hero_facts_inputs(self, details):
        """(item, facts) for HeroFacts from ``details``, the page's ratings
        (details, then TMDB / Cinemeta extras) and the looked-up facts."""
        details = details or {}
        ratings = {**(getattr(self, "_page_ratings", None) or {}), **(getattr(self, "_cc_ratings", None) or {})}
        item = self._facts_item(details)
        # imdbRating holds TMDB's score when the metadata is TMDB's, and a
        # card's rating may be IMDb's: only the ratings above say which.
        item.pop("imdbRating", None)
        item.pop("vote_average", None)
        if ratings.get("tmdb_rating"):
            item["rating"] = ratings["tmdb_rating"]  # hero_meta reads it as TMDB's
        else:
            item.pop("rating", None)
        facts = {}
        if str(details.get("certification") or "").strip():
            facts["certification"] = str(details["certification"]).strip()
        runtime = self._fact_runtime(details.get("runtime"))
        if runtime:
            facts["runtime"] = runtime
        facts.update(getattr(self, "_hero_lookup_facts", None) or {})
        if ratings.get("imdb_rating"):
            facts["imdb_rating"] = ratings["imdb_rating"]  # the page's own rating wins
        if ratings.get("tmdb_rating"):
            facts["tmdb_rating"] = ratings["tmdb_rating"]
        for key, value in self._details_ids(details).items():
            facts.setdefault(key, value)  # links even before the title has a rating
        return item, facts

    @staticmethod
    def _details_ids(details):
        """{"imdb_id", "tmdb_id", "tmdb_type"} the loaded details carry."""
        details = details if isinstance(details, dict) else {}
        ids = {}
        tt = next((str(i).split(":")[0] for i in (details.get("imdb_id"), *(details.get("alias_ids") or []))
                   if i and str(i).startswith("tt")), "")
        if tt:
            ids["imdb_id"] = tt
        if str(details.get("tmdb_id") or "").isdigit():
            ids["tmdb_id"] = str(details["tmdb_id"])
            if details.get("tmdb_type") in ("movie", "tv"):
                ids["tmdb_type"] = details["tmdb_type"]
        return ids

    def _hero_lookup_ref(self, item):
        """(tmdb id, IMDb id) the fact lookup can go by, or None when there is
        nothing to look up (no ids, or not a film / series)."""
        if self.is_channel or self.is_collection or str(item.get("type")) not in ("movie", "series", "anime", "tv"):
            return None
        from . import hero_details
        tmdb_id, _c_type = hero_details._tmdb_ref(item)
        tt = next((str(i).split(":")[0] for i in (item.get("imdb_id"), item.get("id"), *(item.get("alias_ids") or []))
                   if i and str(i).startswith("tt")), "")
        return (tmdb_id or "", tt) if (tmdb_id or tt) else None

    def _refresh_hero_facts(self, details):
        """Fill the fact lines from ``details`` now, then from the same TMDB /
        Cinemeta lookup the Home banner uses (cached, usually instant). The
        lookup runs again when the details bring ids it did not have."""
        if getattr(self, "_is_content_filtered", False):
            return
        item, facts = self._hero_facts_inputs(details)
        self.hero_facts.set_item(item, facts)
        ref = self._hero_lookup_ref(item)
        if ref is not None and ref != self._hero_lookup_key:
            self._hero_lookup_key = ref
            self._start_hero_facts_lookup(item, ref)

    def _start_hero_facts_lookup(self, item, ref):
        from . import database, hero_details
        if database._is_testing():
            return  # no network lookups from unit tests
        lookup_item = dict(item)
        if ref[1] and not str(lookup_item.get("imdb_id") or "").startswith("tt"):
            lookup_item["imdb_id"] = ref[1]  # found among alias_ids: fetch() reads imdb_id

        def worker():
            facts = hero_details.fetch(lookup_item)

            def apply():
                if (getattr(self, "_destroyed", False) or getattr(self, "_is_content_filtered", False)
                        or ref != self._hero_lookup_key or not facts):
                    return False  # gone, filtered, or a newer lookup is on its way
                self._hero_lookup_facts = dict(facts)
                details = getattr(self, "movie_details", None) or {}
                tmdb_id = str(facts.get("tmdb_id") or "")
                if details and tmdb_id.isdigit() and not str(details.get("tmdb_id") or "").strip():
                    # Resolved from the IMDb id: the share menu gains its TMDB link.
                    details["tmdb_id"] = tmdb_id
                    if facts.get("tmdb_type") in ("movie", "tv"):
                        details["tmdb_type"] = facts["tmdb_type"]
                    self._update_share_menu(details)
                self._refresh_hero_facts(details)
                return False
            GLib.idle_add(apply)

        threading.Thread(target=worker, daemon=True, name="DetailsFacts").start()

    def _apply_tmdb_extras(self, cc):
        if not cc or getattr(self, "_destroyed", False):
            return
        if cc.get("logo"):
            self._set_title_logo(cc["logo"])
        details = getattr(self, "movie_details", None) or {}
        if cc.get("imdb_rating"):
            tt_id = next((str(i) for i in (details.get("imdb_id"), details.get("id"), self.movie_stub.get("imdb_id"),
                                           *(self.movie_stub.get("alias_ids") or [])) if i and str(i).startswith("tt")), None)
            self._set_rating_badge(self.imdb_btn, self.imdb_value_label, cc["imdb_rating"],
                                   f"https://www.imdb.com/title/{tt_id.split(':')[0]}/" if tt_id else None, "_imdb_btn_hid")
            if tt_id:
                self._rating_links_dict()["IMDb"] = f"https://www.imdb.com/title/{tt_id.split(':')[0]}/"
                self._cc_rating_links["IMDb"] = self._rating_links_dict()["IMDb"]
        if cc.get("tmdb_id"):
            # TMDB goes with IMDb everywhere: the link (and the share menu's
            # Copy TMDB) needs only the id, which the credits lookup resolved
            # from the IMDb id, with TMDB's own movie / tv kind.
            kind = cc.get("tmdb_type") if cc.get("tmdb_type") in ("movie", "tv") else self._tmdb_kind(details)
            if not str(details.get("tmdb_id") or "").strip() or str(details.get("tmdb_id")) == str(cc["tmdb_id"]):
                details["tmdb_id"] = str(cc["tmdb_id"])
                details["tmdb_type"] = kind
            url = f"https://www.themoviedb.org/{kind}/{cc['tmdb_id']}"
            if cc.get("tmdb_rating"):
                self._set_rating_badge(self.tmdb_btn, self.tmdb_value_label, cc["tmdb_rating"], url, "_tmdb_btn_hid")
                details["tmdb_rating"] = cc["tmdb_rating"]
            self._rating_links_dict()["TMDB"] = url
            self._cc_rating_links["TMDB"] = url
            if details:
                self._update_share_menu(details)
        if cc.get("imdb_rating") or cc.get("tmdb_rating"):
            from .home_hero import rating_text
            for key in ("imdb_rating", "tmdb_rating"):
                value = rating_text(cc.get(key))
                if value:
                    self._cc_ratings[key] = value
            self._refresh_hero_facts(details)
        self.render_more_like_this(cc.get("recommendations") or [])
