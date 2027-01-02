# clips.py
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


"""Cutting a clip out of a video, saved in Downloads.

Nothing is encoded again: it takes seconds and the quality stays. A copied
video can only begin at a keyframe, so what lies between that and the chosen
start is kept in the file, marked not to be shown. MP4 has such a mark (the
edit list), Matroska has not.

An HLS stream can only be entered at the keyframe after a time, which would
lose the beginning. A piece that is wider than the clip is copied first, with
the times of the stream, and the clip is cut from that.

Also a whole audio track or subtitle, as a file of its own ("kind" in the clip).

A clip has a download record with a "clip" entry: what to cut, from where. It
is no copy of the film: nothing may play or resume it in the film's place."""

import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time

from gettext import gettext as _

from gi.repository import GLib

from . import database, doh, hls_proxy, http_downloader, live_recorder

logger = logging.getLogger(__name__)

SHORTEST = 0.5
# Copied before and after a clip from HLS: more than a keyframe interval.
LEAD_SECONDS = 20.0
TAIL_SECONDS = 3.0
# Nothing written for that long: the source is gone.
STALL_SECONDS = 90
PROBE_SECONDS = 60
_PARTIAL = (".part", ".part.merged")


class ClipError(Exception):
    pass


class _Refused(ClipError):
    """The container does not take a codec."""


class _Stopped(Exception):
    pass


def file_name(title, start, end):
    name = re.sub(r'[\\/*?:"<>|\x00-\x1f]', "", str(title or "")).strip()[:80].strip()
    times = "-".join(live_recorder.clock(t).replace(":", ".") for t in (start, end))
    return f"{name or 'clip'} {times}.mp4"


# ffmpeg's format and codec for a track that is saved, by the track's codec.
_AUDIO = {"aac": (".m4a", "mp4"), "mp3": (".mp3", "mp3")}
_ANY_AUDIO = (".mka", "matroska")
_SUBTITLES = {"ass": (".ass", "ass", "copy"), "ssa": (".ass", "ass", "copy"),
              "webvtt": (".vtt", "webvtt", "webvtt"), "subrip": (".srt", "srt", "srt"),
              "mov_text": (".srt", "srt", "srt"), "text": (".srt", "srt", "srt"),
              "hdmv_pgs_subtitle": (".sup", "sup", "copy")}
_ANY_SUBTITLE = (".mks", "matroska", "copy")


def _track_extension(clip):
    if clip["kind"] == "audio":
        return _AUDIO.get(clip.get("codec"), _ANY_AUDIO)[0]
    ext = os.path.splitext(str(clip["url"]).split("?", 1)[0])[1].lower() if clip.get("file") else ""
    if ext == ".webvtt" or hls_proxy.is_hls_stream(clip["url"]) and clip.get("file"):
        return ".vtt"
    if ext in (".srt", ".vtt", ".ass", ".ssa", ".sub", ".sup"):
        return ext
    return _SUBTITLES.get(clip.get("codec"), _ANY_SUBTITLE)[0]


def _free_path(name):
    """A path no file or download has, in any container: deleting a download
    also deletes its .mkv/.mp4 twin."""
    folder = http_downloader.get_downloads_dir()
    taken = {v for d in database.get_downloads() for v in http_downloader.path_variants(d.get("file_path"))}
    base, ext = os.path.splitext(name)
    number = 1
    while True:
        path = os.path.join(folder, base + (f" ({number})" if number > 1 else "") + ext)
        if not any(v in taken or os.path.exists(v) for v in http_downloader.path_variants(path)):
            return path
        number += 1


