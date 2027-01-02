# stream_processing.py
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

"""Turning raw addon and scraper results into the app's stream list, plus stream identity, URL expiry and magnet helpers."""

import urllib.request
import urllib.parse
import urllib.error
import time
import hashlib
import socket
import re
from .content_filters import ADULT_KEYWORD_REGEX
from .stream_matching import TITLE_VERDICT_KEY, _STREAM_ADULT_MARKERS_RE, _extract_quality, movie_stream_verdict, stream_full_title_match, stream_has_adult_markers, stream_trust_key
from .stream_release_names import MATCH_MISMATCH, MATCH_UNKNOWN, drop_same_file_siblings, match_stream_to_episode, match_stream_to_movie
from .stream_types import is_direct_stream, is_player_page_url, is_torrent_stream, is_web_page_url, is_youtube_full_video, is_youtube_stream, mark_addon_as_torrent


DEFAULT_TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://tracker.bittorrent.eu.org:451/announce",
    "udp://explodie.org:6969/announce",
    "udp://tracker.openbittorrent.com:6969/announce",
    "udp://tracker.openbittorrent.com:80/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://open.demonii.com:1337/announce",
    "udp://tracker.tiny-vps.com:6969/announce",
    "udp://tracker.moeking.me:6969/announce",
    "udp://uploads.gamebase.info:6969/announce",
    "udp://tracker.cyberia.is:6969/announce",
    "udp://tracker.pomf.se:80/announce",
    "udp://tracker.leechers-paradise.org:6969/announce",
    "udp://p4p.arenabg.com:1337/announce",
    "udp://tracker.srv00.com:6969/announce",
    "http://tracker.openbittorrent.com:80/announce",
    "udp://tracker.dler.com:6969/announce",
    "udp://tracker-udp.gbitt.info:80/announce",
    "udp://evan.im:6969/announce",
    "udp://bittorrent-tracker.e-n-c-r-y-p-t.net:1337/announce",
    "udp://tracker.opentorrent.top:6969/announce",
    "udp://tracker.corpscorp.online:80/announce",
    "udp://tracker.peerfect.org:6969/announce",
    "udp://tracker.ilibr.org:6969/announce",
    "udp://tracker.qu.ax:6969/announce",
    "udp://tracker.dump.cl:6969/announce",
    "http://tracker.waaa.moe:6969/announce",
    "udp://tracker.bluefrog.pw:2710/announce",
    "udp://tracker.aruku.ovh:8081/announce",
    "udp://anime-tracker.aruku.kro.kr:8081/announce",
    "udp://mail.segso.net:6969/announce",
    "udp://tracker.opentrackr.com:6969/announce",
    "https://tracker.leechshield.link:443/announce",
    "http://wegkxfcivgx.ydns.eu:80/announce",
    "https://t.213891.xyz:443/announce",
    "udp://tracker.gmi.gd:6969/announce",
    "udp://tracker.teambelgium.net:6969/announce",
    "http://tracker.xn--djrq4gl4hvoi.top:80/announce",
    "http://tracker.dhitechnical.com:6969/announce",
    "udp://tracker.wildkat.net:6969/announce",
    "udp://torrentclub.online:1984/announce",
    "http://bt1.archive.org:6969/announce",
    "http://bt2.archive.org:6969/announce",
    "udp://t.overflow.biz:6969/announce",
    "http://tracker.renfei.net:8080/announce",
    "https://tracker.zhuqiy.com:443/announce",
    "udp://open.stealth.si:80/announce"
]


EXPIRING_CREDENTIAL_QUERY_KEYS = {
    "accesskey", "accesssignature", "accesssig", "access_token", "accesstoken",
    "auth", "authkey", "authsig", "authsignature", "auth_token", "authtoken",
    "e", "exp", "expiration", "expire", "expires", "expiresat", "expiresin",
    "expires_in", "expiry", "hmac", "jwt", "keypairid", "policy", "sig",
    "signature", "signed", "st", "t", "token", "wsipauth", "wssecret"
}


EXPIRING_CREDENTIAL_FRAGMENTS = ("token", "signature", "expires", "expiry")


def has_likely_expiring_playback_credentials(url):
    """Return True if the URL contains tokens/signatures indicating short-lived credentials."""
    if not url or not isinstance(url, str):
        return False
    u_lower = url.lower()
    if any(h in u_lower for h in ("video-downloads.googleusercontent.com", "googleusercontent.com", "fastdl-one.pages.dev", "instadl.rest")):
        return True
    if "?" not in url:
        return False
    try:
        parsed = urllib.parse.urlparse(url)
        params = {key.lower(): values for key, values in urllib.parse.parse_qs(parsed.query, keep_blank_values=True).items()}
        for key in params.keys():
            k_lower = key.strip().lower()
            if not k_lower:
                continue
            k_compact = k_lower.replace("-", "").replace("_", "").replace(".", "")
            if k_lower in EXPIRING_CREDENTIAL_QUERY_KEYS or k_compact in EXPIRING_CREDENTIAL_QUERY_KEYS:
                return True
            if any(frag in k_lower or frag in k_compact for frag in EXPIRING_CREDENTIAL_FRAGMENTS):
                return True
    except Exception:
        pass
    return False


def get_stream_url_expiry_timestamp(url, saved_at=None):
    """
    Extract the numeric expiration epoch timestamp from an HTTP stream URL if present in query parameters.
    Returns float timestamp (seconds since epoch) or None.
    """
    if not url or not isinstance(url, str) or "?" not in url:
        return None
    try:
        parsed = urllib.parse.urlparse(url)
        params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        # Look for direct timestamp parameters
        ts_keys = ("exp", "expires", "expires_at", "expiresat", "expiry", "expiration", "e", "until", "valid_until")
        for k in ts_keys:
            val_list = params.get(k)
            if not val_list or not val_list[0]:
                continue
            try:
                val = float(val_list[0].strip())
                if 1000000000 <= val <= 3000000000:
                    return val
                elif val > 3000000000:
                    return val / 1000.0
            except (ValueError, TypeError):
                continue
        # Look for relative duration parameter (e.g. expires_in=7200)
        rel_keys = ("expires_in", "expiresin", "ttl", "x-amz-expires")
        for k in rel_keys:
            val_list = params.get(k)
            if not val_list or not val_list[0]:
                continue
            try:
                rel_val = float(val_list[0].strip())
                if 0 < rel_val < 864000:  # Up to 10 days
                    if k == "x-amz-expires" and params.get("x-amz-date"):
                        try:
                            import datetime
                            issued_at = datetime.datetime.strptime(
                                params["x-amz-date"][0].strip(), "%Y%m%dT%H%M%SZ"
                            ).replace(tzinfo=datetime.timezone.utc).timestamp()
                            return issued_at + rel_val
                        except (ValueError, TypeError, IndexError):
                            pass
                    base_ts = float(saved_at) if saved_at else time.time()
                    return base_ts + rel_val
            except (ValueError, TypeError):
                continue
    except Exception:
        pass
    return None


