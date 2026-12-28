#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The planes of pixels of a WebCodecs :obj:`webrtc.VideoFrame`, where they are in a buffer, and how they're copied."""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING, NamedTuple

import wrtc
from webrtc.enums import PredefinedColorSpace, VideoPixelFormat
from webrtc.exceptions import NotSupportedError
from webrtc.models.dom_rect import DOMRectReadOnly
from webrtc.models.video_frame_init import PlaneLayout
from webrtc.utils.webidl import MAX_UNSIGNED_LONG, enum_member, unsigned_long

if TYPE_CHECKING:
    from typing_extensions import Buffer

    from webrtc.models.dom_rect import DOMRectInit
    from webrtc.models.video_color_space import VideoColorSpace
    from webrtc.models.video_frame_init import VideoFrameCopyToOptions


OffsetAndStride = tuple[int, int]
_NativePlacedPlane = tuple[int, int, int, int, int, int]

_SKIPPED_PLANE: _NativePlacedPlane = (0, 0, 0, 0, 0, 0)


class Size(NamedTuple):
    """A size in pixels.

    Args:
        width (:obj:`int`): The width.
        height (:obj:`int`): The height.
    """

    width: int
    height: int


class _Subsampling(NamedTuple):
    x: int
    y: int


RGB_FORMATS = (VideoPixelFormat.RGBA, VideoPixelFormat.RGBX, VideoPixelFormat.BGRA, VideoPixelFormat.BGRX)
_RGB_WITHOUT_ALPHA = {VideoPixelFormat.RGBA: VideoPixelFormat.RGBX, VideoPixelFormat.BGRA: VideoPixelFormat.BGRX}

_FULL_RESOLUTION = _Subsampling(x=1, y=1)
_HALF_RESOLUTION = _Subsampling(x=2, y=2)
_YUV_CHROMA = {'I420': _HALF_RESOLUTION, 'I422': _Subsampling(x=2, y=1), 'I444': _FULL_RESOLUTION}
_YUV_WITH_ALPHA_PREFIXES = ('I420A', 'I422A', 'I444A')
_SIXTEEN_BIT_SUFFIXES = ('P10', 'P12')


class _PlaneRegion(NamedTuple):
    left_bytes: int
    top: int
    width_bytes: int
    height: int


class _Plane(NamedTuple):
    sample_bytes: int
    subsampling: _Subsampling

    def region(self, rect: DOMRectReadOnly) -> _PlaneRegion:
        left = int(rect.x) // self.subsampling.x
        top = int(rect.y) // self.subsampling.y
        right = _ceil_div(int(rect.x + rect.width), self.subsampling.x)
        bottom = _ceil_div(int(rect.y + rect.height), self.subsampling.y)
        return _PlaneRegion(left * self.sample_bytes, top, (right - left) * self.sample_bytes, bottom - top)


class PlacedPlane(NamedTuple):
    """The rows of a plane that are copied and their place in a buffer, in the order the native copy takes them.

    Args:
        left_bytes (:obj:`int`): The offset of the first pixel in a row of the source.
        top (:obj:`int`): The first row in the source.
        width_bytes (:obj:`int`): The length of a row without padding.
        height (:obj:`int`): The number of rows.
        offset (:obj:`int`): The offset of the first row in the buffer.
        stride (:obj:`int`): The bytes from a row to the next in the buffer.
    """

    left_bytes: int
    top: int
    width_bytes: int
    height: int
    offset: int
    stride: int

    @property
    def end(self) -> int:
        """The offset after its last row."""
        return self.offset + self.stride * self.height


class BufferLayout(NamedTuple):
    """Where the planes of a frame are in a buffer.

    Args:
        size (:obj:`int`): The bytes the buffer needs.
        planes (:obj:`list` of :obj:`PlacedPlane`): The planes.
    """

    size: int
    planes: list[PlacedPlane]


class CopyPlan(NamedTuple):
    """What to copy and where to, once the options are checked.

    Args:
        resource (:obj:`wrtc.VideoFrameBuffer`): The pixels to copy.
        format (:obj:`webrtc.VideoPixelFormat`): The format to write.
        rect (:obj:`webrtc.DOMRectReadOnly`): The part of the pixels to copy.
        size (:obj:`int`): The bytes the destination needs.
        planes (:obj:`list` of :obj:`PlacedPlane`): The planes to write.
        converts (:obj:`bool`): Whether the format to write isn't the one of the pixels.
    """

    resource: wrtc.VideoFrameBuffer
    format: VideoPixelFormat
    rect: DOMRectReadOnly
    size: int
    planes: list[PlacedPlane]
    converts: bool

    def copy_plane(self, index: int, destination: Buffer, *, stride: int) -> None:
        """Writes one of the planes to a destination of its own."""
        plane = self.planes[index]
        offset = 0
        only_this_plane = [_SKIPPED_PLANE] * len(self.planes)
        only_this_plane[index] = (plane.left_bytes, plane.top, plane.width_bytes, plane.height, offset, stride)
        self.resource.copyPlanes(destination, only_this_plane)