def start(clip, title, window=None):
    """Cut ``clip`` in the background. Returns the download's key.

    clip: start, end, to_end (of the film), url (or path), headers, hls, pin (the HLS variant),
    video {index, width, height, codec}, audio {index, lang} or None, audio_url
    for sound that is a file of its own, item_id and media_type of the film.
    A whole track: kind "audio" or "subtitle", codec; for a subtitle also
    its number in the film, or file when the url is the subtitle itself."""
    name = file_name(title, clip["start"], clip["end"])
    if clip.get("kind"):
        name = (re.sub(r'[\\/*?:"<>|\x00-\x1f]', "", str(title or "")).strip()[:120].strip() or clip["kind"]) + _track_extension(clip)
    path = _free_path(name)
    key = f"clip_{time.time_ns():x}"
    database.add_download(key, title, is_http=True, url=clip["url"], file_path=path,
                          status="downloading", clip=clip)
    _run_in_background(key, clip, path, title, window)
    return key


def cut_again(record, window=None):
    """After a failure or an interruption."""
    if not http_downloader._is_active(record["info_hash"]):
        database.update_http_download_status(record["info_hash"], status="downloading")
        _run_in_background(record["info_hash"], record["clip"], record["file_path"], record.get("name"), window)
    return True


def _run_in_background(key, clip, path, title, window):
    task = {
        "abort_event": threading.Event(), "url": clip["url"], "file_path": path, "downloaded": 0,
        "total_length": 0, "progress": 0.0, "speed": 0.0, "status": "downloading", "error": None, "name": title,
    }
    task["thread"] = threading.Thread(target=_work, args=(key, task, clip, path, title, window),
                                      name=f"Clip-{key}", daemon=True)
    with http_downloader._downloads_lock:
        task["before"] = (http_downloader._active_downloads.get(key) or {}).get("thread")
        http_downloader._active_downloads[key] = task
    task["thread"].start()


def _work(key, task, clip, path, title, window):
    message = None
    if task["before"]:
        task["before"].join(timeout=20)  # it writes the same files
    try:
        done = _cut(task, clip, path)
        if not http_downloader._is_current_task(key, task):
            os.remove(done)  # deleted meanwhile
            return
        final = path if done == path + ".part" else os.path.splitext(path)[0] + ".mkv"
        http_downloader._finalize_http_download(key, task, done, final, os.path.basename(final), None)
        message = {"audio": _("Audio saved in Downloads: {name}"),
                   "subtitle": _("Subtitle saved in Downloads: {name}"),
                   }.get(clip.get("kind"), _("Clip saved in Downloads: {name}")).format(name=title)
    except _Stopped:
        if http_downloader._is_current_task(key, task) and not task.get("exiting"):
            task["status"] = "paused"
            database.update_http_download_status(key, status="paused")
    except Exception as e:
        logger.error("Cutting a clip failed: %s", e)
        if http_downloader._is_current_task(key, task):
            task.update(status="failed", error=str(e))
            database.update_http_download_status(key, status="failed")
            message = {"audio": _("The audio could not be saved: {error}"),
                       "subtitle": _("The subtitle could not be saved: {error}"),
                       }.get(clip.get("kind"), _("The clip could not be saved: {error}")).format(error=e)
    finally:
        with http_downloader._downloads_lock:
            now = http_downloader._active_downloads.get(key)
        if now is None or now is task:
            _remove_partial(path)
    if message and window is not None:
        GLib.idle_add(lambda: window._show_toast(message, timeout=6) and False)


def _remove_partial(path):
    for variant in http_downloader.path_variants(path):
        for suffix in _PARTIAL:
            try:
                os.remove(variant + suffix)
            except OSError:
                pass


_thumbnail_lock = threading.Lock()


def thumbnail_path(key):
    from .movie_widget import IMAGE_CACHE_DIR
    return os.path.join(IMAGE_CACHE_DIR, f"{key}.jpg")


