# continue_watching_card.py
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

"""The Continue Watching card's size and appearance, the details hydration fills in, and click handling."""

from gettext import gettext as _
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gtk
from . import database
from .stream_matching import display_title
from .movie_card_parts import (
    _sync_name_placeholder,
    _clear_title_logo_overlay,
    _add_title_logo_overlay,
    _apply_widget_card_metrics,
)


class ContinueWatchingCardMixin:
    """The Continue Watching card's size and appearance, the details hydration fills in, and click handling."""

    def apply_card_metrics(self, metrics=None):
        """Update Continue Watching card dimensions from ``appearance.cw_card_metrics()`` in place."""
        if metrics is None:
            from . import appearance
            metrics = appearance.cw_card_metrics()
        return _apply_widget_card_metrics(self, metrics)

    def apply_card_appearance(self, metrics=None):
        """Sync Continue Watching card layout, labels, and artwork in place."""
        from . import appearance, app_prefs
        if metrics is None:
            metrics = appearance.cw_card_metrics()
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
        self.title_label.set_visible(show_labels)
        if getattr(self, "sub_label", None) is not None:
            self.sub_label.set_visible(show_labels)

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
                self._landscape_logo = _add_title_logo_overlay(
                    self, self.overlay, self.item_data, card_w, poster_h, show_text=not show_labels
                )
            for overlay_widget in (
                getattr(self, "play_btn_ref", None),
                getattr(self, "_pbar", None),
                getattr(self, "remove_btn_ref", None),
            ):
                if overlay_widget is not None:
                    self.overlay.remove_overlay(overlay_widget)
                    self.overlay.add_overlay(overlay_widget)
        _sync_name_placeholder(self)
        return True

    def _apply_resolved_meta(self, title, year, poster_url, is_adult=False, *args, **kwargs):
        try:
            from . import database, api
            if is_adult or (database.is_adult_content_hidden() and api.is_adult_item(self.item_data)):
                self.set_visible(False)
                return
            updated = False
            if title and title != "Unknown" and (not self.item_data.get("title") or self.item_data.get("title") == "Unknown"):
                self.item_data["title"] = title
                title = display_title(self.item_data)
                updated = True
                if hasattr(self, "title_label") and self.title_label:
                    self.title_label.set_label(title)
                if getattr(self, "_overlay_title_label", None) is not None:
                    self._overlay_title_label.set_label(title)
                _sync_name_placeholder(self)
            if poster_url and not database.is_scraper_image_url(poster_url):
                if self.item_data.get("medium_cover_image") != poster_url:
                    self.item_data["medium_cover_image"] = poster_url
                    self.item_data["poster"] = poster_url
                    updated = True
            if updated:
                database.save_continue_watching(self.item_data, sync_to_remote=False)
        except Exception:
            pass

    def _on_card_released(self, gesture, n_press, x, y):
        if n_press > 1:
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        picked = self.pick(x, y, Gtk.PickFlags.DEFAULT)
        target = picked
        while target is not None:
            if target == self.remove_btn_ref or target == self.play_btn_ref:
                return
            if target == self:
                break
            target = target.get_parent()
            
        if self.click_callback:
            self.click_callback(self.item_data)

    def _add_play_button(self, on_play_clicked):
        # Center Play Button Overlay
        play_btn = Gtk.Button()
        play_btn.set_can_focus(False)
        play_icon = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
        play_icon.set_pixel_size(20)
        play_btn.set_child(play_icon)
        play_btn.add_css_class("continue-play-circle")
        play_btn.add_css_class("continue-play-btn")
        play_btn.add_css_class("circular")
        play_btn.add_css_class("osd")
        play_btn.set_halign(Gtk.Align.CENTER)
        play_btn.set_valign(Gtk.Align.CENTER)
        play_btn.set_tooltip_text(_("Play"))
        if on_play_clicked:
            play_btn.connect("clicked", lambda btn: on_play_clicked(self.item_data))
        self.overlay.add_overlay(play_btn)
        self.play_btn_ref = play_btn

    def _add_remove_button(self, on_remove_clicked):
        # Remove button on hover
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
            remove_btn.connect("clicked", lambda btn: on_remove_clicked(self.item_data, self))
            self.overlay.add_overlay(remove_btn)
            self.remove_btn_ref = remove_btn
            
            hover = Gtk.EventControllerMotion()
            hover.connect("enter", lambda *args: remove_btn.set_visible(True))
            hover.connect("leave", lambda *args: remove_btn.set_visible(False))
            self.add_controller(hover)
