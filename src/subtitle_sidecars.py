# subtitle_sidecars.py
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


"""Subtitles saved next to a downloaded video, as "<video>.<language>.srt".

They are fetched when the download starts, one in each of the user's
languages, and shown when the file is played, also without a connection."""

import logging
import os
import re
import subprocess
import tempfile
import threading

from . import api, api_subtitles, database, media_languages, subtitle_files

logger = logging.getLogger("PopcornBox.SubtitleSidecars")

_EXTENSIONS = (".srt", ".vtt", ".ass")
_VIDEOS = (".mkv", ".mp4", ".avi", ".webm", ".mov", ".ts", ".m4v")
# Files tried for one language: a host may be gone, or answer with a web page.
TRIES = 3


def _stem(video):
    video = str(video)
    return os.path.splitext(video[:-len(".part")] if video.endswith(".part") else video)[0]


def language_of(path):
    """The language code in a subtitle's file name, or None."""
    match = re.search(r"\.([a-z]{2,3})(?:-[a-z0-9]{2,8})?\.(?:srt|vtt|ass)$", os.path.basename(str(path)).lower())
    if not match or not (match[1] == "und" or match[1] in media_languages.SUBTITLE_LANGUAGE_MAP
                         or match[1] in media_languages.SUBTITLE_LANGUAGE_NAMES):
        return None
    return match[1]


def files_for(video):
    """[(path, language)] of the subtitles saved for ``video``, and only those:
    another film's name can begin the same way."""
    folder, name = os.path.split(_stem(video))
    found = []
    try:
        listed = sorted(os.listdir(folder))
    except OSError:
        return found
    for entry in listed:
        lang = language_of(entry) if entry.startswith(name + ".") else None
        if lang and re.fullmatch(r"\.[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?", os.path.splitext(entry)[0][len(name):]):
            found.append((os.path.join(folder, entry), lang))
    return found


def best_for(video):
    """The saved subtitle in the language the user likes best, or None."""
    ranks = media_languages._build_language_rank_sets(api._parse_preferred_languages())
    found = files_for(video)

    def rank(item):
        place = media_languages._match_subtitle_language({"lang": item[1]}, ranks)
        return place if place >= 0 else len(ranks)
    return min(found, key=rank)[0] if found else None


def in_downloads(path):
    """Whether ``path`` is one of the stream downloads."""
    from . import http_downloader
    return bool(path) and os.path.dirname(str(path)) == http_downloader.get_downloads_dir()


def of_another_video(subtitle, video):
    """A season in one folder: whether the subtitle is another episode's."""
    folder = os.path.dirname(subtitle)
    try:
        others = [e for e in os.listdir(folder) if e.lower().endswith(_VIDEOS)]
    except OSError:
        return False
    name = os.path.basename(subtitle)
    return not name.startswith(os.path.basename(_stem(video)) + ".") and any(
        name.startswith(os.path.splitext(e)[0] + ".") for e in others)


def remove_for(video):
    for path, _lang in files_for(video):
        try:
            os.remove(path)
        except OSError as e:
            logger.warning("Could not delete a subtitle: %s", e)


def _kind(data):
    """The extension for what is in a subtitle file; None for anything else,
    such as a web page saying that the file is gone."""
    text = data.replace(b"\0", b"")
    if b"[Script Info]" in text[:2000]:
        return ".ass"
    if b"-->" not in text:
        return None
    return ".vtt" if b"WEBVTT" in text[:50] else ".srt"


def _fetch(subtitle, headers):
    url = subtitle["url"]
    if subtitle_files.is_playlist(url):
        return _fetch_parts(url, headers)
    if not headers:
        return api_subtitles._fetch_subtitle_bytes(url)
    with open(subtitle_files.local_copy(url, headers), "rb") as f:
        return f.read()


def _fetch_parts(url, headers):
    """A subtitle in several parts, as one."""
    from . import clips
    if not api._is_remote_http_url(url):
        raise ValueError("not a web address")
    with tempfile.TemporaryDirectory(prefix="popcornbox-subtitle-") as folder:
        path = os.path.join(folder, "all.vtt")
        subprocess.run(["ffmpeg", "-y", "-nostdin", "-v", "error", *clips._input(url, headers, True), "-i", url,
                        "-map", "0:s:0", "-f", "webvtt", path],
                       timeout=300, check=True, stderr=subprocess.DEVNULL, env=clips._env())
        with open(path, "rb") as f:
            return f.read()