def thumbnail(key, path):
    """A picture out of the clip at ``path`` (made once), or None. Takes a
    moment: not for the main thread."""
    target = thumbnail_path(key)
    with _thumbnail_lock:  # one at a time, for a page full of clips
        if os.path.isfile(target):
            return target
        os.makedirs(os.path.dirname(target), exist_ok=True)
        begin = min(60.0, http_downloader._probe_media_duration(path) / 3)
        try:
            # The one most like its neighbours out of 50: no black, no fade.
            subprocess.run(["ffmpeg", "-y", "-nostdin", "-v", "error", "-ss", f"{begin:.2f}", "-i", path,
                            "-an", "-sn", "-vf", "thumbnail=50,scale=384:-2", "-frames:v", "1", "-f", "image2",
                            "-c:v", "mjpeg", "-q:v", "4", "-pix_fmt", "yuvj420p", target + ".tmp"],
                           timeout=30, stderr=subprocess.DEVNULL, check=True)
            os.replace(target + ".tmp", target)
        except (OSError, subprocess.SubprocessError) as e:
            logger.debug("No picture of a clip: %s", type(e).__name__)
            return None
    return target


def forget_thumbnail(key):
    try:
        os.remove(thumbnail_path(key))
    except OSError:
        pass


def _is_link(url):
    return str(url).startswith(("http://", "https://"))


def _input(url, headers, hls):
    """ffmpeg's options for reading ``url``, without the -i."""
    if not _is_link(url):
        if not os.path.isfile(url):
            raise ClipError(_("the video file is gone"))
        return []
    args = ["-protocol_whitelist", "file,http,https,httpproxy,tcp,tls,crypto"]
    lines = "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items() if v and k.lower() != "range")
    if lines:
        args += ["-headers", lines]
    if hls:
        return ["-allowed_extensions", "ALL", *http_downloader._ffmpeg_hls_demuxer_flags("ffmpeg"), *args,
                # A playlist whose link does not say so has to be named.
                *([] if re.search(r"\.(m3u8?|mp4|m4[avs]|mkv|mka|webm|mov|ts|aac|mp3)$", url.split("?", 1)[0].lower())
                  else ["-f", "hls"])]
    return [*args, "-reconnect", "1", "-reconnect_on_network_error", "1", "-reconnect_delay_max", "10"]


def _open_hls(clip):
    """(link ffmpeg reads, session to close) for an HLS stream."""
    from . import media_languages
    sid = hls_proxy.new_session_id()
    headers = {k: v for k, v in (clip.get("headers") or {}).items() if v}
    try:
        session = hls_proxy.HlsSession(
            sid, clip["url"], headers=headers, variant_pin=clip.get("pin"),
            audio_languages=[*media_languages._parse_preferred_audio_languages(),
                             (clip.get("audio") or {}).get("lang") or "en", "en"],
        ).fetch_and_parse(timeout=15.0)
    except Exception as e:
        logger.debug("Clip: reading the stream directly: %s", e)
        return clip["url"], None
    if session.is_master_proxy:
        hls_proxy._sessions[sid] = session
        return hls_proxy.get_master_proxy_url(sid), sid
    if (session.is_fmp4 or session.is_segment_proxy) and session.segments:
        hls_proxy._sessions[sid] = session
        return hls_proxy.get_sliced_url(sid, offset=0.0), sid
    return session.url or clip["url"], None


def pick_tracks(streams, clip):
    """ffmpeg's -map for the picture and sound that were playing, out of the
    many qualities an HLS stream lists."""
    video, audio = clip.get("video") or {}, clip.get("audio")
    videos = [s for s in streams if s.get("codec_type") == "video"]
    if not videos:
        raise ClipError(_("no picture found"))

    def rate(s):
        return int((s.get("tags") or {}).get("variant_bitrate") or 0)

    height = video.get("height") or 0
    best = min(videos, key=lambda s: (abs((s.get("height") or 0) - height) if height else 0,
                                      -(s.get("height") or 0), -rate(s)))
    maps = [f"0:{best['index']}"]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    if audio and audios and not clip.get("audio_url"):
        lang = audio.get("lang")
        same = [s for s in audios if lang and (s.get("tags") or {}).get("language") == lang]
        index = audio.get("index") or 0
        listed = audios[index] if index < len(audios) else audios[0]
        chosen = listed if not same or listed in same else same[0]
        maps.append(f"0:{chosen['index']}")
    return maps


