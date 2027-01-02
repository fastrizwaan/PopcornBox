"""
HLS Slicing Proxy Server for PopcornBox.

Solves FFmpeg / MPV buffer underrun bug on fragmented MP4 (fMP4) HLS streams.
When FFmpeg seeks in fMP4 HLS streams with #EXT-X-MAP, FFmpeg jumps directly to
a media fragment without reloading the init segment (init.mp4), resulting in
corrupt NAL units, decoder starvation, and unrecoverable buffer underruns.

This module runs a lightweight local HTTP proxy on 127.0.0.1 that parses HLS
playlists, detects fMP4 streams, caches segment URLs, and generates dynamically
sliced playlists on demand starting at any seek offset. MPV opens the sliced
playlist as a clean new stream with #EXT-X-MAP at the beginning, allowing instant
resuming and seeking in 1-2 seconds without freezing.
"""

import bisect
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from gi.repository import GLib

from .local_server import new_session_id, register_port, reject_foreign_host
# Used here, or reached as hls_proxy.<name> by other modules and tests.
from .hls_inspect import (  # noqa: F401
    logger,
    _FAKE_IMAGE_PREFIXES,
    PlaceholderSegmentsError,
    _is_placeholder_body,
    _find_mpegts_sync_offset,
    _read_past_image_prefix,
    _disguised_offset_in_segments,
    _remote_request,
    _MISSING_CODES,
    _h264_sps_height,
    _mpegts_video_height,
    _parse_master_variants,
    _rewrite_variant_attributes,
    split_variant_pin,
    with_variant_pin,
    _keep_only_variant,
    _trim_master_renditions,
    _trim_master_for_fast_open,
    audio_languages_left_out,
    _raise_if_mostly_unplayable,
)


MAX_PLAYLIST_BYTES = 8 * 1024 * 1024


_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def _build_request_headers(raw_headers: dict = None) -> dict:
    """Return a normalized header dict ensuring a browser User-Agent is present."""
    headers = dict(raw_headers or {})
    if not any(k.lower() == "user-agent" for k in headers):
        headers["User-Agent"] = _DEFAULT_USER_AGENT
    return headers


def _read_playlist_text(response) -> str:
    """Read a playlist with a hard cap so a remote server cannot exhaust memory."""
    data = bytearray()
    while len(data) <= MAX_PLAYLIST_BYTES:
        chunk = response.read(min(64 * 1024, MAX_PLAYLIST_BYTES + 1 - len(data)))
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray)):
            raise ValueError("Invalid playlist response chunk")
        if not data and not chunk.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"#EXTM3U"):
            # A video file behind a link labelled HLS: stop at the first chunk
            # (the caller then plays the direct URL) instead of reading 8 MB.
            raise ValueError("Response is not an HLS playlist")
        data.extend(chunk)
    if len(data) > MAX_PLAYLIST_BYTES:
        raise ValueError(f"HLS playlist exceeds {MAX_PLAYLIST_BYTES} bytes")
    return data.decode("utf-8", errors="ignore")


def _sanitize_url(url: str) -> str:
    """Sanitize URL path by percent-encoding spaces and brackets."""
    if not url or not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return url
    try:
        parts = urllib.parse.urlsplit(url)
        clean_path = urllib.parse.unquote(parts.path)
        quoted_path = urllib.parse.quote(clean_path, safe="/:@&=+$,;~*()!'")
        clean_query = parts.query.replace(" ", "%20") if parts.query else ""
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, quoted_path, clean_query, parts.fragment))
    except Exception:
        return url.replace(" ", "%20")


def _resolve_relative_url(base_url: str, relative_url: str) -> str:
    """Resolve a relative URL against a base URL, preserving query parameters/tokens when appropriate."""
    full_url = urllib.parse.urljoin(base_url, relative_url)
    parsed_base = urllib.parse.urlparse(base_url)
    parsed_rel = urllib.parse.urlparse(relative_url)
    if parsed_base.query and not parsed_rel.query and not parsed_rel.netloc:
        delimiter = "&" if "?" in full_url else "?"
        full_url = f"{full_url}{delimiter}{parsed_base.query}"
    return _sanitize_url(full_url)


_VARIANT_PROBE_BYTES = 256 * 1024
_VARIANT_PROBE_TIMEOUT = 5.0
# Answers meaning the request will never be served (not a passing error).
_REFUSED_CODES = (401, 403, 410)
_VARIANT_PROBE_MAX = 6


# Masters prepared lately, by URL: going on in a lower quality then asks the
# host, too slow already, for nothing but that video. Kept short: the links
# inside playlists expire.
_recent_masters = {}
_RECENT_MASTER_SECONDS = 600
_RECENT_MASTERS_MAX = 3


# By read_ahead(): more at once and some hosts refuse.
SEGMENTS_AT_ONCE = 4


