#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The visible rect, display size, rotation and flip of a frame, and DOMRect."""

from __future__ import annotations

import math

import pytest

import webrtc
from tests.video_frame.small_frames import frame_of, i420_4x2


def test_rotations_round_to_90_and_combine_with_the_flip() -> None:
    """Rotations are rounded to a multiple of 90, and combine with the flip of the frame they're added to."""
    frame = frame_of(bytes(32), 'RGBX', width=4, height=2, rotation=-315)
    assert frame.rotation == 90
    assert (frame.display_width, frame.display_height) == (2, 4)

    flipped = webrtc.VideoFrame(frame, webrtc.VideoFrameInit(rotation=90, flip=True))
    assert (flipped.rotation, flipped.flip) == (180, True)

    again = webrtc.VideoFrame(flipped, webrtc.VideoFrameInit(rotation=90))
    assert (again.rotation, again.flip) == (90, True)

    for opened in (frame, flipped, again):
        opened.close()


@pytest.mark.parametrize('rotation', [math.inf, -math.inf, math.nan])
def test_rotation_must_be_finite(rotation: float) -> None:
    """A rotation is a WebIDL double: non-finite values are a TypeError, not an OverflowError (found by fuzzing)."""
    with pytest.raises(TypeError):
        frame_of(bytes(32), 'RGBX', width=4, height=2, rotation=rotation)

    frame = frame_of(bytes(32), 'RGBX', width=4, height=2)
    with frame, pytest.raises(TypeError):
        webrtc.VideoFrame(frame, webrtc.VideoFrameInit(rotation=rotation))


@pytest.mark.asyncio
async def test_visible_rect_of_a_buffer_is_the_frame() -> None:
    """A frame created from a buffer keeps its visible rect only, which becomes the whole frame."""
    frame = i420_4x2(visible_rect=webrtc.DOMRectInit(x=2, y=0, width=2, height=2))

    assert (frame.coded_width, frame.coded_height) == (2, 2)
    assert frame.visible_rect == webrtc.DOMRectReadOnly(0, 0, 2, 2)

    out = bytearray(frame.allocation_size())
    await frame.copy_to(out)
    assert list(out) == [3, 4, 7, 8, 10, 12]
    frame.close()


def test_dom_rect_from_rect_and_to_json() -> None:
    """fromRect() copies a rect init, toJSON() gives every attribute."""
    rect = webrtc.DOMRectReadOnly.fromRect(webrtc.DOMRectInit(x=1, y=2, width=-3, height=4))

    assert rect == webrtc.DOMRectReadOnly(1, 2, -3, 4)
    assert webrtc.DOMRectReadOnly.from_rect() == webrtc.DOMRectReadOnly()
    assert rect.toJSON() == {
        'x': 1,
        'y': 2,
        'width': -3,
        'height': 4,
        'top': 2,
        'right': 1,
        'bottom': 6,
        'left': -2,
    }


@pytest.mark.parametrize(
    ('rect', 'error'),
    [
        (webrtc.DOMRectInit(x=2, y=0, width=4, height=2), 'inside of the coded size'),
        (webrtc.DOMRectInit(x=0, y=0, width=2.5, height=2), 'integer coordinates'),
    ],
    ids=['outside', 'fractional'],
)
def test_invalid_visible_rect_of_a_frame(rect: webrtc.DOMRectInit, error: str) -> None:
    """The visible rect is inside the coded size, with integer coordinates."""
    with i420_4x2() as frame, pytest.raises(TypeError, match=error):
        webrtc.VideoFrame(frame, webrtc.VideoFrameInit(visible_rect=rect))


def test_display_size_of_a_frame_of_a_frame() -> None:
    """A display size scaled down to nothing is a TypeError."""
    init = webrtc.VideoFrameInit(display_width=8, display_height=6)
    with i420_4x2() as frame, webrtc.VideoFrame(frame, init) as shown:
        assert (shown.display_width, shown.display_height) == (8, 6)

    one_pixel = webrtc.VideoFrameInit(visible_rect=webrtc.DOMRectInit(width=1, height=1))
    with (
        frame_of(bytes(32), 'RGBX', width=4, height=2, display_width=1, display_height=1) as small,
        pytest.raises(TypeError, match='display size would be zero'),
    ):
        webrtc.VideoFrame(small, one_pixel)
