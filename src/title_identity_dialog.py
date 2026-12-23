# title_identity_dialog.py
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


"""The "Wrong title?" dialog: pick which TMDb title a plugin's card is."""

import threading
from gettext import gettext as _

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from . import title_identity


def search_titles(query):
    """TMDb films and series for ``query`` that the content filters allow, best first."""
    import urllib.parse
    from . import api, tmdb_helper
    key = tmdb_helper.get_tmdb_api_key()
    if not key or not query.strip():
        return []
    data = tmdb_helper._get_cached_request(
        f"https://api.themoviedb.org/3/search/multi?api_key={key}&query={urllib.parse.quote(query.strip())}",
        max_age_hours=24, timeout=6.0)
    found = []
    for res in (data or {}).get("results") or []:
        if res.get("media_type") not in ("movie", "tv") or not res.get("id"):
            continue
        if api.is_adult_item(res) or api.is_content_filtered(res):
            continue
        found.append({
            "tmdb_id": str(res["id"]), "kind": res["media_type"],
            "title": res.get("title") or res.get("name") or "",
            "original": res.get("original_title") or res.get("original_name") or "",
            "year": str(res.get("release_date") or res.get("first_air_date") or "")[:4],
            "overview": (res.get("overview") or "").strip(),
            "poster": f"https://image.tmdb.org/t/p/w154{res['poster_path']}" if res.get("poster_path") else "",
        })
    return found


class TitleMatchDialog(Adw.Dialog):
    """``on_done()`` runs after a choice is saved for the card ``route_id``."""

    def __init__(self, route_id, title, on_done):
        super().__init__()
        self.route_id, self._on_done, self._search_id = route_id, on_done, 0
        self.set_title(_("Pick the right title"))
        self.set_content_width(560)
        self.set_content_height(620)

        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for side in ("start", "end", "top", "bottom"):
            getattr(box, f"set_margin_{side}")(16)
        self.entry = Gtk.SearchEntry(text=title or "")
        self.entry.connect("activate", lambda *_a: self.search())
        self.entry.connect("search-changed", lambda *_a: self.search())
        box.append(self.entry)
        self.status = Gtk.Label(wrap=True)
        self.status.add_css_class("dim-label")
        box.append(self.status)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, valign=Gtk.Align.START)
        self.list.add_css_class("boxed-list")
        self.list.set_visible(False)
        box.append(Gtk.ScrolledWindow(child=self.list, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        own = Gtk.Button(label=_("None of these: use the site's own details"))
        own.connect("clicked", lambda *_a: self._pick(None))
        box.append(own)
        view.set_content(box)
        self.search()

    def search(self):
        self._search_id += 1
        search_id, query = self._search_id, self.entry.get_text()
        self.status.set_text(_("Searching…"))
        self.status.set_visible(True)

        def work():
            try:
                found = search_titles(query)
            except Exception as e:
                print(f"[MATCH] title search failed: {e}")
                found = []
            GLib.idle_add(self._show, search_id, found)

        threading.Thread(target=work, daemon=True, name="TitleMatchSearch").start()

    def _show(self, search_id, found):
        if search_id != self._search_id:
            return False
        self.list.remove_all()
        self.list.set_visible(bool(found))
        self.status.set_visible(not found)
        self.status.set_text(_("No titles found"))
        for item in found:
            self.list.append(self._row(item))
        return False

    def _row(self, item):
        from .movie_widget import load_image_into_picture
        kind = _("Series") if item["kind"] == "tv" else _("Movie")
        about = [p for p in (item["year"], kind, item["original"] if item["original"] != item["title"] else "") if p]
        row = Adw.ActionRow(title=GLib.markup_escape_text(item["title"]),
                            subtitle=GLib.markup_escape_text("  •  ".join(about)), activatable=True)
        row.set_tooltip_text(item["overview"] or None)
        poster = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, width_request=46, height_request=69,
                             margin_top=6, margin_bottom=6)
        if item["poster"]:
            load_image_into_picture(item["poster"], poster, width=92, height=138)
        row.add_prefix(poster)
        row.connect("activated", lambda *_a: self._pick(item))
        return row

    def _pick(self, item):
        if item:
            title_identity.choose(self.route_id, item["tmdb_id"], item["kind"])
        else:
            title_identity.choose(self.route_id)
        self.close()
        self._on_done()
