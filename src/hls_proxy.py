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
import logging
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

logger = logging.getLogger("PopcornBox.HLSProxy")

MAX_PLAYLIST_BYTES = 8 * 1024 * 1024

_FAKE_IMAGE_PREFIXES = (
    b"\x89PNG\r\n\x1a\n",
    b"GIF87a",
    b"GIF89a",
    b"\xff\xd8\xff",
    b"BM",
    b"RIFF",
)
# A real segment, even a short one, is far larger than a stand-in picture.
_PLACEHOLDER_MAX_BYTES = 16 * 1024
# Segments sampled across a disguised stream, and the share of them that may
# be stand-in pictures before the stream counts as unplayable.
_PLACEHOLDER_SAMPLES = 8
_PLACEHOLDER_MAX_SHARE = 0.5


class PlaceholderSegmentsError(urllib.error.URLError):
    """The host answers most segment requests with a stand-in picture."""


def _is_placeholder_body(data: bytes) -> bool:
    """A whole (short) body that is a picture with no MPEG-TS packets after it."""
    return (
        len(data) <= _PLACEHOLDER_MAX_BYTES
        and bytes(data[:8]).startswith(_FAKE_IMAGE_PREFIXES)
        and not _find_mpegts_sync_offset(bytes(data))
    )


# How far into a segment that starts with an image the TS packets may begin.
_DISGUISE_SCAN_BYTES = 1024 * 1024
_FAR_SYNC_PACKETS = 5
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


def _find_mpegts_sync_offset(data: bytes) -> int:
    """Return the byte offset of embedded MPEG-TS packets if prepended with a fake header, else 0."""
    if not data or len(data) < 189:
        return 0
    if data.startswith(b"ID3") or data[4:8] in (b"ftyp", b"styp", b"moof", b"sidx"):
        return 0
    has_fake_prefix = data.startswith(_FAKE_IMAGE_PREFIXES)
    # Valid MPEG-TS starts with 0x47 at byte 0 and byte 188 (unless spoofed with GIF8, which starts with 0x47 'G')
    if not has_fake_prefix and data[0] == 0x47 and data[188] == 0x47:
        return 0

    max_scan = min(len(data) - 189, 2048)
    for offset in range(1, max_scan + 1):
        if data[offset] == 0x47 and data[offset + 188] == 0x47:
            if offset + 376 < len(data):
                if data[offset + 376] == 0x47:
                    return offset
            elif has_fake_prefix or offset >= 8:
                return offset
    if has_fake_prefix:
        # Some hosts prepend a whole picture (StreamIMDB: a ~140 KB JPEG).
        # Past the short scan, five packets in a row rule out image bytes.
        span = 188 * (_FAR_SYNC_PACKETS - 1)
        offset = data.find(b"\x47", max_scan + 1)
        while offset != -1 and offset + span < len(data):
            if all(data[offset + 188 * k] == 0x47 for k in range(1, _FAR_SYNC_PACKETS)):
                return offset
            offset = data.find(b"\x47", offset + 1)
    return 0


def _read_past_image_prefix(resp, data: bytearray, cap: int = None) -> int:
    """Keep reading a segment that starts with an image until its MPEG-TS
    packets appear (or cap bytes); returns their offset, or 0."""
    cap = _DISGUISE_SCAN_BYTES if cap is None else cap
    offset = _find_mpegts_sync_offset(bytes(data))
    while not offset and bytes(data[:8]).startswith(_FAKE_IMAGE_PREFIXES) and len(data) < cap:
        piece = resp.read(65536)
        if not piece:
            break
        data.extend(piece)
        offset = _find_mpegts_sync_offset(bytes(data))
    return offset


# Segments looked at for TS packets behind a picture when the first one shows
# none (it may be a stand-in, or a picture larger than the ranged probe).
_DISGUISE_PROBE_SEGMENTS = 6


