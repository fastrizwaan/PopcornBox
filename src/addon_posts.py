# addon_posts.py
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


"""An addon's posts of one title, as its catalogs list them.

Some addons bring several sites, and a site can list a show in several posts
(a season each, another dub, a better copy). A card shows one of them, under
its clean title; the dialog here lists all, by their own names, to open."""

import concurrent.futures
import re
import threading
import unicodedata
from gettext import gettext as _

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, GObject, Gtk

from . import api, database
from .stream_matching import clean_media_title


def owner_addon(route_id):
    """The enabled addon that alone issues ids like ``route_id``, or None."""
    return next((a for a in database.get_addons()
                 if a.get("enabled", True) and api.addon_owns_item_id(a, route_id)), None)


def _words(text):
    text = unicodedata.normalize("NFKC", str(text or "")).casefold().replace("\u2019", "").replace("'", "")
    return re.findall(r"[^\W_]+", text)


def plain_title(title):
    """The title without release words, up to its first bracket:
    "Show (Season 2 - 3) Site : Hindi 720p" is "Show"."""
    title = str(title or "")
    cut = re.split(r"(?<=\w)\s*[(\[{|]", title, maxsplit=1)[0].strip() or title
    return clean_media_title(cut, "series")[0] or cut


def short_title(title):
    """The plain title without its subtitle, to search by: posts are often named by it alone."""
    name = plain_title(title)
    return re.split(r"\s*[:\u2013\u2014]\s*|\s+-\s+", name, maxsplit=1)[0].strip() or name.strip()


def names_title(post_name, title):
    """True when a post is of ``title``: it has the whole title in its name, or
    is named by the title's beginning alone ("Show" for "Show: The Subtitle").
    "Show: Another Subtitle" is not."""
    want, plain = _words(plain_title(title)), _words(plain_title(post_name))
    if not want:
        return False
    return (f" {' '.join(want)} " in f" {' '.join(_words(post_name))} "
            or bool(plain) and want[:len(plain)] == plain)


def find_posts(route_id, title, on_found=None, is_cancelled=lambda: False):
    """The posts of ``title`` in every searchable catalog of the addon that owns
    ``route_id``, in the catalogs' order. ``on_found(posts)`` gets those of each
    catalog as it answers."""
    addon = owner_addon(route_id)
    query = short_title(title)
    if not addon or not query:
        return []
    names = {c.get("id"): re.sub(r"\s*\((?:other|series|movie)\)$", "", str(c.get("name") or ""))
             for c in addon.get("catalogs") or [] if isinstance(c, dict)}
    catalogs = {}
    for kind in ("other", "series", "movie"):
        for cat_id in api._get_search_catalogs_for_addon(addon, kind, cache_only=False) or []:
            catalogs.setdefault((kind, cat_id), None)

    silent = []

    def search(entry):
        kind, cat_id = entry
        if is_cancelled():
            return []
        try:
            items = api.fetch_items(
                media_type=kind, query=query, catalog_id=cat_id, target_manifest_url=addon["manifest_url"],
                target_catalog_id=cat_id, page=1, limit=25, title_only=True, timeout=8) or []
        except Exception as e:
            print(f"[POSTS] search failed catalog={cat_id!r}: {e}")
            items = []
        if not items:
            silent.append(entry)
        found = [dict(item, catalog_name=names.get(cat_id) or addon.get("name") or "", catalog_id=cat_id)
                 for item in items
                 if api.addon_owns_item_id(addon, str(item.get("id") or ""))
                 and names_title(item.get("title") or item.get("name"), title)
                 and not (database.is_adult_content_hidden()
                          and (api.is_adult_item(item) or api.is_content_filtered(item)))]
        if found and on_found and not is_cancelled():
            on_found(found)
        return found

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        found_in = dict(zip(catalogs, pool.map(search, catalogs)))
    # An addon that limits requests may have refused some. A catalog that truly
    # has nothing is answered from the cache.
    for entry in list(silent):
        found_in[entry] = search(entry)
    posts = {}
    for found in found_in.values():
        for post in found:
            posts.setdefault(post["id"], post)
    return list(posts.values())


