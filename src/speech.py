# speech.py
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


"""Where somebody speaks in a film's sound.

The network is Silero VAD v5 for 16 kHz (MIT, see silero_vad_16k.NOTICE.md),
computed with numpy: spectrum, four convolutions, one LSTM cell. Pieces of the
sound are computed side by side, so an hour takes some seconds."""

import os
import struct

import numpy as np

RATE = 16_000
CHUNK = 512
# Seconds of one value of speech_in().
STEP = CHUNK / RATE
_CONTEXT = 64
# The network needs to hear a little before what it says counts.
_WARM_UP = 12
_PIECE = 512
_weights = None


def _load():
    global _weights
    if _weights is None:
        with open(os.path.join(os.path.dirname(__file__), "silero_vad_16k.bin"), "rb") as f:
            data = f.read()
        if data[:8] != b"NSVAD16\0":
            raise ValueError("not the speech network")
        at, arrays = 12, []
        for _n in range(struct.unpack_from("<I", data, 8)[0]):
            size = struct.unpack_from("<I", data, at)[0]
            arrays.append(np.frombuffer(data, "<f2", size, at + 4).astype(np.float32))
            at += 4 + 2 * size
        a = arrays
        layers = [(a[2 * i].reshape(o, n * 3), a[2 * i + 1], stride) for i, (o, n, stride) in enumerate(
            ((128, 129, 1), (64, 128, 2), (64, 64, 2), (128, 64, 1)))]
        cell = np.concatenate([a[8].reshape(512, 128), a[9].reshape(512, 128)], axis=1)
        _weights = layers, cell.T.copy(), a[10] + a[11], a[12], a[13][0]
    return _weights


def _features(sound):
    """(many, CHUNK + 64 samples) -> (many, 128)"""
    layers = _load()[0]
    padded = np.concatenate([sound, sound[:, -2:-_CONTEXT - 2:-1]], axis=1)
    frames = np.lib.stride_tricks.sliding_window_view(padded, 256, axis=1)[:, ::128]
    window = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(256) / 256)).astype(np.float32)
    x = np.abs(np.fft.rfft(frames * window, axis=2)).astype(np.float32)  # (many, time, channel)
    for weight, bias, stride in layers:
        wide = np.pad(x, ((0, 0), (1, 1), (0, 0)))
        kernels = np.lib.stride_tricks.sliding_window_view(wide, 3, axis=1)[:, ::stride]
        x = np.maximum(kernels.reshape(-1, weight.shape[1]) @ weight.T + bias, 0).reshape(
            x.shape[0], kernels.shape[1], -1)
    return x[:, 0]


def _sigmoid(x):
    return 1 / (1 + np.exp(-x))


def speech_in(sound, stopped=lambda: False):
    """How likely somebody speaks in each STEP of ``sound`` (float32, mono, at
    RATE), or None when stopped."""
    _layers, cell_weight, cell_bias, last, last_bias = _load()
    count = len(sound) // CHUNK
    if not count:
        return np.zeros(0, np.float32)
    sound = np.concatenate([np.zeros(_CONTEXT, np.float32), sound[:count * CHUNK]])
    chunks = np.lib.stride_tricks.sliding_window_view(sound, CHUNK + _CONTEXT)[::CHUNK]
    features = []
    for begin in range(0, count, 2048):
        if stopped():
            return None
        features.append(_features(chunks[begin:begin + 2048]))
    features = np.concatenate(features)
    pieces = -(-count // _PIECE)
    # Each piece starts a little early, to warm up.
    rows = np.arange(pieces)[:, None] * _PIECE + np.arange(-_WARM_UP, _PIECE)[None]
    known = (rows >= 0) & (rows < count)
    laid = np.where(known[..., None], features[np.clip(rows, 0, count - 1)], 0)
    hidden, memory = np.zeros((pieces, 128), np.float32), np.zeros((pieces, 128), np.float32)
    result = np.zeros((pieces, _PIECE), np.float32)
    for step in range(_PIECE + _WARM_UP):
        if step % 64 == 0 and stopped():
            return None
        gates = np.concatenate([laid[:, step], hidden], axis=1) @ cell_weight + cell_bias
        memory = _sigmoid(gates[:, 128:256]) * memory + _sigmoid(gates[:, :128]) * np.tanh(gates[:, 256:384])
        hidden = _sigmoid(gates[:, 384:]) * np.tanh(memory)
        fresh = known[:, step][:, None]
        hidden, memory = hidden * fresh, memory * fresh
        if step >= _WARM_UP:
            result[:, step - _WARM_UP] = _sigmoid(np.maximum(hidden, 0) @ last + last_bias)
    return result.reshape(-1)[:count]