def _disguised_offset_in_segments(seg_urls, headers, timeout: float = 5.0) -> int:
    """The offset of MPEG-TS packets behind a picture in the first of these
    segments that has them, 0 when none does.

    Hosts that disguise segments as pictures (VidRock's Nova) answer for some
    segments, the first among them, with a stand-in (a 72-byte WebP). Judged
    by that one the stream looked plain, went to mpv unproxied, and mpv,
    unable to read any picture-wrapped segment, skipped to the end."""
    for url in list(seg_urls or [])[:_DISGUISE_PROBE_SEGMENTS]:
        if not url or not str(url).startswith(("http://", "https://")):
            continue
        try:
            with urllib.request.urlopen(_remote_request(url, headers=headers), timeout=timeout) as resp:
                data = bytearray(resp.read(_PLACEHOLDER_MAX_BYTES + 1))
                if _is_placeholder_body(bytes(data)):
                    continue
                offset = _read_past_image_prefix(resp, data)
        except Exception as e:
            logger.debug(f"[HLSProxy] Disguise probe of a segment skipped ({e})")
            continue
        if offset > 0:
            return offset
        if not bytes(data[:8]).startswith(_FAKE_IMAGE_PREFIXES):
            return 0  # a plain segment: the stream is not disguised
    return 0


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


def _remote_request(url: str, headers=None) -> urllib.request.Request:
    """Build a request for a URL taken from a remote manifest.

    Manifest URIs are untrusted. urllib also opens file://, ftp:// and data:
    URLs, so anything other than http(s) with a host is refused here.
    """
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
    except ValueError as e:
        raise urllib.error.URLError(f"invalid manifest URL: {e}") from e
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise urllib.error.URLError(f"refusing non-HTTP manifest URL scheme {parts.scheme!r}")
    return urllib.request.Request(url, headers=headers or {})


def _resolve_relative_url(base_url: str, relative_url: str) -> str:
    """Resolve a relative URL against a base URL, preserving query parameters/tokens when appropriate."""
    full_url = urllib.parse.urljoin(base_url, relative_url)
    parsed_base = urllib.parse.urlparse(base_url)
    parsed_rel = urllib.parse.urlparse(relative_url)
    if parsed_base.query and not parsed_rel.query and not parsed_rel.netloc:
        delimiter = "&" if "?" in full_url else "?"
        full_url = f"{full_url}{delimiter}{parsed_base.query}"
    return _sanitize_url(full_url)


_H264_HIGH_PROFILES = {100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135}
_VARIANT_PROBE_BYTES = 256 * 1024
_VARIANT_PROBE_TIMEOUT = 5.0
# Answers meaning the request will never be served (not a passing error).
_REFUSED_CODES = (401, 403, 410)
# The segment is gone from the CDN (Peachify's "Hexon Nitro" 1080p: TikTok
# image CDN answers 404 for its first segment). Only counted for the first
# segment of the variant MPV plays, asked again without a range.
_MISSING_CODES = (404,)
_VARIANT_PROBE_MAX = 6


class _BitReader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def u(self, n: int) -> int:
        value = 0
        for _ in range(n):
            byte = self.data[self.pos >> 3]  # IndexError on truncated data is handled by caller
            value = (value << 1) | ((byte >> (7 - (self.pos & 7))) & 1)
            self.pos += 1
        return value

    def ue(self) -> int:
        zeros = 0
        while self.u(1) == 0:
            zeros += 1
            if zeros > 31:
                raise ValueError("invalid Exp-Golomb code")
        return (1 << zeros) - 1 + self.u(zeros)

    def se(self) -> int:
        k = self.ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)


