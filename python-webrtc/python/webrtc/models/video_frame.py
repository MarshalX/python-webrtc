#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The WebCodecs :obj:`VideoFrame`."""

from __future__ import annotations

import asyncio
import copy
import math
import warnings
from typing import TYPE_CHECKING, overload

import wrtc
from webrtc.enums import AlphaOption, VideoPixelFormat
from webrtc.exceptions import DataCloneError, InvalidStateError, RTCException
from webrtc.models.closable import Closable
from webrtc.models.dom_rect import DOMRectReadOnly
from webrtc.models.transfer import Transfer
from webrtc.models.video_color_space import REC601, REC709, SRGB, VideoColorSpace
from webrtc.models.video_frame_init import (
    PlaneLayout,
    VideoFrameBufferInit,
    VideoFrameCopyToOptions,
    VideoFrameInit,
    VideoFrameMetadata,
)
from webrtc.models.video_frame_layout import (
    RGB_FORMATS,
    CopyPlan,
    Size,
    copy_pixels,
    cropped,
    has_alpha,
    parse_visible_rect,
    plan_copy,
    visible_planes,
    without_alpha,
)
from webrtc.utils.webidl import enum_member, is_buffer, timestamp_in_microseconds, unsigned_long

if TYPE_CHECKING:
    from typing_extensions import Buffer


def _coded_size(init: VideoFrameBufferInit) -> Size:
    width = unsigned_long(init.coded_width, 'coded_width')
    height = unsigned_long(init.coded_height, 'coded_height')
    if width == 0 or height == 0:
        msg = 'The coded size must be positive'
        raise TypeError(msg)
    return Size(width, height)


def _requested_display_size(init: VideoFrameBufferInit | VideoFrameInit) -> Size | None:
    if (init.display_width is None) != (init.display_height is None):
        msg = 'display_width and display_height go together'
        raise TypeError(msg)
    if init.display_width is None:
        return None

    width = unsigned_long(init.display_width, 'display_width')
    height = unsigned_long(init.display_height, 'display_height')
    if width == 0 or height == 0:
        msg = 'The display size must be positive'
        raise TypeError(msg)
    return Size(width, height)


def _visible_pixels(
    data: Buffer, init: VideoFrameBufferInit, format: VideoPixelFormat, *, coded_size: Size
) -> wrtc.VideoFrameBuffer:
    coded_rect = DOMRectReadOnly(0, 0, coded_size.width, coded_size.height)
    rect = parse_visible_rect(coded_rect, init.visible_rect, coded_size=coded_size, format=format)
    planes = visible_planes(data, rect, format, coded_size=coded_size, layout=init.layout)
    return wrtc.VideoFrameBuffer.fromData(format.value, int(rect.width), int(rect.height), data, planes)


def _color_space(init: VideoFrameBufferInit, format: VideoPixelFormat) -> VideoColorSpace:
    if init.color_space is not None:
        return VideoColorSpace._from_init(init.color_space)
    return SRGB if format in RGB_FORMATS else REC709


def _nearest_right_angle(rotation: float) -> int:
    if not math.isfinite(rotation):
        msg = f'The rotation must be finite, not {rotation!r}'
        raise TypeError(msg)
    return math.floor(rotation / 90 + 0.5) * 90 % 360


def _is_sideways(rotation: int) -> bool:
    return rotation in {90, 270}


def _rotated(size: Size, rotation: int) -> Size:
    return Size(size.height, size.width) if _is_sideways(rotation) else size


def _copy_metadata(metadata: VideoFrameMetadata | None) -> VideoFrameMetadata:
    if metadata is None:
        return VideoFrameMetadata()
    if not isinstance(metadata, VideoFrameMetadata):
        msg = f'metadata is a VideoFrameMetadata, not {type(metadata).__name__}'
        raise TypeError(msg)
    try:
        return copy.deepcopy(metadata)
    except (TypeError, copy.Error) as e:
        raise DataCloneError(str(e)) from None