def _probe(task, url, args):
    """The streams ffmpeg finds in ``url``."""
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(["ffprobe", "-v", "error", *args, "-show_streams", "-of", "json", url],
                                stdout=out, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=_env())
        end = time.monotonic() + PROBE_SECONDS
        try:
            while proc.poll() is None:
                if task["abort_event"].wait(0.1):
                    raise _Stopped()
                if time.monotonic() > end:
                    raise ClipError(_("the video could not be read"))
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        out.seek(0)
        return (json.loads(out.read() or b"{}") or {}).get("streams") or []


def _env():
    return {**os.environ, **doh.get_doh_env()}


def _cut(task, clip, path):
    """Returns the finished file, still under its temporary name."""
    if clip.get("kind") == "audio":
        return _save_audio(task, clip, path + ".part")
    if clip.get("kind") == "subtitle":
        return _save_subtitle(task, clip, path + ".part")
    begin, length = float(clip["start"]), float(clip["end"]) - float(clip["start"])
    headers, part = clip.get("headers"), path + ".part"
    audio_url = clip.get("audio_url") if clip.get("audio") else None
    if not (clip.get("hls") or (audio_url and hls_proxy.is_hls_stream(audio_url))):
        audio = clip.get("audio")
        maps = [f"0:V:{(clip.get('video') or {}).get('index') or 0}"]
        sources = [*_input(clip["url"], headers, False), "-ss", f"{begin:.3f}", "-i", clip["url"]]
        if audio_url:
            sources += [*_input(audio_url, headers, False), "-ss", f"{begin:.3f}", "-i", audio_url]
            maps.append("1:a:0")
        elif audio:
            maps.append(f"0:a:{audio.get('index') or 0}")
        return _write(task, clip, sources, maps, length, path, 0.0)

    link, session = (_open_hls(clip) if clip.get("hls") else (clip["url"], None))
    try:
        args = _input(link, headers, bool(clip.get("hls")))
        maps = pick_tracks(_probe(task, link, args), clip)
        lead = max(0.0, begin - LEAD_SECONDS)
        window = ["-ss", f"{lead:.3f}", "-t", f"{begin - lead + length + TAIL_SECONDS:.3f}"]
        sources = [*args, *window, "-i", link]
        if audio_url:
            sources += [*_input(audio_url, headers, hls_proxy.is_hls_stream(audio_url)), *window, "-i", audio_url]
            maps.append("1:a:0")
        piece = part + ".merged"
        _ffmpeg(task, ["-copyts", "-start_at_zero", *sources, *_maps(maps), "-c", "copy", "-f", "matroska", piece],
                piece, lambda t: (t - lead) / max(1.0, begin - lead + length) * 0.95)
    finally:
        if session:
            hls_proxy.close_session(session)
    maps = ["0:v:0"] + (["0:a:0"] if len(maps) > 1 else [])
    return _write(task, clip, ["-seek_timestamp", "1", "-ss", f"{begin:.3f}", "-i", piece], maps, length, path, 0.95)


def _segment_sound(session, index):
    """A fingerprint of the sound in one segment, or None."""
    try:
        return subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0", "-map", "0:a", "-c", "copy", "-f", "md5", "-"],
            input=session.read_segment(index, tries=2), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=30, check=True).stdout.strip() or None
    except Exception:
        return None


