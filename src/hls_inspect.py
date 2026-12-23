# hls_inspect.py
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

"""Inspecting HLS media: placeholder and image-disguised segments, a variant's real video height from its H.264 SPS, and parsing, pinning and trimming master playlists."""

import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


logger = logging.getLogger("PopcornBox.HLSProxy")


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
        # Some hosts prepend a whole picture (one: a ~140 KB JPEG).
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

    Hosts that disguise segments as pictures (one provider's server) answer for some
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


_H264_HIGH_PROFILES = {100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135}


# The segment is gone from the CDN (one provider's 1080p server: TikTok
# image CDN answers 404 for its first segment). Only counted for the first
# segment of the variant MPV plays, asked again without a range.
_MISSING_CODES = (404,)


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


def with_variant_pin(url, variant):
    """The master's URL, pinned to one of its variants (see split_variant_pin)."""
    return f"{split_variant_pin(url)[0]}#{_VARIANT_PIN_KEY}={urllib.parse.quote(variant, safe='')}"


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


def _trim_master_for_fast_open(master_text: str, audio_languages=None) -> str | None:
    """
    Keep only what playback can use, when the master names more playlists
    than FFmpeg opens quickly: the top variant (FFmpeg plays one and never
    switches quality) and, in its audio group, one rendition per language
    (the DEFAULT one, else the first listed: "Hindi (5.1)" and "Hindi" are
    the same language twice). Every language stays selectable. A master with
    3 qualities and 10 audio renditions of ~650 KB each (one proxy)
    took FFmpeg ~45 s to open; the playlists left are also served from the
    proxy, fetched in parallel (HlsSession.prefetch_routed_media).
    Masters of up to _FAST_OPEN_MAX_PLAYLISTS playlists are left alone.
    ``audio_languages``: when one rendition per language is still too many (18
    languages took 10-18 s), only these and the DEFAULT one are kept.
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
        if audio_languages and 1 + sum('URI="' in lines[i] for i in keep) > _FAST_OPEN_MAX_PLAYLISTS:
            wanted = [i for i in keep if is_default(i) or any(
                languages_match(attr(lines[i], "LANGUAGE") or attr(lines[i], "NAME"), lang)
                for lang in audio_languages)]
            keep = wanted or keep[:1]
        drop.update(i for i in in_group if i not in keep and 'URI="' in lines[i])
    if not drop:
        return None
    return "\n".join(line for i, line in enumerate(lines) if i not in drop)


def audio_languages_left_out(master_text: str, trimmed_text: str) -> list:
    """[(LANGUAGE, NAME)], one per language, of the audio in a master that its
    trimmed copy (_trim_master_for_fast_open) no longer has."""
    from .media_languages import languages_match

    def audio(text):
        found = []
        for line in text.splitlines():
            if line.startswith("#EXT-X-MEDIA:") and re.search(r"TYPE=AUDIO", line, re.IGNORECASE):
                lang, name = (re.search(key + r'="([^"]*)"', line) for key in ("LANGUAGE", "NAME"))
                found.append((lang.group(1) if lang else "", name.group(1) if name else ""))
        return [f for f in found if any(f)]

    listed = audio(trimmed_text)
    out = []
    for lang, name in audio(master_text):
        if not any((lang or name) == (k_lang or k_name) or languages_match(lang or name, k_lang or k_name)
                   for k_lang, k_name in listed):
            listed.append((lang, name))
            out.append((lang, name))
    return out


def _raise_if_mostly_unplayable(seg_urls, headers, label, timeout: float = 5.0):
    """Raise PlaceholderSegmentsError when most sampled segments are stand-ins.

    Some hosts that disguise segments as pictures (two providers'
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
