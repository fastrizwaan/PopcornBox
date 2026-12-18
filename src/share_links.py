# share_links.py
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

"""Share text, share-service URLs and app deep links for a details-page item.

Also parses incoming stremio:// and nuvio:// detail links so PopcornBox can
open them. The nuvio:// formats follow Nuvio's AppUrlBridge
(NuvioDesktop/composeApp/.../core/deeplink/AppUrlBridge.kt).

State-free so it can be tested without GTK.
"""

import re
import unicodedata
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

_SERIES_TYPES = ("series", "anime", "tv")

# (id, label) in menu order.
SHARE_TARGETS = (
    ("whatsapp", "WhatsApp Web"),
    ("telegram", "Telegram"),
    ("x", "X (Twitter)"),
    ("facebook", "Facebook"),
    ("reddit", "Reddit"),
    ("email", "Email"),
)


def _is_series(details, media_type):
    return (media_type or details.get("type")) in _SERIES_TYPES


def _imdb_id(details):
    for key in ("imdb_id", "id"):
        val = str(details.get(key) or "")
        if val.startswith("tt"):
            return val.split(":")[0]
    return None


def _tmdb_id(details):
    val = str(details.get("tmdb_id") or "").strip()
    if not val:
        item_id = str(details.get("id") or "")
        if item_id.startswith("tmdb:"):
            val = item_id[len("tmdb:"):].split(":")[0]
    return val if val.isdigit() else None


def imdb_link(details, media_type=None):
    imdb = _imdb_id(details)
    return f"https://www.imdb.com/title/{imdb}/" if imdb else None


def tmdb_link(details, media_type=None):
    tmdb = _tmdb_id(details)
    if not tmdb:
        return None
    # TMDB's own kind wins: an IMDb id opened as a series may be a TMDB movie.
    kind = str(details.get("tmdb_type") or "").lower()
    if kind not in ("movie", "tv"):
        kind = "tv" if _is_series(details, media_type) else "movie"
    return f"https://www.themoviedb.org/{kind}/{tmdb}"


def item_link(details, media_type=None):
    """Public web page for the item: IMDb, else TMDB, else None."""
    return imdb_link(details, media_type) or tmdb_link(details, media_type)


