# same_film_posts.py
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

"""One card for a film a plugin's site lists in several posts.

Some sites make a post per release (another dub, a better copy), and a plugin's
catalog then has a card for each. The first card stays and carries the other
posts' ids as ``other_posts``; its page asks the plugin for all of them."""

import re

from .stream_matching import is_custom_plugin_route_id

# A film's page asks its plugin for at most this many posts besides its own.
MAX_OTHER_POSTS = 3

_DATE_OR_PART = re.compile(r"(?:19|20)\d\d-\d\d-\d\d|\b(?:s\d{1,2}|e\d{1,3}|season-\d+|episode-\d+|ep-?\d+|part-\d+|day-\d+)\b")
_LABEL_NOISE = re.compile(r"^(?:ful+|movie|film|dual|audio|org|dd\d*|\d|x26[45]|hevc|esubs?|download|\d{3,4}p|\d{1,2})$")


def _slug(post_id):
    """The last part of a post's address, or "" for an id that has none."""
    text = str(post_id or "").strip()
    if "://" not in text:
        return ""
    return text.split("?")[0].split("#")[0].rstrip("/").rsplit("/", 1)[-1].lower()


def film_key(item):
    """What two cards of one film share, or None for a card to leave alone:
    series (a post is a season), a film without a year, and a post whose
    address names another film than its card does."""
    if not isinstance(item, dict) or item.get("type") != "movie":
        return None
    post_id, plugin = item.get("id"), item.get("catalog_plugin_id")
    year = str(item.get("year") or "")[:4]
    words = re.findall(r"\w+", str(item.get("title") or "").casefold().replace("’", "").replace("'", ""))
    if not (plugin and words and re.fullmatch(r"\d{4}", year) and is_custom_plugin_route_id(post_id)):
        return None
    slug = _slug(post_id)
    if not slug or not all(word in slug for word in words[:3]):
        return None
    # A weekly show's episodes are films to some sites: same name, another date.
    return (str(plugin), " ".join(words), year, tuple(_DATE_OR_PART.findall(slug)))


def join_post(card, item):
    """Note ``item``'s post(s) on the card that stands for the film."""
    posts = card.setdefault("other_posts", [])
    for post_id in [item.get("id"), *(item.get("other_posts") or [])]:
        if post_id and post_id != card.get("id") and post_id not in posts:
            posts.append(post_id)


def merge_posts(items, cards=None):
    """``items`` with one card per film. ``cards`` (film key -> card) keeps the
    cards already shown, for a list that arrives in pages."""
    cards = {} if cards is None else cards
    out = []
    for item in items:
        key = film_key(item)
        card = cards.get(key) if key else None
        if card is not None and card is not item:
            join_post(card, item)
            continue
        if key:
            cards[key] = item
        out.append(item)
    return out


def post_label(post_id, title, year):
    """What tells a post from the film's others, from its address
    ("hdtc-telugu-full-movie" -> "HDTC Telugu"), or ""."""
    slug = _slug(post_id)
    if year and str(year) in slug:
        rest = slug.split(str(year), 1)[1]
    else:
        named = re.sub(r"\W+", "-", str(title or "").casefold()).strip("-")
        rest = slug[len(named):] if named and slug.startswith(named) else ""
    words = [w for w in rest.split("-") if w and not _LABEL_NOISE.match(w)]
    tags = ("hdtc", "hdts", "hdcam", "hdrip", "hq", "web", "dl", "v2", "v3")
    return " ".join(w.upper() if w in tags else w.capitalize() for w in words[:5])


def label_streams(streams, label):
    """The streams with their post's label in the title: a host's own title
    ("Site 480p") does not say which dub it is."""
    if not label:
        return list(streams or [])
    return [dict(s, title=f"{s.get('title') or s.get('name') or ''} · {label}".strip(" ·"))
            if isinstance(s, dict) else s for s in streams or []]