class VideoFrame(Closable):
    """One frame of video. It holds the pixels along with how and when to show them.

    A frame holds its pixels until :meth:`close` is called or a ``with`` block around it ends. Close every frame
    once done with it, including frames read from a track. A frame that is garbage collected while open emits a
    :obj:`ResourceWarning`.

    See :mdn:`VideoFrame`.

    Args:
        source: A bytes-like buffer of pixels, which is copied into the frame. It can also be another
            :obj:`VideoFrame`, whose pixels are shared without copying.
        init (:obj:`webrtc.VideoFrameBufferInit` or :obj:`webrtc.VideoFrameInit`, optional): The options. A
            buffer requires a :obj:`webrtc.VideoFrameBufferInit`, and a frame takes an optional
            :obj:`webrtc.VideoFrameInit`.

    Raises:
        TypeError: If the source or the options are invalid, or the buffer is too small for them.
        webrtc.InvalidStateError: If the source frame is closed.

    Example::

        frame = webrtc.VideoFrame(
            i420, webrtc.VideoFrameBufferInit(format='I420', coded_width=640, coded_height=480, timestamp=0)
        )
    """

    _resource: wrtc.VideoFrameBuffer | None
    _format: VideoPixelFormat
    _visible_rect: DOMRectReadOnly
    _display_size: Size
    _rotation: int
    _flip: bool
    _timestamp: int
    _duration: int | None
    _color_space: VideoColorSpace
    _metadata: VideoFrameMetadata

    @overload
    def __init__(self, image: VideoFrame, /, init: VideoFrameInit | None = None) -> None: ...

    @overload
    def __init__(self, data: Buffer, /, init: VideoFrameBufferInit) -> None: ...

    def __init__(
        self,
        source: Buffer | VideoFrame,
        /,
        init: VideoFrameBufferInit | VideoFrameInit | None = None,
    ) -> None:
        self._resource = None
        if isinstance(source, VideoFrame):
            if isinstance(init, VideoFrameBufferInit):
                msg = 'A VideoFrame of a VideoFrame takes a VideoFrameInit'
                raise TypeError(msg)
            self._init_from_frame(source, init if init is not None else VideoFrameInit())
        elif is_buffer(source):
            if not isinstance(init, VideoFrameBufferInit):
                msg = 'A VideoFrame of a buffer needs a VideoFrameBufferInit'
                raise TypeError(msg)
            self._init_from_buffer(source, init)
        else:
            msg = f'A VideoFrame is created from a buffer or a VideoFrame, not {type(source).__name__}'
            raise TypeError(msg)

    def _init_from_buffer(self, data: Buffer, init: VideoFrameBufferInit) -> None:
        format = enum_member(VideoPixelFormat, init.format)
        coded_size = _coded_size(init)
        display_size = _requested_display_size(init)
        timestamp = timestamp_in_microseconds(init.timestamp)

        transfer = Transfer(init.transfer)
        resource = _visible_pixels(data, init, format, coded_size=coded_size)
        size = Size(resource.width, resource.height)
        rotation = _nearest_right_angle(init.rotation)

        self._format = format
        self._visible_rect = DOMRectReadOnly(0, 0, size.width, size.height)
        self._display_size = display_size if display_size is not None else _rotated(size, rotation)
        self._rotation = rotation
        self._flip = bool(init.flip)
        self._timestamp = timestamp
        self._duration = init.duration
        self._color_space = _color_space(init, format)
        transfer.detach()
        self._metadata = _copy_metadata(init.metadata)
        self._resource = resource

    def _init_from_frame(self, source: VideoFrame, init: VideoFrameInit) -> None:
        resource = source._open_resource()
        display_size = _requested_display_size(init)

        format = source._format
        if AlphaOption(init.alpha) == AlphaOption.discard and has_alpha(format):
            resource = resource.withoutAlpha()
            format = without_alpha(format)

        coded_size = Size(resource.width, resource.height)
        rect = parse_visible_rect(source._visible_rect, init.visible_rect, coded_size=coded_size, format=format)
        rotation = source._rotated_by(_nearest_right_angle(init.rotation))
        if display_size is None:
            is_cropped = init.visible_rect is not None
            unrotated = source._scaled_like_display(rect) if is_cropped else source._unrotated_display_size()
            display_size = _rotated(unrotated, rotation)

        self._format = format
        self._visible_rect = rect
        self._display_size = display_size
        self._rotation = rotation
        self._flip = source._flip != bool(init.flip)
        self._timestamp = init.timestamp if init.timestamp is not None else source._timestamp
        self._duration = init.duration if init.duration is not None else source._duration
        self._color_space = source._color_space
        self._metadata = _copy_metadata(init.metadata) if init.metadata is not None else source._metadata
        self._resource = resource

    def _rotated_by(self, rotation: int) -> int:
        # spec: a frame is mirrored before it is rotated, so a mirrored one turns the other way
        turn = -rotation if self._flip else rotation
        return (self._rotation + turn) % 360

    def _unrotated_display_size(self) -> Size:
        return _rotated(self._display_size, self._rotation)

    def _scaled_like_display(self, rect: DOMRectReadOnly) -> Size:
        shown = self._unrotated_display_size()
        width = round(rect.width * (shown.width / self._visible_rect.width))
        height = round(rect.height * (shown.height / self._visible_rect.height))
        if width == 0 or height == 0:
            msg = 'The display size would be zero'
            raise TypeError(msg)
        return Size(width, height)

    @classmethod
    def _from_native(cls, native: tuple[wrtc.VideoFrameBuffer, int, int, int]) -> VideoFrame:
        resource, timestamp, rotation, rtp_timestamp = native
        size = Size(resource.width, resource.height)

        frame = cls.__new__(cls)
        frame._format = VideoPixelFormat(resource.format)
        frame._visible_rect = DOMRectReadOnly(0, 0, size.width, size.height)
        frame._display_size = _rotated(size, rotation)
        frame._rotation = rotation
        frame._flip = False
        frame._timestamp = timestamp
        frame._duration = None
        frame._color_space = REC601
        frame._metadata = VideoFrameMetadata(rtp_timestamp if rtp_timestamp != 0 else None)
        frame._resource = resource
        return frame

    def _open_resource(self) -> wrtc.VideoFrameBuffer:
        resource = self._resource
        if resource is None:
            msg = 'The frame is closed'
            raise InvalidStateError(msg)
        return resource

    def _take_resource(self) -> wrtc.VideoFrameBuffer:
        resource = self._open_resource()
        rect = self._visible_rect
        if (rect.x, rect.y, rect.width, rect.height) != (0, 0, resource.width, resource.height):
            resource = cropped(resource, format=self._format, visible_rect=rect)
        self._resource = None
        return resource

    def __del__(self) -> None:
        if getattr(self, '_resource', None) is not None:
            warnings.warn('A VideoFrame was garbage collected without being closed', ResourceWarning, stacklevel=2)

    @property
    def format(self) -> VideoPixelFormat | None:
        """:obj:`webrtc.VideoPixelFormat`, optional: The pixel format, or :obj:`None` once closed.

        See :mdn:`VideoFrame/format`.
        """
        return self._format if self._resource is not None else None

    @property
    def coded_width(self) -> int:
        """:obj:`int`: The width of the stored pixels, or 0 once closed.

        See :mdn:`VideoFrame/codedWidth`.
        """
        resource = self._resource
        return resource.width if resource is not None else 0

    @property
    def coded_height(self) -> int:
        """:obj:`int`: The height of the stored pixels, or 0 once closed.

        See :mdn:`VideoFrame/codedHeight`.
        """
        resource = self._resource
        return resource.height if resource is not None else 0

    @property
    def coded_rect(self) -> DOMRectReadOnly | None:
        """:obj:`webrtc.DOMRectReadOnly`, optional: A rectangle of all the stored pixels, or :obj:`None` once closed.

        See :mdn:`VideoFrame/codedRect`.
        """
        resource = self._resource
        if resource is None:
            return None
        return DOMRectReadOnly(0, 0, resource.width, resource.height)

    @property
    def visible_rect(self) -> DOMRectReadOnly | None:
        """:obj:`webrtc.DOMRectReadOnly`, optional: The part of the stored pixels to show, or :obj:`None` once closed.

        See :mdn:`VideoFrame/visibleRect`.
        """
        return self._visible_rect if self._resource is not None else None

    @property
    def rotation(self) -> int:
        """:obj:`int`: The clockwise rotation to apply when showing the frame, which is 0, 90, 180 or 270.

        Frames from a track carry the rotation that the sender signalled. The pixels themselves are not rotated.

        See :mdn:`VideoFrame/rotation`.
        """
        return self._rotation

    @property
    def flip(self) -> bool:
        """:obj:`bool`: Whether to mirror the frame horizontally when showing it, before :attr:`rotation`.

        See :mdn:`VideoFrame/flip`.
        """
        return self._flip

    @property
    def display_width(self) -> int:
        """:obj:`int`: The width to show the frame at after rotation, or 0 once closed.

        See :mdn:`VideoFrame/displayWidth`.
        """
        return self._display_size.width if self._resource is not None else 0

    @property
    def display_height(self) -> int:
        """:obj:`int`: The height to show the frame at after rotation, or 0 once closed.

        See :mdn:`VideoFrame/displayHeight`.
        """
        return self._display_size.height if self._resource is not None else 0

    @property
    def timestamp(self) -> int:
        """:obj:`int`: The presentation time in microseconds, kept after closing.

        See :mdn:`VideoFrame/timestamp`.
        """
        return self._timestamp

    @property
    def duration(self) -> int | None:
        """:obj:`int`, optional: The duration in microseconds, or :obj:`None` if unknown, as for frames from a track.

        See :mdn:`VideoFrame/duration`.
        """
        return self._duration

    @property
    def color_space(self) -> VideoColorSpace:
        """:obj:`webrtc.VideoColorSpace`: The color space of the pixels, kept after closing.

        See :mdn:`VideoFrame/colorSpace`.
        """
        return self._color_space

    def metadata(self) -> VideoFrameMetadata:
        """Returns a copy of the frame's extra facts, like the RTP timestamp of a frame received from a peer.

        See :mdn:`VideoFrame/metadata`.

        Returns:
            :obj:`webrtc.VideoFrameMetadata`: A deep copy, so changing it leaves the frame untouched.

        Raises:
            webrtc.InvalidStateError: If the frame is closed.
        """
        _ = self._open_resource()
        return _copy_metadata(self._metadata)

    def _plan_copy(self, options: VideoFrameCopyToOptions | None) -> CopyPlan:
        resource = self._open_resource()
        if options is None:
            options = VideoFrameCopyToOptions()
        return plan_copy(resource, options, format=self._format, visible_rect=self._visible_rect)

    def allocation_size(self, options: VideoFrameCopyToOptions | None = None) -> int:
        """Computes the minimum destination size for :meth:`copy_to` with the same options.

        See :mdn:`VideoFrame/allocationSize`.

        Args:
            options (:obj:`webrtc.VideoFrameCopyToOptions`, optional): What to copy and how.

        Returns:
            :obj:`int`: The number of bytes.

        Raises:
            webrtc.InvalidStateError: If the frame is closed.
            TypeError: If the options are invalid, like a rectangle outside the frame or overlapping planes.
            webrtc.NotSupportedError: If the format or color space can't be converted to.
        """
        return self._plan_copy(options).size

    def copy_to(
        self, destination: bytearray | memoryview, options: VideoFrameCopyToOptions | None = None
    ) -> asyncio.Future[list[PlaneLayout]]:
        """Copies the pixels into a buffer, converting them to RGB if asked.

        The copy happens before this returns, so the future is already done. Call it from a running event loop.
        Errors are set on the future and not raised. RGB conversion uses the frame's matrix and range.

        See :mdn:`VideoFrame/copyTo`.

        Args:
            destination (:obj:`bytearray` or writable :obj:`memoryview`): The buffer to write to, at least
                :meth:`allocation_size` bytes long.
            options (:obj:`webrtc.VideoFrameCopyToOptions`, optional): What to copy and how.

        Returns:
            :obj:`asyncio.Future`: Resolves to a :obj:`list` of :obj:`webrtc.PlaneLayout` that says where each plane was
            written. It fails with the errors of :meth:`allocation_size`, or :obj:`TypeError` if the buffer is too
            small.
        """
        future = asyncio.get_running_loop().create_future()
        try:
            future.set_result(self._copy_to(destination, options))
        except (TypeError, ValueError, LookupError, RuntimeError, RTCException) as e:
            future.set_exception(e)
        return future

    def _copy_to(
        self, destination: bytearray | memoryview, options: VideoFrameCopyToOptions | None
    ) -> list[PlaneLayout]:
        return copy_pixels(self._plan_copy(options), destination, self._color_space)

    def clone(self) -> VideoFrame:
        """Creates another frame that shares these pixels without copying them. Each frame must be closed separately.

        See :mdn:`VideoFrame/clone`.

        Returns:
            :obj:`VideoFrame`: The new frame.

        Raises:
            webrtc.InvalidStateError: If the frame is closed.
        """
        resource = self._open_resource()
        frame = VideoFrame.__new__(VideoFrame)
        frame.__dict__.update(self.__dict__)
        frame._resource = resource
        return frame

    def close(self) -> None:
        """Releases this frame's hold on the pixels. Closing a closed frame does nothing.

        After that, the size and rectangle attributes read as empty, and most methods raise
        :obj:`webrtc.InvalidStateError`.

        See :mdn:`VideoFrame/close`.
        """
        self._resource = None

    def __repr__(self) -> str:
        resource = self._resource
        if resource is None:
            return '<webrtc.VideoFrame closed>'
        return (
            f'<webrtc.VideoFrame {self._format.value} {resource.width}x{resource.height} timestamp={self._timestamp}>'
        )

    #: Alias for :attr:`coded_width`
    codedWidth = coded_width
    #: Alias for :attr:`coded_height`
    codedHeight = coded_height
    #: Alias for :attr:`coded_rect`
    codedRect = coded_rect
    #: Alias for :attr:`visible_rect`
    visibleRect = visible_rect
    #: Alias for :attr:`display_width`
    displayWidth = display_width
    #: Alias for :attr:`display_height`
    displayHeight = display_height
    #: Alias for :attr:`color_space`
    colorSpace = color_space
    #: Alias for :meth:`allocation_size`
    allocationSize = allocation_size
    #: Alias for :meth:`copy_to`
    copyTo = copy_to
