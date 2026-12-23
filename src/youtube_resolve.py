# youtube_resolve.py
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

"""Resolving YouTube links with yt-dlp: the video id in a URL, the safe-mode player clients and format, and the direct stream URLs for mpv."""

import subprocess
import os
import re
import shutil
import json
from . import database
from .app_paths import prefix_path


def extract_youtube_id(url_or_id):
    """Extract standard 11-character YouTube video ID from various URL patterns or raw ID."""
    if not url_or_id:
        return ""
    s = str(url_or_id).strip()
    import re
    if s.startswith("yt_id:"):
        parts = s.split(":")
        for p in reversed(parts):
            p_clean = p.strip()
            if len(p_clean) == 11 and re.match(r'^[a-zA-Z0-9_-]{11}$', p_clean):
                return p_clean
        s = parts[-1].strip()

    if re.match(r'^[a-zA-Z0-9_-]{11}$', s):
        return s
    patterns = [
        r'(?:v=|v\/|vi=|vi\/|youtu\.be\/|embed\/|shorts\/|e\/|watch\?.*v=)([a-zA-Z0-9_-]{11})',
        r'^([a-zA-Z0-9_-]{11})$'
    ]
    for pattern in patterns:
        m = re.search(pattern, s)
        if m:
            return m.group(1)
    if "v=" in s:
        return s.split("v=")[-1].split("&")[0]
    elif "youtu.be/" in s:
        return s.split("youtu.be/")[-1].split("?")[0]
    elif "embed/" in s:
        return s.split("embed/")[-1].split("?")[0]
    elif "/" in s and not s.startswith("http"):
        return s.split("/")[-1]
    return s


# YouTube clients tried by safe mode, in order. "visionos" serves 1080p DASH
# without needing PO tokens or the JS challenge solver; "default" is
# yt-dlp's own client set; "android" only offers 360p muxed streams, so it
# is the last resort.
YOUTUBE_SAFE_MODE_CLIENTS = ("visionos", "default", "android")


# Prefer plain https DASH (direct googlevideo URLs mpv opens without the
# HLS proxy), then any 1080p pair, then whatever muxed stream exists.
YOUTUBE_SAFE_MODE_FORMAT = (
    "bestvideo[height<=1080][protocol=https]+bestaudio[protocol=https]"
    "/bestvideo[height<=1080]+bestaudio"
    "/best[height<=1080]/best"
)


# What mpv's ytdl hook asks of every other site.
YTDL_FORMAT = "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best"


def youtube_safe_mode_ytdl_raw_options():
    """ytdl-raw-options for MPV's ytdl_hook in safe mode.

    The client list contains commas, which would split the key-value list,
    so the value uses MPV's %len% quoting.
    """
    value = "youtube:player_client=" + ",".join(YOUTUBE_SAFE_MODE_CLIENTS)
    return f"no-playlist=,extractor-args=%{len(value)}%{value}"


def youtube_first_ytdl_raw_options():
    """ytdl-raw-options for the first try: only the client whose links open
    fastest and are refused least. All of yt-dlp's clients need YouTube's
    JS challenge solved, which takes seconds and may leave slower formats."""
    value = "youtube:player_client=" + YOUTUBE_SAFE_MODE_CLIENTS[0]
    return f"no-playlist=,extractor-args=%{len(value)}%{value}"


