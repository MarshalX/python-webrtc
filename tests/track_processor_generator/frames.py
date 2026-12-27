#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Frames and audio of the processor and generator tests, written and read."""

from __future__ import annotations

import asyncio
from typing import TypeVar

import webrtc
from tests.helpers.timing import seconds

TIMEOUT = seconds(10)
I420_4X2 = bytes(range(1, 13))


def i420(width: int, height: int) -> bytes:
    chroma = ((width + 1) // 2) * ((height + 1) // 2)
    return bytes([81] * (width * height) + [90] * chroma + [240] * chroma)


def video_frame(timestamp: int, width: int = 4, height: int = 2) -> webrtc.VideoFrame:
    return webrtc.VideoFrame(
        i420(width, height),
        webrtc.VideoFrameBufferInit(format='I420', coded_width=width, coded_height=height, timestamp=timestamp),
    )


_T = TypeVar('_T')


async def read(reader: webrtc.ReadableStreamDefaultReader[_T]) -> webrtc.ReadableStreamReadResult[_T]:
    return await asyncio.wait_for(reader.read(), TIMEOUT)


def as_video_frame(value: object) -> webrtc.VideoFrame:
    assert isinstance(value, webrtc.VideoFrame)
    return value


def as_audio_data(value: object) -> webrtc.AudioData:
    assert isinstance(value, webrtc.AudioData)
    return value


async def read_frame(reader: webrtc.ReadableStreamDefaultReader[_T]) -> webrtc.VideoFrame:
    return as_video_frame((await read(reader)).value)


async def copied(frame: webrtc.VideoFrame) -> bytearray:
    """The frame's pixels, in its own format."""
    out = bytearray(frame.allocation_size())
    await frame.copy_to(out)
    return out


def silent_audio() -> webrtc.AudioData:
    """10 ms of 16-bit mono silence."""
    return webrtc.AudioData(
        webrtc.AudioDataInit(
            format='s16', sample_rate=48000, number_of_frames=480, number_of_channels=1, timestamp=0, data=bytes(960)
        )
    )
