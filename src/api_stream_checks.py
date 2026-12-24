# api_stream_checks.py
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

"""Refreshing a stream, single-addon torrents, and probing streams: reachability, HTML error pages and tiny movie files."""

import urllib.request
import urllib.parse
import urllib.error
import os
import time
from . import database
from . import tmdb_helper
from . import plugins
import concurrent.futures
import threading
import re
from .content_filters import is_type_match
from .stream_types import is_torrent_stream, is_direct_stream
from .stream_processing import (
    check_stream_rate_limit_warning,
    get_stream_cache_key,
    process_raw_streams,
    find_best_matching_stream,
    extract_stream_headers,
    _SHORTENER_HOST_KEYWORDS,
    _stream_url_probe_signature,
)
from . import doh
import shutil as _shutil
import subprocess as _subprocess


def refresh_stream(imdb_id, media_type="movie", season=None, episode=None, old_stream=None, provider=None):
    """Refresh a stale stream by fetching fresh links from addons and matching the original stream.
    
    Returns:
        (refreshed_stream, candidate_streams)
    """
    if not imdb_id:
        return old_stream, []
    
    target_provider = provider
    if not target_provider and old_stream and isinstance(old_stream, dict):
        anames = old_stream.get("addon_names", [])
        target_provider = anames[0] if anames else old_stream.get("addon_name")
    
    # 1. Fetch fresh streams. Bypass both the SQLite stream cache and the
    # short-lived URL cache: the whole point of auto-heal is to get a freshly
    # signed debrid URL, and the URL cache would otherwise hand back the
    # exact same expired link.
    #
    # A queue can contain many links that all expired together, so reuse the
    # last refresh result briefly instead of re-querying the provider once
    # per failed link.
    cache_key = (
        str(imdb_id),
        media_type,
        season,
        episode,
        (target_provider or "").lower(),
    )
    now = time.time()
    fresh_streams = None
    with _api._REFRESH_RESULT_CACHE_LOCK:
        cached = _api._REFRESH_RESULT_CACHE.get(cache_key)
        if cached and cached[1] > now:
            fresh_streams = cached[0]
        elif cached:
            _api._REFRESH_RESULT_CACHE.pop(cache_key, None)

    if fresh_streams is None:
        from . import plugins
        if plugins.is_plugins_enabled() and target_provider:
            for s in plugins.get_all_scrapers():
                if plugins.get_scraper_provider_name(s).strip().casefold() == str(target_provider).strip().casefold():
                    try:
                        from . import tmdb_helper
                        tmdb_id = tmdb_helper.resolve_tmdb_id_for_kind(imdb_id, media_type, None)
                        strms = plugins.execute_scraper(s, tmdb_id=tmdb_id, media_type=media_type, season=season, episode=episode)
                        if strms:
                            fresh_streams = process_raw_streams(strms, season=season, episode=episode)
                            break
                    except Exception as e:
                        _api.logger.error(f"[AUTO-HEAL] Failed to refresh plugin scraper {target_provider}: {e}")

    if fresh_streams is None:
        fresh_streams = _api.get_torrents(
            imdb_id,
            media_type=media_type,
            season=season,
            episode=episode,
            use_cache=False,
            provider=target_provider,
            bypass_url_cache=True
        )
        # Nothing from the failed provider: no search of every provider at
        # once here. Failover goes on with its queue, then the details
        # page's next provider sets (stream_tiers), like the search did.
        if fresh_streams:
            ttl = _api._REFRESH_RESULT_TTL
        else:
            ttl = _api._REFRESH_EMPTY_TTL
        with _api._REFRESH_RESULT_CACHE_LOCK:
            _api._REFRESH_RESULT_CACHE[cache_key] = (fresh_streams or [], now + ttl)
            if len(_api._REFRESH_RESULT_CACHE) > 50:
                for key in [k for k, v in _api._REFRESH_RESULT_CACHE.items() if v[1] <= now]:
                    _api._REFRESH_RESULT_CACHE.pop(key, None)
                while len(_api._REFRESH_RESULT_CACHE) > 40:
                    _api._REFRESH_RESULT_CACHE.pop(next(iter(_api._REFRESH_RESULT_CACHE)))
    
    target_is_direct = is_direct_stream(old_stream) if old_stream else False
    target_is_torrent = is_torrent_stream(old_stream) if old_stream else False

    if fresh_streams:
        if target_is_direct:
            fresh_streams = [s for s in fresh_streams if is_direct_stream(s)]
        elif target_is_torrent:
            fresh_streams = [s for s in fresh_streams if is_torrent_stream(s)]

    if not fresh_streams:
        return old_stream, []
    
    pref_q = (old_stream.get("quality") or old_stream.get("stream_quality")) if isinstance(old_stream, dict) else None
    matched = find_best_matching_stream(old_stream, fresh_streams, preferred_provider=target_provider, preferred_quality=pref_q)
    
    if matched:
        if isinstance(old_stream, dict) and old_stream.get("behaviorHints") and not matched.get("behaviorHints"):
            matched["behaviorHints"] = old_stream["behaviorHints"]
        if isinstance(old_stream, dict) and old_stream.get("binge_group") and not matched.get("binge_group"):
            matched["binge_group"] = old_stream["binge_group"]
        matched["_refreshed"] = True
        return matched, fresh_streams
    
    return old_stream, fresh_streams