def _open_sound(clip):
    """The session of a stream with picture and sound in the same segments,
    to read the sound from: from the smallest picture that has the very same
    sound, several segments at once. None for any other stream."""
    from . import media_languages

    def session(pin):
        return hls_proxy.HlsSession(
            hls_proxy.new_session_id(), clip["url"], variant_pin=pin,
            headers={k: v for k, v in (clip.get("headers") or {}).items() if v},
            audio_languages=[*media_languages._parse_preferred_audio_languages(), "en"]).fetch_and_parse(timeout=15.0)

    def simple(s):
        return bool(s.segments) and not (s.is_master_proxy or s.is_fmp4 or s.is_encrypted())
    try:
        chosen = session(clip.get("pin"))
        if not simple(chosen):
            return None
        smallest = chosen.qualities[-1] if chosen.qualities else None
        if smallest and smallest[0] < chosen.playing_height:
            other, middle = session(smallest[1]), len(chosen.segments) // 2
            if simple(other) and len(other.segments) == len(chosen.segments):
                sound = _segment_sound(chosen, middle)
                if sound and sound == _segment_sound(other, middle):
                    chosen = other
    except Exception as e:
        logger.debug("Sound is read the ordinary way: %s", type(e).__name__)
        return None
    chosen.read_ahead()
    hls_proxy._sessions[chosen.session_id] = chosen
    return chosen


def _save_audio(task, clip, target):
    """The whole sound, as it is in the film."""
    length, session, ahead = float(clip["end"]), None, None
    url, hls = (clip["audio_url"], None) if clip.get("audio_url") else (clip["url"], clip.get("hls"))
    try:
        if clip.get("audio_url"):
            args, track = _input(url, clip.get("headers"), hls_proxy.is_hls_stream(url)), "0:a:0"
        elif hls:
            ahead = _open_sound(clip)
            if ahead:
                url, session = hls_proxy.get_sliced_url(ahead.session_id, offset=0.0), ahead.session_id
            else:
                url, session = _open_hls(clip)
            args = _input(url, clip.get("headers"), True)
            maps = pick_tracks(_probe(task, url, args), clip)
            if len(maps) < 2:
                raise ClipError(_("no sound found"))
            track = maps[1]
        else:
            args, track = _input(url, clip.get("headers"), False), f"0:a:{(clip.get('audio') or {}).get('index') or 0}"
        _ffmpeg(task, [*args, "-i", url, "-map", track, "-map_chapters", "-1", "-c", "copy",
                       "-f", _AUDIO.get(clip.get("codec"), _ANY_AUDIO)[1], target], target, lambda t: t / length)
    finally:
        if ahead:
            ahead.stop_ahead()
        if session:
            hls_proxy.close_session(session)
    if ahead and ahead.segment_lost:
        raise ClipError(_("the video stopped coming"))  # ffmpeg leaves a hole
    # A connection that ends early is no error for ffmpeg.
    if http_downloader._probe_media_duration(target) < length * 0.95 - 10:
        raise ClipError(_("the video stopped coming"))
    return target


def _save_subtitle(task, clip, target):
    url, headers = clip["url"], clip.get("headers")
    if clip.get("file"):
        from . import subtitle_files, subtitle_sidecars
        if _is_link(url) and subtitle_files.is_playlist(url):
            data = subtitle_sidecars._fetch_parts(url, headers)
        else:
            path = subtitle_files.local_copy(url, headers) if _is_link(url) else url
            if not os.path.isfile(path):
                raise ClipError(_("the subtitle file is gone"))
            with open(path, "rb") as f:
                data = f.read()
        with open(target, "wb") as f:
            f.write(data)
        return target
    # Its lines are all over the film. The picture is read along: it tells how far that is, and whether the end was reached.
    length, reached = float(clip["end"]), [0.0]
    _ext, form, codec = _SUBTITLES.get(clip.get("codec"), _ANY_SUBTITLE)
    with tempfile.NamedTemporaryFile(prefix="popcornbox-times-") as times:
        def progress(_seconds):
            # ffmpeg itself tells the time of the last line it wrote. Here:
            # "#tb 0: 1/1000", then "0, <time>, <time shown>, ..." for a frame.
            times.seek(0)
            unit = re.search(rb"#tb 0: (\d+)/(\d+)", times.read(1000))
            times.seek(max(0, os.path.getsize(times.name) - 1000))
            frames = re.findall(rb"^0, *-?\d+, *(\d+),", times.read(), re.M)
            if unit and frames:
                reached[0] = max(reached[0], int(frames[-1]) * int(unit[1]) / int(unit[2]))
            return reached[0] / length
        _ffmpeg(task, [*_input(url, headers, False), "-i", url,
                       "-map", f"0:s:{clip['subtitle']}", "-c", codec, "-f", form, target,
                       "-map", f"0:V:{(clip.get('video') or {}).get('index') or 0}", "-c", "copy",
                       "-f", "framecrc", times.name], target, progress)
    if reached[0] < length * 0.95 - 10:
        raise ClipError(_("the video stopped coming"))
    if not os.path.getsize(target):
        raise ClipError(_("there is no text in it"))
    return target


