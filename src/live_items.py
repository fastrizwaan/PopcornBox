# live_items.py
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


"""What is live: channels, radio and live events. They have no position to go
back to, their links soon expire, and saving one means recording it."""

import re

LIVE_TYPES = frozenset({
    "tv", "channel", "channels", "tvchannel", "tvchannels", "live", "livetv",
    "iptv", "music", "radio", "radios",
})

# Series some catalogs type "tv", and video channels: not live.
_TITLE_ID_PREFIXES = ("tt", "tmdb:", "imdb:", "tvdb:", "kitsu:", "mal:", "anilist:", "yt_id:")


def is_live(item):
    """Whether ``item`` (a card, its details or a saved entry) is live."""
    if not isinstance(item, dict):
        return False
    if str(item.get("type") or item.get("media_type") or "").strip().lower() not in LIVE_TYPES:
        return False
    if item.get("is_live") is True:  # the details page worked it out
        return True
    if item.get("season") is not None or item.get("episode") is not None:
        return False
    videos = item.get("videos")
    if isinstance(videos, (list, tuple)) and len(videos) > 1:
        return False
    return not any(str(item.get(key) or "").startswith(_TITLE_ID_PREFIXES)
                   for key in ("id", "imdb_id"))


def stream_rank(stream):
    """Order for a live title's streams, higher first: the one its source
    recommends, then HLS, which adapts to the connection."""
    if not isinstance(stream, dict):
        return (0, 0)
    text = " ".join(str(stream.get(key) or "") for key in ("name", "title", "stream_title", "description")).lower()
    is_hls = bool(stream.get("is_hls") or ".m3u8" in str(stream.get("url") or "").lower()
                  or re.search(r"\bhls\b", text))
    return (int(re.search(r"\brecommended\b", text) is not None), int(is_hls))