def _h264_sps_height(sps: bytes) -> int:
    """Return the cropped frame height from an H.264 SPS NAL payload (after the NAL header byte)."""
    rbsp = re.sub(b"\x00\x00\x03", b"\x00\x00", bytes(sps))
    r = _BitReader(rbsp)
    profile_idc = r.u(8)
    r.u(16)  # constraint flags + level_idc
    r.ue()  # seq_parameter_set_id
    chroma_format_idc = 1
    if profile_idc in _H264_HIGH_PROFILES:
        chroma_format_idc = r.ue()
        if chroma_format_idc == 3:
            r.u(1)
        r.ue()
        r.ue()
        r.u(1)
        if r.u(1):  # seq_scaling_matrix_present_flag
            for i in range(8 if chroma_format_idc != 3 else 12):
                if r.u(1):
                    last, nxt = 8, 8
                    for _ in range(16 if i < 6 else 64):
                        if nxt != 0:
                            nxt = (last + r.se() + 256) % 256
                        last = nxt if nxt != 0 else last
    r.ue()  # log2_max_frame_num_minus4
    poc_type = r.ue()
    if poc_type == 0:
        r.ue()
    elif poc_type == 1:
        r.u(1)
        r.se()
        r.se()
        for _ in range(r.ue()):
            r.se()
    r.ue()  # max_num_ref_frames
    r.u(1)
    r.ue()  # pic_width_in_mbs_minus1
    height_map_units = r.ue() + 1
    frame_mbs_only = r.u(1)
    if not frame_mbs_only:
        r.u(1)
    r.u(1)
    height = (2 - frame_mbs_only) * height_map_units * 16
    if r.u(1):  # frame_cropping_flag
        r.ue()
        r.ue()
        crop_top = r.ue()
        crop_bottom = r.ue()
        unit_y = (2 - frame_mbs_only) * (2 if chroma_format_idc == 1 else 1)
        height -= (crop_top + crop_bottom) * unit_y
    return height


def _mpegts_video_height(data: bytes) -> int:
    """Return the H.264 frame height found in the first SPS of an MPEG-TS chunk, or 0."""
    offset = _find_mpegts_sync_offset(data)
    if len(data) < offset + 188 or data[offset] != 0x47:
        return 0
    streams = {}
    for pos in range(offset, len(data) - 187, 188):
        if data[pos] != 0x47:
            break
        pid = ((data[pos + 1] & 0x1F) << 8) | data[pos + 2]
        afc = (data[pos + 3] >> 4) & 3
        start = pos + 4
        if afc & 2:
            start += 1 + data[pos + 4]
        if afc & 1 and start < pos + 188:
            streams.setdefault(pid, bytearray()).extend(data[start:pos + 188])
    for payload in streams.values():
        idx = payload.find(b"\x00\x00\x01")
        while idx != -1 and idx + 4 < len(payload):
            if payload[idx + 3] & 0x1F == 7:
                end = payload.find(b"\x00\x00\x01", idx + 4)
                nal = payload[idx + 4:end if end != -1 else len(payload)]
                try:
                    height = _h264_sps_height(nal)
                except (IndexError, ValueError):
                    height = 0
                if 64 <= height <= 4320:
                    return height
            idx = payload.find(b"\x00\x00\x01", idx + 3)
    return 0


def _parse_master_variants(master_text: str) -> list[dict]:
    """Return the #EXT-X-STREAM-INF entries of a master playlist with their line indices."""
    lines = master_text.splitlines()
    variants = []
    for i, line in enumerate(lines):
        if not line.startswith("#EXT-X-STREAM-INF:"):
            continue
        j = i + 1
        while j < len(lines) and (not lines[j].strip() or lines[j].startswith("#")):
            j += 1
        if j >= len(lines):
            continue
        bw = re.search(r"(?<![-A-Z])BANDWIDTH=(\d+)", line)
        res = re.search(r"RESOLUTION=(\d+)x(\d+)", line)
        variants.append({
            "inf_index": i,
            "uri": lines[j].strip(),
            "bandwidth": int(bw.group(1)) if bw else 0,
            "width": int(res.group(1)) if res else 0,
            "height": int(res.group(2)) if res else 0,
        })
    return variants


