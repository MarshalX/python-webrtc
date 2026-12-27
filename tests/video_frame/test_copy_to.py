#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The pixels of a frame, copied in its format or converted to another."""

from __future__ import annotations

import struct

import pytest

import webrtc
from tests.helpers.typed import mistyped
from tests.video_frame.small_frames import I420_DATA, frame_of, i420_4x2
from webrtc import PlaneLayout, VideoPixelFormat

BT601_LIMITED_RED = (81, 90, 240)
BT601_LIMITED = webrtc.VideoColorSpaceInit(matrix='smpte170m', full_range=False)


def solid_i420_4x4(yuv: tuple[int, int, int], color_space: webrtc.VideoColorSpaceInit) -> webrtc.VideoFrame:
    """A 4x4 I420 frame of a single color."""
    y, u, v = yuv
    return frame_of(bytes([y] * 16 + [u] * 4 + [v] * 4), 'I420', width=4, height=4, color_space=color_space)


def rgba(pixel: bytes | bytearray, format: webrtc.VideoPixelFormatValue) -> tuple[int, int, int, int]:
    """The red, green, blue and alpha of a pixel of an RGB or BGR format."""
    if format.startswith('BGR'):
        return pixel[2], pixel[1], pixel[0], pixel[3]
    return pixel[0], pixel[1], pixel[2], pixel[3]


def assert_red(pixel: bytes | bytearray, format: webrtc.VideoPixelFormatValue) -> None:
    red, green, blue, _ = rgba(pixel, format)
    assert red > 245
    assert green < 10
    assert blue < 10


@pytest.mark.asyncio
async def test_planes_are_written_at_the_layout_asked_for() -> None:
    """CopyTo writes the planes at the layout asked for, and returns it."""
    frame = i420_4x2()
    out = bytearray(12)
    assert await frame.copy_to(out) == [PlaneLayout(0, 4), PlaneLayout(8, 2), PlaneLayout(10, 2)]
    assert bytes(out) == I420_DATA

    layout = [PlaneLayout(9, 5), PlaneLayout(1, 3), PlaneLayout(5, 3)]
    options = webrtc.VideoFrameCopyToOptions(layout=layout)
    assert frame.allocation_size(options) == 19
    out = bytearray(19)
    await frame.copy_to(out, options)
    assert list(out) == [0, 9, 10, 0, 0, 11, 12, 0, 0, 1, 2, 3, 4, 0, 5, 6, 7, 8, 0]
    frame.close()


@pytest.mark.asyncio
async def test_a_rect_copies_part_of_the_frame() -> None:
    """A rect copies part of the frame, aligned to the chroma planes."""
    frame = i420_4x2()
    options = webrtc.VideoFrameCopyToOptions(rect=webrtc.DOMRectInit(x=2, y=0, width=2, height=2))
    unaligned = webrtc.VideoFrameCopyToOptions(rect=webrtc.DOMRectInit(x=1, y=0, width=2, height=2))

    out = bytearray(frame.allocation_size(options))
    await frame.copy_to(out, options)

    assert list(out) == [3, 4, 7, 8, 10, 12]
    with pytest.raises(TypeError):
        frame.allocation_size(unaligned)
    frame.close()


@pytest.mark.asyncio
async def test_a_small_buffer_or_wrong_layout_is_a_type_error() -> None:
    """A small buffer and a layout of the wrong number of planes are TypeErrors, other formats aren't supported."""
    frame = i420_4x2()
    overlapping = [PlaneLayout(0, 4), PlaneLayout(0, 2), PlaneLayout(10, 2)]

    with pytest.raises(TypeError):
        await frame.copy_to(bytearray(11))
    with pytest.raises(TypeError):
        frame.allocation_size(webrtc.VideoFrameCopyToOptions(layout=[PlaneLayout(0, 4)]))
    with pytest.raises(TypeError):
        frame.allocation_size(webrtc.VideoFrameCopyToOptions(layout=overlapping))
    with pytest.raises(webrtc.NotSupportedError):
        frame.allocation_size(webrtc.VideoFrameCopyToOptions(format='NV12'))
    frame.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['RGBA', 'RGBX', 'BGRA', 'BGRX'])
async def test_i420_converts_to_rgb_with_the_matrix_of_the_frame(format: webrtc.VideoPixelFormatValue) -> None:
    """CopyTo converts YUV to the RGB formats, with the matrix and range of the frame."""
    frame = solid_i420_4x4(BT601_LIMITED_RED, BT601_LIMITED)
    options = webrtc.VideoFrameCopyToOptions(format=format)

    out = bytearray(frame.allocation_size(options))
    layout = await frame.copy_to(out, options)

    assert len(out) == 64
    assert layout == [PlaneLayout(0, 16)]
    assert_red(out[:4], format)
    assert rgba(out[:4], format)[3] == 255
    frame.close()


@pytest.mark.asyncio
async def test_rgb_formats_swap_and_alpha() -> None:
    """RGBA converts to BGRA by swapping R and B, keeping alpha, and to RGBX without it."""
    frame = frame_of(bytes([1, 2, 3, 4] * 4), 'RGBA', width=2, height=2)
    out = bytearray(16)

    assert frame.color_space.matrix == 'rgb'
    assert frame.color_space.full_range is True

    await frame.copy_to(out, webrtc.VideoFrameCopyToOptions(format='BGRA'))
    assert list(out[:4]) == [3, 2, 1, 4]

    await frame.copy_to(out, webrtc.VideoFrameCopyToOptions(format='RGBX'))
    assert list(out[:4]) == [1, 2, 3, 255]
    frame.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['RGBA', 'BGRA'])
