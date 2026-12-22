# stream_types.py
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

"""Classifying a stream as torrent, direct or YouTube, and remembering which addons serve torrents."""

import re


_WEB_PAGE_SEGMENT = re.compile(r"\.(?:s?html?)$", re.IGNORECASE)


def is_web_page_url(url):
    """True for an address of a web page, not of media: a path segment ends
    in .html/.htm/.shtml. One provider hands some clients a decoy such as
    "https://www.example.cms/movie-<title>_1080P-.html/season-0/episode-0-":
    listed as a 1080p stream it ended the search for a preferred stream at
    once and could never play."""
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return False
    path = url.split("?", 1)[0].split("#", 1)[0]
    path = path.split("://", 1)[1].partition("/")[2]
    return any(_WEB_PAGE_SEGMENT.search(seg) for seg in path.split("/") if seg)


_PLAYER_PAGE_PATH = re.compile(r"^/(?:movie|tv)/(?:tt\d{7,9}|\d+)(?:/\d+){0,2}/?$", re.IGNORECASE)


def is_player_page_url(url, embed_marker="embed"):
    """True for a site's player page rather than media: an embed address
    (``embed_marker`` in it), or a "/movie/<id>" / "/tv/<id>/<season>/<episode>"
    page by IMDb or TMDB ID, which plays in a browser only."""
    if not isinstance(url, str):
        return False
    low = url.lower()
    if embed_marker and embed_marker in low:
        return True
    if not low.startswith(("http://", "https://")):
        return False
    path = low.split("?", 1)[0].split("#", 1)[0].split("://", 1)[1].partition("/")[2]
    return bool(_PLAYER_PAGE_PATH.match("/" + path))


def is_torrent_stream(stream):
    """Determine if a stream dictionary represents a torrent stream."""
    if not isinstance(stream, dict):
        return False
    if stream.get("is_torrent") is True or stream.get("stream_type") == "torrent":
        return True
    if stream.get("infoHash") or stream.get("info_hash"):
        return True
    url = str(stream.get("url") or stream.get("stream_url") or stream.get("magnet") or "").strip()
    url_l = url.lower()
    if url_l.startswith("magnet:"):
        return True
    if url_l.split("?", 1)[0].endswith(".torrent"):
        return True
    if stream.get("is_http") is False and (int(stream.get("seeders") or 0) > 0 or int(stream.get("seeds") or 0) > 0):
        return True
    return False


def is_direct_stream(stream):
    """Determine if a stream dictionary represents a direct (HTTP/HLS/DASH/live) stream."""
    if not isinstance(stream, dict):
        return False
    if is_torrent_stream(stream):
        return False
    if stream.get("is_http") is True or stream.get("stream_type") in ("direct", "hls", "dash", "live"):
        return True
    url = str(stream.get("url") or stream.get("stream_url") or "").strip().lower()
    if url.startswith(("http://", "https://")):
        return True
    return False


def is_youtube_stream(stream):
    """Determine if a stream dictionary represents a YouTube video/stream."""
    if not isinstance(stream, dict):
        return False
    if stream.get("is_youtube") is True:
        return True
    if stream.get("custom_plugin_id") == "custom.youtube":
        return True
    if stream.get("ytId") or stream.get("youtube_id"):
        return True
    url = str(stream.get("url") or stream.get("stream_url") or stream.get("externalUrl") or "").strip().lower()
    if url and ("youtube.com" in url or "youtu.be" in url or "googlevideo.com" in url):
        return True
    addon_names = list(stream.get("addon_names") or [])
    if stream.get("addon_name"):
        addon_names.append(stream.get("addon_name"))
    for an in addon_names:
        an_lower = str(an).strip().lower()
        if an_lower in ("youtube", "youtubeprovider", "custom.youtube") or an_lower.startswith("youtube "):
            return True
    s_name = str(stream.get("name") or "").strip().lower()
    if s_name == "youtube" or s_name.startswith("youtube [") or s_name.startswith("youtube •") or s_name.startswith("youtube/"):
        return True
    return False


def is_youtube_full_video(stream):
    """A YouTube video a stream plugin offers as the movie or episode itself
    (the YouTube plugin's full uploads), as opposed to a trailer. Any other
    YouTube link in a stream list is a trailer (Cinemeta/Streailer ytId)."""
    if not isinstance(stream, dict) or not stream.get("custom_plugin_id"):
        return False
    if not is_youtube_stream(stream):
        return False
    hints = stream.get("behaviorHints")
    if isinstance(hints, dict) and hints.get("bingeGroup") == "trailer":
        return False
    for key in ("name", "title", "stream_title"):
        if re.search(r"\btrailer\b", str(stream.get(key) or ""), re.I):
            return False
    return True


_known_torrent_addons = set()


def mark_addon_as_torrent(addon_identifier):
    """Dynamically register an addon as a torrent provider."""
    if addon_identifier:
        _known_torrent_addons.add(str(addon_identifier).lower())


def is_torrent_addon(addon):
    """Determine if an addon dictionary represents a torrent provider."""
    if not isinstance(addon, dict):
        return False
    name = str(addon.get("name") or "").lower()
    addon_id = str(addon.get("id") or "").lower()
    desc = str(addon.get("description") or "").lower()
    manifest_url = str(addon.get("manifest_url") or "").lower()

    if any(k in _known_torrent_addons for k in (name, addon_id, manifest_url) if k):
        return True

    # Generic words only: an addon is also known as a torrent provider once
    # it answers with infoHash/magnet streams (mark_addon_as_torrent).
    torrent_keywords = (
        "torrent", "p2p", "jackett", "prowlarr", "debrid",
        "seeders", "peers", "magnet", "webtorrent",
    )
    for kw in torrent_keywords:
        if kw in name or kw in addon_id or kw in manifest_url:
            return True
    if any(k in desc for k in ("torrent", "p2p", "seeders", "peers", "magnet")):
        return True

    # Try inspecting any base64 encoded URL component in manifest_url
    if "/" in manifest_url:
        import base64
        # Base64 is case-sensitive: decode the URL as given, not lowercased.
        for part in str(addon.get("manifest_url") or "").split("/"):
            part_clean = part.split(".")[0]
            if len(part_clean) >= 8 and len(part_clean) % 4 in (0, 2, 3):
                try:
                    padded = part_clean + "=" * ((4 - len(part_clean) % 4) % 4)
                    decoded = base64.b64decode(padded).decode("utf-8", errors="ignore").lower()
                    if any(k in decoded for k in ("seeders", "torrent", "magnet", "peers")):
                        return True
                except Exception:
                    pass
    return False