def _rewrite_variant_attributes(master_text: str, variants: list[dict], actual_heights: list[int]) -> str:
    """
    Rewrite RESOLUTION/BANDWIDTH so the variant ranking matches the measured
    video heights. Players pick the highest BANDWIDTH, so the advertised
    bandwidths are redistributed in order of real height. Returns the original
    text when the variant a player would pick is already the sharpest one, so
    harmless mislabels lower down never force the app to reload the stream.
    """
    by_real = sorted(range(len(variants)), key=lambda k: actual_heights[k], reverse=True)
    by_bw = sorted(range(len(variants)), key=lambda k: variants[k]["bandwidth"], reverse=True)
    if actual_heights[by_bw[0]] == actual_heights[by_real[0]]:
        return master_text

    bandwidths = sorted((v["bandwidth"] for v in variants), reverse=True)
    lines = master_text.splitlines()
    for rank, k in enumerate(by_real):
        v = variants[k]
        height = actual_heights[k]
        line = lines[v["inf_index"]]
        if v["bandwidth"]:
            line = re.sub(r"(?<![-A-Z])BANDWIDTH=\d+", f"BANDWIDTH={bandwidths[rank]}", line, count=1)
        if v["height"]:
            width = round(v["width"] * height / v["height"]) if v["width"] else round(height * 16 / 9)
            width += width & 1
            line = re.sub(r"RESOLUTION=\d+x\d+", f"RESOLUTION={width}x{height}", line, count=1)
        lines[v["inf_index"]] = line
    return "\n".join(lines)


_VARIANT_PIN_KEY = "pb-variant"


def split_variant_pin(url):
    """
    Split a quality pin off a stream URL. Providers that list each quality as
    its own stream append `#pb-variant=<variant playlist name>` to the master
    URL; the fragment never reaches the network. Returns (clean_url, pin|None).
    """
    if not isinstance(url, str) or "#" not in url:
        return url, None
    base, _sep, fragment = url.partition("#")
    params = urllib.parse.parse_qs(fragment, keep_blank_values=False)
    pin = (params.get(_VARIANT_PIN_KEY) or [None])[0]
    if not pin:
        return url, None
    return base, pin


def _keep_only_variant(master_text: str, variant_pin: str) -> str | None:
    """Return the master with only the #EXT-X-STREAM-INF entry whose URI matches the pin."""
    variants = _parse_master_variants(master_text)
    if not variants:
        return None
    pin = variant_pin.split("?", 1)[0]

    def _path(uri):
        return uri.split("?", 1)[0]

    # An exact path match wins: many masters name every variant "playlist.m3u8"
    # inside per-quality folders (720p/playlist.m3u8, 1080p/playlist.m3u8, ...).
    keep = [v for v in variants if _path(v["uri"]) == pin]
    if not keep:
        keep = [v for v in variants if _path(v["uri"]).rsplit("/", 1)[-1] == pin.rsplit("/", 1)[-1]]
    if len(keep) != 1:
        return None
    lines = master_text.splitlines()
    drop = set()
    for v in variants:
        if v is keep[0]:
            continue
        drop.add(v["inf_index"])
        j = v["inf_index"] + 1
        while j < len(lines) and (not lines[j].strip() or lines[j].startswith("#")):
            j += 1
        drop.add(j)
    return "\n".join(line for i, line in enumerate(lines) if i not in drop)