def is_stream_url_expired(url, buffer_seconds=180, saved_at=None):
    """
    Determine if a stream URL has expired or will expire within buffer_seconds.
    If the URL has expiring credentials with a known expiry timestamp, checks if now + buffer_seconds >= expiry.
    If the URL has expiring credentials but no timestamp, checks if saved_at is older than 1 hour.
    """
    if not url or not isinstance(url, str):
        return False
    if not url.startswith(("http://", "https://")):
        return False
    
    expiry_ts = get_stream_url_expiry_timestamp(url, saved_at=saved_at)
    now = time.time()
    if expiry_ts is not None:
        return (now + buffer_seconds) >= expiry_ts
    
    # If it has signed/token credentials but no explicit timestamp, treat as ephemeral (1 hour default max TTL)
    if has_likely_expiring_playback_credentials(url):
        if saved_at:
            try:
                age = now - float(saved_at)
                if age > 3600:  # 1 hour
                    return True
            except (ValueError, TypeError):
                return True
    return False


def stream_matches_binge_group(stream, target_binge_group):
    """Return True if the stream matches the target bingeGroup from behaviorHints."""
    if not stream or not target_binge_group or not isinstance(stream, dict):
        return False
    bh = stream.get("behaviorHints")
    stream_bg = stream.get("binge_group") or (bh.get("bingeGroup") if isinstance(bh, dict) else None)
    if not stream_bg or not isinstance(stream_bg, str):
        return False
    return stream_bg.strip().lower() == str(target_binge_group).strip().lower()


def check_stream_rate_limit_warning(stream):
    """
    Check if a stream entry returned by an addon is actually a rate-limit/ban notice.
    Returns the warning string if detected, or None.
    """
    if not isinstance(stream, dict):
        return None

    # Check behaviorHints (e.g. bingeGroup: "fenixflix-ratelimit")
    bh = stream.get("behaviorHints")
    if isinstance(bh, dict):
        bg = str(bh.get("bingeGroup") or "").lower()
        if "ratelimit" in bg or "rate-limit" in bg or "banned" in bg:
            return str(stream.get("title") or stream.get("name") or bg).strip()

    name = str(stream.get("name") or "")
    title = str(stream.get("title") or stream.get("stream_title") or "")
    desc = str(stream.get("description") or "")
    filename = str(stream.get("filename") or "")
    combined = f"{name} {title} {desc} {filename}".lower()

    warning_signatures = [
        "muitas requisições",
        "muitas requisicoes",
        "aguarde 5 minutos",
        "aguarde alguns minutos",
        "rate limit exceeded",
        "rate limit reached",
        "rate-limit",
        "too many requests",
        "slow down",
        "temporarily banned",
        "temporarily blocked",
        "(banned)",
        "ip banned",
        "ip blocked",
    ]
    for sig in warning_signatures:
        if sig in combined:
            return (title or name or desc or sig).strip()

    has_media = bool(stream.get("url") or stream.get("infoHash") or stream.get("magnet") or stream.get("ytId"))
    if not has_media and any(w in combined for w in ["banned", "bloqueado", "aguarde", "limit"]):
        return (title or name or "Rate limit message").strip()

    return None


def _get_stream_provider_options():
    """Read bounded timeout/retry preferences, with safe defaults."""
    timeout_seconds = 30
    retries = 1
    try:
        from .settings_store import settings
        timeout_seconds = settings.get_double("stream-provider-timeout")
        retries = settings.get_double("stream-provider-retries")
    except Exception:
        pass
    return max(5, min(int(timeout_seconds), 30)), max(0, min(int(retries), 2))


# How long a custom plugin may take for streams by default. Embed-site
# scrapers that wait on their site's own upstream lookups (one: 20-25 s a
# server) were cut off at the 20 s provider timeout.
DEFAULT_CUSTOM_PLUGIN_TIMEOUT = 45.0


def get_custom_plugin_timeout():
    """Seconds a custom plugin may take for streams (Preferences, 15-120 s)."""
    timeout_seconds = DEFAULT_CUSTOM_PLUGIN_TIMEOUT
    try:
        from .settings_store import settings
        timeout_seconds = settings.get_double("custom-plugin-timeout")
    except Exception:
        pass
    return float(max(15, min(int(timeout_seconds or DEFAULT_CUSTOM_PLUGIN_TIMEOUT), 120)))


def get_stream_cache_key(imdb_id, media_type="movie", season=None, episode=None):
    primary = imdb_id[0] if isinstance(imdb_id, list) else imdb_id
    primary = str(primary or "")
    if season is not None and episode is not None:
        if ":" in primary:
            parts = primary.split(":")
            if len(parts) >= 3 and parts[-1].isdigit() and parts[-2].isdigit():
                primary = ":".join(parts[:-2])
            elif len(parts) == 2 and parts[-1].isdigit() and parts[0].startswith("tt"):
                primary = parts[0]
        return f"{primary}:S{season}:E{episode}"
    return f"{primary}:{media_type}"


_RE_SIZE = re.compile(
    r'(?:💾|📦|[Ss]ize[:\s]*|\b)([\d.]+)\s*([TtGgMmKk][iI]?[Bb])(?!\s*(?:[pP][sS]|/[sS]|[iI][tT][sS]?|[bB][pP][sS]))\b'
)