def get_torrents(imdb_id, media_type="movie", season=None, episode=None, use_cache=True, provider=None, bypass_url_cache=False):
    if not imdb_id:
        return []

    if str(imdb_id).startswith("http://") or str(imdb_id).startswith("https://"):
        parts = str(imdb_id).split("||")
        stream_url = parts[0]
        item_title = parts[1] if len(parts) > 1 and parts[1] else "Live Stream"
        return [{
            "url": stream_url,
            "name": "Live Stream",
            "title": item_title,
            "behaviorHints": {"filename": "stream.mp3"}
        }]

        
    cache_key = get_stream_cache_key(imdb_id, media_type, season, episode)
    if use_cache:
        cached = database.get_cached_streams(cache_key, max_age_hours=24)
        if cached:
            cached = [s for s in cached if not check_stream_rate_limit_warning(s)]
            if cached:
                return cached

    actual_media = media_type
    
    stremio_addons = _api.get_stream_addons(media_type=actual_media, item_id=imdb_id, only_working=True)
    if not stremio_addons:
        stremio_addons = _api.get_stream_addons(media_type=actual_media, item_id=imdb_id, only_working=False)
    if not stremio_addons:
        return []
    if provider:
        p_lower = str(provider).strip().lower()
        stremio_addons.sort(key=lambda a: 0 if (p_lower in a.get("name", "").lower() or a.get("name", "").lower() in p_lower) else 1)
    refresh_started_at = time.time()
    
    def fetch_from_addon(addon_orig):
        addon = dict(addon_orig)  # Shallow copy to avoid mutating shared dict in concurrent threads
        resources = addon.get("resources")
        manifest_url = addon.get("manifest_url", "")
        addon_types = addon.get("types")
        addon_prefixes = addon.get("idPrefixes")
        
        if addon.get("id") == "local.iptv-org":
            streams_data = _api._get_cached_request("https://iptv-org.github.io/api/streams.json", max_age_hours=24)
            strms = [s for s in streams_data if s.get("channel") == imdb_id] if streams_data else []
            valid_strms = []
            for s in strms:
                height = s.get("height", "")
                res_str = f"{height}p" if height else "Live"
                valid_strms.append({
                    "url": s.get("url"),
                    "name": "IPTV-Org",
                    "title": f"Resolution: {res_str}",
                    "behaviorHints": {"filename": "live.m3u8"}
                })
            return addon.get("name", "Unknown"), valid_strms

        if (resources is None or addon_types is None or "idPrefixes" not in addon) and manifest_url:
            try:
                manifest_data = _api._get_cached_request(manifest_url, max_age_hours=168)
                if manifest_data:
                    resources = manifest_data.get("resources", [])
                    addon["resources"] = resources
                    addon_types = manifest_data.get("types", [])
                    addon["types"] = addon_types
                    addon_prefixes = manifest_data.get("idPrefixes")
                    addon["idPrefixes"] = addon_prefixes
            except Exception:
                pass

        if addon_types is not None:
            type_match = next((t for t in addon_types if is_type_match(t, actual_media)), None)
            if not type_match:
                has_cat_match = any(is_type_match(cat.get("type"), actual_media) for cat in addon.get("catalogs", []))
                has_prefix_match = addon_prefixes and any(str(imdb_id).startswith(p) for p in addon_prefixes)
                if not (has_cat_match or has_prefix_match):
                    return addon.get("name", "Unknown"), []

        if addon_prefixes is not None:
            if not any(str(imdb_id).startswith(p) for p in addon_prefixes):
                return addon.get("name", "Unknown"), []
                
        if not _api.is_stream_provider(addon, media_type=actual_media, item_id=imdb_id):
            return addon.get("name", "Unknown"), []
        if not _api.is_addon_online(manifest_url):
            return addon.get("name", "Unknown"), []
                
        if "manifest.json" in manifest_url:
            base_url = manifest_url.rsplit('manifest.json', 1)[0]
        else:
            base_url = manifest_url
        if not base_url.endswith('/'):
            base_url += '/'
            
        if actual_media == "series" and season is not None and episode is not None:
            clean_id = str(imdb_id)
            if clean_id.startswith(("tt", "tmdb:")):
                if ":" in clean_id:
                    parts = clean_id.split(":")
                    if len(parts) >= 3 and parts[-1].isdigit() and parts[-2].isdigit():
                        clean_id = ":".join(parts[:-2])
                    elif len(parts) == 2 and parts[-1].isdigit() and parts[0].startswith("tt"):
                        clean_id = parts[0]
                url = f"{base_url}stream/series/{urllib.parse.quote(clean_id, safe=':')}:{season}:{episode}.json"
            elif clean_id.startswith("kitsu:"):
                parts = clean_id.split(":")
                kitsu_base = ":".join(parts[:2]) if len(parts) >= 2 else clean_id
                url = f"{base_url}stream/series/{urllib.parse.quote(kitsu_base, safe=':')}:{episode}.json"
            else:
                url = f"{base_url}stream/series/{urllib.parse.quote(str(imdb_id), safe=':')}.json"
        else:
            url = f"{base_url}stream/{urllib.parse.quote(str(actual_media), safe='')}/{urllib.parse.quote(str(imdb_id), safe=':')}.json"
            
        streams = _api._request_addon_streams(addon, url, timeout=12, bypass_url_cache=bypass_url_cache)
        return addon.get("name", "Unknown"), streams
            
    all_streams = []
    # Keep the legacy force-refresh path aligned with the main discovery path;
    # spawning one worker per installed provider amplified canceled/overlapping
    # refreshes even though requests are paced later at the host boundary.
    num_workers = min(len(stremio_addons), 4)
    if num_workers > 0:
        # Explicit executor: a `with` block would call shutdown(wait=True) on
        # exit and block until every slow addon finishes, defeating the
        # as_completed timeout below.
        try:
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=num_workers)
            future_to_addon = {executor.submit(fetch_from_addon, addon): addon for addon in stremio_addons}
        except RuntimeError:
            return []

        try:
            try:
                for future in concurrent.futures.as_completed(future_to_addon, timeout=15):
                    try:
                        addon_name, streams = future.result()
                        if streams:
                            for s in streams:
                                s = dict(s) if isinstance(s, dict) else s
                                s["addon_name"] = addon_name
                                all_streams.append(s)
                    except Exception as e:
                        print(f"Error in addon future: {e}")
            except concurrent.futures.TimeoutError:
                print("Timeout fetching streams from some addons")
        except RuntimeError as e:
            if "shutdown" in str(e).lower() or "interpreter" in str(e).lower():
                return []
            raise
        finally:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            
    valid_streams = process_raw_streams(all_streams, season=season, episode=episode)
    if valid_streams:
        database.save_cached_streams_full(
            cache_key, cache_key + ":source:direct", cache_key + ":source:torrent",
            valid_streams, started_at=refresh_started_at,
        )
    return valid_streams