def _link_refused(url, user_agent):
    """Whether YouTube refuses ``url`` (HTTP 403 or 410), as it does about one
    link in five, for good, right after giving it out. Such a link still
    answers for a few bytes, so ask for the whole file like mpv does, and
    read none of it. Not reached is not refused."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": user_agent or "Mozilla/5.0", "Range": "bytes=0-"})
    try:
        with urllib.request.urlopen(req, timeout=5):
            return False
    except urllib.error.HTTPError as e:
        return e.code in (403, 410)
    except Exception:
        return False


def _links_open(video_url, audio_url, user_agent):
    for url in (audio_url, video_url):
        if url and "googlevideo.com" in url and _link_refused(url, user_agent):
            print("[Trailer] YouTube refused a link, getting another")
            return False
    return True


def _find_yt_dlp():
    yt_dlp_bin = shutil.which("yt-dlp")
    if not yt_dlp_bin:
        for p in [prefix_path("bin", "yt-dlp"), "/usr/bin/yt-dlp", "/usr/local/bin/yt-dlp", os.path.expanduser("~/.local/bin/yt-dlp")]:
            if os.path.exists(p):
                return p
    return yt_dlp_bin or shutil.which("youtube-dl")


def _run_yt_dlp_json(yt_dlp_bin, watch_url, client, timeout):
    """Run yt-dlp for one player client; returns the info dict or None."""
    import json
    cmd = [
        yt_dlp_bin,
        "-j",
        "--no-warnings",
        "--no-playlist",
        "--no-cache-dir",
        "--no-update",
        "--socket-timeout", "6",
    ]
    if client and client != "default":
        cmd += ["--extractor-args", f"youtube:player_client={client}"]
    cmd += ["-f", YOUTUBE_SAFE_MODE_FORMAT, watch_url]
    run_env = dict(os.environ)
    try:
        from . import doh
        run_env.update(doh.get_doh_env())
    except Exception:
        pass
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=run_env)
    except Exception as e:
        print(f"[Trailer] yt-dlp ({client}) execution error: {e}")
        return None
    if res.returncode != 0 or not res.stdout.strip():
        err = (res.stderr or "").strip().splitlines()
        print(f"[Trailer] yt-dlp ({client}) failed: {err[-1] if err else res.returncode}")
        return None
    try:
        return json.loads(res.stdout.strip().splitlines()[0])
    except Exception as e:
        print(f"[Trailer] yt-dlp ({client}) JSON parse error: {e}")
        return None


def _streams_from_info(info):
    """Returns (video_url, audio_url, user_agent) from a yt-dlp info dict."""
    ua = (info.get("http_headers") or {}).get("User-Agent", "")
    req_formats = info.get("requested_formats") or []
    if req_formats:
        v_url = req_formats[0].get("url", "")
        a_url = req_formats[1].get("url", "") if len(req_formats) > 1 else ""
        ua = (req_formats[0].get("http_headers") or {}).get("User-Agent", "") or ua
        if v_url:
            return (v_url, a_url or None, ua)
    direct_url = info.get("url", "")
    if direct_url:
        return (direct_url, None, ua)
    return (None, None, "")


def resolve_youtube_url(clean_id_or_url, watch_url=None):
    """
    Multi-tier resolution for YouTube streams:
    1. SQLite trailer_stream_cache (up to 4 hours TTL)
    2. Local yt-dlp binary, trying YOUTUBE_SAFE_MODE_CLIENTS in order
    Links YouTube refuses are passed over.
    Returns (video_url, audio_url, user_agent) or (None, None, "").
    """
    clean_id = extract_youtube_id(clean_id_or_url)
    if not clean_id:
        clean_id = str(clean_id_or_url or "").strip()

    if not watch_url:
        if clean_id.startswith("http://") or clean_id.startswith("https://"):
            watch_url = clean_id
        elif clean_id:
            watch_url = f"https://www.youtube.com/watch?v={clean_id}"
        else:
            return (None, None, "")

    from . import database
    cacheable = bool(clean_id) and not clean_id.startswith("http")
    # 1. Check SQLite trailer stream cache
    if cacheable:
        cached = database.get_cached_trailer_stream(clean_id, max_age_hours=4)
        if cached:
            cached_video, cached_audio, cached_ua = cached
            if cached_video and _links_open(cached_video, cached_audio, cached_ua):
                return (cached_video, cached_audio, cached_ua or "")

    # 2. Try yt-dlp binary if available
    yt_dlp_bin = _find_yt_dlp()
    failed = set()  # clients that gave no links at all
    if yt_dlp_bin:
        # The best client up to three times: after a refused link the next is
        # usually good.
        for client in YOUTUBE_SAFE_MODE_CLIENTS[:1] * 2 + YOUTUBE_SAFE_MODE_CLIENTS:
            if client in failed:
                continue
            info = _run_yt_dlp_json(yt_dlp_bin, watch_url, client, timeout=12)
            if not info:
                failed.add(client)
                continue
            v_url, a_url, ua = _streams_from_info(info)
            if v_url and _links_open(v_url, a_url, ua):
                print(f"[Trailer] yt-dlp ({client}) resolved {info.get('format_id', '')} {info.get('resolution', '')}")
                if cacheable:
                    database.save_cached_trailer_stream(clean_id, v_url, ua, audio_url=a_url)
                return (v_url, a_url, ua)

    return (None, None, "")