_RE_BITRATE = re.compile(
    r'~?([\d.]+)\s*([MmKkGg]bps|[MmKkGg]b/s|[MmKkGg]bit/s)\b', re.IGNORECASE
)


_RE_SEED = re.compile(r'(?:👤|👥|\b[Ss]eeders?[:\s]*|\b[Ss]eeds?[:\s]*)\s*(\d+)')


def process_raw_streams(all_streams, season=None, episode=None, ep_title=None, title=None, expected_year=None, preferred_provider=None, title_is_adult=False):
    if not all_streams:
        return []
    valid_streams = []
    wrong_movie = []  # rejected as a different film; their mirrors go too
    seen_keys = {}  # {dedup_key: index in valid_streams} for O(1) duplicate lookup
    # An adult-marked stream for a non-adult title is a wrong match, never shown.
    # Exceptions: the title itself is adult, or the stream comes from the catalog
    # provider whose card was opened (e.g. a deliberately browsed adult catalog).
    # ``title_is_adult`` lets the caller pass what the raw catalog title said
    # ("[18+] Title …") after the display title was cleaned of such tags.
    title_is_adult = bool(title_is_adult) or bool(title and (_STREAM_ADULT_MARKERS_RE.search(str(title)) or ADULT_KEYWORD_REGEX.search(str(title))))
    for s in all_streams:
        if (
            not title_is_adult
            and stream_has_adult_markers(s)
            and not (preferred_provider and stream_matches_provider(s, preferred_provider))
        ):
            print(f"[STREAM DEBUG] dropped adult-marked stream for non-adult title={title!r} name={str(s.get('name') or s.get('title') or '')[:60]!r}")
            continue
        if check_stream_rate_limit_warning(s):
            continue
        yt_id = str(s.get("ytId") or "").strip()
        raw_stream_url = str(s.get("url") or "")
        external_url = str(s.get("externalUrl") or "")
        info_hash = str(s.get("infoHash") or s.get("info_hash") or "").lower()
        source_addon_names = []
        raw_addon_names = s.get("addon_names") or []
        if isinstance(raw_addon_names, str):
            raw_addon_names = [raw_addon_names]
        if isinstance(raw_addon_names, (list, tuple, set)):
            source_addon_names.extend(str(name).strip() for name in raw_addon_names if name)
        if s.get("addon_name"):
            source_addon_names.append(str(s.get("addon_name")).strip())
        source_addon_names = list(dict.fromkeys(name for name in source_addon_names if name))
        
        if yt_id and not raw_stream_url and not external_url:
            if re.fullmatch(r"^[a-zA-Z0-9_-]{11}$", yt_id):
                raw_stream_url = f"https://www.youtube.com/watch?v={yt_id}"
            else:
                yt_id = ""

        is_external = bool(s.get("is_external") or (external_url and not raw_stream_url))
        stream_url = raw_stream_url or external_url

        # A link wrapped in another app's local streaming-server proxy: play
        # the destination directly with its headers.
        unwrapped = unwrap_stremio_proxy_url(stream_url)
        if unwrapped:
            stream_url, wrapped_headers = unwrapped
            s = dict(s)
            s["url"] = stream_url
            s["headers"] = {**wrapped_headers, **(s.get("headers") if isinstance(s.get("headers"), dict) else {})}
            if raw_stream_url:
                raw_stream_url = stream_url

        # Stream URLs from addons and scrapers are untrusted. Keep local file
        # URIs and relative paths out of libmpv; local media is opened through
        # the application's own file and playlist flows.
        if stream_url:
            try:
                parsed_stream_url = urllib.parse.urlsplit(stream_url)
            except ValueError:
                continue
            scheme = parsed_stream_url.scheme.lower()
            if scheme not in ("http", "https", "magnet"):
                continue
            if scheme in ("http", "https") and not parsed_stream_url.hostname:
                continue
        
        # Filter out non-media external HTML pages, embeds, and preview/teaser sample clips
        stream_url_lower = stream_url.lower()
        is_embed_or_html = (
            is_player_page_url(stream_url_lower, "/embed/")
            or is_web_page_url(stream_url)
        )
        is_preview_clip = (
            "index_preview" in stream_url_lower
            or "_preview_" in stream_url_lower
        )
        if not info_hash and not yt_id and (is_external or is_embed_or_html or is_preview_clip):
            continue

        if stream_url.startswith("magnet:") and not info_hash:
            match = re.search(r'xt=urn:btih:([a-zA-Z0-9]+)', stream_url, re.IGNORECASE)
            if match:
                info_hash = match.group(1).lower()
        elif s.get("magnet") and not info_hash:
            match = re.search(r'xt=urn:btih:([a-zA-Z0-9]+)', str(s.get("magnet")), re.IGNORECASE)
            if match:
                info_hash = match.group(1).lower()

        is_torrent = is_torrent_stream(s) or bool(
            info_hash
            or stream_url.startswith("magnet:")
            or str(s.get("magnet") or "").startswith("magnet:")
            or stream_url.split('?')[0].lower().endswith(".torrent")
        )
        if is_torrent and source_addon_names and not s.get("is_nuvio_plugin"):
            for aname in source_addon_names:
                mark_addon_as_torrent(aname)
        is_http = not is_torrent and bool(
            stream_url.startswith(("http://", "https://"))
            or s.get("is_http")
            or s.get("stream_type") in ("direct", "hls", "dash", "live")
        )

        if not info_hash and not stream_url and not is_torrent and not is_http:
            continue

        raw_id = info_hash if is_torrent and info_hash else hashlib.md5(stream_url.encode()).hexdigest()
        
        desc_str = s.get("title") or s.get("description") or ""
        name_str = s.get("name") or ""
        
        desc_clean = " • ".join([line.strip() for line in desc_str.splitlines() if line.strip()])
        name_clean = " • ".join([line.strip() for line in name_str.splitlines() if line.strip()])
        
        if desc_clean and name_clean and name_clean not in desc_clean:
            full_title = f"{name_clean} - {desc_clean}"
        else:
            full_title = desc_clean or name_clean
            
        title_str = desc_str
        name_and_title = (name_str + " " + title_str)

        file_idx = s.get("fileIdx")
        if is_http:
            dedup_key = f"http:{raw_id}:{file_idx if file_idx is not None else ''}"
        elif file_idx is not None:
            dedup_key = f"torrent:{raw_id}:{file_idx}"
        elif desc_clean:
            dedup_key = f"torrent:{raw_id}:{desc_clean}"
        else:
            dedup_key = f"{raw_id}:{full_title}"

        if dedup_key in seen_keys:
            idx = seen_keys[dedup_key]
            if idx is not None and 0 <= idx < len(valid_streams):
                vs = valid_streams[idx]
                for addon_name in source_addon_names:
                    if addon_name not in vs.get("addon_names", []):
                        vs.setdefault("addon_names", []).append(addon_name)
                if s.get("sources"):
                    existing_sources = vs.setdefault("sources", [])
                    for src in s["sources"]:
                        if src and src not in existing_sources:
                            existing_sources.append(src)
                if s.get("subtitles"):
                    existing_subs = vs.setdefault("subtitles", [])
                    for sub in s["subtitles"]:
                        if sub and sub not in existing_subs:
                            existing_subs.append(sub)
                if s.get("is_nuvio_plugin"):
                    vs["is_nuvio_plugin"] = True
                if s.get("id_lookup"):
                    vs["id_lookup"] = True
                if s.get("own_page"):
                    vs["own_page"] = True
                # The same file found by an ID lookup is confirmed by that ID,
                # even when a title-searched source also returned it.
                if s.get("id_source") and not vs.get("id_source"):
                    vs["id_source"] = s["id_source"]
                if s.get("catalog_backed"):
                    vs["catalog_backed"] = True
                if s.get("plugin_scraper_id") and not vs.get("plugin_scraper_id"):
                    vs["plugin_scraper_id"] = s["plugin_scraper_id"]
                if s.get("plugin_scraper_tmdb_id") and not vs.get("plugin_scraper_tmdb_id"):
                    vs["plugin_scraper_tmdb_id"] = s["plugin_scraper_tmdb_id"]
            continue

        quality, q_val = _extract_quality(name_str)
        if not quality:
            quality, q_val = _extract_quality(title_str)
        if not quality:
            # A plugin may give it as a field of its own only.
            quality, q_val = _extract_quality(str(s.get("quality") or ""))
        if not quality:
            quality, q_val = "Unknown", 0
        
        combined_text = f"{title_str} {name_str}"
        size = ""
        size_gb = 0.0
        size_matches = list(_RE_SIZE.finditer(combined_text)) or list(_RE_SIZE.finditer(str(s.get("size") or "")))
        if size_matches:
            explicit_match = next((m for m in size_matches if any(p in m.group(0) for p in ['💾', '📦', 'ize', 'ize:'])), None)
            chosen_match = explicit_match or size_matches[-1]
            unit = chosen_match.group(2).upper()
            try:
                val = float(chosen_match.group(1))
                size = f"{chosen_match.group(1)} {unit}"
                if "TB" in unit:
                    size_gb = val * 1024.0
                elif "GB" in unit:
                    size_gb = val
                elif "MB" in unit:
                    size_gb = val / 1024.0
                elif "KB" in unit:
                    size_gb = val / (1024.0 * 1024.0)
            except ValueError:
                pass
            
        bitrate = ""
        bitrate_match = _RE_BITRATE.search(combined_text)
        if bitrate_match:
            bitrate = f"{bitrate_match.group(1)} {bitrate_match.group(2)}"
            
        seeders = 0
        if s.get("seeders") is not None:
            try:
                seeders = int(s.get("seeders"))
            except (ValueError, TypeError):
                seeders = 0
        elif s.get("seeds") is not None:
            try:
                seeders = int(s.get("seeds"))
            except (ValueError, TypeError):
                seeders = 0
        if seeders == 0:
            seed_match = _RE_SEED.search(title_str)
            if seed_match:
                try:
                    seeders = int(seed_match.group(1))
                except ValueError:
                    pass

        behavior_hints = s.get("behaviorHints") or {}
        filename = behavior_hints.get("filename") or behavior_hints.get("videoFilename")
        # A direct link without a file name gets its label for one. That says no
        # more than the label does, so title checks must not take it for a file's.
        filename_from_label = not filename and not is_torrent
        if not filename:
            filename = title_str.split('\n')[0] if '\n' in title_str else ""
        if not filename:
            filename = name_and_title.replace('/', '_')

        binge_group = behavior_hints.get("bingeGroup") if isinstance(behavior_hints, dict) else None
        if not binge_group:
            binge_group = s.get("binge_group")
        saved_at = s.get("saved_at") or time.time()
        expires_at = s.get("expires_at") or get_stream_url_expiry_timestamp(stream_url, saved_at=saved_at)
        has_expiring_credentials = bool(
            s.get("has_expiring_credentials")
            or has_likely_expiring_playback_credentials(stream_url)
        )

        is_trailer = bool(
            yt_id
            or s.get("is_trailer")
            or (isinstance(behavior_hints, dict) and behavior_hints.get("bingeGroup") == "trailer")
            or any("trailer" in str(a).lower() or "streailer" in str(a).lower() for a in [s.get("addon_name", ""), s.get("name", ""), s.get("title", "")])
            or "youtube.com" in stream_url.lower() or "youtu.be" in stream_url.lower()
        ) and not is_youtube_full_video(s)
            
        stream_entry = {
            "hash": raw_id,
            "infoHash": info_hash if is_torrent else "",
            "url": stream_url,
            "magnet": s.get("magnet") or (stream_url if stream_url.startswith("magnet:") else (f"magnet:?xt=urn:btih:{info_hash}" if is_torrent and info_hash else "")),
            "sources": s.get("sources") or [],
            "externalUrl": external_url,
            "is_external": is_external,
            "is_http": is_http,
            "is_torrent": is_torrent,
            "is_trailer": is_trailer,
            "ytId": yt_id or s.get("ytId", ""),
            "quality": quality,
            "q_val": q_val,
            "size": size,
            "size_gb": size_gb,
            "bitrate": bitrate,
            "seeders": seeders,
            "title": s.get("name") or "",
            # Preserve the raw display/provider label so title matching can
            # ignore it when stream_title combines it with the actual release.
            "name": name_str,
            "stream_title": full_title,
            "file_index": s.get("fileIdx"),
            "filename": filename,
            "filename_from_label": filename_from_label,
            "behaviorHints": behavior_hints,
            "binge_group": binge_group,
            "saved_at": saved_at,
            "expires_at": expires_at,
            "has_expiring_credentials": has_expiring_credentials,
            "addon_name": source_addon_names[0] if source_addon_names else "",
            "addon_names": source_addon_names,
            "is_nuvio_plugin": bool(s.get("is_nuvio_plugin")),
            "plugin_scraper_id": s.get("plugin_scraper_id"),
            # Preserved so the cache-filter can evict results for a different item.
            "plugin_scraper_tmdb_id": s.get("plugin_scraper_tmdb_id"),
            "is_custom_plugin": bool(s.get("is_custom_plugin")),
            "custom_plugin_id": s.get("custom_plugin_id"),
            "id_lookup": bool(s.get("id_lookup")),
            "own_page": bool(s.get("own_page")),
            "site_audio_language": str(s.get("site_audio_language") or ""),
            "id_source": str(s.get("id_source") or ""),
            "catalog_backed": bool(s.get("catalog_backed")),
            "is_youtube": bool(s.get("is_youtube") or is_youtube_stream(s) or yt_id or ("youtube.com" in stream_url_lower or "youtu.be" in stream_url_lower or "googlevideo.com" in stream_url_lower)),
            "stream_type": "torrent" if is_torrent else (s.get("stream_type") or ("direct" if is_http else "")),
            "headers": s.get("headers"),
            "subtitles": s.get("subtitles") or [],
        }
        if s.get("is_hls"):
            stream_entry["is_hls"] = True  # its URL may not tell

        if season is not None and episode is not None:
            # Streams the owning addon returned for its own episode id are that
            # episode; their files often carry no SxxEyy ("Hai.Taubba.1080p...").
            ep_match = (
                MATCH_UNKNOWN if stream_entry.get("own_page")
                else match_stream_to_episode(stream_entry, season, episode, ep_title, series_title=title)
            )
            # Filter out streams that explicitly belong to a different episode or season!
            if ep_match == MATCH_MISMATCH:
                seen_keys[dedup_key] = None
                continue
            stream_entry["ep_match"] = ep_match
        else:
            if title:
                # The one verdict (stream_matching.movie_stream_verdict), cached
                # on the entry for every later reader.
                if movie_stream_verdict(stream_entry, title, expected_year) == MATCH_MISMATCH:
                    seen_keys[dedup_key] = None
                    wrong_movie.append(stream_entry)
                    continue
            stream_entry["ep_match"] = MATCH_UNKNOWN
        stream_entry["title_match"] = bool(title and stream_full_title_match(stream_entry, title))

        seen_keys[dedup_key] = len(valid_streams)
        valid_streams.append(stream_entry)

    try:
        from . import app_prefs
        prefer_direct = bool(app_prefs.get("stream_prefer_direct"))
    except Exception:
        prefer_direct = True

    def _rank_key(x):
        is_yt = 1 if (x.get("is_youtube") or is_youtube_stream(x)) else 0
        not_yt = 1 - is_yt
        is_torrent = is_torrent_stream(x)
        is_http = not is_torrent and (is_direct_stream(x) or bool(x.get("is_http")))
        seeds = int(x.get("seeders") or x.get("seeds") or 0)
        has_seeds = 1 if (is_http or seeds > 0) else 0
        ep_m = x.get("ep_match", 0)
        q_val = x.get("q_val", 0)
        quality = str(x.get("quality") or "").upper()
        # q_val: 4=4K, 3=1080p, 2=720p, 1=480p, 0=360p/Unknown
        is_1080p = (q_val == 3) or ("1080" in quality)
        is_720p = (q_val == 2) or ("720" in quality)
        is_4k = (q_val == 4) or ("4K" in quality) or ("2160" in quality)

        if is_yt:
            if is_1080p:
                tier = 14
            elif is_720p:
                tier = 13
            elif not is_4k:
                tier = 12
            else:
                tier = 11
        elif is_1080p:
            if is_http:
                tier = 120
            elif seeds > 50:
                tier = 110
            elif seeds > 0:
                tier = 40
            else:
                tier = 10
        elif is_720p:
            if is_http:
                tier = 100
            elif seeds > 50:
                tier = 90
            elif seeds > 0:
                tier = 30
            else:
                tier = 9
        elif not is_4k:
            if is_http:
                tier = 80
            elif seeds > 50:
                tier = 70
            elif seeds > 0:
                tier = 20
            else:
                tier = 8
        else: # 4K
            if is_http:
                tier = 60
            elif seeds > 50:
                tier = 50
            elif seeds > 0:
                tier = 15
            else:
                tier = 5

        size_gb = float(x.get("size_gb") or 0.0)
        seeders = seeds if not is_http else (1 if is_yt else 100)
        # Trust order first (opened catalog, ID-based custom plugins, ID-backed
        # catalogs, ID lookups, full-title matches), so a mismatched result sinks to the
        # bottom; quality and seeds only order streams of equal trust.
        # Prefer Direct Links puts every direct stream before every torrent
        # (window_common.stream_sort_key_all does the same for Play).
        direct_first = 1 if (is_http and not is_yt and prefer_direct) else 0
        return (direct_first, *stream_trust_key(x), not_yt, has_seeds, ep_m, tier, seeders, size_gb)

    # Marked on the stream itself so the details page keeps this order when it re-sorts.
    for entry in valid_streams:
        entry["from_opened_catalog"] = bool(preferred_provider and stream_matches_provider(entry, preferred_provider))
    proven_wrong = [s for s in wrong_movie if (s.get(TITLE_VERDICT_KEY) or {}).get("proof")]
    if proven_wrong:
        valid_streams = drop_same_file_siblings(valid_streams, proven_wrong)
    valid_streams.sort(key=_rank_key, reverse=True)
    return valid_streams


