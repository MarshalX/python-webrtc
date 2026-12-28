#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Making frames of a buffer or of another frame, their metadata, and closing them."""

from __future__ import annotations

import gc
import threading

import pytest

import webrtc
from tests.helpers.typed import mistyped
from tests.video_frame.small_frames import I420_DATA, frame_of, i420_4x2
from webrtc import PlaneLayout, VideoPixelFormat


def test_a_frame_of_a_buffer_has_its_init_and_defaults() -> None:
    """A frame has the attributes of its init, and defaults for the rest."""
    frame = i420_4x2(duration=15)

    assert frame.format == VideoPixelFormat.I420
    assert (frame.coded_width, frame.coded_height) == (4, 2)
    assert frame.visible_rect == webrtc.DOMRectReadOnly(0, 0, 4, 2)
    assert frame.coded_rect == frame.visible_rect
    assert (frame.display_width, frame.display_height) == (4, 2)
    assert (frame.timestamp, frame.duration) == (0, 15)
    assert frame.color_space == webrtc.VideoColorSpace('bt709', 'bt709', 'bt709', full_range=False)
    assert frame.codedWidth == frame.coded_width
    assert frame.allocationSize() == 12
    frame.close()


def test_an_init_comes_from_its_nested_json_form() -> None:
    """An init comes from its JSON form, with camelCase names and nested dictionaries."""
    init = webrtc.VideoFrameBufferInit.from_json({
        'format': 'I420',
        'codedWidth': 4,
        'codedHeight': 2,
        'timestamp': 7,
        'visibleRect': {'x': 2, 'width': 2, 'height': 2},
        'layout': [{'offset': 0, 'stride': 4}, {'offset': 8, 'stride': 2}, {'offset': 10, 'stride': 2}],
        'colorSpace': {'fullRange': True},
        'unknown': 1,
    })

    assert init.visible_rect == webrtc.DOMRectInit(x=2, width=2, height=2)
    assert init.layout == [PlaneLayout(0, 4), PlaneLayout(8, 2), PlaneLayout(10, 2)]
    assert init.color_space == webrtc.VideoColorSpaceInit(full_range=True)

    with webrtc.VideoFrame(I420_DATA, init) as frame:
        assert frame.timestamp == 7
        assert frame.visible_rect == webrtc.DOMRectReadOnly(0, 0, 2, 2)
        assert frame.color_space.full_range is True

    options = webrtc.VideoFrameCopyToOptions.from_json({'rect': {'width': 4, 'height': 2}, 'format': 'RGBA'})
    assert options.rect == webrtc.DOMRectInit(width=4, height=2)


def test_buffer_needs_an_init() -> None:
    """A frame of a buffer has no defaults for its format and size."""
    buffer_instead_of_a_frame: webrtc.VideoFrame = mistyped(I420_DATA)

    with pytest.raises(TypeError, match='needs a VideoFrameBufferInit'):
        webrtc.VideoFrame(buffer_instead_of_a_frame)


@pytest.mark.parametrize(
    'init',
    [
        {'format': 'ABCD', 'coded_width': 4, 'coded_height': 2, 'timestamp': 0},
        {'format': 'I420', 'coded_width': 0, 'coded_height': 2, 'timestamp': 0},
        {'format': 'I420', 'coded_width': 2**32, 'coded_height': 2, 'timestamp': 0},
        {'format': 'I420', 'coded_width': 4, 'coded_height': 2, 'timestamp': 0, 'visible_rect': {'width': 0}},
        {'format': 'I420', 'coded_width': 4, 'coded_height': 2, 'timestamp': 0, 'display_width': 8},
        {'format': 'I420', 'coded_width': 4, 'coded_height': 2, 'timestamp': 0, 'visible_rect': {'x': 1, 'width': 2}},
        {'format': 'I420', 'coded_width': 4, 'coded_height': 2},
    ],
)
def test_an_invalid_init_is_a_type_error(init: dict[str, object]) -> None:
    """An invalid init, or a rect that isn't aligned to the chroma planes, is a TypeError."""
    with pytest.raises(TypeError):
        webrtc.VideoFrame(I420_DATA, webrtc.VideoFrameBufferInit.from_json(init))


def test_a_buffer_too_small_for_the_layout_is_refused() -> None:
    """The buffer must hold the frame at its layout."""
    with pytest.raises(TypeError):
        i420_4x2(I420_DATA[:11])

    stride_smaller_than_a_row = PlaneLayout(0, 3)
    with pytest.raises(TypeError):
        i420_4x2(layout=[stride_smaller_than_a_row, PlaneLayout(8, 2), PlaneLayout(10, 2)])