def _wanted(own, item_id, media_type, season, episode, title, have):
    """{language code: [subtitles, best first]} that are not there yet."""
    languages = api._parse_preferred_languages()
    ranks = media_languages._build_language_rank_sets(languages)
    there = {media_languages._match_subtitle_language({"lang": lang}, ranks) for _path, lang in have}
    if {media_languages._match_subtitle_language({"lang": lang}, ranks) for lang in languages} <= there:
        return {}
    title = re.sub(r"\s+S\d+E\d+$", "", str(title or "")) if not str(item_id or "").startswith("tt") else None
    found = []
    if item_id or title:
        # Without the stream's own: what is found is kept for the title, and
        # their links are only good for this stream.
        found = api.get_subtitles(item_id, media_type or "movie", season, episode, title=title) or []
    found = [*media_languages._filter_subtitles_by_language(own, ranks), *found]
    wanted, seen = {}, set()
    for subtitle in found:
        place = media_languages._match_subtitle_language(subtitle, ranks)
        if place < 0 or place in there or not subtitle.get("url") or subtitle["url"] in seen:
            continue
        seen.add(subtitle["url"])
        code = languages[place].split("-")[0].split("_")[0]
        wanted.setdefault(code if re.fullmatch("[a-z]{2,3}", code) else "und", []).append(subtitle)
    if not wanted and not have and own:
        # In no language the user asked for, but it is the stream's own.
        code = str(own[0].get("lang") or "").lower().split("-")[0]
        wanted["und" if language_of(f"x.{code}.srt") is None else code] = own[:TRIES]
    return wanted


def save(video, own=(), headers=None, item_id=None, media_type=None, season=None, episode=None, title=None,
         avoid=(), still_wanted=lambda: True):
    """Fetch and save the subtitles of ``video`` (takes a while). ``own``: those
    the stream came with. ``avoid``: paths that are other files of a torrent.
    Returns the paths written."""
    # Copies: a playlist's are still being looked up (hls_proxy).
    own = [dict(s) for s in own or () if isinstance(s, dict) and s.get("url")]
    own_urls = {s["url"] for s in own}
    written = []
    for lang, subtitles in _wanted(own, item_id, media_type, season, episode, title, files_for(video)).items():
        for subtitle in subtitles[:TRIES]:
            try:
                data = _fetch(subtitle, headers if subtitle["url"] in own_urls else None)
                ext = _kind(data)
                if ext is None:
                    raise ValueError("not a subtitle file")
            except Exception as e:
                logger.info("A %s subtitle could not be fetched: %s", lang, type(e).__name__)
                continue
            path = f"{_stem(video)}.{lang}{ext}"
            if path in avoid or os.path.exists(path):
                break
            if not still_wanted():
                return written
            os.makedirs(os.path.dirname(path), exist_ok=True)  # a torrent's, before its first bytes
            part = path + ".part"
            with open(part, "wb") as f:
                f.write(data)
            os.replace(part, path)
            written.append(path)
            break
    logger.info("%d subtitle(s) saved with %s", len(written), os.path.basename(str(video)))
    return written


def save_for_torrent(engine):
    """The path of the video whose subtitles are being saved, or None: not for
    a torrent that was only streamed, nor while it is at another file than the
    one that was downloaded."""
    record = next((d for d in database.get_downloads() if d.get("info_hash") == engine.info_hash), None)
    target = engine.target
    if not record or not record.get("is_download_only") or not target:
        return None
    if record.get("file_index") is None:
        same = (record.get("season"), record.get("episode")) == (engine.season, engine.episode)
    else:
        same = int(record["file_index"]) == target["index"]
    if not same:
        return None
    path = engine._target_path()
    save_in_background(engine.info_hash, path,
                       torrent_files=[os.path.join(engine.session_dir, f["path"]) for f in engine._files()])
    return path


def save_in_background(key, video, own=(), headers=None, torrent_files=()):
    """For the download ``key``. Nothing here may hold up the video."""
    record = next((d for d in database.get_downloads() if d.get("info_hash") == key), None)
    if record is None or record.get("clip") or record.get("record_seconds"):
        return

    def listed():
        return any(d.get("info_hash") == key for d in database.get_downloads())

    def work():
        try:
            save(video, own, headers, record.get("item_id"), record.get("media_type"), record.get("season"),
                 record.get("episode"), record.get("name"), set(torrent_files), listed)
        except Exception as e:
            logger.warning("Saving subtitles with a download failed: %s", e)
    threading.Thread(target=work, daemon=True, name="SubtitleSidecars").start()