def stream_matches_provider(stream, provider_name):
    if not provider_name or not isinstance(stream, dict):
        return False
    p_lower = str(provider_name).strip().lower()
    for an in stream.get("addon_names", []):
        if p_lower in str(an).strip().lower() or str(an).strip().lower() in p_lower:
            return True
    an_single = stream.get("addon_name")
    if an_single and (p_lower in str(an_single).strip().lower() or str(an_single).strip().lower() in p_lower):
        return True
    return False


def streams_match(s1, s2):
    if not s1 or not s2: return False
    if s1 is s2: return True

    is_http1 = bool(s1.get("is_http") or (isinstance(s1.get("url"), str) and s1.get("url", "").startswith(("http://", "https://")) and not s1.get("hash") and not s1.get("infoHash")))
    is_http2 = bool(s2.get("is_http") or (isinstance(s2.get("url"), str) and s2.get("url", "").startswith(("http://", "https://")) and not s2.get("hash") and not s2.get("infoHash")))
    if is_http1 != is_http2:
        return False

    u1, u2 = s1.get("url") or "", s2.get("url") or ""
    if u1 and u2:
        import urllib.parse
        clean_u1 = urllib.parse.unquote(str(u1)).strip()
        clean_u2 = urllib.parse.unquote(str(u2)).strip()
        if clean_u1 == clean_u2:
            return True

        # Same URL path excluding query parameters / session tokens
        if u1.startswith("http") and u2.startswith("http"):
            p1 = clean_u1.split("?")[0].rstrip("/")
            p2 = clean_u2.split("?")[0].rstrip("/")
            if p1 == p2 and len(p1) > 20:
                return True

    # Conflicting distinct qualities cannot match
    q1 = (s1.get("quality") or "").strip().lower()
    q2 = (s2.get("quality") or "").strip().lower()
    if q1 and q2 and q1 not in ("unknown", "") and q2 not in ("unknown", "") and q1 != q2:
        return False

    h1 = (s1.get("hash") or s1.get("infoHash") or "").lower()
    h2 = (s2.get("hash") or s2.get("infoHash") or "").lower()
    if h1 and h2 and h1 != h2 and not (u1 and u2 and u1 == u2):
        return False

    if h1 and h2 and h1 == h2:
        idx1 = s1.get("file_index") if s1.get("file_index") is not None else s1.get("fileIdx")
        idx2 = s2.get("file_index") if s2.get("file_index") is not None else s2.get("fileIdx")
        if idx1 is None or idx2 is None or idx1 == idx2:
            return True

    m1 = s1.get("magnet") or ""
    m2 = s2.get("magnet") or ""
    if m1 and m2 and m1 == m2:
        return True

    f1 = (s1.get("filename") or "").strip().lower()
    f2 = (s2.get("filename") or "").strip().lower()
    t1 = (s1.get("stream_title") or s1.get("title") or "").strip().lower()
    t2 = (s2.get("stream_title") or s2.get("title") or "").strip().lower()

    # Provider match
    prov1 = s1.get("addon_names") or ([s1.get("addon_name")] if s1.get("addon_name") else [])
    prov2 = s2.get("addon_names") or ([s2.get("addon_name")] if s2.get("addon_name") else [])
    common_prov = any(stream_matches_provider(s2, p) for p in prov1) or any(stream_matches_provider(s1, p) for p in prov2)

    # Same provider + same filename or title or quality
    if common_prov:
        if f1 and f2 and f1 == f2:
            return True
        if t1 and t2 and t1 == t2:
            return True
        q1 = (s1.get("quality") or "").strip().lower()
        q2 = (s2.get("quality") or "").strip().lower()
        if q1 and q2 and q1 == q2 and (f1 == f2 or t1 == t2 or (t1 and t2 and (t1 in t2 or t2 in t1))):
            return True

    # Same specific filename across streams
    if f1 and f2 and f1 == f2 and len(f1) > 5 and not f1.startswith("stream."):
        return True

    # Same title and no conflicting hashes/urls
    if t1 and t2 and t1 == t2 and not h1 and not h2:
        q1 = (s1.get("quality") or "").strip().lower()
        q2 = (s2.get("quality") or "").strip().lower()
        if not q1 or not q2 or q1 == q2:
            return True

    return False