_has_ffprobe = bool(_shutil.which('ffprobe'))


def _ping_stream_url(stream):
    url = stream.get("url")
    if not url or not isinstance(url, str) or not (url.startswith("http://") or url.startswith("https://")):
        return stream
    if " " in url:
        url = url.replace(" ", "%20")
        stream["url"] = url
    headers = extract_stream_headers(stream, url)
    # A stream that brings its own Referer is asked for as its provider set it
    # up: such CDNs refuse requests without that Referer or with another
    # User-Agent, so the generic header fallbacks below are not tried.
    from .stream_processing import plays_with_headers_as_given
    brings_referer = plays_with_headers_as_given(url, headers)

    for attempt in range(2):
        if _api._has_ffprobe:
            try:
                cmd = ['ffprobe', '-v', 'error', '-threads', '1', '-analyzeduration', '1000000', '-probesize', '1000000']
                headers_str = "".join([f"{k}: {v}\r\n" for k, v in headers.items()])
                if headers_str:
                    cmd.extend(['-headers', headers_str])
                cmd.extend(['-show_entries', 'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1', url])

                run_env = dict(os.environ)
                try:
                    from . import doh
                    run_env.update(doh.get_doh_env())
                except Exception:
                    pass
                res = _subprocess.run(cmd, capture_output=True, timeout=3.5, env=run_env)
                if res.returncode == 0:
                    stream["is_working"] = True
                    return stream
            except Exception:
                pass

        # Fallback to urllib if ffprobe fails (or isn't available)
        try:
            req_headers = dict(headers)
            has_presigned_sig = any(k in url for k in ("X-Amz-Signature", "X-Amz-Algorithm", "token=", "sig="))
            if has_presigned_sig:
                req_headers["Range"] = "bytes=0-1024"
                req = urllib.request.Request(url, headers=req_headers, method='GET')
            else:
                req = urllib.request.Request(url, headers=req_headers, method='HEAD')
            with urllib.request.urlopen(req, timeout=3.0, context=_api._SSL_CONTEXT) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if resp.status < 400 and "text/html" not in ctype and "application/xhtml" not in ctype:
                    stream["is_working"] = True
                    return stream
                stream["is_working"] = False
                return stream
        except urllib.error.HTTPError as e:
            if brings_referer and e.code == 429:
                # A 429 can also mean the CDN does not accept that Referer
                # (one copied from another site): asked again without the
                # Referer only.
                headers = {k: v for k, v in headers.items() if k.lower() != 'referer'}
            elif brings_referer:
                # Refused with the provider's own headers; dropping its
                # User-Agent cannot help.
                pass
            elif e.code in (428, 429):
                headers = {k: v for k, v in headers.items() if k.lower() not in ('user-agent', 'referer')}
            elif e.code in (401, 403) and not any(k.lower() == 'user-agent' for k in headers):
                headers = dict(headers)
                headers['User-Agent'] = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'
            try:
                e.close()
            except Exception:
                pass
        except Exception:
            pass

        try:
            req = urllib.request.Request(url, headers=dict(headers, Range='bytes=0-100'))
            with urllib.request.urlopen(req, timeout=3.0, context=_api._SSL_CONTEXT) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if resp.status < 400 and "text/html" not in ctype and "application/xhtml" not in ctype:
                    stream["is_working"] = True
                    return stream
                stream["is_working"] = False
                return stream
        except urllib.error.HTTPError as e:
            if brings_referer:
                # Such CDNs reject requests without the stream's own Referer
                # and User-Agent (429/403); retrying without them cannot help.
                pass
            elif e.code in (428, 429):
                headers = {k: v for k, v in headers.items() if k.lower() not in ('user-agent', 'referer')}
            elif e.code in (401, 403) and not any(k.lower() == 'user-agent' for k in headers):
                headers = dict(headers)
                headers['User-Agent'] = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'
            try:
                e.close()
            except Exception:
                pass
        except Exception:
            pass

        if attempt < 1:
            time.sleep(0.3)

    stream["is_working"] = False
    return stream