@pytest.mark.parametrize(
    ('full_range', 'yuv'),
    [(False, (74, 97, 240)), (True, (67, 92, 255))],
    ids=['limited', 'full'],
)
async def test_bt2020_converts_with_its_matrix_and_range(
    format: webrtc.VideoPixelFormatValue, *, full_range: bool, yuv: tuple[int, int, int]
) -> None:
    """BT.2020 frames convert with the BT.2020 matrix in their range."""
    frame = solid_i420_4x4(yuv, webrtc.VideoColorSpaceInit(matrix='bt2020-ncl', full_range=full_range))
    out = bytearray(64)

    await frame.copy_to(out, webrtc.VideoFrameCopyToOptions(format=format))

    assert_red(out[:4], format)
    frame.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['RGBA', 'BGRA'])
@pytest.mark.parametrize(
    ('full_range', 'yuv'),
    [(False, (63, 102, 240)), (True, (54, 99, 255))],
    ids=['limited', 'full'],
)
async def test_bt709_converts_with_its_matrix_and_range(
    format: webrtc.VideoPixelFormatValue, *, full_range: bool, yuv: tuple[int, int, int]
) -> None:
    """BT.709 frames convert with the BT.709 matrix in their range."""
    frame = solid_i420_4x4(yuv, webrtc.VideoColorSpaceInit(matrix='bt709', full_range=full_range))
    out = bytearray(64)

    await frame.copy_to(out, webrtc.VideoFrameCopyToOptions(format=format))

    assert_red(out[:4], format)
    frame.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['RGBX', 'BGRX'])
async def test_nv12_chroma_reads_as_u_then_v(format: webrtc.VideoPixelFormatValue) -> None:
    """The interleaved chroma is read as U then V."""
    y, u, v = BT601_LIMITED_RED
    frame = frame_of(bytes([y] * 8 + [u, v] * 2), 'NV12', width=4, height=2, color_space=BT601_LIMITED)
    out = bytearray(32)

    await frame.copy_to(out, webrtc.VideoFrameCopyToOptions(format=format))

    for offset in range(0, len(out), 4):
        pixel = out[offset : offset + 4]
        assert_red(pixel, format)
        assert rgba(pixel, format)[3] == 255
    frame.close()


@pytest.mark.asyncio
async def test_convert_i422a_to_rgba_keeps_the_alpha() -> None:
    """The I422A alpha plane becomes the RGBA alpha."""
    alpha = [10, 20, 30, 40, 50, 60, 70, 80]
    grey_y_u_v = [128] * (8 + 4 + 4)
    frame = frame_of(bytes(grey_y_u_v + alpha), 'I422A', width=4, height=2)
    out = bytearray(32)

    await frame.copy_to(out, webrtc.VideoFrameCopyToOptions(format='RGBA'))
    assert list(out[3::4]) == alpha

    await frame.copy_to(out, webrtc.VideoFrameCopyToOptions(format='RGBX'))
    assert list(out[3::4]) == [255] * 8
    frame.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('format', 'size'),
    [
        ('I420P10', 24),
        ('I420A', 20),
        ('I422', 16),
        ('I444P12', 48),
        ('I444A', 32),
        ('NV12', 12),
    ],
)
async def test_other_formats_round_trip(format: webrtc.VideoPixelFormatValue, size: int) -> None:
    """Every planar format is kept as it is, and converts to RGBA."""
    data = bytes(i % 200 for i in range(size))
    frame = frame_of(data, format, width=4, height=2)
    out = bytearray(size)

    assert frame.allocation_size() == size
    await frame.copy_to(out)
    assert bytes(out) == data

    await frame.copy_to(bytearray(32), webrtc.VideoFrameCopyToOptions(format='RGBA'))
    frame.close()


def test_high_bit_depth_samples_are_little_endian_16_bit() -> None:
    """P10 formats have 2 bytes a sample."""
    y = struct.pack('<8H', *[1023] * 8)
    uv = struct.pack('<4H', *[512] * 4)

    frame = frame_of(y + uv, 'I420P10', width=4, height=2)

    assert frame.allocation_size() == 24
    frame.close()


@pytest.mark.parametrize('format', ['RGBA', 'BGRX'])
def test_rgb_is_only_in_srgb(format: webrtc.VideoPixelFormatValue) -> None:
    """Conversions to RGB are in srgb, the only color space libyuv converts to."""
    frame = i420_4x2()
    options = webrtc.VideoFrameCopyToOptions(format=format, color_space='srgb')

    assert frame.allocation_size(options) == 32
    assert webrtc.VideoFrameCopyToOptions.from_json({'colorSpace': 'srgb'}).color_space == 'srgb'
    for color_space in ('srgb-linear', 'display-p3', 'display-p3-linear'):
        with pytest.raises(webrtc.NotSupportedError, match=color_space):
            frame.allocation_size(webrtc.VideoFrameCopyToOptions(format=format, color_space=color_space))
    assert frame.allocation_size(webrtc.VideoFrameCopyToOptions(color_space='display-p3')) == 12
    with pytest.raises(TypeError, match='not a PredefinedColorSpace'):
        frame.allocation_size(webrtc.VideoFrameCopyToOptions(color_space=mistyped('rec2020')))
    frame.close()


def test_discarding_the_alpha_of_rgba() -> None:
    """Discarding the alpha of an RGB format gives its X format."""
    for format, opaque in (('RGBA', VideoPixelFormat.RGBX), ('BGRA', VideoPixelFormat.BGRX)):
        with (
            frame_of(bytes(32), format, width=4, height=2) as frame,
            webrtc.VideoFrame(frame, webrtc.VideoFrameInit(alpha='discard')) as discarded,
        ):
            assert discarded.format == opaque
