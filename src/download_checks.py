"""What a link gives when it is not the video, and what a download is missing."""

import json
import math
import os
import re
import subprocess
import xml.etree.ElementTree as ElementTree
from gettext import gettext as _
from urllib.parse import urljoin

from . import media_languages

HEAD_BYTES = 2048  # enough to tell what a link gives


class NotAVideo(RuntimeError):
    """What the link gives cannot be downloaded; asking again is no use."""


def _is_text(head):
    """Whether all of ``head`` is text: no kind of video begins that way."""
    try:
        text = head.decode("utf-8")
    except UnicodeDecodeError as e:
        if e.start < len(head) - 3 or not e.start:  # not just cut in a letter
            return False
        text = head[:e.start].decode("utf-8")
    return bool(text.strip()) and not re.search(r"[\x00-\x08\x0e-\x1f]", text)


def not_a_video(head):
    """Why what begins with ``head`` is no video, or None. Hosts answer with
    a page or a message, and status 200, when a link is not good any more."""
    if _is_text(head):
        return _("the site sent a web page or a message instead of the video")
    if head.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8")):
        return _("the site sent a picture instead of the video")
    return None


def _iso_seconds(text):
    """Seconds of a duration such as PT1H39M29.9S."""
    found = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?)?", text or "")
    return sum(float(v or 0) * f for v, f in zip(found.groups(), (86400, 3600, 60, 1))) if found else 0.0


def dash_length(manifest):
    """Seconds of the video of a DASH manifest, 0.0 when it does not say."""
    if "<ContentProtection" in manifest or ":ContentProtection" in manifest:
        raise NotAVideo(_("this video is copy protected (DRM)"))
    if re.search(r"<MPD[^>]*\stype=[\"']dynamic", manifest):
        raise NotAVideo(_("this is a live stream"))
    found = re.search(r"mediaPresentationDuration=[\"']([^\"']+)", manifest)
    return _iso_seconds(found[1]) if found else 0.0


def _say_how_many(period, space, length):
    """List the segments that are only numbered: ffmpeg asks for one more than
    there are then, and that looked like a part that is missing."""
    for template in list(period.iter(space + "SegmentTemplate")):
        try:
            each, scale = int(template.get("duration")), int(template.get("timescale") or 1)
        except (TypeError, ValueError):
            continue
        if length > 0 and each > 0 and scale > 0 and template.find(space + "SegmentTimeline") is None:
            # A last one of a few hundredths is a rounding.
            count = max(1, math.ceil((length - 0.25) * scale / each))
            timeline = ElementTree.SubElement(template, space + "SegmentTimeline")
            ElementTree.SubElement(timeline, space + "S", {"t": "0", "d": str(each), "r": str(count - 1)})
            del template.attrib["duration"]


def dash_of_one_quality(manifest, url):
    """The manifest with the best picture only, and the best sound in the
    language the user likes: ffmpeg takes any language, and opens all there
    are before it starts (20 s for 48 of them). As it was when not understood."""
    try:
        root = ElementTree.fromstring(manifest.lstrip("\ufeff \r\n\t").encode())
    except (ElementTree.ParseError, ValueError):
        return manifest
    space = root.tag.partition("}")[0] + "}" if root.tag.startswith("{") else ""
    ranks = media_languages._build_language_rank_sets([*media_languages._parse_preferred_audio_languages(), "en"])

    def number(rep, group, name):
        found = re.match(r"\d+", rep.get(name) or group.get(name) or "")
        return int(found[0]) if found else 0

    def kind(group):
        reps = group.findall(space + "Representation")
        says = " ".join(str(e.get(a)) for e in (group, *reps[:1]) for a in ("contentType", "mimeType"))
        return next((k for k in ("video", "audio") if k in says), None)

    def liked(group):
        place = media_languages._match_subtitle_language({"lang": group.get("lang")}, ranks)
        return -place if place >= 0 else -len(ranks)

    for period in root.findall(space + "Period"):
        best = {}
        groups = period.findall(space + "AdaptationSet")
        for group in groups:
            if any("trickmode" in (e.get("schemeIdUri") or "") for e in group):
                continue  # pictures for winding
            for rep in group.findall(space + "Representation"):
                worth = (liked(group) if kind(group) == "audio" else number(rep, group, "height"),
                         number(rep, group, "bandwidth"))
                if kind(group) and worth > best.get(kind(group), ((-999, 0),))[0]:
                    best[kind(group)] = (worth, group, rep)
        if "video" not in best:
            return manifest
        for group in groups:
            kept = [rep for _w, g, rep in best.values() if g is group]
            if not kept:
                period.remove(group)
                continue
            for rep in group.findall(space + "Representation"):
                if rep not in kept:
                    group.remove(rep)
        _say_how_many(period, space, _iso_seconds(period.get("duration") or root.get("mediaPresentationDuration")))
    base = root.find(space + "BaseURL")
    if base is None:
        base = ElementTree.Element(space + "BaseURL")
        root.insert(0, base)
    base.text = urljoin(url, (base.text or "").strip() or ".")
    if space:
        ElementTree.register_namespace("", space[1:-1])
    return ElementTree.tostring(root, encoding="unicode", xml_declaration=True)