_NON_MEDIA_HTML_SIGNATURES_LOCK = threading.Lock()


_NON_MEDIA_HTML_HOST_PATHS = set()  # (netloc, path) confirmed to serve text/html webpages


def _is_known_non_media_html_url(url: str) -> bool:
    """Fast synchronous check against known/confirmed non-media HTML redirector signatures."""
    netloc, path, is_suspicious = _stream_url_probe_signature(url)
    if not is_suspicious:
        if netloc:
            with _NON_MEDIA_HTML_SIGNATURES_LOCK:
                return (netloc, path) in _NON_MEDIA_HTML_HOST_PATHS or (netloc, "*") in _NON_MEDIA_HTML_HOST_PATHS
        return False
    if any(k in (netloc or "") for k in _SHORTENER_HOST_KEYWORDS):
        return True
    with _NON_MEDIA_HTML_SIGNATURES_LOCK:
        return (netloc, path) in _NON_MEDIA_HTML_HOST_PATHS or (netloc, "*") in _NON_MEDIA_HTML_HOST_PATHS


def _probe_url_returns_html(url: str, headers: dict = None, timeout: float = 2.5) -> bool:
    """Return True if probing an ambiguous URL reveals text/html or a challenge page."""
    req_headers = dict(headers or {})
    if not any(k.lower() == "user-agent" for k in req_headers):
        req_headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    for method, extra in (("HEAD", {}), ("GET", {"Range": "bytes=0-255"})):
        try:
            h = dict(req_headers, **extra)
            req = urllib.request.Request(url, headers=h, method=method)
            with urllib.request.urlopen(req, timeout=timeout, context=_api._SSL_CONTEXT) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/html" in ctype or "application/xhtml" in ctype:
                    return True
                if method == "GET":
                    sample = resp.read(256).lstrip().lower()
                    if sample.startswith((b"<!doctype html", b"<html")):
                        return True
                return False
        except urllib.error.HTTPError as he:
            hdrs_lower = {k.lower(): str(v).lower() for k, v in (he.headers.items() if he.headers else [])}
            if hdrs_lower.get("cf-mitigated") == "challenge":
                return True
            if method == "HEAD" and he.code in (405, 501):
                continue
            return False
        except Exception:
            return False
    return False


