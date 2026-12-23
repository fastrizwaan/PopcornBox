# details_credits.py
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

"""The details page's cast, production companies and More Like This rows."""

from gettext import gettext as _
import threading
from .movie_widget import load_image_into_picture
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, GLib, Gtk, Pango


class DetailsCreditsMixin:
    """The details page's cast, production companies and More Like This rows."""

    # What the sections show, so the same data does not build them twice.
    _shown_credits = None
    _more_items = None

    def render_more_like_this(self, items):
        from . import api, database
        if self._more_items is not None and items == self._more_items:
            return  # saved details, then the same ones fetched
        while child := self.more_hbox.get_first_child():
            self.more_hbox.remove(child)
        self._more_items = items
        if database.rating_mode() and any(
                api.needs_rating_lookup(it) and not api.is_adult_item(it) for it in items):
            # TMDb's recommendations carry no age rating: no card, and no
            # poster, before each one's is known.
            self.more_section_box.set_visible(False)

            def _verify():
                checked = api.prefilter_kids_safe_items([dict(it) for it in items], media_type=self.media_type)
                GLib.idle_add(_show, checked)

            def _show(checked):
                if not self._destroyed and self._more_items is items:
                    self._show_more_cards(checked)
                return False

            threading.Thread(target=_verify, daemon=True, name="MoreLikeThisRatings").start()
            return
        self._show_more_cards(items)

    def _show_more_cards(self, items):
        from . import api, database
        hide_adult = database.is_adult_content_hidden()
        shown = 0
        for item in items:
            if hide_adult and (api.is_adult_item(item) or api.is_content_filtered(item)):
                continue
            if api.is_hidden_unreleased(item):
                continue
            if database.is_hidden_watched(item):
                continue
            self.more_hbox.append(self._build_more_card(item))
            shown += 1
        self.more_section_box.set_visible(shown > 0)

    def _build_more_card(self, item):
        """A Home-style poster card (same size, radius, labels and landscape
        setting as catalog rows) for one recommendation."""
        from .movie_widget import MovieWidget
        it = dict(item)
        it.setdefault("catalog_name", _("More Like This"))
        it.setdefault("addon_name", "TMDB")

        def on_clicked(data):
            if self.window and hasattr(self.window, "_on_movie_clicked"):
                self.window._on_movie_clicked(data)

        card = MovieWidget(it, on_clicked)
        card.set_hexpand(False)
        card.set_valign(Gtk.Align.START)
        return card

    def _build_person_card(self, member, role_text=""):
        from .movie_widget import load_image_into_picture
        card_btn = Gtk.Button()
        card_btn.add_css_class("cast-member-btn")
        name = member.get("name", "")
        role_tip = f" ({role_text})" if role_text else ""
        card_btn.set_tooltip_text(f"{name}{role_tip}")

        btn_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        btn_box.set_size_request(88, -1)

        circle = Gtk.Box()
        circle.add_css_class("cast-avatar-circle")
        circle.set_halign(Gtk.Align.CENTER)
        circle.set_valign(Gtk.Align.CENTER)
        circle.set_overflow(Gtk.Overflow.HIDDEN)

        if member.get("photo"):
            pic = Gtk.Picture()
            pic.set_size_request(76, 76)
            pic.set_can_shrink(True)
            pic.set_content_fit(Gtk.ContentFit.COVER)
            pic.add_css_class("cast-avatar-pic")
            # A Gtk.Picture's natural width is the loaded image's (152px), so
            # the circle grew to the card's width and the photo sat off
            # centre; the clamp holds it to the circle's 76px.
            pic_clamp = Adw.Clamp(maximum_size=76, tightening_threshold=76)
            pic_clamp.set_child(pic)
            circle.append(pic_clamp)
            load_image_into_picture(member["photo"], pic, width=152, height=152)
        else:
            initial = (name[:1] if name else "?").upper()
            init_lbl = Gtk.Label(label=initial)
            init_lbl.add_css_class("cast-avatar-initials")
            # Homogeneous: the one child gets the circle's full width, so the
            # letter is centred. (hexpand would spread up and stretch the card.)
            circle.set_homogeneous(True)
            circle.append(init_lbl)

        btn_box.append(circle)

        name_lbl = Gtk.Label(label=name)
        name_lbl.set_lines(1)
        name_lbl.set_max_width_chars(11)
        name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        name_lbl.set_halign(Gtk.Align.CENTER)
        name_lbl.set_justify(Gtk.Justification.CENTER)
        name_lbl.add_css_class("cast-member-name")
        btn_box.append(name_lbl)

        if role_text:
            role_lbl = Gtk.Label(label=role_text)
            role_lbl.set_lines(1)
            role_lbl.set_max_width_chars(12)
            role_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            role_lbl.set_halign(Gtk.Align.CENTER)
            role_lbl.set_justify(Gtk.Justification.CENTER)
            role_lbl.add_css_class("cast-member-role")
            btn_box.append(role_lbl)

        card_btn.set_child(btn_box)
        mid = member.get("id")
        mname = name
        mph = member.get("photo")
        card_btn.connect("clicked", lambda b, mid=mid, mname=mname, mph=mph: self._on_cast_member_clicked(mid, mname, mph))
        return card_btn

    def render_cast_and_production(self, credits_data):
        if not credits_data or getattr(self, '_destroyed', False):
            return
        crew = credits_data.get("crew", [])
        cast = credits_data.get("cast", [])
        prod_companies = credits_data.get("production_companies", [])
        networks = credits_data.get("networks", [])

        is_tv = self.media_type in ["series", "anime", "tv"]
        shown = (is_tv, cast, crew, prod_companies, networks)
        if shown == self._shown_credits:
            return
        self._shown_credits = shown

        # 1. Render Cast
        while child := self.cast_hbox.get_first_child():
            self.cast_hbox.remove(child)

        if cast:
            if hasattr(self, 'cast_label'):
                self.cast_label.set_visible(False)

            self.cast_title_label.set_text(_("Series Cast") if is_tv else _("Cast"))
            for member in cast[:35]:
                char = member.get("character") or member.get("role") or ""
                card_btn = self._build_person_card(member, role_text=char)
                self.cast_hbox.append(card_btn)

            self.cast_section_box.set_visible(True)
        else:
            self.cast_section_box.set_visible(False)

        # 2. Render Crew
        if hasattr(self, "crew_hbox") and hasattr(self, "crew_section_box"):
            while child := self.crew_hbox.get_first_child():
                self.crew_hbox.remove(child)

            if crew:
                has_creator = any(m.get("job") == "Creator" for m in crew)
                if is_tv and has_creator:
                    self.crew_title_label.set_text(_("Creators & Crew"))
                elif not is_tv:
                    self.crew_title_label.set_text(_("Director & Crew"))
                else:
                    self.crew_title_label.set_text(_("Crew"))

                for member in crew[:25]:
                    job = member.get("job") or member.get("role") or "Crew"
                    card_btn = self._build_person_card(member, role_text=job)
                    self.crew_hbox.append(card_btn)

                self.crew_section_box.set_visible(True)
            else:
                self.crew_section_box.set_visible(False)

        # Render Companies / Networks
        companies = networks if (networks and self.media_type in ["series", "anime", "tv"]) else (prod_companies or networks)
        title = _("Networks") if (networks and self.media_type in ["series", "anime", "tv"]) else _("Production")
        self.prod_title_label.set_text(title)

        while child := self.prod_hbox.get_first_child():
            self.prod_hbox.remove(child)

        if companies:
            is_tv = self.media_type in ["series", "anime", "tv"]
            default_type = "network" if (networks and is_tv) else "company"
            for comp in companies[:15]:
                card_btn = Gtk.Button()
                card_btn.add_css_class("company-logo-card")
                card_btn.set_tooltip_text(comp["name"])
                card_btn.set_cursor_from_name("pointer")

                inner_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                inner_box.set_halign(Gtk.Align.CENTER)
                inner_box.set_valign(Gtk.Align.CENTER)
                card_btn.set_child(inner_box)

                if comp.get("logo"):
                    logo_pic = Gtk.Picture()
                    logo_pic.set_size_request(100, 36)
                    logo_pic.set_can_shrink(True)
                    logo_pic.set_content_fit(Gtk.ContentFit.CONTAIN)
                    logo_pic.add_css_class("company-logo-pic")
                    inner_box.append(logo_pic)

                    def make_on_error(box=inner_box, pic=logo_pic, name=comp["name"]):
                        def _err():
                            try:
                                if pic.get_parent() == box:
                                    box.remove(pic)
                                fallback_lbl = Gtk.Label(label=name)
                                fallback_lbl.set_lines(1)
                                fallback_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                                fallback_lbl.set_halign(Gtk.Align.CENTER)
                                fallback_lbl.set_justify(Gtk.Justification.CENTER)
                                fallback_lbl.add_css_class("company-fallback-label")
                                box.append(fallback_lbl)
                            except Exception:
                                pass
                        return _err

                    load_image_into_picture(comp["logo"], logo_pic, width=130, height=36, on_error=make_on_error(), crop=False)
                else:
                    comp_lbl = Gtk.Label(label=comp["name"])
                    comp_lbl.set_lines(1)
                    comp_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                    comp_lbl.set_halign(Gtk.Align.CENTER)
                    comp_lbl.set_justify(Gtk.Justification.CENTER)
                    comp_lbl.add_css_class("company-fallback-label")
                    inner_box.append(comp_lbl)

                cid = comp.get("id")
                cname = comp.get("name")
                clogo = comp.get("logo")
                ctype = comp.get("type") or default_type
                if cid:
                    card_btn.connect("clicked", lambda b, cid=cid, cname=cname, clogo=clogo, ctype=ctype: self._on_company_clicked(cid, cname, clogo, ctype))

                self.prod_hbox.append(card_btn)

            self.prod_section_box.set_visible(True)
        else:
            self.prod_section_box.set_visible(False)

    def _on_cast_member_clicked(self, member_id, member_name, photo_url=None):
        try:
            # Abort stream provider search and metadata in details page so cast page gets exclusive network
            self._note_stream_search_cut_off()
            if hasattr(self, 'stream_abort_event') and self.stream_abort_event:
                self.stream_abort_event.set()
            if hasattr(self, 'page_abort_event') and self.page_abort_event:
                self.page_abort_event.set()
            if hasattr(self, '_live_check_abort_event') and self._live_check_abort_event:
                self._live_check_abort_event.set()
            if hasattr(self, '_trailer_fast_abort') and self._trailer_fast_abort:
                self._trailer_fast_abort.set()
            self._fetching_streams = False
            if hasattr(self, '_set_provider_spinner_active'):
                try: self._set_provider_spinner_active(False)
                except Exception: pass

            if hasattr(self.window, "open_person_details"):
                self.window.open_person_details(member_id, member_name, photo_url=photo_url)
            else:
                from .person_dialog import PersonDetailDialog
                dialog = PersonDetailDialog(self.window, member_id, member_name, photo_url=photo_url)
                dialog.present(self.window)
        except Exception as e:
            print(f"[CAST CLICK ERROR] Could not open person details: {e}")

    def _on_company_clicked(self, entity_id, entity_name, logo_url=None, entity_type="company"):
        try:
            from .company_dialog import CompanyDetailDialog
            dialog = CompanyDetailDialog(self.window, entity_id, entity_name, logo_url=logo_url, entity_type=entity_type)
            dialog.present(self.window)
        except Exception as e:
            print(f"[COMPANY CLICK ERROR] Could not open company details dialog: {e}")
