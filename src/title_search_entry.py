# title_search_entry.py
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
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""The search box over a grid of title cards (a person's filmography, a studio's catalog)."""

from gettext import gettext as _
import re
import unicodedata
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk


def _plain(text):
    """``text`` without case, accents and punctuation: "WALL·E" is "wall e"."""
    text = unicodedata.normalize("NFKD", str(text or "").casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w\s]|_", " ", text).split())


def title_matches(item, query):
    """Whether every word of ``query`` is in the item's title, original title or year."""
    names = [_plain(item.get(k)) for k in ("title", "name", "original_title", "original_name", "year")]
    names += [n.replace(" ", "") for n in names]  # "spiderman" finds "Spider-Man"
    return all(any(word in n for n in names) for word in _plain(query).split())


class TitleSearchEntry(Gtk.SearchEntry):
    """Hides the cards of ``flowbox`` whose title does not match what is
    typed; ``empty_label`` shows when none does. The cards stay built."""

    def __init__(self, flowbox):
        super().__init__(placeholder_text=_("Search titles"), valign=Gtk.Align.CENTER)
        self.set_width_chars(16)
        self.set_search_delay(100)
        self.empty_label = Gtk.Label(label=_("No titles match your search"), visible=False)
        self.empty_label.add_css_class("dim-label")
        self.empty_label.set_margin_top(24)
        self._flowbox = flowbox
        flowbox.set_filter_func(self._shows)
        self.connect("search-changed", lambda _e: self.refresh())
        self.connect("stop-search", lambda _e: self.set_text(""))

    def _shows(self, child):
        query = self.get_text()
        item = getattr(child.get_child(), "movie_data", None)
        return not query.strip() or not isinstance(item, dict) or title_matches(item, query)

    def refresh(self):
        """Filter again, after typing or when the grid has other cards."""
        self._flowbox.invalidate_filter()
        child, any_card, any_shown = self._flowbox.get_first_child(), False, False
        while child is not None and not any_shown:
            any_card, any_shown = True, self._shows(child)
            child = child.get_next_sibling()
        self.empty_label.set_visible(any_card and not any_shown)