def filter_non_media_html_streams(streams: list, allow_network_probe: bool = True) -> list:
    """Drop direct HTTP stream entries that point to HTML shorteners or challenge-gated webpages."""
    # An addon's settings page ("Update! Open Configure") is a notice, whatever
    # title or episode it was sent for.
    streams = [s for s in streams or [] if not (
        isinstance(s, dict) and re.search(r"^https?://[^?#]+/configure/?(?:[?#]|$)", str(s.get("url") or ""), re.IGNORECASE))]
    if not streams:
        return []
    candidates_to_probe = {}
    for s in streams:
        if not isinstance(s, dict) or is_torrent_stream(s):
            continue
        url = s.get("url")
        netloc, path, is_suspicious = _stream_url_probe_signature(url)
        if is_suspicious and netloc:
            sig = (netloc, path)
            with _NON_MEDIA_HTML_SIGNATURES_LOCK:
                already_known = sig in _NON_MEDIA_HTML_HOST_PATHS
            if not already_known and allow_network_probe and sig not in candidates_to_probe:
                candidates_to_probe[sig] = (url, extract_stream_headers(s, url))

    def _run_probe(probe_map):
        newly_blocked_hosts = set()
        def _check(item):
            sig, (u, hdrs) = item
            return sig, _api._probe_url_returns_html(u, headers=hdrs, timeout=2.5)
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(probe_map))) as ex:
                for sig, is_html in ex.map(_check, probe_map.items()):
                    if is_html:
                        with _NON_MEDIA_HTML_SIGNATURES_LOCK:
                            _NON_MEDIA_HTML_HOST_PATHS.add(sig)
                        newly_blocked_hosts.add(sig[0])
                        print(f"[STREAM DEBUG] detected non-media text/html redirector host={sig[0]!r} path={sig[1]!r}")
        except RuntimeError:
            pass
        return newly_blocked_hosts

    if candidates_to_probe and allow_network_probe:
        blocked_hosts = _run_probe(candidates_to_probe)
        # If a host on a base domain returned a challenge/HTML gate (e.g. p.111477.xyz),
        # probe one representative URL for sibling subdomains in the same batch (e.g. a.111477.xyz)
        # that redirect back to the gated host.
        if blocked_hosts:
            blocked_bases = {".".join(h.split(".")[-2:]) for h in blocked_hosts if "." in h}
            sibling_probes = {}
            for s in streams:
                if not isinstance(s, dict) or is_torrent_stream(s):
                    continue
                url = s.get("url")
                if not url or not isinstance(url, str) or not url.startswith(("http://", "https://")):
                    continue
                netloc = (urllib.parse.urlsplit(url).netloc or "").lower()
                if netloc and netloc not in blocked_hosts and any(netloc == b or netloc.endswith("." + b) for b in blocked_bases):
                    sig = (netloc, "*")
                    with _NON_MEDIA_HTML_SIGNATURES_LOCK:
                        already_known = sig in _NON_MEDIA_HTML_HOST_PATHS
                    if not already_known and sig not in sibling_probes:
                        sibling_probes[sig] = (url, extract_stream_headers(s, url))
            if sibling_probes:
                _run_probe(sibling_probes)

    kept = []
    for s in streams:
        if not isinstance(s, dict) or is_torrent_stream(s):
            kept.append(s)
            continue
        url = s.get("url")
        if _is_known_non_media_html_url(url):
            continue
        kept.append(s)
    return kept


