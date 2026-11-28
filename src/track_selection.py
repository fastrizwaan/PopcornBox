# track_selection.py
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

"""Pick the audio and subtitle tracks for a file from mpv's track-list.

The choice is made in mpv's on_preloaded hook, before decoders start. A track
switched after playback began makes mpv refetch the stream from the current
position: on a network stream that is seconds of silence (audio) or a frozen
picture (subtitles). Everything here is pure so the hook does no settings or
database reads; the caller resolves preferences beforehand.
"""

from .media_languages import find_best_audio_track, languages_match


def hls_playing_program(tracks):
    """HLS program (quality variant) whose video mpv plays.

    The selected video's program once mpv has selected tracks. Before that (in
    on_preloaded nothing is selected yet) the highest-bitrate variant, which
    is what mpv picks with its default hls-bitrate=max."""
    videos = [t for t in tracks or [] if t.get("type") == "video" and not t.get("albumart")]
    selected = next((t for t in videos if t.get("selected")), None)
    if selected is not None:
        return selected.get("program-id")
    variants = [t for t in videos if t.get("hls-bitrate") is not None and t.get("program-id") is not None]
    if not variants:
        return None
    return max(variants, key=lambda t: t.get("hls-bitrate") or 0).get("program-id")


def collapse_variant_audio(tracks, playing_program=None, current_aid=0):
    """Audio tracks without HLS quality-variant duplicates.

    When mpv opens a master playlist whose variants each mux their own audio,
    every variant's copy is a separate track (one per HLS program), although
    they are the same soundtrack. Tracks that live in a program with a video
    track and share language, title, codec and layout are kept once: the
    playing copy, else the selected one, else the copy in the playing video's
    program. Picking a copy from another program would make mpv download a
    second variant just for its audio."""
    tracks = tracks or []
    audio = [t for t in tracks if t.get("type") == "audio"]
    video_programs = {
        t.get("program-id") for t in tracks
        if t.get("type") == "video" and t.get("program-id") is not None
    }

    def variant_key(t):
        if t.get("external") or t.get("hls-bitrate") is None or t.get("program-id") not in video_programs:
            return None
        return (
            (t.get("lang") or "").strip().lower(), (t.get("title") or "").strip(),
            t.get("codec"), t.get("demux-channel-count"), t.get("demux-samplerate"),
        )

    groups = {}
    for t in audio:
        key = variant_key(t)
        if key is not None:
            groups.setdefault(key, []).append(t)

    keep = set()
    for members in groups.values():
        if len({m.get("program-id") for m in members}) < 2:
            keep.update(id(m) for m in members)
            continue
        best = (
            next((m for m in members if current_aid and int(m.get("id", 0)) == current_aid), None)
            or next((m for m in members if m.get("selected")), None)
            or next((m for m in members if playing_program is not None and m.get("program-id") == playing_program), None)
            or members[0]
        )
        keep.add(id(best))
    return [t for t in audio if variant_key(t) is None or id(t) in keep]


def _match_saved_track(tracks, pref):
    """Track matching a remembered choice: language+title, language+id,
    language, then title. A saved id alone never matches, because ids differ
    between releases."""
    p_lang = (pref.get("lang") or "").lower()
    p_title = (pref.get("title") or "").lower()
    p_id = pref.get("track_id")
    if p_lang and p_title:
        hit = next((t for t in tracks if languages_match(t.get("lang"), p_lang) and p_title in (t.get("title") or "").lower()), None)
        if hit:
            return hit
    if p_lang and p_id is not None:
        hit = next((t for t in tracks if languages_match(t.get("lang"), p_lang) and int(t.get("id", -1)) == int(p_id)), None)
        if hit:
            return hit
    if p_lang:
        hit = next((t for t in tracks if languages_match(t.get("lang"), p_lang)), None)
        if hit:
            return hit
    if p_title:
        return next((t for t in tracks if p_title in (t.get("title") or "").lower()), None)
    return None


def choose_audio_track(tracks, pref=None, preferred_langs=None, fallback_lang=None):
    """Audio track id to select, 0 for audio off, or None to leave mpv's choice.

    pref: the remembered choice for this title ({"lang", "title", "track_id",
    "disabled"}) or None. preferred_langs: the user's audio languages in
    priority order. fallback_lang: a routed HLS master's declared default
    rendition, used when the user set no audio language."""
    if pref and pref.get("disabled"):
        return 0
    audio = collapse_variant_audio(tracks, hls_playing_program(tracks))
    if not audio:
        return None
    matched = _match_saved_track(audio, pref) if pref else None
    if not matched and fallback_lang:
        matched = next((t for t in audio if languages_match(t.get("lang"), fallback_lang)), None)
    if not matched:
        matched = find_best_audio_track(audio, preferred_langs)
    if not matched:
        matched = next((t for t in audio if t.get("default")), audio[0])
    return int(matched.get("id", 0))


def choose_subtitle_track(tracks, pref=None, embedded_wins=True, has_saved_external=False, preferred_langs=None):
    """Embedded subtitle track id to select, "no" for subtitles off, or None
    to leave the decision to the external-subtitle path after file-loaded."""
    if pref and (pref.get("disabled") or pref.get("sub_visibility") == "no"):
        return "no"
    subs = [t for t in tracks or [] if t.get("type") == "sub" and not t.get("external")]
    if not subs:
        return None
    if pref and not pref.get("is_external"):
        matched = _match_saved_track(subs, pref)
        if matched:
            return int(matched.get("id", 0))
    if has_saved_external or not embedded_wins:
        return None
    from .api import find_best_subtitle_track
    best = find_best_subtitle_track(subs, preferred_langs=preferred_langs, only_embedded=True)
    return int(best.get("id", 0)) if best else None