class HlsSession:
    """Represents a parsed HLS VOD playlist session."""

    renditions_trimmed = False

    def __init__(self, session_id: str, url: str, headers: dict = None, variant_pin: str = None, audio_languages=None):
        self.session_id = session_id
        # Languages worth keeping when a master has too many audio tracks to
        # open quickly; None keeps every language.
        self.audio_languages = audio_languages
        url, url_pin = split_variant_pin(url)
        self.variant_pin = variant_pin or url_pin
        self.variant_pinned = False
        self.url = _sanitize_url(url)
        self.headers = dict(headers or {})
        self.header_lines = []
        self.segments = []  # list of (duration, inf_line, resolved_seg_url)
        self.cumulative_times = []  # list of float start times
        self.total_duration = 0.0
        self.is_fmp4 = False
        self.is_segment_proxy = False
        self._seg_sync_offset = 0
        self.is_vod = True
        self.target_duration = 4.0
        self.media_sequence = 0
        self.is_ready = False
        self.is_master_proxy = False
        self.master_sanitized_text = ""
        self.extracted_subtitles = []
        self.variant_url = ""
        self.variants_corrected = False
        # Masters whose segments carry fake image headers get every variant and
        # rendition routed through child sessions: index -> upstream playlist URL.
        self.routed_media = {}
        self.video_media = None  # index of the best quality among them
        self.prefetch_media = False
        # What preparing has fetched already, by URL: a playlist, or the first
        # bytes of a segment. Slow hosts take a second for each request.
        self._playlists = {}
        self._segment_heads = {}
        self._known_subtitles = None
        self.left_out_audio = []  # [(language, name)] not opened, see below
        self.playing_variant = ""
        self.audio_all_separate = False
        self.source_text = ""
        self._media_locks = {}
        self._media_locks_lock = threading.Lock()
        self.default_audio_language = ""
        self.master_url = self.url
        self.qualities = []  # (height, playlist) of the master, best first
        self.playing_height = 0
        self.created_at = time.time()
        self._ahead = None  # {segment: Future} while read_ahead() is on
        self._ahead_pool = None
        self._ahead_lock = threading.Lock()
        self.segment_lost = False
        # For a download, set before the playlist is read: every segment goes
        # through here, and ffmpeg gets no answer for one that is lost. It
        # would leave a hole; this way the file ends there and can go on.
        self.for_download = False
        self.media_offset = 0.0  # where the routed playlists begin
        self.is_plain = False  # ends, and has one key and header for all

    def _playlist_at(self, url: str, req_headers: dict) -> str:
        """A playlist of this master, fetched once."""
        text = self._playlists.get(url)
        if text is None:
            req = _remote_request(url, headers=req_headers)
            with urllib.request.urlopen(req, timeout=_VARIANT_PROBE_TIMEOUT) as resp:
                text = self._playlists[url] = _read_playlist_text(resp)
        return text

    def fetch_and_parse(self, timeout: float = 15.0, text: str = None):
        """``text``: the playlist, when it has been fetched already."""
        try:
            recent = _recent_masters.get(self.url) if self.variant_pin and text is None else None
            if recent and time.monotonic() - recent["at"] < _RECENT_MASTER_SECONDS:
                # Not what was read of its segments: they may be refused by now.
                self._playlists = recent["playlists"]
                self._known_subtitles = recent["subtitles"]
                return self._parse(recent["text"], recent["base"], _build_request_headers(self.headers), timeout)
            if text is None:
                return self._fetch_and_parse(timeout)
            return self._parse(text, self.url, _build_request_headers(self.headers), timeout)
        finally:
            if not self.routed_media:  # media_child uses them
                self._segment_heads, self._playlists = {}, {}

    def _fetch_and_parse(self, timeout: float):
        req_headers = _build_request_headers(self.headers)

        text = None
        current_url = self.url
        for attempt in range(2):
            try:
                req = _remote_request(current_url, headers=req_headers)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    text = _read_playlist_text(resp)
                    # Relative URIs resolve against where the playlist was
                    # served from, not the redirecting link (pengu.uk/play/...).
                    final_url = resp.geturl() if hasattr(resp, "geturl") else None
                    if isinstance(final_url, str) and final_url:
                        current_url = final_url
                break
            except urllib.error.HTTPError as he:
                if he.code in (402, 429):
                    # Payment required / Quota exceeded / Too Many Requests: do not retry!
                    from . import api
                    api.set_provider_cooldown(current_url, duration_seconds=900, reason=f"HTTP {he.code} Payment Required / Quota Exceeded")
                    raise
                elif he.code == 428 and any(k.lower() == "user-agent" for k in req_headers):
                    req_headers = {k: v for k, v in req_headers.items() if k.lower() != "user-agent"}
                elif he.code in (401, 403) and not any(k.lower() == "user-agent" for k in req_headers):
                    req_headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                else:
                    if he.code == 403:
                        from . import api
                        api.set_provider_cooldown(current_url, duration_seconds=600, reason="HTTP 403 Forbidden (Blocked)")
                    raise

        if not text:
            raise RuntimeError(f"Empty playlist response for {self.url}")
        self.source_text = text
        return self._parse(text, current_url, req_headers, timeout)

    def _parse(self, text: str, current_url: str, req_headers: dict, timeout: float):
        # Check if master playlist (#EXT-X-STREAM-INF)
        if "#EXT-X-STREAM-INF" in text:
            if "#EXT-X-MEDIA:" in text and re.search(r'#EXT-X-MEDIA:[^\n\r]*TYPE=SUBTITLES', text, re.IGNORECASE):
                # Their files are looked up while the rest is prepared.
                if self._known_subtitles is not None:
                    self.extracted_subtitles = self._known_subtitles
                    return self._parse_master_or_media(text, current_url, req_headers, timeout)
                self.extracted_subtitles = self._list_subtitles(text, current_url)
                logger.info(f"[HLSProxy] Extracted {len(self.extracted_subtitles)} subtitles from master playlist")
                resolving = threading.Thread(target=self._resolve_subtitles, args=(self.extracted_subtitles, req_headers),
                                             daemon=True, name="HlsSubtitles")
                resolving.start()
                try:
                    return self._parse_master_or_media(text, current_url, req_headers, timeout)
                finally:
                    # One not found by now is opened through its playlist.
                    resolving.join(timeout=0.5)
        return self._parse_master_or_media(text, current_url, req_headers, timeout)

    def _parse_master_or_media(self, text: str, current_url: str, req_headers: dict, timeout: float):
        if "#EXT-X-STREAM-INF" in text:
            while len(_recent_masters) >= _RECENT_MASTERS_MAX and self.master_url not in _recent_masters:
                _recent_masters.pop(next(iter(_recent_masters)))
            _recent_masters[self.master_url] = {
                "at": time.monotonic(), "text": text, "base": current_url, "playlists": self._playlists,
                "subtitles": self.extracted_subtitles,
            }
            by_height = {}
            for variant in _parse_master_variants(text):
                by_height.setdefault(variant["height"], variant["uri"])
            self.qualities = sorted(((h, uri) for h, uri in by_height.items() if h), reverse=True)
            pinned = _keep_only_variant(text, self.variant_pin) if self.variant_pin else None
            if pinned:
                self.playing_height = _parse_master_variants(pinned)[0]["height"]
            elif self.qualities:
                self.playing_height = self.qualities[0][0]

            # If the master playlist defines separate audio tracks (#EXT-X-MEDIA:TYPE=AUDIO),
            # following only a video variant strips the audio entirely and results in silent video.
            # Direct MPV playback handles multi-rendition master playlists with separate audio natively.
            if "#EXT-X-MEDIA:" in text and re.search(r'#EXT-X-MEDIA:[^\n\r]*TYPE=AUDIO', text, re.IGNORECASE):
                # MPV picks the variant with the highest BANDWIDTH. Some providers
                # mislabel a low-resolution decoy as the top variant, so measure
                # the real heights and re-rank before MPV sees the master.
                pinned = _keep_only_variant(text, self.variant_pin) if self.variant_pin else None
                if pinned:
                    text = pinned
                    self.variant_pinned = True
                else:
                    corrected = self._correct_mislabeled_variants(text, current_url, req_headers)
                    if corrected != text:
                        text = corrected
                        self.variants_corrected = True
                trimmed = _trim_master_renditions(text)
                if trimmed:
                    text = trimmed
                    self.renditions_trimmed = True
                lean = _trim_master_for_fast_open(text, self.audio_languages)
                if lean:
                    self.left_out_audio = audio_languages_left_out(text, lean)
                    self.playing_variant = _parse_master_variants(lean)[0]["uri"]
                    text = lean
                    self.renditions_trimmed = True
                    self.prefetch_media = True
                audio_lines = re.findall(r"#EXT-X-MEDIA:[^\n\r]*TYPE=AUDIO[^\n\r]*", text)
                self.audio_all_separate = bool(audio_lines) and all('URI="' in line for line in audio_lines)
                default_audio = re.search(
                    r'#EXT-X-MEDIA:(?=[^\n]*TYPE=AUDIO)(?=[^\n]*DEFAULT=YES)[^\n]*LANGUAGE="([^"]+)"', text
                )
                self.default_audio_language = default_audio.group(1) if default_audio else ""
                disguised = self._master_segments_disguised(text, current_url, req_headers)
                needs_query = not disguised and self._master_query_required(text, current_url, req_headers)
                if needs_query:
                    logger.info("[HLSProxy] Master's query (token) is required on its playlists: routing them")
                if (self.extracted_subtitles or self.variants_corrected or self.variant_pinned
                        or self.renditions_trimmed or disguised or needs_query or self.for_download):
                    self.master_sanitized_text = self._strip_subtitles_from_master(text, current_url)
                    if disguised or needs_query or self.prefetch_media or self.for_download:
                        self.master_sanitized_text = self._route_master_media(self.master_sanitized_text)
                    if self.prefetch_media:
                        self.prefetch_routed_media()
                    self.is_master_proxy = True
                    self.is_fmp4 = False
                    self.is_ready = True
                    logger.info(
                        f"[HLSProxy] Serving sanitized master (subtitles={len(self.extracted_subtitles)}, "
                        f"variants_corrected={self.variants_corrected}, pinned={self.variant_pin if self.variant_pinned else None}, "
                        f"renditions_trimmed={self.renditions_trimmed}, "
                        f"routed_media={len(self.routed_media)}): {current_url}"
                    )
                    return self
                else:
                    logger.info(f"[HLSProxy] Master playlist has separate audio tracks (#EXT-X-MEDIA:TYPE=AUDIO), passing through for native MPV playback: {current_url}")
                    self.is_fmp4 = False
                    self.is_ready = True
                    return self

            variant_url = ""
            if self.variant_pin:
                pinned = _keep_only_variant(text, self.variant_pin)
                if pinned:
                    variant_url = self._extract_best_variant_url(pinned, current_url)
                    self.variant_pinned = bool(variant_url)
            if not variant_url:
                variant_url = self._extract_best_variant_url(text, current_url)
            if variant_url:
                logger.info(f"[HLSProxy] Master playlist detected, following variant: {variant_url}")
                current_url = variant_url
                self.variant_url = variant_url
                self.url = current_url
                req = _remote_request(current_url, headers=req_headers)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    text = _read_playlist_text(resp)

        lines = text.splitlines()
        headers = []
        segments = []
        cum_times = []
        cur_time = 0.0
        i = 0
        in_header = True

        while i < len(lines):
            line = lines[i].strip()
            if not line:
                i += 1
                continue

            if line.startswith("#EXT-X-MAP:"):
                self.is_fmp4 = True
                # Resolve relative URI in #EXT-X-MAP:URI="..."
                m_match = re.search(r'URI="([^"]+)"', line)
                if m_match:
                    sub_url = m_match.group(1)
                    full_map = _resolve_relative_url(current_url, sub_url)
                    line = line.replace(f'URI="{sub_url}"', f'URI="{full_map}"')
                headers.append(line)
                i += 1
            elif line.startswith("#EXT-X-KEY:"):
                # Resolve relative URI in #EXT-X-KEY:...,URI="..."
                m_match = re.search(r'URI="([^"]+)"', line)
                if m_match:
                    sub_url = m_match.group(1)
                    full_key = _resolve_relative_url(current_url, sub_url)
                    line = line.replace(f'URI="{sub_url}"', f'URI="{full_key}"')
                headers.append(line)
                i += 1
            elif line.startswith("#EXT-X-TARGETDURATION:"):
                try:
                    self.target_duration = float(line.split(":")[1])
                except Exception:
                    pass
                headers.append(line)
                i += 1
            elif line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
                try:
                    self.media_sequence = int(line.split(":")[1])
                except Exception:
                    pass
                i += 1
            elif line.startswith("#EXTINF:"):
                in_header = False
                inf_line = line
                try:
                    dur_str = line[8:].split(",", 1)[0].strip()
                    dur = float(dur_str)
                except Exception:
                    dur = self.target_duration or 4.0
                i += 1
                # Skip any intermediate comment lines before segment URI
                while i < len(lines) and lines[i].strip().startswith("#") and not lines[i].strip().startswith("#EXTINF:"):
                    i += 1
                if i < len(lines):
                    seg_url = lines[i].strip()
                    full_seg_url = _resolve_relative_url(current_url, seg_url)
                    segments.append((dur, inf_line, full_seg_url))
                    cum_times.append(cur_time)
                    cur_time += dur
                    i += 1
            elif in_header:
                if not line.startswith("#EXT-X-ENDLIST"):
                    headers.append(line)
                i += 1
            else:
                i += 1

        self.header_lines = headers
        self.segments = segments
        self.cumulative_times = cum_times
        self.total_duration = cur_time
        self.is_plain = bool(segments) and "#EXT-X-ENDLIST" in text and not re.search(
            r"^#EXT-X-(KEY|MAP|BYTERANGE)", text.partition("#EXTINF")[2], re.M)
        self.is_ready = True
        is_encrypted = any(
            h.startswith("#EXT-X-KEY:") and "METHOD=NONE" not in h
            for h in headers
        )
        if not self.is_fmp4 and not is_encrypted and segments:
            self._probe_segment_header(req_headers, timeout=min(timeout, 5.0))
        return self

    def _probe_segment_header(self, req_headers: dict, timeout: float = 5.0):
        """Probe the first segment for fake binary/image headers before MPEG-TS sync bytes."""
        if not self.segments:
            return
        first_url = self.segments[0][2]
        if not first_url or not first_url.startswith(("http://", "https://")):
            return
        if self._segment_heads.get(first_url, b"")[:1] == b"\x47":
            return  # read while preparing the master: plain MPEG-TS
        probe_headers = dict(req_headers)
        probe_headers["Range"] = "bytes=0-1023"
        try:
            req = _remote_request(first_url, headers=probe_headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                sample = bytearray(resp.read(1024))
                ranged = resp.status == 206
                offset = _find_mpegts_sync_offset(bytes(sample))
                if not offset and not ranged:
                    offset = _read_past_image_prefix(resp, sample)
            if not offset and ranged and bytes(sample[:8]).startswith(_FAKE_IMAGE_PREFIXES):
                # A whole picture can outgrow the ranged probe: read on.
                with urllib.request.urlopen(_remote_request(first_url, headers=req_headers),
                                            timeout=timeout) as resp:
                    offset = _read_past_image_prefix(resp, bytearray(resp.read(65536)))
            if not offset and bytes(sample[:8]).startswith(_FAKE_IMAGE_PREFIXES):
                # The first segment may be a stand-in picture: look on.
                offset = _disguised_offset_in_segments(
                    [seg[2] for seg in self.segments], req_headers, timeout)
            if offset > 0:
                self.is_segment_proxy = True
                self._seg_sync_offset = offset
                logger.info(
                    f"[HLSProxy] Detected {offset}-byte disguised header before MPEG-TS in {first_url[:80]}; using segment proxy"
                )
        except Exception as e:
            logger.debug(f"[HLSProxy] Segment header probe skipped ({e})")

    def check_segments_not_placeholders(self, timeout: float = 5.0):
        """Raise PlaceholderSegmentsError when most sampled segments are
        stand-in pictures or missing (see _raise_if_mostly_unplayable)."""
        _raise_if_mostly_unplayable([seg[2] for seg in self.segments],
                                    _build_request_headers(self.headers), self.url, timeout)

    def _master_segments_disguised(self, master_text: str, base_url: str, req_headers: dict) -> bool:
        """True when the played variant's segments hide MPEG-TS behind a fake
        image header.

        The variant probed is the one MPV plays (the highest BANDWIDTH). Raises
        when that variant cannot play, so the prepare callback marks the stream
        blocked and the player fails over at once instead of letting MPV wait
        out the loading timeout: its segments are refused (401/403/410), its
        first segment is gone (404), or most of them are stand-in pictures."""
        variants = _parse_master_variants(master_text)
        if not variants:
            return False
        played = max(variants, key=lambda v: (v["bandwidth"], v["height"], -v["inf_index"]))
        probing_segment = False
        try:
            variant_url = _resolve_relative_url(base_url, played["uri"])
            playlist = self._playlist_at(variant_url, req_headers)
            if "#EXT-X-MAP" in playlist:
                return False
            seg_urls = [_resolve_relative_url(variant_url, l.strip())
                        for l in playlist.splitlines() if l.strip() and not l.startswith("#")]
            if not seg_urls:
                return False
            seg_url = seg_urls[0]
            probing_segment = True
            probe_headers = dict(req_headers)
            probe_headers["Range"] = "bytes=0-1023"
            try:
                sample = self._segment_heads.get(seg_url)
                if not sample:
                    req = _remote_request(seg_url, headers=probe_headers)
                    with urllib.request.urlopen(req, timeout=_VARIANT_PROBE_TIMEOUT) as resp:
                        sample = self._segment_heads[seg_url] = resp.read(1024)
            except urllib.error.HTTPError as e:
                if e.code not in _REFUSED_CODES + _MISSING_CODES:
                    raise
                # Asked again without the range, in case only that was refused.
                with urllib.request.urlopen(_remote_request(seg_url, headers=req_headers),
                                            timeout=_VARIANT_PROBE_TIMEOUT) as resp:
                    sample = resp.read(1024)
            probing_segment = False
            disguised = _find_mpegts_sync_offset(sample) > 0
            if not disguised and bytes(sample[:8]).startswith(_FAKE_IMAGE_PREFIXES):
                # A stand-in picture, or one longer than the sample: look on.
                disguised = _disguised_offset_in_segments(seg_urls, req_headers, _VARIANT_PROBE_TIMEOUT) > 0
            if disguised:
                # Picture-disguising hosts are the ones that serve stand-ins.
                _raise_if_mostly_unplayable(seg_urls, req_headers, base_url, _VARIANT_PROBE_TIMEOUT)
            return disguised
        except PlaceholderSegmentsError:
            raise
        except urllib.error.HTTPError as e:
            if e.code in _REFUSED_CODES:
                # The CDN refuses the segments (e.g. tokens bound to the network
                # that resolved the link). MPV would skip every one of them and
                # sit on the loading screen until the timeout: fail now instead.
                logger.warning(f"[HLSProxy] Master's segments refused (HTTP {e.code}): {base_url[:80]}")
                raise
            if e.code in _MISSING_CODES and probing_segment:
                logger.warning(f"[HLSProxy] First segment of the played variant is gone (HTTP {e.code}): {base_url[:80]}")
                raise
            logger.debug(f"[HLSProxy] Disguised-segment probe of master skipped ({e})")
            return False
        except Exception as e:
            logger.debug(f"[HLSProxy] Disguised-segment probe of master skipped ({e})")
            return False

    def _master_query_required(self, master_text: str, base_url: str, req_headers: dict) -> bool:
        """True when the master URL's query (an access token) must also be on
        its playlists and segments, which name none: FFmpeg would request them
        without it and be refused, so they have to go through the proxy, which
        carries the query over (_resolve_relative_url)."""
        if not urllib.parse.urlsplit(base_url).query:
            return False
        variants = _parse_master_variants(master_text)
        uri = variants[0]["uri"] if variants else ""
        if not uri or urllib.parse.urlsplit(uri).query:
            return False
        bare = _sanitize_url(urllib.parse.urljoin(base_url, uri))
        if urllib.parse.urlsplit(bare).netloc != urllib.parse.urlsplit(base_url).netloc:
            return False
        try:
            with urllib.request.urlopen(_remote_request(bare, headers=req_headers), timeout=_VARIANT_PROBE_TIMEOUT) as resp:
                resp.read(64)
            return False
        except urllib.error.HTTPError as e:
            return e.code in (401, 403)
        except Exception as e:
            logger.debug(f"[HLSProxy] Master query probe skipped ({e})")
            return False

    def _route_master_media(self, master_text: str) -> str:
        """
        Point every variant and rendition of an (absolute-URI) master at local
        /media/<n>.m3u8 endpoints. Each is served by a child session whose
        segments go through the header-stripping segment proxy, so MPV can play
        multi-audio masters whose segments are disguised as images.
        """
        port = start_proxy_port()
        out = []
        expect_variant_uri = False

        def route(url):
            index = len(self.routed_media)
            self.routed_media[index] = url
            return f"http://127.0.0.1:{port}/hls/{self.session_id}/media/{index}.m3u8"

        for line in master_text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#EXT-X-MEDIA:"):
                m = re.search(r'URI="([^"]+)"', stripped)
                if m and m.group(1).startswith(("http://", "https://")):
                    line = stripped.replace(f'URI="{m.group(1)}"', f'URI="{route(m.group(1))}"')
            elif stripped.startswith("#EXT-X-STREAM-INF:"):
                expect_variant_uri = True
            elif expect_variant_uri and stripped and not stripped.startswith("#"):
                if stripped.startswith(("http://", "https://")):
                    line = route(stripped)
                    if self.video_media is None:
                        self.video_media = len(self.routed_media) - 1
                expect_variant_uri = False
            out.append(line)
        return "\n".join(out)

    def media_child(self, index: int):
        """Return (creating on first use) the child session for a routed media
        playlist. A request for one still being prefetched waits for it."""
        child_id = f"{self.session_id}-m{index}"
        child = _sessions.get(child_id)
        if child is not None or index not in self.routed_media:
            return child
        with self._media_locks_lock:
            lock = self._media_locks.setdefault(index, threading.Lock())
        with lock:
            child = _sessions.get(child_id)
            if child is None:
                child = HlsSession(child_id, self.routed_media[index], headers=self.headers)
                child._segment_heads = dict(self._segment_heads)
                child.fetch_and_parse(timeout=20.0, text=self._playlists.get(self.routed_media[index]))
                if child.source_text:
                    self._playlists[self.routed_media[index]] = child.source_text
                if self.for_download and child.is_plain:
                    child.for_download = True
                    child.read_ahead(2)  # each of picture and sound
                _sessions[child_id] = child
        return child

    def prefetch_routed_media(self):
        """Fetch every routed playlist at once, in the background. FFmpeg
        reads them one after the other before the first frame; from memory
        that takes no time, from a slow provider seconds each."""
        def fetch(index):
            try:
                self.media_child(index)
            except Exception as e:
                logger.debug(f"[HLSProxy] Prefetch of routed playlist {index} failed: {e}")
        for index in list(self.routed_media):
            threading.Thread(target=fetch, args=(index,), daemon=True, name="HlsMediaPrefetch").start()

    def _probe_variant_height(self, variant_url: str, req_headers: dict) -> int:
        """Return the real video height of a variant's first MPEG-TS segment, or 0 if unknown."""
        playlist = self._playlist_at(variant_url, req_headers)
        if "#EXT-X-MAP" in playlist or re.search(r"#EXT-X-KEY:(?![^\n]*METHOD=NONE)", playlist):
            return 0  # fMP4 or encrypted segments cannot be read as plain TS
        first_seg = next(
            (l.strip() for l in playlist.splitlines() if l.strip() and not l.startswith("#")), ""
        )
        if not first_seg:
            return 0
        seg_url = _resolve_relative_url(variant_url, first_seg)
        seg_headers = dict(req_headers)
        seg_headers["Range"] = f"bytes=0-{_VARIANT_PROBE_BYTES - 1}"
        req = _remote_request(seg_url, headers=seg_headers)
        with urllib.request.urlopen(req, timeout=_VARIANT_PROBE_TIMEOUT) as resp:
            data = resp.read(_VARIANT_PROBE_BYTES)
        self._segment_heads[seg_url] = bytes(data[:1024])
        return _mpegts_video_height(data)

    def _correct_mislabeled_variants(self, master_text: str, base_url: str, req_headers: dict) -> str:
        variants = _parse_master_variants(master_text)
        if not 2 <= len(variants) <= _VARIANT_PROBE_MAX:
            return master_text
        if len({(v["height"], v["bandwidth"]) for v in variants}) == 1:
            # Same picture, different audio groups: nothing to re-rank, and
            # probing would download segments from every variant.
            return master_text
        urls = [_resolve_relative_url(base_url, v["uri"]) for v in variants]
        heights = [0] * len(variants)
        pool = ThreadPoolExecutor(max_workers=len(variants), thread_name_prefix="HlsVariantProbe")
        try:
            futures = [pool.submit(self._probe_variant_height, u, req_headers) for u in urls]
            deadline = time.monotonic() + _VARIANT_PROBE_TIMEOUT * 2
            for k, fut in enumerate(futures):
                try:
                    heights[k] = fut.result(timeout=max(0.0, deadline - time.monotonic()))
                except Exception as e:
                    logger.debug(f"[HLSProxy] Variant probe failed for {urls[k][:100]}: {e}")
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        if not all(heights):
            return master_text
        corrected = _rewrite_variant_attributes(master_text, variants, heights)
        if corrected != master_text:
            summary = ", ".join(
                f"{v['uri'].rsplit('/', 1)[-1][:40]} {v['height'] or '?'}p->{h}p" for v, h in zip(variants, heights)
            )
            logger.info(f"[HLSProxy] Corrected mislabeled HLS variants: {summary}")
        return corrected

    def _extract_best_variant_url(self, master_text: str, base_url: str) -> str:
        lines = master_text.splitlines()
        variants = []
        for i, l in enumerate(lines):
            if l.startswith("#EXT-X-STREAM-INF:"):
                bw = 0
                res = 0
                bw_m = re.search(r"BANDWIDTH=(\d+)", l)
                if bw_m:
                    bw = int(bw_m.group(1))
                res_m = re.search(r"RESOLUTION=\d+x(\d+)", l)
                if res_m:
                    res = int(res_m.group(1))
                if i + 1 < len(lines):
                    v_url = lines[i + 1].strip()
                    if v_url and not v_url.startswith("#"):
                        full_v_url = _resolve_relative_url(base_url, v_url)
                        variants.append((res, bw, full_v_url))

        if variants:
            # Sort by resolution, then bandwidth descending
            variants.sort(key=lambda x: (x[0], x[1]), reverse=True)
            return variants[0][2]
        return ""

    def _extract_subtitles(self, master_text: str, base_url: str, req_headers: dict) -> list[dict]:
        subtitles = self._list_subtitles(master_text, base_url)
        self._resolve_subtitles(subtitles, req_headers)
        return subtitles

    def _list_subtitles(self, master_text: str, base_url: str) -> list[dict]:
        lines = master_text.splitlines()
        subtitles = []
        track_id = 1
        for line in lines:
            line = line.strip()
            if not line.startswith("#EXT-X-MEDIA:") or not re.search(r"TYPE=SUBTITLES", line, re.IGNORECASE):
                continue

            uri_m = re.search(r'URI="([^"]+)"', line)
            if not uri_m:
                continue
            sub_uri = _resolve_relative_url(base_url, uri_m.group(1))

            name_m = re.search(r'NAME="([^"]+)"', line)
            name = name_m.group(1) if name_m else "Subtitles"

            lang_m = re.search(r'LANGUAGE="([^"]+)"', line)
            lang = lang_m.group(1) if lang_m else ""

            def_m = re.search(r'DEFAULT=(YES|NO)', line, re.IGNORECASE)
            is_default = bool(def_m and def_m.group(1).upper() == "YES")

            auto_m = re.search(r'AUTOSELECT=(YES|NO)', line, re.IGNORECASE)
            is_autoselect = bool(auto_m and auto_m.group(1).upper() == "YES")

            forced_m = re.search(r'FORCED=(YES|NO)', line, re.IGNORECASE)
            is_forced = bool(forced_m and forced_m.group(1).upper() == "YES")

            clean_lang = re.sub(r'[\.\[].*', '', lang).strip() or lang

            # These URLs are handed to mpv's sub-add; keep local files out.
            if not str(sub_uri).lower().startswith(("http://", "https://")):
                continue

            subtitles.append({
                "type": "sub",
                "id": track_id,
                "url": sub_uri,
                "title": name,
                "lang": clean_lang,
                "raw_lang": lang,
                "default": is_default,
                "autoselect": is_autoselect,
                "forced": is_forced,
                "external": True,
            })
            track_id += 1
        return subtitles

    def _resolve_subtitles(self, subtitles: list, req_headers: dict):
        """Point each at the file behind its playlist. A few at a time: one
        after the other takes seconds, and some hosts stall on many at once."""
        if not subtitles:
            return
        with ThreadPoolExecutor(max_workers=min(3, len(subtitles)), thread_name_prefix="HlsSubtitle") as pool:
            for sub, url in zip(subtitles, pool.map(
                    lambda sub: self._subtitle_file_url(sub["url"], req_headers), list(subtitles))):
                if url.lower().startswith(("http://", "https://")):
                    sub["url"] = url

    def _subtitle_file_url(self, sub_uri: str, req_headers: dict) -> str:
        """The file behind a subtitle rendition's playlist, or the playlist
        itself when it has several parts or cannot be read."""
        resolved_vtt = sub_uri
        clean_path = sub_uri.split("?", 1)[0].lower()
        if clean_path.endswith(".m3u8") or ".m3u8" in sub_uri.lower():
            try:
                s_req = _remote_request(sub_uri, headers=req_headers)
                with urllib.request.urlopen(s_req, timeout=5.0) as resp:
                    s_text = _read_playlist_text(resp)
                seg_lines = [
                    s_line.strip()
                    for s_line in s_text.splitlines()
                    if s_line.strip() and not s_line.strip().startswith("#")
                ]
                if len(seg_lines) == 1:
                    resolved_vtt = _resolve_relative_url(sub_uri, seg_lines[0])
                elif len(seg_lines) > 1:
                    # Segmented WebVTT playlist: keep the playlist URL so all segments play.
                    resolved_vtt = sub_uri
            except Exception as e:
                logger.warning(f"[HLSProxy] Could not fetch inner subtitle playlist {sub_uri}: {e}")
                resolved_vtt = sub_uri
        return resolved_vtt

    def _strip_subtitles_from_master(self, master_text: str, base_url: str) -> str:
        lines = master_text.splitlines()
        out = []
        i = 0
        while i < len(lines):
            line = lines[i].strip()
            if not line:
                out.append("")
                i += 1
                continue
            if line.startswith("#EXT-X-MEDIA:"):
                if re.search(r"TYPE=SUBTITLES", line, re.IGNORECASE):
                    i += 1
                    continue
                m = re.search(r'URI="([^"]+)"', line)
                if m:
                    resolved = _resolve_relative_url(base_url, m.group(1))
                    line = line.replace(f'URI="{m.group(1)}"', f'URI="{resolved}"')
                out.append(line)
                i += 1
                continue
            if line.startswith("#EXT-X-STREAM-INF:"):
                line = re.sub(r',?\s*SUBTITLES="[^"]*"', '', line)
                line = re.sub(r'SUBTITLES="[^"]*",?\s*', '', line)
                out.append(line)
                i += 1
                if i < len(lines):
                    var_line = lines[i].strip()
                    if var_line and not var_line.startswith("#"):
                        resolved_var = _resolve_relative_url(base_url, var_line)
                        out.append(resolved_var)
                        i += 1
                continue
            out.append(line)
            i += 1
        return "\n".join(out)

    def slice_start_index(self, offset: float) -> int:
        if not self.segments or offset <= 0:
            return 0
        # Tolerance prevents floating-point or URL formatting rounding from snapping back a segment.
        idx = bisect.bisect_right(self.cumulative_times, float(offset) + 1e-4) - 1
        return max(0, min(idx, len(self.segments) - 1))

    def actual_offset_for(self, offset: float) -> float:
        if not self.segments or not self.cumulative_times or offset <= 0:
            return 0.0
        return float(self.cumulative_times[self.slice_start_index(offset)])

    def next_segment_offset(self, offset: float) -> float | None:
        if not self.segments or not self.cumulative_times:
            return None
        next_idx = self.slice_start_index(offset) + 1
        if next_idx < len(self.cumulative_times):
            return float(self.cumulative_times[next_idx])
        return None

    def is_encrypted(self) -> bool:
        return any(h.startswith("#EXT-X-KEY:") and "METHOD=NONE" not in h for h in self.header_lines)

    def read_segment(self, index: int, tries: int = 4) -> bytes:
        """The whole segment, without a picture put before it."""
        for attempt in range(tries):
            try:
                req = _remote_request(self.segments[index][2], headers=_build_request_headers(self.headers))
                with urllib.request.urlopen(req, timeout=20.0) as resp:
                    data = bytearray()
                    while len(data) < max(1024, (self._seg_sync_offset or 0) + 512):
                        piece = resp.read(65536)
                        if not piece:
                            break
                        data += piece
                    start = 0 if self.is_fmp4 or self.is_encrypted() else _read_past_image_prefix(resp, data)
                    return bytes(data[start:]) + resp.read()
            except Exception:
                if attempt == tries - 1:
                    raise
                time.sleep(1.0 + attempt)

    def read_ahead(self, at_once: int = SEGMENTS_AT_ONCE):
        """Serve the segments through here, the next ones fetched meanwhile:
        for reading a stream as fast as it comes. End it with stop_ahead()."""
        self._at_once = at_once
        self._ahead, self._ahead_pool = {}, ThreadPoolExecutor(at_once, thread_name_prefix="HlsAhead")
        self.is_segment_proxy = True

    def stop_ahead(self):
        with self._ahead_lock:
            if self._ahead_pool:
                self._ahead_pool.shutdown(wait=False, cancel_futures=True)
            self._ahead = self._ahead_pool = None

    def segment_from_ahead(self, index: int) -> bytes:
        with self._ahead_lock:
            if self._ahead_pool is None:
                raise OSError("closed")
            for old in [i for i in self._ahead if i < index]:
                self._ahead.pop(old).cancel()
            for i in range(index, min(index + self._at_once, len(self.segments))):
                if i not in self._ahead:
                    self._ahead[i] = self._ahead_pool.submit(self.read_segment, i)
            wanted = self._ahead[index]
        try:
            return wanted.result()
        except BaseException as e:  # CancelledError too
            if self._ahead_pool is None:
                raise OSError("closed") from None
            self.segment_lost = True
            raise OSError(type(e).__name__) from None

    def lost(self) -> bool:
        """Whether a segment could not be fetched, of this or a part of it."""
        return self.segment_lost or any(
            child.segment_lost for i in self.routed_media
            if (child := _sessions.get(f"{self.session_id}-m{i}")) is not None)

    def slice_manifest(self, offset: float, local_port: int = None) -> tuple[bytes, float]:
        start_idx = self.slice_start_index(offset)
        actual_offset = float(self.cumulative_times[start_idx]) if self.cumulative_times else 0.0

        sliced = self.segments[start_idx:]
        out = []
        sequence_tag = f"#EXT-X-MEDIA-SEQUENCE:{self.media_sequence + start_idx}"
        sequence_written = False
        for h in self.header_lines:
            if h.startswith("#EXT-X-MEDIA-SEQUENCE:"):
                if not sequence_written:
                    out.append(sequence_tag)
                    sequence_written = True
                continue

            out.append(h)

        if not sequence_written:
            target_duration_index = next(
                (
                    index
                    for index, line in enumerate(out)
                    if line.startswith("#EXT-X-TARGETDURATION:")
                ),
                None,
            )
            sequence_index = (
                target_duration_index + 1
                if target_duration_index is not None
                else (1 if out and out[0] == "#EXTM3U" else 0)
            )
            out.insert(sequence_index, sequence_tag)
        for idx, (_dur, inf_line, full_url) in enumerate(sliced):
            out.append(inf_line)
            if self.is_segment_proxy and local_port:
                seg_idx = start_idx + idx
                out.append(f"http://127.0.0.1:{local_port}/hls/{self.session_id}/seg/{seg_idx}.ts")
            else:
                out.append(full_url)
        out.append("#EXT-X-ENDLIST")
        return "\n".join(out).encode("utf-8"), actual_offset


class _HlsProxyHandler(BaseHTTPRequestHandler):
    def _serve_stripped_segment(self, session: HlsSession, seg_idx: int):
        """Fetch an upstream segment and strip any prepended non-TS header before streaming."""
        if seg_idx < 0 or seg_idx >= len(session.segments):
            self.send_response(404)
            self.end_headers()
            return

        if session._ahead is not None:
            try:
                data = session.segment_from_ahead(seg_idx)
            except Exception as e:
                logger.warning(f"[HLSProxy] Segment {seg_idx} could not be fetched: {e}")
                while session.for_download and session._ahead_pool is not None:
                    time.sleep(0.2)
                self.send_response(502)
                self.end_headers()
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass
            return

        seg_url = session.segments[seg_idx][2]
        req_headers = _build_request_headers(session.headers)
        req = _remote_request(seg_url, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=20.0) as resp:
                first_chunk = bytearray()
                min_probe = max(1024, (session._seg_sync_offset or 0) + 512)
                while len(first_chunk) < min_probe:
                    piece = resp.read(65536)
                    if not piece:
                        break
                    first_chunk.extend(piece)

                # Each segment's picture can differ in size from the first's.
                strip_off = _read_past_image_prefix(resp, first_chunk)
                raw_first = bytes(first_chunk)
                payload = raw_first[strip_off:] if strip_off > 0 else raw_first

                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                upstream_len = resp.headers.get("Content-Length")
                if upstream_len and upstream_len.isdigit():
                    adj_len = max(len(payload), int(upstream_len) - strip_off)
                    self.send_header("Content-Length", str(adj_len))
                self.end_headers()

                if payload:
                    self.wfile.write(payload)
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            return
        except urllib.error.HTTPError as he:
            logger.warning(f"[HLSProxy] Upstream segment HTTP {he.code}: {seg_url[:80]}")
            self.send_response(he.code if 400 <= he.code < 600 else 502)
            self.end_headers()
        except Exception as e:
            logger.debug(f"[HLSProxy] Segment proxy fetch error ({e}): {seg_url[:80]}")
            try:
                self.send_response(502)
                self.end_headers()
            except Exception:
                pass

    def do_GET(self):
        if reject_foreign_host(self):
            return
        parsed = urllib.parse.urlparse(self.path)
        parts = parsed.path.strip("/").split("/")
        if len(parts) >= 2 and parts[0] == "hls":
            session_id = parts[1]
            session = _sessions.get(session_id)
            if session:
                if len(parts) >= 4 and parts[2] == "seg":
                    try:
                        seg_idx = int(parts[3].split(".", 1)[0])
                    except (ValueError, TypeError):
                        self.send_response(404)
                        self.end_headers()
                        return
                    self._serve_stripped_segment(session, seg_idx)
                    return

                if len(parts) >= 4 and parts[2] == "media" and session.routed_media:
                    try:
                        child = session.media_child(int(parts[3].split(".", 1)[0]))
                    except Exception as e:
                        logger.warning(f"[HLSProxy] Routed media playlist failed: {e}")
                        child = None
                    if child is None or not child.segments:
                        self.send_response(502 if child is None else 404)
                        self.end_headers()
                        return
                    body, _actual = child.slice_manifest(session.media_offset, local_port=_proxy_port)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if session.is_master_proxy:
                    body = session.master_sanitized_text.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                qs = urllib.parse.parse_qs(parsed.query)
                offset = 0.0
                try:
                    offset = float(qs.get("offset", [0])[0])
                except (ValueError, TypeError):
                    offset = 0.0
                body, actual_off = session.slice_manifest(offset, local_port=_proxy_port)
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-HLS-Total-Duration", str(session.total_duration))
                self.send_header("X-HLS-Actual-Offset", str(actual_off))
                self.end_headers()
                self.wfile.write(body)
                return

        self.send_response(404)
        self.end_headers()

    def log_message(self, *args):
        # Silence standard HTTP access logging to keep console clean
        pass


_server_lock = threading.Lock()
_proxy_server = None
_proxy_port = None
_sessions = {}


def start_proxy_server() -> int:
    """Ensures the local HLS slicing proxy server is running and returns its port."""
    global _proxy_server, _proxy_port
    with _server_lock:
        if _proxy_server is not None and _proxy_port is not None:
            return _proxy_port

        server = ThreadingHTTPServer(("127.0.0.1", 0), _HlsProxyHandler)
        _proxy_port = server.server_address[1]
        _proxy_server = server
        register_port(_proxy_port)
        threading.Thread(target=server.serve_forever, daemon=True, name="HlsProxyServer").start()
        logger.info(f"[HLSProxy] Slicing proxy listening on 127.0.0.1:{_proxy_port}")
        return _proxy_port


def is_hls_stream(url: str) -> bool:
    """Check if a URL points to an HLS stream manifest."""
    if not url or not isinstance(url, str):
        return False
    u = url.lower()
    return any(x in u for x in [".m3u8", "/hls/", "manifest.m3u8"])


def get_sliced_url(session_id: str, offset: float = 0.0) -> str:
    """Get the local HTTP URL for a sliced HLS playlist."""
    port = start_proxy_port()
    return f"http://127.0.0.1:{port}/hls/{session_id}/playlist.m3u8?offset={float(offset or 0.0):.6f}"


def get_actual_offset(session_id: str | None, offset: float) -> float:
    """Return the exact segment boundary start time that slice_manifest(offset) uses."""
    session = _sessions.get(session_id) if session_id else None
    if session is None:
        return max(0.0, float(offset or 0.0))
    return session.actual_offset_for(float(offset or 0.0))


def get_next_segment_offset(session_id: str | None, offset: float) -> float | None:
    """Return the start time of the segment following the one containing `offset`, or None."""
    session = _sessions.get(session_id) if session_id else None
    if session is None:
        return None
    return session.next_segment_offset(float(offset or 0.0))


def get_master_proxy_url(session_id: str) -> str:
    """Get the local HTTP URL for a sanitized HLS master playlist."""
    port = start_proxy_port()
    return f"http://127.0.0.1:{port}/hls/{session_id}/master.m3u8"


def start_proxy_port() -> int:
    return start_proxy_server()


def close_session(session_id: str):
    """Release session resources when playback ends."""
    session = _sessions.pop(session_id, None)
    if session is not None:
        session.stop_ahead()
    # Child sessions of a routed master (see HlsSession.media_child)
    for child_id in [k for k in list(_sessions) if k.startswith(f"{session_id}-m")]:
        child = _sessions.pop(child_id, None)
        if child is not None:
            child.stop_ahead()


def is_segment_proxy_session(session_id: str | None) -> bool:
    """Return True if the active HLS proxy session rewrites/strips segments."""
    if not session_id:
        return False
    session = _sessions.get(session_id)
    return bool(session and session.is_segment_proxy)


def session_has_corrected_variants(session_id: str | None) -> bool:
    """Return True if the session's master differs in its variants from the original
    (mislabeled variants re-ranked, or a single quality pinned)."""
    session = _sessions.get(session_id) if session_id else None
    return bool(session and (
        session.variants_corrected or session.variant_pinned or session.routed_media
        or session.renditions_trimmed
    ))


def start_without_skipping(session_id: str | None, position: float) -> float:
    """Where to start a stream with separate audio so that no picture is lost.

    FFmpeg goes to the audio segment holding the position and drops the
    picture until the next keyframe, up to a whole segment further on. From
    just before a video segment nothing is dropped; from just after its start
    (its first keyframe) that whole segment was."""
    session = _sessions.get(session_id) if isinstance(session_id, str) else None
    if session is None or session.video_media is None:
        return position
    start = 0.0
    for duration in re.findall(r"#EXTINF:([\d.]+)", session._playlists.get(session.routed_media[session.video_media], "")):
        if start + float(duration) > position:
            return max(0.0, start - 0.2)
        start += float(duration)
    return position


def lower_quality(session_id: str | None) -> tuple | None:
    """(height, URL) to play a session's stream one quality lower than now,
    None when it has none."""
    session = _sessions.get(session_id) if isinstance(session_id, str) else None
    if session is None:
        return None
    lower = next(((h, uri) for h, uri in session.qualities if h < session.playing_height), None)
    return (lower[0], with_variant_pin(session.master_url, lower[1])) if lower else None


def left_out_audio(session_id: str | None) -> list:
    """[(language, name)] the stream has but was opened without: with that
    many, opening them all takes too long (_trim_master_for_fast_open)."""
    session = _sessions.get(session_id) if isinstance(session_id, str) else None
    return list(session.left_out_audio) if session else []


def audio_all_separate(session_id: str | None) -> bool:
    """Whether every audio track the stream lists is a playlist of its own.
    Audio also packed into the video is then a copy it does not mention (one
    that is a choice of its own is listed without a URI)."""
    session = _sessions.get(session_id) if isinstance(session_id, str) else None
    return bool(session and session.audio_all_separate)


def same_quality(session_id: str | None) -> str | None:
    """URL that opens a session's stream again in the quality playing now,
    from the playlists already fetched."""
    session = _sessions.get(session_id) if isinstance(session_id, str) else None
    if session is None or not session.playing_variant:
        return None
    return with_variant_pin(session.master_url, session.playing_variant)


def session_default_audio_language(session_id: str | None) -> str:
    """
    Language of the master's DEFAULT audio rendition for routed masters. Their
    video segments often carry an extra, untagged audio track that MPV would
    otherwise prefer over the declared renditions.
    """
    session = _sessions.get(session_id) if session_id else None
    if session and session.routed_media:
        return session.default_audio_language
    return ""


def prepare_hls_stream_async(url: str, headers: dict = None, seek_target: float = 0.0, callback = None, variant_pin: str = None, audio_languages=None):
    """
    Asynchronously prepare an HLS stream.
    If the stream is fragmented MP4 (fMP4 with #EXT-X-MAP), parses the manifest
    into memory, registers a proxy session, and yields the sliced local URL.
    Otherwise yields is_fmp4=False so normal MPV playback can proceed.
    
    callback(is_fmp4: bool, session_id: str | None, playback_url: str | None, total_duration: float | None, actual_offset: float, is_blocked: bool = False, extracted_subtitles: list | None = None)
    """
    def _failed(reason):
        from .utils import playback_trace
        playback_trace("hls prepare failed", re.sub(r"https?://\S+", "<link>", str(reason))[:160])

    def _worker():
        try:
            from . import api
            if api.is_provider_in_cooldown(url):
                rem = api.get_provider_cooldown_remaining(url)
                logger.warning(f"[HLSProxy] Skipping HLS stream: host is in cooldown for {rem}s: {url}")
                _failed(f"host is in cooldown for {rem}s")
                if callback:
                    GLib.idle_add(callback, False, None, None, None, 0.0, True, None)
                return

            session_id = new_session_id()
            session = HlsSession(session_id, url, headers=headers, variant_pin=variant_pin,
                                 audio_languages=audio_languages).fetch_and_parse(timeout=10.0)
            if session.is_master_proxy:
                _sessions[session_id] = session
                master_url = get_master_proxy_url(session_id)
                logger.info(f"[HLSProxy] Prepared sanitized master HLS session {session_id}: {master_url}")
                if callback:
                    GLib.idle_add(callback, False, session_id, master_url, None, 0.0, False, session.extracted_subtitles)
                return
            elif (session.is_fmp4 or session.is_segment_proxy) and session.segments:
                if session.is_segment_proxy:
                    session.check_segments_not_placeholders()
                _sessions[session_id] = session
                actual_offset = session.actual_offset_for(seek_target)
                sliced_url = get_sliced_url(session_id, offset=actual_offset)
                kind = "fMP4" if session.is_fmp4 else "segment-proxy"
                logger.info(f"[HLSProxy] Prepared {kind} HLS session {session_id}: {len(session.segments)} segs, dur={session.total_duration:.1f}s, offset={actual_offset:.2f}s")
                if callback:
                    GLib.idle_add(callback, True, session_id, sliced_url, session.total_duration, actual_offset, False, session.extracted_subtitles)
                return
            else:
                effective_playback_url = session.url or url
                logger.debug(f"[HLSProxy] Stream is not fMP4 or has no segments: {effective_playback_url}")
                if callback:
                    GLib.idle_add(callback, False, None, effective_playback_url, session.total_duration if session.total_duration > 0 else None, 0.0, False, session.extracted_subtitles)
                return
        except urllib.error.HTTPError as he:
            logger.warning(f"[HLSProxy] HLS stream HTTP error {he.code}: {he.reason} ({url})")
            _failed(f"HTTP {he.code} {he.reason}")
            if callback:
                # Any HTTP 4xx or 5xx error means the manifest cannot be fetched; do not pass dead URL to MPV
                GLib.idle_add(callback, False, None, None, None, 0.0, True, None)
        except urllib.error.URLError as ue:
            logger.warning(f"[HLSProxy] Failed to connect to HLS stream ({ue.reason}) ({url})")
            _failed(ue.reason)
            if callback:
                # Host not found, connection refused, or network unreachable
                GLib.idle_add(callback, False, None, None, None, 0.0, True, None)
        except Exception as e:
            logger.warning(f"[HLSProxy] Failed to prepare HLS stream ({e}), falling back to direct URL")
            _failed(e)
            if callback:
                GLib.idle_add(callback, False, None, url, None, 0.0, False, None)

    threading.Thread(target=_worker, daemon=True, name="HlsPrepareWorker").start()