# A film is never this small. Some CDNs answer some lookups with a
# ~1 MB "please upgrade the app" clip under the
# film's name, so only its size gives it away.
MIN_MOVIE_FILE_BYTES = 20 * 1024 * 1024


_PROGRESSIVE_FILE_RE = re.compile(r"\.(?:mp4|mkv|webm|m4v|mov|avi)$", re.IGNORECASE)


_DIRECT_FILE_SIZES = {}  # url -> bytes (0 = unknown), so a URL is measured once per run


_DIRECT_FILE_SIZES_LOCK = threading.Lock()


_DIRECT_FILE_PROBE_LIMIT = 8


def _is_progressive_file_url(url):
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return False
    return bool(_PROGRESSIVE_FILE_RE.search(urllib.parse.urlsplit(url).path or ""))


def _declared_stream_bytes(stream):
    hints = stream.get("behaviorHints") if isinstance(stream.get("behaviorHints"), dict) else {}
    for value in (hints.get("videoSize"), stream.get("videoSize")):
        try:
            if value and int(value) > 0:
                return int(value)
        except (TypeError, ValueError):
            pass
    return 0


def _probe_direct_file_bytes(url, headers, abort_event=None):
    """Total size of a direct video file from a 2-byte range request; 0 when unknown."""
    with _DIRECT_FILE_SIZES_LOCK:
        if url in _DIRECT_FILE_SIZES:
            return _DIRECT_FILE_SIZES[url]
    host = urllib.parse.urlsplit(url).netloc.lower()
    size = 0
    # Paced on the host's clock in its own window, so a probe never takes the
    # slot a stream request is waiting for.
    with _api._acquire_provider_slot(host, timeout=3.0, abort_event=abort_event, slot_key=f"{host}#size-probe") as ok:
        if ok:
            req_headers = dict(headers or {})
            if not any(k.lower() == "user-agent" for k in req_headers):
                req_headers["User-Agent"] = (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                )
            req_headers["Range"] = "bytes=0-1"
            try:
                req = urllib.request.Request(url, headers=req_headers)
                with urllib.request.urlopen(req, timeout=3.0, context=_api._SSL_CONTEXT) as resp:
                    total = (resp.headers.get("Content-Range") or "").rsplit("/", 1)[-1].strip()
                    length = str(resp.headers.get("Content-Length") or "").strip()
                    if total.isdigit():
                        size = int(total)
                    elif resp.status == 200 and length.isdigit():
                        size = int(length)
            except Exception:
                size = 0
    with _DIRECT_FILE_SIZES_LOCK:
        _DIRECT_FILE_SIZES[url] = size
    return size