def find_best_matching_stream(target_stream, candidate_streams, preferred_provider=None, preferred_quality=None):
    if not candidate_streams:
        return None
    if not target_stream or not isinstance(target_stream, dict):
        if preferred_provider:
            prov_matches = [c for c in candidate_streams if stream_matches_provider(c, preferred_provider)]
            if prov_matches:
                if preferred_quality:
                    q_matches = [c for c in prov_matches if (c.get("quality") or "").lower() == str(preferred_quality).lower()]
                    if q_matches:
                        return q_matches[0]
                return prov_matches[0]
        return candidate_streams[0]

    # 1. Exact match via streams_match
    for c in candidate_streams:
        if streams_match(target_stream, c):
            return c

    # 2. Score candidates by similarity to target stream
    target_prov = preferred_provider
    if not target_prov:
        an = target_stream.get("addon_names", [])
        target_prov = an[0] if an else target_stream.get("addon_name")

    target_q = (target_stream.get("quality") or preferred_quality or "").strip().lower()
    target_fn = (target_stream.get("filename") or "").strip().lower()
    target_title = (target_stream.get("stream_title") or target_stream.get("title") or "").strip().lower()
    target_size = float(target_stream.get("size_gb") or 0.0)
    target_is_direct = is_direct_stream(target_stream)
    target_is_torrent = is_torrent_stream(target_stream)

    best_score = -1
    best_cand = None

    for c in candidate_streams:
        if not isinstance(c, dict):
            continue
        if target_is_direct and not is_direct_stream(c):
            continue
        if target_is_torrent and not is_torrent_stream(c):
            continue
        score = 0
        c_prov_match = stream_matches_provider(c, target_prov)
        if c_prov_match:
            score += 100  # Strongly prioritize same provider

        # Binge group matching
        target_bg = target_stream.get("binge_group") or (target_stream.get("behaviorHints") or {}).get("bingeGroup")
        c_bg = c.get("binge_group") or (c.get("behaviorHints") or {}).get("bingeGroup")
        if target_bg and c_bg and str(target_bg).strip().lower() == str(c_bg).strip().lower():
            score += 150  # Strongly prioritize matching binge group

        c_fn = (c.get("filename") or "").strip().lower()
        if target_fn and c_fn and target_fn == c_fn:
            score += 80
        elif target_fn and c_fn and (target_fn in c_fn or c_fn in target_fn):
            score += 40

        c_title = (c.get("stream_title") or c.get("title") or "").strip().lower()
        if target_title and c_title and target_title == c_title:
            score += 60
        elif target_title and c_title and (target_title in c_title or c_title in target_title):
            score += 30

        c_q = (c.get("quality") or "").strip().lower()
        if target_q and c_q and target_q == c_q:
            score += 40

        c_size = float(c.get("size_gb") or 0.0)
        if target_size > 0 and c_size > 0:
            diff = abs(target_size - c_size) / target_size
            if diff < 0.05:
                score += 30
            elif diff < 0.15:
                score += 15

        if bool(target_stream.get("is_http")) == bool(c.get("is_http")):
            score += 20

        if score > best_score:
            best_score = score
            best_cand = c

    if best_cand and (best_score >= 100 or (best_score >= 40 and not target_prov)):
        return best_cand
    elif best_cand and target_prov and stream_matches_provider(best_cand, target_prov):
        return best_cand

    return None