def _last_packets(path, about):
    """``about``, or earlier when the last pictures or sounds end before it:
    the length of an unfinished file counts some that are not there."""
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-read_intervals", f"{max(0.0, about - 15):.3f}%{about + 5:.3f}", "-show_entries",
             "packet=codec_type,pts_time,duration_time", "-of", "json", path], stderr=subprocess.DEVNULL, timeout=30)
        ends = {}
        for p in json.loads(out).get("packets") or []:
            if p.get("codec_type") in ("video", "audio") and "pts_time" in p:
                end = float(p["pts_time"]) + float(p.get("duration_time") or 0)
                ends[p["codec_type"]] = max(end, ends.get(p["codec_type"], 0.0))
    except (OSError, subprocess.SubprocessError, ValueError):
        return about
    return min([about, *ends.values()])


def complete_until(path):
    """The second up to which an unfinished file has both picture and sound,
    0.0 when that cannot be told: one of them is often written further."""
    if not os.path.isfile(path) or not os.path.getsize(path):
        return 0.0
    try:
        found = json.loads(subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,start_time,duration:stream_tags=DURATION", "-of", "json", path],
            stderr=subprocess.DEVNULL, timeout=20))
        whole = float(found["format"]["duration"])
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return 0.0
    ends = [whole]
    for s in found.get("streams") or []:
        if s.get("codec_type") in ("video", "audio"):
            try:
                ends.append(float(s["duration"]) + max(0.0, float(s.get("start_time") or 0)))
            except (KeyError, ValueError):
                h, m, sec = ((s.get("tags") or {}).get("DURATION") or "0:0:0").split(":")
                ends.append(int(h) * 3600 + int(m) * 60 + float(sec) or whole)
    return _last_packets(path, max(0.0, min(ends)))


def _packets(path, interval):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-read_intervals", interval, "-show_data_hash", "md5", "-show_entries",
         "packet=codec_type,pts_time,dts_time,flags,data_hash", "-of", "json", path],
        stderr=subprocess.DEVNULL, timeout=60)
    found = [p for p in json.loads(out).get("packets") or [] if "data_hash" in p and "dts_time" in p]
    return ([p for p in found if p.get("codec_type") == "video"], [p for p in found if p.get("codec_type") == "audio"])


def where_to_join(path, later, about, around=40):
    """(second of ``path``, second of ``later``) at which both have the same
    picture, and ``later`` has its sound too: with the sound in a playlist of
    its own it begins later than the picture. The place nearest to ``about``,
    None when there is none. The pictures are compared, the times in a
    playlist are not exact: joined by them, a second was lost."""
    try:
        pictures, sounds = _packets(later, "%+30")
        there = _packets(path, f"{max(0.0, about - around):.3f}%{about + around:.3f}")[0]
        begins = float(sounds[0]["dts_time"]) if sounds else float("-inf")
        hashes = [p["data_hash"] for p in there]
        for n, p in enumerate(pictures):
            if "K" not in p.get("flags", "") or float(p["dts_time"]) < begins - 0.1:
                continue
            first = [q["data_hash"] for q in pictures[n:n + 8]]
            # Near the end of the file fewer of them can be compared.
            found = [float(there[i]["dts_time"]) for i in range(len(there)) if hashes[i:i + 8] == first[:len(hashes) - i]]
            if found:
                return min(found, key=lambda t: abs(t - about)), float(p.get("pts_time", p["dts_time"]))
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


_LOST_PIECE = (b"too many times, skipping", b"Failed to open fragment")


def lost_a_piece(log):
    """Whether ffmpeg left out a part it could not get: it goes on then, and
    ends as if all was well."""
    log.seek(0, os.SEEK_END)
    log.seek(max(0, log.tell() - 200_000))
    text = log.read()
    return any(t in text for t in _LOST_PIECE)