def has_alpha(format: VideoPixelFormat) -> bool:
    """Whether the pixels of a format have an alpha channel."""
    return format in _RGB_WITHOUT_ALPHA or format.value.startswith(_YUV_WITH_ALPHA_PREFIXES)


def without_alpha(format: VideoPixelFormat) -> VideoPixelFormat:
    """The same format without its alpha channel."""
    if format in _RGB_WITHOUT_ALPHA:
        return _RGB_WITHOUT_ALPHA[format]
    return VideoPixelFormat(format.value.replace('A', '', 1))


def parse_visible_rect(
    default: DOMRectReadOnly,
    override: DOMRectInit | DOMRectReadOnly | None,
    *,
    coded_size: Size,
    format: VideoPixelFormat,
) -> DOMRectReadOnly:
    """The Parse Visible Rect algorithm of WebCodecs."""
    rect = default if override is None else _checked_rect(override, coded_size)

    for plane in _planes(format):
        if rect.x % plane.subsampling.x != 0 or rect.y % plane.subsampling.y != 0:
            msg = f'The rect must be aligned to the subsampling of {format.value}'
            raise TypeError(msg)
    return rect


def compute_layout(rect: DOMRectReadOnly, format: VideoPixelFormat, layout: list[PlaneLayout] | None) -> BufferLayout:
    """The Compute Layout and Allocation Size algorithm of WebCodecs."""
    placements = _checked_placements(layout)
    planes = _planes(format)
    if placements is not None and len(placements) != len(planes):
        msg = f'The layout must have {len(planes)} planes for {format.value}'
        raise TypeError(msg)

    size = 0
    placed_planes: list[PlacedPlane] = []
    for index, plane in enumerate(planes):
        region = plane.region(rect)
        if placements is None:
            placed = PlacedPlane(*region, offset=size, stride=region.width_bytes)
        else:
            placed = _place(region, placements[index], index)
        _check_fits(placed, placed_planes)

        size = max(size, placed.end)
        placed_planes.append(placed)
    return BufferLayout(size, placed_planes)


def visible_planes(
    data: Buffer,
    visible_rect: DOMRectReadOnly,
    format: VideoPixelFormat,
    *,
    coded_size: Size,
    layout: list[PlaneLayout] | None,
) -> list[OffsetAndStride]:
    """Where each plane of the visible rect starts in a buffer with all the coded pixels, and its stride."""
    coded_rect = DOMRectReadOnly(0, 0, coded_size.width, coded_size.height)
    coded = compute_layout(coded_rect, format, layout)
    if memoryview(data).nbytes < coded.size:
        msg = f'The data must be at least {coded.size} bytes for this format and size'
        raise TypeError(msg)

    visible: list[OffsetAndStride] = []
    for placed, plane in zip(coded.planes, _planes(format)):
        region = plane.region(visible_rect)
        offset = placed.offset + region.top * placed.stride + region.left_bytes
        visible.append((offset, placed.stride))
    return visible


def plan_copy(
    resource: wrtc.VideoFrameBuffer,
    options: VideoFrameCopyToOptions,
    *,
    format: VideoPixelFormat,
    visible_rect: DOMRectReadOnly,
) -> CopyPlan:
    """The Parse VideoFrameCopyToOptions algorithm of WebCodecs."""
    written_format = _written_format(options, format)
    coded_size = Size(resource.width, resource.height)
    rect = parse_visible_rect(visible_rect, options.rect, coded_size=coded_size, format=format)
    size, planes = compute_layout(rect, written_format, options.layout)
    return CopyPlan(resource, written_format, rect, size, planes, converts=written_format != format)


def copy_pixels(plan: CopyPlan, destination: bytearray | memoryview, color_space: VideoColorSpace) -> list[PlaneLayout]:
    """Writes the planes to the destination, and returns where each one is."""
    if memoryview(destination).nbytes < plan.size:
        msg = f'The destination must be at least {plan.size} bytes'
        raise TypeError(msg)

    if plan.converts:
        _convert_to_rgb(plan, destination, color_space)
    else:
        plan.resource.copyPlanes(destination, [tuple(plane) for plane in plan.planes])
    return [PlaneLayout(plane.offset, plane.stride) for plane in plan.planes]