@pytest.mark.asyncio
async def test_buffer_is_copied() -> None:
    """Changing the buffer later doesn't change the frame."""
    data = bytearray(I420_DATA)
    frame = i420_4x2(data)

    data[0] = 99

    out = bytearray(12)
    await frame.copy_to(out)
    assert bytes(out) == I420_DATA
    frame.close()


def test_a_frame_of_a_frame_shares_its_pixels() -> None:
    """A frame from another one shares its pixels, with a visible rect, display size, timestamp or alpha of its own."""
    frame = i420_4x2(timestamp=1234, display_width=8, display_height=2)
    right_half = webrtc.DOMRectInit(x=2, y=0, width=2, height=2)

    crop = webrtc.VideoFrame(frame, webrtc.VideoFrameInit(visible_rect=right_half))
    assert crop.visible_rect is not None
    assert (crop.coded_width, crop.visible_rect.x, crop.visible_rect.width) == (4, 2, 2)
    assert (crop.display_width, crop.display_height) == (4, 2)
    assert crop.timestamp == 1234

    later = webrtc.VideoFrame(frame, webrtc.VideoFrameInit(timestamp=5, duration=6))
    assert (later.timestamp, later.duration) == (5, 6)

    alpha = frame_of(bytes(20), 'I420A', width=4, height=2)
    assert webrtc.VideoFrame(alpha, webrtc.VideoFrameInit(alpha='discard')).format == VideoPixelFormat.I420
    assert webrtc.VideoFrame(alpha, webrtc.VideoFrameInit(alpha='keep')).format == VideoPixelFormat.I420A

    for opened in (frame, crop, later, alpha):
        opened.close()


@pytest.mark.asyncio
async def test_close_and_clone() -> None:
    """A closed frame has no pixels, a clone is closed separately."""
    frame = i420_4x2()
    clone = frame.clone()

    frame.close()
    frame.close()

    assert frame.format is None
    assert frame.coded_width == 0
    assert frame.visible_rect is None
    assert frame.timestamp == 0
    with pytest.raises(webrtc.InvalidStateError):
        frame.allocation_size()
    with pytest.raises(webrtc.InvalidStateError):
        await frame.copy_to(bytearray(12))
    with pytest.raises(webrtc.InvalidStateError):
        frame.clone()
    with pytest.raises(webrtc.InvalidStateError):
        webrtc.VideoFrame(frame)

    clone_format = clone.format
    assert clone_format == VideoPixelFormat.I420
    with clone:
        assert clone.allocation_size() == 12
    assert clone.format is None


def drop_unclosed_frame() -> None:
    i420_4x2()
    gc.collect()


def test_unclosed_frame_warns() -> None:
    """A frame garbage collected without being closed warns."""
    with pytest.warns(ResourceWarning):
        drop_unclosed_frame()


def test_metadata_is_copied() -> None:
    """The metadata of an init is a deep copy, kept by frames of the frame unless given again."""
    metadata = webrtc.VideoFrameMetadata(rtp_timestamp=7)
    frame = i420_4x2(metadata=metadata)

    metadata.rtp_timestamp = 8

    assert frame.metadata() == webrtc.VideoFrameMetadata(rtp_timestamp=7)
    assert frame.metadata() is not frame.metadata()
    other = webrtc.VideoFrame(frame)
    assert other.metadata().rtp_timestamp == 7
    replaced = webrtc.VideoFrame(frame, webrtc.VideoFrameInit(metadata=webrtc.VideoFrameMetadata()))
    assert replaced.metadata().rtp_timestamp is None
    assert i420_4x2().metadata() == webrtc.VideoFrameMetadata()

    for opened in (frame, other, replaced):
        opened.close()
    with pytest.raises(webrtc.InvalidStateError):
        frame.metadata()


def test_the_metadata_of_an_init_comes_from_json_too() -> None:
    """The metadata of an init comes from its JSON form too."""
    init = webrtc.VideoFrameInit.from_json({'metadata': {'rtpTimestamp': 3}})

    assert init.metadata == webrtc.VideoFrameMetadata(rtp_timestamp=3)


