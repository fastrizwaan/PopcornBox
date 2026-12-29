# sound_reader.py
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


"""What is said when in the video that plays, heard a second time in the
background with ffmpeg (for subtitle_listen)."""

import subprocess
import tempfile
import threading
import time

import numpy as np

from . import clips, hls_proxy, live_recorder, speech

# A part of a stream that is heard, and how many of them over the film.
SAMPLE_SECONDS = 30.0
SAMPLES = 10
_FIRST, _LAST = 0.08, 0.88
_SILENT_SECONDS = 30
# So much is computed at once: four minutes.
_BLOCK = 8192 * speech.CHUNK
_LEAD = 16 * speech.CHUNK


class Unheard(Exception):
    """The sound could not be read."""


def sample_starts(duration):
    """Where to listen, in seconds, spread over the film without its credits."""
    step = (_LAST - _FIRST) / (SAMPLES - 1)
    return [duration * (_FIRST + step * i) for i in range(SAMPLES)]


class Sound:
    """The sound of a clips-style source ({"url", "headers", "hls", "audio",
    "audio_url", ...}). Close it after use."""

    def __init__(self, source, stopped):
        self.stopped = stopped
        self._session = None
        self._stream = f"0:a:{(source.get('audio') or {}).get('index') or 0}"
        url, headers, hls = source["url"], source.get("headers"), bool(source.get("hls"))
        if source.get("audio_url"):
            # The sound alone: a file or playlist of its own.
            url, hls, self._stream = source["audio_url"], hls_proxy.is_hls_stream(source["audio_url"]), "0:a:0"
        elif hls:
            url, self._session = clips._open_hls(source)
        self._url = url
        self._args = clips._input(url, headers, hls)
        if hls and not source.get("audio_url"):
            try:
                self._stream = self._cheapest(source)
            except Exception:
                self.close()
                raise

    def _cheapest(self, source):
        """The sound that was playing, from the lowest quality that has it:
        the picture that comes along is thrown away."""
        stop = threading.Event()
        streams = clips._probe({"abort_event": stop}, self._url, self._args)
        audios = [s for s in streams if s.get("codec_type") == "audio"]
        if not audios:
            raise Unheard("no sound")
        lang = (source.get("audio") or {}).get("lang")
        same = [s for s in audios if lang and (s.get("tags") or {}).get("language") == lang] or audios
        best = min(same, key=lambda s: int((s.get("tags") or {}).get("variant_bitrate") or 0))
        return f"0:{best['index']}"

    def close(self):
        if self._session:
            hls_proxy.close_session(self._session)
            self._session = None

    def speech(self, start=None, length=None):
        """speech.speech_in() of the whole sound, or of a part of it."""
        window = [] if start is None else ["-ss", f"{start:.3f}", "-t", f"{length:.3f}"]
        command = [*live_recorder._TIED_TO_APP, "ffmpeg", "-nostdin", "-v", "error", *self._args, *window,
                   "-i", self._url, "-map", self._stream, "-vn", "-sn", "-dn",
                   # Silence where the sound starts late or has a hole.
                   "-af", f"aresample={speech.RATE}:async=1:first_pts=0", "-ac", "1", "-f", "s16le", "pipe:1"]
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors, stdin=subprocess.DEVNULL,
                                       env=clips._env())
            heard_at, over = [time.monotonic()], threading.Event()

            def watch():
                # A read waits as long as the host does; this ends it.
                while not over.wait(0.5):
                    if self.stopped() or time.monotonic() - heard_at[0] > _SILENT_SECONDS:
                        process.kill()
                        return
            threading.Thread(target=watch, daemon=True, name="SoundWatch").start()
            found, lead = [], np.zeros(0, np.float32)
            try:
                while True:
                    data = bytearray()
                    while len(data) < 2 * _BLOCK:
                        piece = process.stdout.read1(min(1 << 16, 2 * _BLOCK - len(data)))
                        if not piece:
                            break
                        heard_at[0] = time.monotonic()
                        data += piece
                    sound = np.frombuffer(bytes(data[:len(data) & ~1]), "<i2").astype(np.float32) / 32768
                    if len(sound) >= speech.CHUNK:
                        likely = speech.speech_in(np.concatenate([lead, sound]), self.stopped)
                        heard_at[0] = time.monotonic()
                        if likely is None:
                            raise Unheard("stopped")
                        found.append(likely[len(lead) // speech.CHUNK:])
                        lead = sound[-_LEAD:]
                    if len(data) < 2 * _BLOCK:
                        break
                process.wait(timeout=10)
            finally:
                over.set()
                if process.poll() is None:
                    process.kill()
                process.wait()
                process.stdout.close()
            if self.stopped():
                raise Unheard("stopped")
            if not found or process.returncode:
                errors.seek(0)
                raise Unheard(errors.read().decode("utf-8", "replace").strip()[-200:] or "no sound came")
        return np.concatenate(found)