def drop_tiny_movie_files(streams, allow_network_probe=True, abort_event=None):
    """Drop direct video files too small to be a film (promo/notice clips).

    Only progressive files (.mp4, .mkv, ...) are checked: HLS playlists and
    torrents are left alone. A size the provider declared is used when there is
    one; otherwise up to a few files per call are measured with a 2-byte range
    request. Unknown sizes keep the stream. Call this from a provider worker
    thread, never from the GTK main thread."""
    if not streams:
        return list(streams or [])
    probes = 0
    kept = []
    for stream in streams:
        if not isinstance(stream, dict) or is_torrent_stream(stream):
            kept.append(stream)
            continue
        url = stream.get("url")
        if not _is_progressive_file_url(url):
            kept.append(stream)
            continue
        size = _declared_stream_bytes(stream)
        if not size:
            with _DIRECT_FILE_SIZES_LOCK:
                size = _DIRECT_FILE_SIZES.get(url, 0)
        if not size and allow_network_probe and probes < _DIRECT_FILE_PROBE_LIMIT:
            probes += 1
            size = _probe_direct_file_bytes(url, extract_stream_headers(stream, url), abort_event=abort_event)
        if size and size < MIN_MOVIE_FILE_BYTES:
            print(f"[STREAM DEBUG] discarded {size}-byte clip, too small for a film url={url[:100]}")
            continue
        if size and not _declared_stream_bytes(stream):
            # Keep the measurement with the stream (and so in the stream cache).
            hints = dict(stream.get("behaviorHints") or {}) if isinstance(stream.get("behaviorHints"), dict) else {}
            hints["videoSize"] = size
            stream = dict(stream, behaviorHints=hints)
        kept.append(stream)
    return kept


def ping_and_filter_streams(streams):
    if not streams:
        return []
    http_streams = [s for s in streams if s.get("url") and (s["url"].startswith("http://") or s["url"].startswith("https://"))]
    if not http_streams:
        return streams
        
    num_workers = min(len(http_streams), 12)
    with concurrent.futures.ThreadPoolExecutor(max_workers=num_workers) as executor:
        results = list(executor.map(_ping_stream_url, http_streams))
        
    working_urls = {s["url"] for s in results if s.get("is_working") is True}
        
    filtered = []
    for s in streams:
        url = s.get("url")
        if not url or not (url.startswith("http://") or url.startswith("https://")):
            filtered.append(s)
        elif url in working_urls:
            filtered.append(s)
    return filtered


# Names that tests patch on api (or that api rebinds) are looked up
# there at call time. Imported last: api imports this module first.
from . import api as _api  # noqa: E402