class AddonPostsDialog(Adw.Dialog):
    """``on_open(post)`` runs with the card of the post the user picks."""

    def __init__(self, route_id, title, on_open, backdrop=None):
        """``backdrop`` is the page's Gtk.Picture; the dialog shows it too, also
        when it arrives later."""
        super().__init__()
        self.add_css_class("addon-posts")
        self._route_id, self._on_open = str(route_id), on_open
        self._closed, self._seen = threading.Event(), set()
        self.connect("closed", lambda *_a: self._closed.set())
        self.set_title(_("All posts of this title"))
        self.set_content_width(640)
        self.set_content_height(620)

        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        overlay = Gtk.Overlay()
        self.artwork = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True, can_target=False,
                                   hexpand=True, vexpand=True)
        self.artwork.add_css_class("addon-posts-artwork")
        if backdrop is not None:
            backdrop.bind_property("paintable", self.artwork, "paintable", GObject.BindingFlags.SYNC_CREATE)
        overlay.set_child(self.artwork)
        scrim = Gtk.Box(can_target=False)
        scrim.add_css_class("addon-posts-scrim")
        # Without a picture the dialog is plain frosted glass, like the others.
        self.artwork.bind_property("paintable", scrim, "visible", GObject.BindingFlags.SYNC_CREATE,
                                   lambda _b, picture: picture is not None)
        overlay.set_overflow(Gtk.Overflow.HIDDEN)
        overlay.add_overlay(scrim)
        overlay.add_overlay(view)
        self.set_child(overlay)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for side in ("start", "end", "top", "bottom"):
            getattr(box, f"set_margin_{side}")(16)
        self.status = Gtk.Label(label=_("Searching…"), wrap=True)
        self.status.add_css_class("dim-label")
        box.append(self.status)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, valign=Gtk.Align.START, visible=False)
        self.list.add_css_class("addon-posts-list")
        box.append(Gtk.ScrolledWindow(child=self.list, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.set_content(box)

        def work():
            try:
                find_posts(self._route_id, title, lambda posts: GLib.idle_add(self._add, posts), self._closed.is_set)
            except Exception as e:
                print(f"[POSTS] {e}")
            GLib.idle_add(self._done)

        threading.Thread(target=work, daemon=True, name="AddonPosts").start()

    def _add(self, posts):
        if self._closed.is_set():
            return False
        for post in posts:
            if post["id"] not in self._seen:
                self._seen.add(post["id"])
                self.list.append(self._row(post))
        self.list.set_visible(bool(self._seen))
        return False

    def _done(self):
        self.status.set_visible(not self._seen)
        self.status.set_text(_("No titles found"))
        return False

    def _row(self, post):
        from .movie_widget import load_image_into_picture
        here = post["id"] == self._route_id
        row = Adw.ActionRow(title=GLib.markup_escape_text(str(post.get("title") or post.get("name") or "")),
                            subtitle=GLib.markup_escape_text(post["catalog_name"]), activatable=not here)
        poster = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, width_request=46, height_request=69,
                             margin_top=6, margin_bottom=6)
        poster.set_overflow(Gtk.Overflow.HIDDEN)
        poster.add_css_class("addon-posts-poster")
        url = post.get("medium_cover_image") or post.get("poster")
        if url:
            load_image_into_picture(url, poster, width=92, height=138)
        row.add_prefix(poster)
        if here:
            mark = Gtk.Image(icon_name="object-select-symbolic", tooltip_text=_("Open now"))
            row.add_suffix(mark)
            row.add_css_class("open-now")
        else:
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda *_a: self._pick(post))
        return row

    def _pick(self, post):
        self.close()
        self._on_open(dict(post, as_posted=True))
