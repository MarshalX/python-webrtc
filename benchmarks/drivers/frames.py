#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Raw media for the drivers in Python: I420 frames with their number drawn in, and PCM."""

from __future__ import annotations

import array
import math
import pathlib
from dataclasses import dataclass, field

NUMBER_BITS = 16
LUMA_BLOCK_SIDE = 16
SAMPLED_ROWS_AND_COLUMNS = range(5, 11)
LUMA_ONE = 235
LUMA_ZERO = 16
LUMA_THRESHOLD = 125
TONE = 440.0


def load_raw(path: str, width: int, height: int) -> list[bytes]:
    """The I420 frames of a raw file."""
    data = pathlib.Path(path).read_bytes()
    size = width * height * 3 // 2
    return [data[start : start + size] for start in range(0, len(data) - size + 1, size)]


def numbered(frame: bytes, width: int, number: int) -> bytes:
    """A copy of an I420 frame with the number drawn in its luma."""
    copy = bytearray(frame)
    for bit in range(NUMBER_BITS):
        is_one = (number >> bit) & 1 != 0
        block = bytes([LUMA_ONE if is_one else LUMA_ZERO]) * LUMA_BLOCK_SIDE
        for y in range(LUMA_BLOCK_SIDE):
            start = y * width + bit * LUMA_BLOCK_SIDE
            copy[start : start + LUMA_BLOCK_SIDE] = block
    return bytes(copy)


def read_number(luma: bytes | bytearray, stride: int) -> int:
    """The number drawn in a luma plane, read at the centers of the blocks, away from compression blur."""
    number = 0
    for bit in range(NUMBER_BITS):
        samples = [
            luma[y * stride + bit * LUMA_BLOCK_SIDE + x]
            for y in SAMPLED_ROWS_AND_COLUMNS
            for x in SAMPLED_ROWS_AND_COLUMNS
        ]
        if sum(samples) / len(samples) > LUMA_THRESHOLD:
            number |= 1 << bit
    return number


def tone(rate: int, frames: int) -> bytes:
    """A chunk of a 440 Hz tone, mono s16."""
    samples = (int(8000 * math.sin(2 * math.pi * TONE * i / rate)) for i in range(frames))
    return array.array('h', samples).tobytes()


@dataclass
class Tally:
    """What a sender wrote or a sink read: frames, audio, and when each numbered frame was."""

    frames: int = 0
    audio_ms: float = 0.0
    numbers: dict[int, float] = field(default_factory=dict)
