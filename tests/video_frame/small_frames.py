#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Frames of a few pixels."""

from __future__ import annotations

from typing_extensions import TypedDict, Unpack

import webrtc
from webrtc import PlaneLayout

Y_SAMPLES = 8
U_SAMPLES = 2
V_SAMPLES = 2
I420_DATA = bytes(range(1, 1 + Y_SAMPLES + U_SAMPLES + V_SAMPLES))


class I420Init(TypedDict, total=False, closed=True):
    duration: int | None
    layout: list[PlaneLayout] | None
    visible_rect: webrtc.DOMRectInit | None
    display_width: int | None
    display_height: int | None
    metadata: webrtc.VideoFrameMetadata | None


class BufferInit(TypedDict, total=False, closed=True):
    rotation: float
    display_width: int | None
    display_height: int | None
    color_space: webrtc.VideoColorSpaceInit | None


def i420_4x2(data: bytes | bytearray = I420_DATA, *, timestamp: int = 0, **init: Unpack[I420Init]) -> webrtc.VideoFrame:
    return webrtc.VideoFrame(
        data,
        webrtc.VideoFrameBufferInit(format='I420', coded_width=4, coded_height=2, timestamp=timestamp, **init),
    )


def frame_of(
    data: bytes, format: webrtc.VideoPixelFormatValue, *, width: int, height: int, **init: Unpack[BufferInit]
) -> webrtc.VideoFrame:
    """A frame of a buffer at timestamp 0."""
    buffer_init = webrtc.VideoFrameBufferInit(
        format=format, coded_width=width, coded_height=height, timestamp=0, **init
    )
    return webrtc.VideoFrame(data, buffer_init)