DEFAULT_BROWSER_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


_STREMIO_PROXY_RE = re.compile(
    r"^https?://(?:127\.0\.0\.1|localhost|\[::1\]):\d+/proxy/(?P<params>[^/?#]+)(?P<rest>/.*)?$", re.I)


def unwrap_stremio_proxy_url(url):
    """(real URL, headers) for a link wrapped in a Stremio-style streaming
    server's proxy, or None.

    Such links look like
    http://127.0.0.1:11470/proxy/d=https%3A%2F%2Fcdn.host&h=Referer%3Ahttps%3A%2F%2Fsite%2F/path/file.mp4?sign=...
    and only work while that other app's server runs. PopcornBox sends
    request headers itself, so it plays the destination directly."""
    if not isinstance(url, str):
        return None
    m = _STREMIO_PROXY_RE.match(url.strip())
    if not m:
        return None
    dest, headers = "", {}
    for key, value in urllib.parse.parse_qsl(m.group("params"), keep_blank_values=True):
        if key == "d":
            dest = value
        elif key == "h" and ":" in value:
            name, val = value.split(":", 1)
            if name.strip():
                headers[name.strip()] = val.strip()
    if not dest.lower().startswith(("http://", "https://")):
        return None
    return dest.rstrip("/") + (m.group("rest") or ""), headers