def _slug(title):
    text = unicodedata.normalize("NFKD", str(title or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", re.sub(r"['`]", "", text)).strip("-")


def stremio_link(details, media_type=None):
    """Stremio's share page (needs an IMDb id), else None:
    https://www.strem.io/s/movie/i-robot-0343818, the IMDb id without "tt".
    The page goes by the number alone, so a title with no Latin letters is left out."""
    imdb = _imdb_id(details)
    if not imdb:
        return None
    kind = "series" if _is_series(details, media_type) else "movie"
    slug = _slug(details.get("title") or details.get("name"))
    return f"https://www.strem.io/s/{kind}/{slug + '-' if slug else ''}{imdb[2:]}"


def stremio_app_link(details, media_type=None):
    """stremio:// deep link that opens the item in the Stremio app, else None."""
    imdb = _imdb_id(details)
    if not imdb:
        return None
    kind = "series" if _is_series(details, media_type) else "movie"
    return f"stremio:///detail/{kind}/{imdb}"


def nuvio_link(details, media_type=None):
    """nuvio:// deep link (Nuvio's buildMetaDeepLinkUrl format), else None."""
    item_id = _imdb_id(details)
    if not item_id:
        tmdb = _tmdb_id(details)
        item_id = f"tmdb:{tmdb}" if tmdb else None
    if not item_id:
        return None
    kind = "series" if _is_series(details, media_type) else "movie"
    return "nuvio://meta?" + urlencode({"type": kind, "id": item_id}, quote_via=quote)


def share_title(details):
    title = str(details.get("title") or details.get("name") or "").strip()
    year = str(details.get("year") or "").strip()
    if title and year and f"({year})" not in title:
        return f"{title} ({year})"
    return title


def _message_lines(details, media_type):
    """(label, link) pairs for the shared message, in order, skipping blanks."""
    pairs = (
        ("IMDb", imdb_link(details, media_type)),
        ("TMDB", tmdb_link(details, media_type)),
        ("Stremio Web", stremio_link(details, media_type)),
        ("Stremio", stremio_app_link(details, media_type)),
        ("Nuvio", nuvio_link(details, media_type)),
    )
    return [(label, link) for label, link in pairs if link]


def share_text(details, media_type=None):
    """Title line followed by one labelled line per available link."""
    lines = [share_title(details)] if share_title(details) else []
    lines += [f"{label}: {link}" for label, link in _message_lines(details, media_type)]
    return "\n".join(lines)


def share_url(target, details, media_type=None):
    """URL that opens `target`'s share/compose screen, or None if unknown."""
    title = share_title(details)
    link = item_link(details, media_type) or ""
    text = share_text(details, media_type)
    if target == "whatsapp":
        return "https://web.whatsapp.com/send?" + urlencode({"text": text}, quote_via=quote)
    if target == "telegram":
        if link:
            # Telegram prints `url` after `text`; keep the message without repeating it.
            rest = [f"{label}: {l}" for label, l in _message_lines(details, media_type) if l != link]
            body = "\n".join([title] + rest) if title else "\n".join(rest)
            return "https://t.me/share/url?" + urlencode({"url": link, "text": body}, quote_via=quote)
        return "https://t.me/share/url?" + urlencode({"url": title}, quote_via=quote)
    if target == "x":
        return "https://twitter.com/intent/tweet?" + urlencode({"text": text}, quote_via=quote)
    if target == "facebook":
        if not link:
            return None
        return "https://www.facebook.com/sharer/sharer.php?" + urlencode({"u": link}, quote_via=quote)
    if target == "reddit":
        if not link:
            return None
        return "https://www.reddit.com/submit?" + urlencode({"url": link, "title": title}, quote_via=quote)
    if target == "email":
        return "mailto:?" + urlencode({"subject": title, "body": text}, quote_via=quote)
    return None


# ---------------------------------------------------------------------------
# Incoming links

APP_LINK_SCHEMES = ("stremio", "nuvio")


def _norm_type(value):
    v = str(value or "").strip().lower()
    if v in ("movie", "movies", "film", "films"):
        return "movie"
    if v in ("series", "show", "shows", "tv", "tvshow", "tvshows"):
        return "series"
    return ""


def _norm_id(value):
    v = unquote(str(value or "")).strip()
    if v.startswith("imdb:"):
        v = v[len("imdb:"):]
    return v


def _meta(kind, item_id):
    kind, item_id = _norm_type(kind), _norm_id(item_id)
    return {"type": kind, "id": item_id} if kind and item_id else None


def _tmdb_meta(kind, raw):
    raw = _norm_id(raw)
    if raw.startswith("tmdb:"):
        raw = raw[len("tmdb:"):]
    return _meta(kind, f"tmdb:{raw}") if raw else None


def parse_app_link(url):
    """Parse a stremio:// or nuvio:// details link into {"type", "id"}.

    Accepted (anything else, e.g. addon-install links, returns None):
      stremio:///detail/<type>/<id>[/<video>]   stremio://detail/<type>/<id>
      https://www.strem.io/s/<type>/<title>-<IMDb id without "tt">
      https://web.stremio.com/#/detail/<type>/<id>
      nuvio://meta?type=<type>&id=<id>          (also imdb= / tmdb= params)
      nuvio://{detail,details,open,watch}/<type>/<id>
      nuvio://{movie,series,show,tv,...}/<id>
      nuvio://imdb/<type>/<id>                  nuvio://tmdb/<type>/<id>
    """
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    host = parts.netloc.lower()
    segs = [s for s in parts.path.split("/") if s.strip()]

    if scheme in ("http", "https"):
        if host in ("www.strem.io", "strem.io", "www.stremio.com", "stremio.com"):
            number = re.search(r"(?:^|-)(\d+)$", segs[2]) if len(segs) == 3 and segs[0] == "s" else None
            return _meta(segs[1], f"tt{number.group(1)}") if number else None
        if host != "web.stremio.com":
            return None
        frag = [s for s in parts.fragment.split("/") if s.strip()]
        if len(frag) >= 3 and frag[0] == "detail":
            return _meta(frag[1], frag[2])
        return None

    if scheme == "stremio":
        # stremio:///detail/... (empty host) or stremio://detail/...
        if host == "detail" and len(segs) >= 2:
            return _meta(segs[0], segs[1])
        if not host and len(segs) >= 3 and segs[0] == "detail":
            return _meta(segs[1], segs[2])
        return None

    if scheme != "nuvio":
        return None
    query = {k: v[0] for k, v in parse_qs(parts.query).items() if v and v[0].strip()}

    def first(*keys):
        return next((query[k] for k in keys if k in query), None)

    if host == "meta":
        kind = first("type", "mediaType", "media_type")
        item_id = first("id", "imdb", "imdbId", "imdb_id")
        if item_id:
            return _meta(kind, item_id)
        tmdb = first("tmdb", "tmdbId", "tmdb_id")
        if tmdb:
            return _tmdb_meta(kind, tmdb)
        return _meta(*segs[:2]) if len(segs) >= 2 else None
    if host in ("detail", "details", "open", "watch"):
        return _meta(*segs[:2]) if len(segs) >= 2 else None
    if host in ("movie", "movies", "series", "show", "shows", "tv"):
        return _meta(host, segs[0]) if segs else None
    if host in ("imdb", "tmdb"):
        first_seg = segs[0] if segs else ""
        if _norm_type(first_seg):
            kind, raw = first_seg, (segs[1] if len(segs) > 1 else "")
        else:
            kind, raw = first("type", "mediaType", "media_type"), first_seg
        return _tmdb_meta(kind, raw) if host == "tmdb" else _meta(kind, raw)
    return None
