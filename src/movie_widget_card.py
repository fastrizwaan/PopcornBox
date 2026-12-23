# movie_widget_card.py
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

"""The poster card's own parts: size and appearance, title and meta labels, the hover layer with its play, favourite and watched buttons, the landscape logo, the tooltip and click handling."""

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gtk, Pango
from gettext import gettext as _
from . import i18n
from . import database
from .stream_matching import display_title
from .movie_card_parts import (
    _sync_name_placeholder,
    _clear_title_logo_overlay,
    _add_title_logo_overlay,
    _apply_widget_card_metrics,
    _accepts_keyword,
    format_card_rating,
)


class MovieWidgetCardMixin:
    """The poster card's own parts: size and appearance, title and meta labels, the hover layer with its play, favourite and watched buttons, the landscape logo, the tooltip and click handling."""

    def apply_card_metrics(self, metrics=None):
        """Update card dimensions from ``appearance.item_card_metrics()`` in place."""
        if metrics is None:
            from . import appearance
            metrics = appearance.item_card_metrics(self.movie_data)
        self._shape_metrics = tuple(metrics)
        return _apply_widget_card_metrics(self, metrics)

    def apply_card_appearance(self, metrics=None):
        """Sync all card appearance settings (size, landscape, labels, hover, tooltips) in place."""
        from . import appearance, app_prefs
        if metrics is None:
            metrics = appearance.item_card_metrics(self.movie_data)
        self._shape_metrics = tuple(metrics)
        card_w, poster_h, _card_h, landscape, show_labels = metrics

        old_landscape = getattr(self, "_landscape", False)
        old_show_labels = getattr(self, "_show_labels", show_labels)
        new_title_img = bool(app_prefs.get("poster_title_image"))
        new_text_title = bool(app_prefs.get("poster_text_title"))
        old_title_img = getattr(self, "_title_image_pref", new_title_img)
        old_text_title = getattr(self, "_text_title_pref", new_text_title)

        self._landscape = landscape
        self._show_labels = show_labels
        self._title_image_pref = new_title_img
        self._text_title_pref = new_text_title

        if landscape:
            self.add_css_class("landscape")
        else:
            self.remove_css_class("landscape")

        _apply_widget_card_metrics(self, metrics, force=True)

        if landscape != old_landscape:
            self._load_artwork(card_w, poster_h)

        if (
            landscape != old_landscape
            or show_labels != old_show_labels
            or new_title_img != old_title_img
            or new_text_title != old_text_title
        ):
            _clear_title_logo_overlay(self)
            if landscape:
                self._add_landscape_logo(card_w, poster_h, show_labels)

        self._sync_labels_and_hover(show_labels)
        self._raise_remove_button()
        _sync_name_placeholder(self)
        self._set_card_tooltip(getattr(self, "_card_tooltip_text", ""))
        return True

    def _is_channel_card(self):
        """Live TV and radio cards (their artwork is a channel logo)."""
        from . import appearance
        m = self.movie_data if isinstance(self.movie_data, dict) else {}
        if not appearance.is_live_tv_or_radio_type(m.get("type") or m.get("media_type")):
            return False
        # Series some catalogs type "tv" carry IMDb/TMDB IDs and real posters.
        item_id = str(m.get("id") or m.get("imdb_id") or "")
        return not item_id.startswith(("tt", "tmdb:", "imdb:", "tvdb:"))

    def _sync_labels_and_hover(self, show_labels):
        """Apply the card's label style (``poster_labels_*``) and ``poster_hover_play``."""
        from . import app_prefs, appearance
        label_style = appearance.card_label_style(appearance.card_label_kind(self.movie_data))
        title_overlay = getattr(self, "_poster_title_overlay", None)
        if title_overlay is not None:
            if title_overlay.get_parent() is self.overlay:
                self.overlay.remove_overlay(title_overlay)
            self._poster_title_overlay = None
            self._poster_title_overlay_label = None
        hover_layer = getattr(self, "_hover_layer", None)
        if hover_layer is not None:
            if self.title_label.get_parent() is hover_layer:
                hover_layer.remove(self.title_label)
            if self.meta_box.get_parent() is hover_layer:
                hover_layer.remove(self.meta_box)
            if hover_layer.get_parent() is self.overlay:
                self.overlay.remove_overlay(hover_layer)
            del self._hover_layer
        motion = getattr(self, "_hover_motion", None)
        if motion is not None:
            try:
                self.remove_controller(motion)
            except Exception:
                pass
            self._hover_motion = None
        self._hover_spec = None
        play_layer = getattr(self, "_live_play_layer", None)
        if play_layer is not None:
            if play_layer.get_parent() is self.overlay:
                self.overlay.remove_overlay(play_layer)
            self._live_play_layer = None
        self.hover_play_btn = None
        self.fav_btn = None
        self.seen_btn = None

        if self.title_label.get_parent() is not self:
            if self.title_label.get_parent() is not None:
                self.title_label.get_parent().remove(self.title_label)
            self.append(self.title_label)
        if self.meta_box.get_parent() is not self:
            if self.meta_box.get_parent() is not None:
                self.meta_box.get_parent().remove(self.meta_box)
            self.append(self.meta_box)

        self.title_label.set_visible(True)
        self.title_label.set_wrap(False)
        self.title_label.set_lines(1)
        self.title_label.set_justify(Gtk.Justification.LEFT)
        self.title_label.set_xalign(0.0)
        self.title_label.remove_css_class("pt-card-title-2line")
        self.title_label.remove_css_class("pt-card-hover-title")

        self.year_label.remove_css_class("pt-card-hover-year")
        self.year_label.set_hexpand(True)
        self.rating_label.remove_css_class("pt-card-hover-rating")
        self.rating_label.set_hexpand(True)
        self.rating_label.set_halign(Gtk.Align.END)
        self.rating_label.set_xalign(1.0)
        self.meta_box.set_spacing(4)
        self.meta_box.set_hexpand(True)
        self.meta_box.set_halign(Gtk.Align.FILL)
        has_meta = bool(self.year_label.get_label() or self.rating_label.get_label())
        self.meta_box.set_visible(has_meta)

        title_only = show_labels and label_style == "title_below"
        if title_only:
            self.title_label.set_wrap(True)
            self.title_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            self.title_label.set_lines(2)
            self.title_label.set_justify(Gtk.Justification.CENTER)
            self.title_label.set_xalign(0.5)
            self.title_label.add_css_class("pt-card-title-2line")

        if not show_labels or title_only:
            self._defer_hover_overlay(
                show_bookmark=getattr(self, "_show_bookmark", self.remove_btn_ref is None),
                include_title=not show_labels,
            )
        elif self._plays_directly():
            self._build_live_play_layer()

        # "Title on Card": a portrait card keeps its name over the artwork
        # (many anime posters carry none); hovering swaps it for the hover
        # layer's title, year and rating. Wide cards have their own.
        if (not show_labels and not getattr(self, "_landscape", False)
                and label_style == "overlay"):
            self._add_poster_title_overlay()

    def _add_poster_title_overlay(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.add_css_class("pt-card-title-scrim")
        box.set_valign(Gtk.Align.END)
        box.set_can_target(False)
        label = Gtk.Label(label=self.title_label.get_label() or "", xalign=0)
        label.add_css_class("pt-card-hover-title")
        label.add_css_class("pt-card-poster-title")
        label.set_wrap(True)
        label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        label.set_lines(2)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        label.set_max_width_chars(1)
        label.set_hexpand(True)
        box.append(label)
        hover = getattr(self, "_hover_layer", None)
        box.set_visible(hover is None or not hover.get_visible())
        self.overlay.add_overlay(box)
        if hover is not None and hover.get_parent() is self.overlay:
            # Keep the hover layer (buttons) on top of the title.
            self.overlay.remove_overlay(hover)
            self.overlay.add_overlay(hover)
        self._poster_title_overlay = box
        self._poster_title_overlay_label = label

    def _plays_directly(self):
        """Live TV and music cards: the hover play button starts playing
        (Preferences → Appearance → Play Button on TV and Music)."""
        from . import app_prefs
        if not app_prefs.get("poster_live_play"):
            return False
        m = self.movie_data if isinstance(self.movie_data, dict) else {}
        kind = str(m.get("type") or m.get("media_type") or "").strip().lower()
        if kind in ("music", "radio"):
            return True
        if kind in ("tv", "tvchannel", "live"):
            # "tv" also names series in some catalogs: those carry their
            # IMDb/TMDB IDs; channels carry their provider's own.
            item_id = str(m.get("id") or m.get("imdb_id") or "")
            return not item_id.startswith(("tt", "tmdb:", "imdb:", "tvdb:"))
        return False

    def _new_hover_play_button(self, halign):
        play_btn = Gtk.Button(icon_name="media-playback-start-symbolic")
        play_btn.add_css_class("circular")
        play_btn.add_css_class("pt-card-hover-play")
        play_btn.set_can_focus(False)
        play_btn.set_halign(halign)
        play_btn.set_tooltip_text(_("Play"))
        play_btn.connect("clicked", self._on_hover_play_clicked)
        return play_btn

    def _build_live_play_layer(self):
        """Cards with labels shown: only a play button over the artwork."""
        layer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        layer.add_css_class("pt-card-live-play")
        layer.set_visible(False)
        play_btn = self._new_hover_play_button(Gtk.Align.CENTER)
        play_btn.set_valign(Gtk.Align.CENTER)
        play_btn.set_vexpand(True)
        layer.append(play_btn)
        self.overlay.add_overlay(layer)
        self._live_play_layer = layer
        self.hover_play_btn = play_btn

        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda *_a: layer.set_visible(True))
        motion.connect("leave", lambda *_a: layer.set_visible(False))
        self.add_controller(motion)
        self._hover_motion = motion

    def _set_card_tooltip(self, text):
        """Card tooltips are opt-in (Preferences → Appearance → Card Tooltips)."""
        self._card_tooltip_text = text or ""
        from . import app_prefs
        if app_prefs.get("poster_card_tooltips") and self._card_tooltip_text:
            self.set_tooltip_text(self._card_tooltip_text)
        else:
            self.set_tooltip_text(None)

    def _add_landscape_logo(self, card_w, poster_h, show_labels):
        """Title artwork (or text) over the bottom-left of a wide card's backdrop."""
        self._landscape_logo = _add_title_logo_overlay(
            self, self.overlay, self.movie_data, card_w, poster_h, show_text=not show_labels)

    def _defer_hover_overlay(self, show_bookmark=True, include_title=True):
        """Set the card up for its hover layer, built the first time the
        pointer enters: Home and search make hundreds of cards, most never
        hovered, and the layer's widgets were a large share of each card's
        cost on the UI thread. Until then the widgets it will hold stay off
        the card, as they would sit hidden inside the layer."""
        self._hover_spec = (show_bookmark, include_title)
        for widget in ((self.title_label, self.meta_box) if include_title else (self.meta_box,)):
            if widget.get_parent() is not None:
                widget.get_parent().remove(widget)
        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda *_a: self._set_hover_layer(True))
        motion.connect("leave", lambda *_a: self._set_hover_layer(False))
        self.add_controller(motion)
        self._hover_motion = motion

    def _ensure_hover_layer(self):
        """The hover layer, built now if it was deferred; None for a card
        without one."""
        layer = getattr(self, "_hover_layer", None)
        spec = getattr(self, "_hover_spec", None)
        if layer is None and spec:
            self._hover_spec = None
            self._build_hover_overlay(*spec)
            layer = self._hover_layer
        return layer

    def _build_hover_overlay(self, show_bookmark=True, include_title=True):
        """Hover layer for cards with hidden labels: a dark gradient with a
        play button, the title and a year + accent-coloured rating line, and
        a favourite toggle in the top corner. The title and meta widgets are
        moved here, so later metadata updates still reach them."""
        hover = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        hover.add_css_class("pt-card-hover")
        hover.set_visible(False)

        top = Gtk.Box(spacing=6)
        if show_bookmark:
            self.seen_btn = Gtk.Button()
            self.seen_btn.add_css_class("circular")
            self.seen_btn.add_css_class("pt-card-fav-btn")
            self.seen_btn.set_can_focus(False)
            self.seen_btn.set_halign(Gtk.Align.START)
            self.seen_btn.connect("clicked", self._on_seen_clicked)
            top.append(self.seen_btn)
            self.fav_btn = Gtk.Button()
            self.fav_btn.add_css_class("circular")
            self.fav_btn.add_css_class("pt-card-fav-btn")
            self.fav_btn.set_can_focus(False)
            self.fav_btn.set_halign(Gtk.Align.END)
            self.fav_btn.set_hexpand(True)
            self.fav_btn.connect("clicked", self._on_fav_clicked)
            top.append(self.fav_btn)
        hover.append(top)

        spacer = Gtk.Box()
        spacer.set_vexpand(True)
        hover.append(spacer)

        from . import app_prefs
        landscape = getattr(self, "_landscape", False)
        end = Gtk.Align.END if landscape else Gtk.Align.START
        self.hover_play_btn = None
        if (app_prefs.get("poster_hover_play") or self._plays_directly()) and not getattr(self, "_is_person_card", False):
            play_btn = self._new_hover_play_button(end)
            play_btn.set_margin_bottom(6)
            hover.append(play_btn)
            self.hover_play_btn = play_btn

        moved = (self.title_label, self.meta_box) if include_title else (self.meta_box,)
        for widget in moved:
            if widget.get_parent() is not None:
                widget.get_parent().remove(widget)
            hover.append(widget)
        if include_title:
            self.title_label.add_css_class("pt-card-hover-title")
        self.year_label.add_css_class("pt-card-hover-year")
        self.year_label.set_hexpand(False)
        self.rating_label.add_css_class("pt-card-hover-rating")
        # Year on the left, rating flush right.
        self.rating_label.set_hexpand(True)
        self.rating_label.set_halign(Gtk.Align.END)
        self.rating_label.set_xalign(1.0)
        self.meta_box.set_spacing(10)
        if landscape and include_title:
            # Wide cards name the title over the backdrop (artwork or text);
            # the hover adds only year and rating, bottom-right.
            self.title_label.set_visible(False)
        if landscape:
            self.meta_box.set_hexpand(False)
            self.meta_box.set_halign(Gtk.Align.END)

        self.overlay.add_overlay(hover)
        self._hover_layer = hover
        # Built on first hover, after the card: it would cover the button.
        self._raise_remove_button()

    def _raise_remove_button(self):
        """Keep the remove button above the card's other overlays, which
        stack in the order they're added and would swallow its clicks."""
        button = getattr(self, "remove_btn_ref", None)
        if button is not None:
            self.overlay.remove_overlay(button)
            self.overlay.add_overlay(button)

    def _set_hover_layer(self, shown):
        if not shown and getattr(self, "_hover_layer", None) is None:
            return
        if self._ensure_hover_layer() is None:
            return
        if shown and getattr(self, "fav_btn", None) is not None:
            self._sync_fav_btn()
        if shown and getattr(self, "seen_btn", None) is not None:
            self._sync_seen_btn()
        self._hover_layer.set_visible(shown)
        title_overlay = getattr(self, "_poster_title_overlay", None)
        if title_overlay is not None:
            title_overlay.set_visible(not shown)
        _sync_name_placeholder(self)

    def _sync_fav_btn(self):
        try:
            fav = database.is_favorite(self.movie_data)
        except Exception:
            fav = False
        self.fav_btn.set_icon_name("starred-symbolic" if fav else "non-starred-symbolic")
        self.fav_btn.set_tooltip_text(_("Remove from Favorites") if fav else _("Add to Favorites"))

    def _on_fav_clicked(self, _btn):
        try:
            if database.is_favorite(self.movie_data):
                database.remove_favorite(self.movie_data)
            else:
                database.add_favorite(dict(self.movie_data))
        except Exception as e:
            print(f"[MovieWidget] favourite toggle failed: {e}")
        self._sync_fav_btn()

    def _sync_seen_btn(self):
        try:
            seen = database.is_watched(self.movie_data)
        except Exception:
            seen = False
        self.seen_btn.set_icon_name("eye-open-negative-filled-symbolic" if seen else "eye-closed-symbolic")
        self.seen_btn.set_tooltip_text(_("Mark as Unwatched") if seen else _("Mark as Watched"))
        if seen:
            self.seen_btn.add_css_class("is-seen")
        else:
            self.seen_btn.remove_css_class("is-seen")

    def _on_seen_clicked(self, _btn):
        try:
            if database.is_watched(self.movie_data):
                database.remove_watched(self.movie_data)
            else:
                database.add_watched(dict(self.movie_data))
        except Exception as e:
            print(f"[MovieWidget] watched toggle failed: {e}")
        self._sync_seen_btn()
        if self._hide_when_watched and database.is_hidden_watched(self.movie_data):
            self.set_visible(False)
            parent = self.get_parent()
            if parent is not None and "FlowBoxChild" in type(parent).__name__:
                parent.set_visible(False)

    def _on_hover_play_clicked(self, _btn):
        if not self.click_callback:
            return
        # Movies, live TV and music start playing; a series opens its page
        # to pick an episode.
        kind = str(self.movie_data.get("type") or self.movie_data.get("media_type") or "movie").lower()
        if self._plays_directly() and _accepts_keyword(self.click_callback, "return_to_list"):
            # Back from the player returns to this card's list, not to a
            # details page the user never asked to see.
            self.click_callback(self.movie_data, auto_play=True, return_to_list=True)
            return
        if kind == "movie" or self._plays_directly():
            try:
                self.click_callback(self.movie_data, auto_play=True)
                return
            except TypeError:
                pass
        self.click_callback(self.movie_data)

    def _on_card_released(self, gesture, n_press, x, y):
        if n_press > 1:
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        picked = self.pick(x, y, Gtk.PickFlags.DEFAULT)
        target = picked
        while target is not None:
            if target == self.remove_btn_ref:
                return
            if target == self:
                break
            # Buttons on the card (hover play / favourite) handle their own click.
            if isinstance(target, Gtk.Button):
                return
            target = target.get_parent()
            
        if self.click_callback:
            self.click_callback(self.movie_data)

    def _add_title_and_meta_labels(self, movie_data):
        title_text = display_title(movie_data) or (
            # Posters a CloudStream site lists without names: blank until the title's page answers.
            "" if str(movie_data.get("id") or "").startswith("cloudstream.") else _("Unknown"))
        self.title_label = Gtk.Label(label=title_text)
        self.title_label.set_lines(1)
        self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.title_label.set_max_width_chars(1)
        self.title_label.set_hexpand(True)
        self.title_label.set_halign(Gtk.Align.FILL)
        self.title_label.set_xalign(0.0)
        self.title_label.add_css_class("pt-card-title")
        self.append(self.title_label)
        
        year_str = str(movie_data.get("year", "")) or str(movie_data.get("releaseInfo", ""))
        rating_str = format_card_rating(movie_data)

        self.meta_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.meta_box.set_hexpand(True)
        self.meta_box.set_halign(Gtk.Align.FILL)
        self.meta_box.add_css_class("pt-card-meta-row")

        self.year_label = Gtk.Label(label=year_str)
        self.year_label.set_halign(Gtk.Align.START)
        self.year_label.set_hexpand(True)
        self.year_label.set_xalign(0.0)
        self.year_label.add_css_class("pt-card-year")
        self.year_label.set_visible(bool(year_str))
        self.meta_box.append(self.year_label)

        self.rating_label = Gtk.Label(label=rating_str)
        self.rating_label.set_halign(Gtk.Align.END)
        self.rating_label.set_hexpand(True)
        self.rating_label.set_xalign(1.0)
        self.rating_label.add_css_class("pt-card-rating")
        self.rating_label.set_visible(bool(rating_str))
        self.meta_box.append(self.rating_label)

        self.meta_box.set_visible(bool(year_str or rating_str))
        self.append(self.meta_box)
        return rating_str, title_text, year_str

    def _set_tooltip_from_data(self, movie_data, rating_str, title_text, year_str):
        cat_name = movie_data.get("catalog_name")
        addon_name = movie_data.get("addon_name")
        tooltip_lines = [title_text]
        raw_catalog_name = (movie_data.get("catalog_title") or movie_data.get("raw_title")
                            or movie_data.get("title") or movie_data.get("name"))
        if raw_catalog_name and raw_catalog_name != title_text:
            tooltip_lines.append(_("Release: {name}").format(name=raw_catalog_name))
        sub_meta = []
        if year_str:
            sub_meta.append(f"({year_str})")
        if rating_str:
            sub_meta.append(rating_str)
        if sub_meta:
            tooltip_lines.append(" ".join(sub_meta))
        genres = movie_data.get("genres")
        if genres and isinstance(genres, list):
            tooltip_lines.append(" • ".join(i18n.genre_names(genres[:3])))
        desc = movie_data.get("description") or movie_data.get("overview")
        if desc and desc not in ("No synopsis available.", "Synopsis temporarily unavailable.", "HD"):
            clean_desc = desc.strip().replace("\r", " ").replace("\n", " ")
            if len(clean_desc) > 180:
                clean_desc = clean_desc[:177] + "..."
            tooltip_lines.append(f"\n{clean_desc}")
        if addon_name and cat_name:
            tooltip_lines.append("\n" + _("Catalog: {catalog}").format(catalog=f"{addon_name} · {i18n.display(cat_name)}"))
        elif addon_name:
            tooltip_lines.append("\n" + _("Addon: {addon}").format(addon=addon_name))
        elif cat_name:
            tooltip_lines.append("\n" + _("Catalog: {catalog}").format(catalog=i18n.display(cat_name)))
        self._set_card_tooltip("\n".join(tooltip_lines))

    def _add_poster_with_remove_button(self, icon_container, on_remove_clicked):
        if on_remove_clicked:
            remove_btn = Gtk.Button(icon_name="window-close-symbolic")
            remove_btn.set_can_focus(False)
            remove_btn.add_css_class("card-remove-btn")
            remove_btn.add_css_class("osd")
            remove_btn.add_css_class("circular")
            remove_btn.set_halign(Gtk.Align.END)
            remove_btn.set_valign(Gtk.Align.START)
            remove_btn.set_margin_top(6)
            remove_btn.set_margin_end(6)
            remove_btn.set_tooltip_text(_("Remove"))
            remove_btn.set_visible(False)
            remove_btn.connect("clicked", lambda btn: on_remove_clicked(self.movie_data, self))
            self.overlay.add_overlay(remove_btn)
            self.remove_btn_ref = remove_btn
            
            hover = Gtk.EventControllerMotion()
            hover.connect("enter", lambda *args: remove_btn.set_visible(True))
            hover.connect("leave", lambda *args: remove_btn.set_visible(False))
            self.add_controller(hover)
            
            icon_container.append(self.overlay)
            self.append(icon_container)
        else:
            icon_container.append(self.overlay)
            self.append(icon_container)