def _maps(maps):
    return [a for m in maps for a in ("-map", m)]


def _write(task, clip, sources, maps, length, path, done):
    """The clip itself: as MP4, with new sound if MP4 does not take the old
    one, and as Matroska when it does not take the picture either."""
    common = [*sources, "-t", f"{length:.3f}", *_maps(maps), "-map_chapters", "-1", "-strict", "-2", "-c", "copy"]
    if (clip.get("video") or {}).get("codec") == "hevc":
        mp4 = ["-tag:v", "hvc1", "-movflags", "+faststart", "-f", "mp4"]
    else:
        mp4 = ["-movflags", "+faststart", "-f", "mp4"]
    twin = os.path.splitext(path)[0] + ".mkv.part"
    ways = [(mp4, path + ".part"), (["-c:a", "aac", "-b:a", "256k", *mp4], path + ".part"),
            (["-f", "matroska"], twin)]
    for number, (options, target) in enumerate(ways, 1):
        try:
            _ffmpeg(task, [*common, *options, target], target, lambda t: done + (1 - done) * t / length)
        except _Refused:
            if number == len(ways):
                raise
            continue
        written = http_downloader._probe_media_duration(target)
        # The end of the film is often some seconds before the length it tells.
        if written < (SHORTEST / 2 if clip.get("to_end") else length * 0.9 - 2):
            raise ClipError(_("the video stopped coming"))
        return target


def _ffmpeg(task, args, target, progress):
    """Run ffmpeg; progress(seconds written) is the share that is done."""
    if task["abort_event"].is_set():
        raise _Stopped()
    seconds = [0]
    with tempfile.TemporaryFile() as errors:
        # Tied to the app: ends with it.
        proc = subprocess.Popen(
            [*live_recorder._TIED_TO_APP, "ffmpeg", "-y", "-nostdin", "-v", "error", "-nostats",
             "-progress", "pipe:1", *args],
            stdout=subprocess.PIPE, stderr=errors, stdin=subprocess.DEVNULL, env=_env())
        reader = threading.Thread(target=http_downloader._parse_ffmpeg_progress, daemon=True,
                                  args=(proc.stdout, lambda us: seconds.__setitem__(0, us / 1_000_000)))
        reader.start()
        before, changed = None, time.monotonic()
        try:
            while proc.poll() is None:
                if task["abort_event"].wait(0.3):
                    raise _Stopped()
                now = os.path.getsize(target) if os.path.exists(target) else 0
                done = progress(seconds[0])
                if (now, done) != before:
                    before, changed = (now, done), time.monotonic()
                    task["downloaded"] = now
                elif time.monotonic() - changed > STALL_SECONDS:
                    raise ClipError(_("the video stopped coming"))
                task["progress"] = max(task["progress"], min(0.99, done))
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            reader.join(timeout=1.0)
            proc.stdout.close()
        progress(seconds[0])
        if proc.returncode:
            errors.seek(0)
            text = errors.read().decode("utf-8", "replace").strip()
            logger.warning("ffmpeg: %s", text[-600:])
            if "Could not write header" in text:
                raise _Refused(_("the format is not supported"))
            raise ClipError(_("the video could not be read"))