# mpv's own. Some CDNs refuse a browser's (428, 403), and an empty one.
PLAYER_USER_AGENT = "libmpv"

# Hosts seen to refuse the app's browser User-Agent and to play with the
# player's, since the app started (window_failover tries that).
_player_user_agent_hosts = set()


def _url_host(url):
    import urllib.parse
    try:
        return (urllib.parse.urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


def remember_player_user_agent_host(url):
    host = _url_host(url)
    if host:
        _player_user_agent_hosts.add(host)


def plays_with_headers_as_given(url, headers=None):
    """True when a stream is requested with its own headers only, without the
    app's default browser User-Agent: it brings its own Referer (its provider
    set the request up), or its host was seen to refuse that User-Agent."""
    if any(str(k).strip().lower() == "referer" for k in (headers or {})):
        return True
    return _url_host(url) in _player_user_agent_hosts


def extract_stream_headers(stream_entry, url=None):
    """
    Extract HTTP headers required for streaming from behaviorHints (proxyHeaders, headers, requestHeaders)
    or query parameters in the stream URL.
    """
    headers = {}
    if not isinstance(stream_entry, dict) and not url:
        return headers

    stream_dict = stream_entry if isinstance(stream_entry, dict) else {}
    target_url = url or stream_dict.get("url") or stream_dict.get("magnet") or ""

    bh = stream_dict.get("behaviorHints")
    if isinstance(bh, dict):
        # 1. Stremio proxyHeaders: {"request": {"User-Agent": "...", "Referer": "..."}}
        proxy_headers = bh.get("proxyHeaders")
        if isinstance(proxy_headers, dict):
            req_headers = proxy_headers.get("request")
            if isinstance(req_headers, dict):
                headers.update({str(k): str(v) for k, v in req_headers.items()})
            else:
                for k, v in proxy_headers.items():
                    if k != "request" and isinstance(v, (str, int, float)):
                        headers[str(k)] = str(v)

        # 2. direct headers object: {"headers": {"Referer": "..."}}
        if isinstance(bh.get("headers"), dict):
            headers.update({str(k): str(v) for k, v in bh["headers"].items()})

        # 3. requestHeaders: {"requestHeaders": {...}}
        if isinstance(bh.get("requestHeaders"), dict):
            headers.update({str(k): str(v) for k, v in bh["requestHeaders"].items()})

    # Also check top-level stream_dict["headers"] if present
    if isinstance(stream_dict.get("headers"), dict):
        headers.update({str(k): str(v) for k, v in stream_dict["headers"].items()})

    # Query params fallback: ?User-Agent=...&Referer=...
    if target_url and isinstance(target_url, str):
        try:
            import urllib.parse
            parsed_url = urllib.parse.urlparse(target_url)
            query_params = urllib.parse.parse_qs(parsed_url.query)
            for key in ["User-Agent", "Referer", "Origin", "Cookie"]:
                for qk, qv in query_params.items():
                    if qk.lower() == key.lower() and qv:
                        headers[key] = qv[0]
        except Exception:
            pass

    if plays_with_headers_as_given(target_url, headers):
        # Requested as its provider set it up: CDNs that check the Referer
        # also refuse a User-Agent they did not expect (429/403).
        pass
    elif not any(k.lower() == "user-agent" for k in headers):
        # Default to standard browser User-Agent for all direct HTTP streams (some CDNs refuse or stall requests without one)
        is_http_url = isinstance(target_url, str) and target_url.startswith(("http://", "https://"))
        if is_http_url or stream_dict.get("is_http"):
            headers["User-Agent"] = DEFAULT_BROWSER_USER_AGENT

    return headers


_SAFE_MEDIA_PATH_HINTS = (".m3u8", ".mpd", ".mp4", ".mkv", ".avi", ".webm", ".mov", ".ts", ".m4v", "/hls/", "/stream/", "/video/", "/api/file/", "/tv/", "/movie/")


_SHORTENER_HOST_KEYWORDS = ("unblockedgames", "thenaukriadda", "techyboy4u", "gadgetsweb", "cryptoinsights", "bloggingvector")


_SHORTENER_QUERY_KEYS = ("sid", "go", "_lp_http", "wp_http", "u")


def _stream_url_probe_signature(url: str):
    """Return (netloc, path, is_suspicious) for detecting unresolved HTML shortener URLs."""
    if not url or not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return None, None, False
    try:
        parsed = urllib.parse.urlsplit(url)
        netloc = (parsed.netloc or "").lower()
        path = (parsed.path or "/").lower()
        full_l = url.lower()
        if any(h in path or h in full_l.split("?", 1)[0] for h in _SAFE_MEDIA_PATH_HINTS):
            return netloc, path, False
        has_shortener_host = any(k in netloc for k in _SHORTENER_HOST_KEYWORDS)
        q_keys = set(urllib.parse.parse_qs(parsed.query, keep_blank_values=True).keys())
        has_shortener_q = any(k in q_keys for k in _SHORTENER_QUERY_KEYS)
        is_wrapper_path_query = (path in ("", "/", "/bulk") and bool(parsed.query))
        return netloc, path, bool(has_shortener_host or (has_shortener_q and is_wrapper_path_query))
    except Exception:
        return None, None, False


def _is_cached_torrent_stream(stream):
    """Identify a torrent result without mistaking its synthetic dedupe hash for a torrent hash."""
    return is_torrent_stream(stream)


def _stream_has_exact_provider(stream, provider_name):
    if not isinstance(stream, dict) or not provider_name:
        return False
    target = str(provider_name).strip().casefold()
    names = list(stream.get("addon_names") or [])
    if stream.get("addon_name"):
        names.append(stream.get("addon_name"))
    return any(str(name).strip().casefold() == target for name in names if name)


def _stream_matches_source_scope(stream, source_scope):
    if not source_scope:
        return True
    if source_scope == "direct":
        return is_direct_stream(stream)
    elif source_scope == "torrent":
        return is_torrent_stream(stream)
    return True


def _merge_parsed_streams(primary, secondary):
    """Merge parsed stream lists without duplicating cards, preferring the first list."""
    merged = []
    seen = set()
    for stream in list(primary or []) + list(secondary or []):
        if not isinstance(stream, dict):
            continue
        key = (
            str(stream.get("hash") or stream.get("infoHash") or stream.get("url") or ""),
            str(stream.get("stream_title") or stream.get("title") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        merged.append(stream)
    return merged


def _mark_opened_catalog(streams, provider_name):
    """Copy streams with from_opened_catalog set for the current card.

    Cached cards keep the flag from whichever card was opened when they were
    saved; recompute it so a stale flag never reorders another card's list.
    """
    marked = []
    for stream in streams or []:
        if isinstance(stream, dict):
            wanted = bool(provider_name and stream_matches_provider(stream, provider_name))
            if bool(stream.get("from_opened_catalog")) != wanted:
                stream = dict(stream, from_opened_catalog=wanted)
        marked.append(stream)
    return marked


def build_magnet(hash_string, title, sources=None):
    title = title or ""
    encoded_title = urllib.parse.quote(title)
    trackers = []
    seen = set()
    if sources and isinstance(sources, list):
        for src in sources:
            if not isinstance(src, str):
                continue
            t = src.strip()
            if t.startswith("tracker:"):
                t = t[len("tracker:"):].strip()
            elif t.startswith("dht:"):
                continue
            if t and (t.startswith("udp://") or t.startswith("http://") or t.startswith("https://")):
                if t not in seen:
                    seen.add(t)
                    trackers.append(t)
    for dt in DEFAULT_TRACKERS:
        if dt not in seen:
            seen.add(dt)
            trackers.append(dt)
    tracker_str = "&tr=".join([urllib.parse.quote(t, safe="") for t in trackers])
    return f"magnet:?xt=urn:btih:{hash_string}&dn={encoded_title}&tr={tracker_str}"


def add_trackers_to_magnet(magnet, sources=None):
    if not magnet or not magnet.startswith("magnet:?"):
        return magnet
    new_trackers = []
    seen = set()
    if sources and isinstance(sources, list):
        for src in sources:
            if not isinstance(src, str):
                continue
            t = src.strip()
            if t.startswith("tracker:"):
                t = t[len("tracker:"):].strip()
            elif t.startswith("dht:"):
                continue
            if t and (t.startswith("udp://") or t.startswith("http://") or t.startswith("https://")):
                if t not in seen:
                    seen.add(t)
                    new_trackers.append(t)
    for dt in DEFAULT_TRACKERS:
        if dt not in seen:
            seen.add(dt)
            new_trackers.append(dt)
    for t in new_trackers:
        enc = urllib.parse.quote(t, safe="")
        if enc not in magnet and t not in magnet:
            magnet += f"&tr={enc}"
    return magnet


def is_stremio_server_running(host="127.0.0.1", port=11470, timeout=0.3):
    """Check if Stremio Streaming Server is active on local machine."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        res = sock.connect_ex((host, port))
        sock.close()
        return res == 0
    except Exception:
        return False


def build_stremio_stream_url(info_hash, file_index=None, sources=None, host="127.0.0.1", port=11470):
    f_idx = file_index if file_index is not None and str(file_index).isdigit() and int(file_index) >= 0 else -1
    base_url = f"http://{host}:{port}/{info_hash}/{f_idx}"
    query_parts = []
    if sources and isinstance(sources, list):
        for s in sources:
            if not isinstance(s, str) or not s.strip():
                continue
            tr = s.strip()
            if tr.startswith("tracker:"):
                query_parts.append(f"tr={urllib.parse.quote(tr, safe='')}")
            elif tr.startswith("dht:"):
                query_parts.append(f"dht={urllib.parse.quote(tr[4:], safe='')}")
            elif tr.startswith(("udp://", "http://", "https://")):
                query_parts.append(f"tr={urllib.parse.quote('tracker:' + tr, safe='')}")
    if query_parts:
        base_url += "?" + "&".join(query_parts)
    return base_url