def cropped(
    resource: wrtc.VideoFrameBuffer, *, format: VideoPixelFormat, visible_rect: DOMRectReadOnly
) -> wrtc.VideoFrameBuffer:
    """A copy of the pixels with only the visible ones."""
    size, planes = compute_layout(visible_rect, format, layout=None)
    pixels = bytearray(size)
    resource.copyPlanes(pixels, [tuple(plane) for plane in planes])

    width = int(visible_rect.width)
    height = int(visible_rect.height)
    offsets_and_strides = [(plane.offset, plane.stride) for plane in planes]
    return wrtc.VideoFrameBuffer.fromData(format.value, width, height, pixels, offsets_and_strides)


@functools.lru_cache(maxsize=len(VideoPixelFormat))
def _planes(format: VideoPixelFormat) -> tuple[_Plane, ...]:
    if format in RGB_FORMATS:
        return (_Plane(4, _FULL_RESOLUTION),)
    if format == VideoPixelFormat.NV12:
        luma = _Plane(1, _FULL_RESOLUTION)
        interleaved_chroma = _Plane(2, _HALF_RESOLUTION)
        return (luma, interleaved_chroma)

    family = format.value[: len('I420')]
    sample_bytes = 2 if format.value.endswith(_SIXTEEN_BIT_SUFFIXES) else 1
    luma = _Plane(sample_bytes, _FULL_RESOLUTION)
    chroma = _Plane(sample_bytes, _YUV_CHROMA[family])
    if has_alpha(format):
        alpha = luma
        return (luma, chroma, chroma, alpha)
    return (luma, chroma, chroma)


def _checked_rect(rect: DOMRectInit | DOMRectReadOnly, coded_size: Size) -> DOMRectReadOnly:
    if min(rect.width, rect.height) <= 0 or min(rect.x, rect.y) < 0:
        msg = 'The rect must have a positive size and offset'
        raise TypeError(msg)
    if rect.x + rect.width > coded_size.width or rect.y + rect.height > coded_size.height:
        msg = 'The rect must be inside of the coded size'
        raise TypeError(msg)
    if any(not float(value).is_integer() for value in (rect.x, rect.y, rect.width, rect.height)):
        msg = 'The rect must have integer coordinates'
        raise TypeError(msg)
    return DOMRectReadOnly(int(rect.x), int(rect.y), int(rect.width), int(rect.height))


def _checked_placements(layout: list[PlaneLayout] | None) -> list[PlaneLayout] | None:
    if layout is None:
        return None
    return [
        PlaneLayout(unsigned_long(plane.offset, 'offset'), unsigned_long(plane.stride, 'stride')) for plane in layout
    ]


def _place(region: _PlaneRegion, placement: PlaneLayout, index: int) -> PlacedPlane:
    if placement.stride < region.width_bytes:
        msg = f'The stride of plane {index} is smaller than its rows'
        raise TypeError(msg)
    return PlacedPlane(*region, offset=placement.offset, stride=placement.stride)


def _check_fits(placed: PlacedPlane, earlier_planes: list[PlacedPlane]) -> None:
    if placed.end > MAX_UNSIGNED_LONG:
        msg = 'The planes are too large'
        raise TypeError(msg)
    for index, earlier in enumerate(earlier_planes):
        if earlier.offset < placed.end and placed.offset < earlier.end:
            msg = f'Planes {index} and {len(earlier_planes)} overlap'
            raise TypeError(msg)


def _ceil_div(dividend: int, divisor: int) -> int:
    return -(-dividend // divisor)


def _written_format(options: VideoFrameCopyToOptions, format: VideoPixelFormat) -> VideoPixelFormat:
    written_format = format
    if options.format is not None:
        written_format = enum_member(VideoPixelFormat, options.format)
        if written_format != format and written_format not in RGB_FORMATS:
            msg = f'Frames are converted to RGB formats only, not {written_format.value}'
            raise NotSupportedError(msg)

    if options.color_space is not None:
        color_space = enum_member(PredefinedColorSpace, options.color_space)
        writes_rgb = options.format is not None and written_format in RGB_FORMATS
        # libwebrtc: libyuv converts the matrix and the range only, so sRGB is all it can promise
        if writes_rgb and color_space != PredefinedColorSpace.srgb:
            msg = f'Frames are converted to RGB in srgb only, not {color_space.value}'
            raise NotSupportedError(msg)
    return written_format


def _convert_to_rgb(plan: CopyPlan, destination: bytearray | memoryview, color_space: VideoColorSpace) -> None:
    (plane,) = plan.planes
    matrix = color_space.matrix
    plan.resource.convertTo(
        destination,
        plan.format.value,
        int(plan.rect.x),
        int(plan.rect.y),
        int(plan.rect.width),
        int(plan.rect.height),
        plane.offset,
        plane.stride,
        str(matrix) if matrix is not None else '',
        bool(color_space.full_range),
    )