@pytest.mark.asyncio
async def test_a_transferred_buffer_is_validated_and_released() -> None:
    """Transferred buffers are validated and memoryviews released; the pixels are copied all the same."""
    data = bytearray(I420_DATA)
    view = memoryview(data)

    def init(transfer: list[bytes | bytearray | memoryview]) -> webrtc.VideoFrameBufferInit:
        return webrtc.VideoFrameBufferInit(
            format='I420', coded_width=4, coded_height=2, timestamp=0, transfer=list(transfer)
        )

    with pytest.raises(webrtc.DataCloneError):
        webrtc.VideoFrame(data, init([data, view]))
    with pytest.raises(TypeError, match='transfer takes buffers'):
        webrtc.VideoFrame(data, init([mistyped(1)]))

    frame = webrtc.VideoFrame(view, init([view]))
    with pytest.raises(ValueError, match='released'):
        view.tobytes()

    data[0] = 0
    data.append(0)
    out = bytearray(12)
    await frame.copy_to(out)
    assert bytes(out) == I420_DATA
    frame.close()

    released = memoryview(b'')
    released.release()
    with pytest.raises(webrtc.DataCloneError, match='released'):
        webrtc.VideoFrame(I420_DATA, init([released]))


def test_construct_with_positional_source() -> None:
    """The image or data of a frame is positional only, as it has another name per overload."""
    frame = i420_4x2()

    with pytest.raises(TypeError):
        webrtc.VideoFrame(source=frame)  # pyrefly: ignore[no-matching-overload]
    frame.close()


def test_to_json_gives_the_four_members_in_camel_case() -> None:
    """toJSON() gives the four members, with fullRange in camelCase."""
    color_space = webrtc.VideoColorSpace('bt709', 'iec61966-2-1', 'rgb', full_range=True)

    assert color_space.to_json() == {
        'primaries': 'bt709',
        'transfer': 'iec61966-2-1',
        'matrix': 'rgb',
        'fullRange': True,
    }
    assert webrtc.VideoColorSpace().toJSON() == {'primaries': None, 'transfer': None, 'matrix': None, 'fullRange': None}


def test_source_must_be_a_buffer_or_a_frame() -> None:
    """A frame is created from a buffer or a frame, each with its own init."""
    init = webrtc.VideoFrameBufferInit(format='I420', coded_width=4, coded_height=2, timestamp=0)
    number: bytes = mistyped(1)
    frame_init: webrtc.VideoFrameInit = mistyped(init)

    with pytest.raises(TypeError, match='from a buffer or a VideoFrame, not int'):
        webrtc.VideoFrame(number, init)
    with i420_4x2() as frame, pytest.raises(TypeError, match='takes a VideoFrameInit'):
        webrtc.VideoFrame(frame, frame_init)


@pytest.mark.parametrize(
    ('init', 'error'),
    [
        ({'display_width': 0, 'display_height': 0}, 'display size must be positive'),
        ({'timestamp': 1.5}, 'timestamp is an integer'),
        ({'metadata': {'rtp_timestamp': 1}}, 'metadata is a VideoFrameMetadata, not dict'),
    ],
    ids=['zero display size', 'float timestamp', 'metadata of another type'],
)
def test_the_error_names_the_invalid_member(init: dict[str, object], error: str) -> None:
    """Each invalid member of a buffer init is a TypeError naming it."""
    buffer_init = webrtc.VideoFrameBufferInit(format='I420', coded_width=4, coded_height=2, timestamp=0)
    for name, value in init.items():
        setattr(buffer_init, name, value)

    with pytest.raises(TypeError, match=error):
        webrtc.VideoFrame(I420_DATA, buffer_init)


def test_metadata_that_can_not_be_cloned() -> None:
    """Metadata that can't be structured-cloned is a DataCloneError."""
    metadata = webrtc.VideoFrameMetadata(rtp_timestamp=mistyped(threading.Lock()))

    with pytest.raises(webrtc.DataCloneError, match='lock'):
        i420_4x2(metadata=metadata)


def test_planes_larger_than_an_unsigned_long() -> None:
    """Planes ending past the largest unsigned long are a TypeError."""
    layout = [PlaneLayout(2**32 - 5, 4), PlaneLayout(0, 2), PlaneLayout(4, 2)]

    with i420_4x2() as frame, pytest.raises(TypeError, match='planes are too large'):
        frame.allocation_size(webrtc.VideoFrameCopyToOptions(layout=layout))


def test_repr_and_closed_coded_rect() -> None:
    """A closed frame has no coded rect."""
    frame = i420_4x2(timestamp=42)
    assert repr(frame) == '<webrtc.VideoFrame I420 4x2 timestamp=42>'

    frame.close()

    assert repr(frame) == '<webrtc.VideoFrame closed>'
    assert frame.coded_rect is None


def test_camel_case_alias_sets_the_member() -> None:
    metadata = webrtc.VideoFrameMetadata()

    metadata.rtpTimestamp = 9

    assert metadata.rtp_timestamp == 9