def _trim_master_renditions(master_text: str) -> str | None:
    """
    Drop variants that only duplicate another one's picture with a different
    audio group, and the audio groups no remaining variant uses.

    FFmpeg's HLS demuxer opens and probes every variant and every audio
    rendition before mpv reports the file as loaded. A master with the same
    1080p video twice, once per audio group (AAC and E-AC-3 copies of the same
    tracks), is six playlists; on a slow provider that took 40 s or more, past
    the loading timeout, so a stream that plays fine was abandoned. Among
    duplicates the AAC variant stays (then the first listed); every language
    in its audio group stays, so the preferred audio language can still be
    chosen. A normal quality ladder (different resolutions) is left alone.
    Returns None when there is nothing to remove.
    """
    variants = _parse_master_variants(master_text)
    if not variants:
        return None
    lines = master_text.splitlines()

    def _attr(v, name):
        m = re.search(name + r'="([^"]+)"', lines[v["inf_index"]])
        return m.group(1) if m else ""

    by_picture = {}
    for v in variants:
        by_picture.setdefault((v["height"], v["bandwidth"]), []).append(v)
    kept = []
    drop = set()
    for same in by_picture.values():
        keep = max(same, key=lambda v: ("mp4a" in _attr(v, "CODECS"), -v["inf_index"]))
        kept.append(keep)
        for v in same:
            if v is keep:
                continue
            drop.add(v["inf_index"])
            j = v["inf_index"] + 1
            while j < len(lines) and (not lines[j].strip() or lines[j].startswith("#")):
                j += 1
            drop.add(j)
    used_groups = {_attr(v, "AUDIO") for v in kept}
    for i, line in enumerate(lines):
        if line.startswith("#EXT-X-MEDIA:") and re.search(r"TYPE=AUDIO", line, re.IGNORECASE):
            group = re.search(r'GROUP-ID="([^"]+)"', line)
            if group and group.group(1) not in used_groups:
                drop.add(i)
    if not drop:
        return None
    return "\n".join(line for i, line in enumerate(lines) if i not in drop)


# FFmpeg reads every variant and audio playlist of a master, one after the
# other, before the first frame. Up to this many (an ordinary quality ladder
# with an audio track or two) it is quick enough and the master is kept.
_FAST_OPEN_MAX_PLAYLISTS = 6


def _trim_master_for_fast_open(master_text: str) -> str | None:
    """
    Keep only what playback can use, when the master names more playlists
    than FFmpeg opens quickly: the top variant (FFmpeg plays one and never
    switches quality) and, in its audio group, one rendition per language
    (the DEFAULT one, else the first listed: "Hindi (5.1)" and "Hindi" are
    the same language twice). Every language stays selectable. A master with
    3 qualities and 10 audio renditions of ~650 KB each (proxy.vidbolt.xyz)
    took FFmpeg ~45 s to open; the playlists left are also served from the
    proxy, fetched in parallel (HlsSession.prefetch_routed_media).
    Masters of up to _FAST_OPEN_MAX_PLAYLISTS playlists are left alone.
    Returns None when there is nothing to remove.
    """
    variants = _parse_master_variants(master_text)
    if not variants:
        return None
    lines = master_text.splitlines()
    audio = [i for i, line in enumerate(lines)
             if line.startswith("#EXT-X-MEDIA:") and re.search(r"TYPE=AUDIO", line, re.IGNORECASE)]
    with_uri = [i for i in audio if 'URI="' in lines[i]]
    if len(variants) + len(with_uri) <= _FAST_OPEN_MAX_PLAYLISTS:
        return None

    def attr(line, name):
        m = re.search(name + r'="([^"]*)"', line)
        return m.group(1) if m else ""

    top = max(variants, key=lambda v: (v["height"], v["bandwidth"], -v["inf_index"]))
    drop = set()
    for v in variants:
        if v is top:
            continue
        drop.add(v["inf_index"])
        j = v["inf_index"] + 1
        while j < len(lines) and (not lines[j].strip() or lines[j].startswith("#")):
            j += 1
        drop.add(j)

    group = attr(lines[top["inf_index"]], "AUDIO")
    in_group = [i for i in audio if attr(lines[i], "GROUP-ID") == group] if group else []
    drop.update(i for i in audio if i not in in_group)
    if in_group:
        from .media_languages import languages_match
        is_default = lambda i: re.search(r"DEFAULT=YES", lines[i], re.IGNORECASE) is not None
        keep = []
        for i in sorted(in_group, key=lambda i: (not is_default(i), i)):
            lang = attr(lines[i], "LANGUAGE") or attr(lines[i], "NAME")
            if not any(languages_match(lang, attr(lines[k], "LANGUAGE") or attr(lines[k], "NAME"))
                       or lang == (attr(lines[k], "LANGUAGE") or attr(lines[k], "NAME")) for k in keep):
                keep.append(i)
        drop.update(i for i in in_group if i not in keep and 'URI="' in lines[i])
    if not drop:
        return None
    return "\n".join(line for i, line in enumerate(lines) if i not in drop)


def _raise_if_mostly_unplayable(seg_urls, headers, label, timeout: float = 5.0):
    """Raise PlaceholderSegmentsError when most sampled segments are stand-ins.

    Some hosts that disguise segments as pictures (VidRock's Nova, Peachify's
    Hexon Nitro) answer for most of a film with a tiny picture (a 1x1 PNG, a
    72-byte WebP) or nothing at all (404). mpv skips each, so playback raced
    ahead, reached the end and showed the timeline at 100% (a forward seek did
    it at once), or never started. Failing here lets the player move on to
    the next stream. The first segment is not sampled (its caller probes it).
    """
    count = len(seg_urls)
    if count < 2:
        return
    picks = sorted({1 + (count - 1) * k // _PLACEHOLDER_SAMPLES for k in range(_PLACEHOLDER_SAMPLES)})
    results = {}

    def _probe(idx):
        try:
            req = _remote_request(seg_urls[idx], headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read(_PLACEHOLDER_MAX_BYTES + 1)
            results[idx] = _is_placeholder_body(data)
        except urllib.error.HTTPError as e:
            if e.code in _MISSING_CODES:
                results[idx] = True
            else:
                logger.debug(f"[HLSProxy] Placeholder probe of segment {idx} skipped ({e})")
        except Exception as e:
            logger.debug(f"[HLSProxy] Placeholder probe of segment {idx} skipped ({e})")

    threads = [threading.Thread(target=_probe, args=(i,), daemon=True) for i in picks]
    for t in threads:
        t.start()
    deadline = time.monotonic() + timeout + 1.0
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    answered = dict(results)
    bad = sorted(i for i, is_stand_in in answered.items() if is_stand_in)
    if answered and len(bad) > len(answered) * _PLACEHOLDER_MAX_SHARE:
        logger.warning(f"[HLSProxy] {len(bad)} of {len(answered)} sampled segments are placeholder "
                       f"pictures or missing (segments {bad}): {str(label)[:80]}")
        raise PlaceholderSegmentsError("segments are placeholder pictures")


class HlsSession:
    """Represents a parsed HLS VOD playlist session."""

    renditions_trimmed = False

    def __init__(self, session_id: str, url: str, headers: dict = None, variant_pin: str = None):
        self.session_id = session_id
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
        self.prefetch_media = False
        self._media_locks = {}
        self._media_locks_lock = threading.Lock()
        self.default_audio_language = ""
        self.created_at = time.time()

    def fetch_and_parse(self, timeout: float = 15.0):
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

        # Check if master playlist (#EXT-X-STREAM-INF)
        if "#EXT-X-STREAM-INF" in text:
            if "#EXT-X-MEDIA:" in text and re.search(r'#EXT-X-MEDIA:[^\n\r]*TYPE=SUBTITLES', text, re.IGNORECASE):
                self.extracted_subtitles = self._extract_subtitles(text, current_url, req_headers)
                logger.info(f"[HLSProxy] Extracted {len(self.extracted_subtitles)} subtitles from master playlist")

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
                lean = _trim_master_for_fast_open(text)
                if lean:
                    text = lean
                    self.renditions_trimmed = True
                    self.prefetch_media = True
                default_audio = re.search(
                    r'#EXT-X-MEDIA:(?=[^\n]*TYPE=AUDIO)(?=[^\n]*DEFAULT=YES)[^\n]*LANGUAGE="([^"]+)"', text
                )
                self.default_audio_language = default_audio.group(1) if default_audio else ""
                disguised = self._master_segments_disguised(text, current_url, req_headers)
                needs_query = not disguised and self._master_query_required(text, current_url, req_headers)
                if needs_query:
                    logger.info("[HLSProxy] Master's query (token) is required on its playlists: routing them")
                if (self.extracted_subtitles or self.variants_corrected or self.variant_pinned
                        or self.renditions_trimmed or disguised or needs_query):
                    self.master_sanitized_text = self._strip_subtitles_from_master(text, current_url)
                    if disguised or needs_query or self.prefetch_media:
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
            req = _remote_request(variant_url, headers=req_headers)
            with urllib.request.urlopen(req, timeout=_VARIANT_PROBE_TIMEOUT) as resp:
                playlist = _read_playlist_text(resp)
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
                req = _remote_request(seg_url, headers=probe_headers)
                with urllib.request.urlopen(req, timeout=_VARIANT_PROBE_TIMEOUT) as resp:
                    sample = resp.read(1024)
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
                child = HlsSession(child_id, self.routed_media[index], headers=self.headers).fetch_and_parse(timeout=20.0)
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
        req = _remote_request(variant_url, headers=req_headers)
        with urllib.request.urlopen(req, timeout=_VARIANT_PROBE_TIMEOUT) as resp:
            playlist = _read_playlist_text(resp)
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

            # These URLs are handed to mpv's sub-add; keep local files out.
            if not str(resolved_vtt).lower().startswith(("http://", "https://")):
                continue

            subtitles.append({
                "type": "sub",
                "id": track_id,
                "url": resolved_vtt,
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
                    body, _actual = child.slice_manifest(0.0, local_port=_proxy_port)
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
    if session_id in _sessions:
        try:
            del _sessions[session_id]
        except KeyError:
            pass
    # Child sessions of a routed master (see HlsSession.media_child)
    for child_id in [k for k in list(_sessions) if k.startswith(f"{session_id}-m")]:
        _sessions.pop(child_id, None)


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


def prepare_hls_stream_async(url: str, headers: dict = None, seek_target: float = 0.0, callback = None, variant_pin: str = None):
    """
    Asynchronously prepare an HLS stream.
    If the stream is fragmented MP4 (fMP4 with #EXT-X-MAP), parses the manifest
    into memory, registers a proxy session, and yields the sliced local URL.
    Otherwise yields is_fmp4=False so normal MPV playback can proceed.
    
    callback(is_fmp4: bool, session_id: str | None, playback_url: str | None, total_duration: float | None, actual_offset: float, is_blocked: bool = False, extracted_subtitles: list | None = None)
    """
    def _worker():
        try:
            from . import api
            if api.is_provider_in_cooldown(url):
                rem = api.get_provider_cooldown_remaining(url)
                logger.warning(f"[HLSProxy] Skipping HLS stream: host is in cooldown for {rem}s: {url}")
                if callback:
                    GLib.idle_add(callback, False, None, None, None, 0.0, True, None)
                return

            session_id = new_session_id()
            session = HlsSession(session_id, url, headers=headers, variant_pin=variant_pin).fetch_and_parse(timeout=10.0)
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
            if callback:
                # Any HTTP 4xx or 5xx error means the manifest cannot be fetched; do not pass dead URL to MPV
                GLib.idle_add(callback, False, None, None, None, 0.0, True, None)
        except urllib.error.URLError as ue:
            logger.warning(f"[HLSProxy] Failed to connect to HLS stream ({ue.reason}) ({url})")
            if callback:
                # Host not found, connection refused, or network unreachable
                GLib.idle_add(callback, False, None, None, None, 0.0, True, None)
        except Exception as e:
            logger.warning(f"[HLSProxy] Failed to prepare HLS stream ({e}), falling back to direct URL")
            if callback:
                GLib.idle_add(callback, False, None, url, None, 0.0, False, None)

    threading.Thread(target=_worker, daemon=True, name="HlsPrepareWorker").start()
