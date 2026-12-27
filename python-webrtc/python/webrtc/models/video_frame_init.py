#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The dictionaries that create, describe and copy a WebCodecs :obj:`webrtc.VideoFrame`."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar

from webrtc.enums import (
    AlphaOption,
    AlphaOptionValue,
    PredefinedColorSpace,
    PredefinedColorSpaceValue,
    VideoPixelFormat,
    VideoPixelFormatValue,
)
from webrtc.models.dom_rect import DOMRectInit, DOMRectReadOnly
from webrtc.models.video_color_space import VideoColorSpace, VideoColorSpaceInit
from webrtc.utils.dictionary import Dictionary
from webrtc.utils.names import Alias, alias

if TYPE_CHECKING:
    from typing_extensions import Buffer


@dataclass
class PlaneLayout(Dictionary):
    """The position of one plane of pixels in a buffer.

    See :mdn:`VideoFrame/copyTo`.

    Args:
        offset (:obj:`int`): The index of the plane's first byte in the buffer.
        stride (:obj:`int`): The number of bytes from the start of one row to the start of the next, padding included.
    """

    offset: int
    stride: int


@dataclass
class VideoFrameMetadata(Dictionary):
    """Extra facts about a frame, returned by :meth:`webrtc.VideoFrame.metadata`.

    See :mdn:`VideoFrame/metadata`.

    Args:
        rtp_timestamp (:obj:`int`, optional): The RTP timestamp of a frame received from a remote peer, or
            :obj:`None` for local frames.
    """

    rtp_timestamp: int | None = None

    #: Alias for :attr:`rtp_timestamp`
    rtpTimestamp: ClassVar[Alias[int | None]] = alias('rtp_timestamp')


@dataclass
class VideoFrameBufferInit(Dictionary):
    """Options to create a :obj:`webrtc.VideoFrame` from a buffer of pixels.

    Only the pixels of the visible rectangle are kept. They become the whole frame, so its coded size is the size
    of ``visible_rect``.

    See :mdn:`VideoFrame/VideoFrame`.

    Args:
        format (:obj:`webrtc.VideoPixelFormat`): The pixel format of the buffer.
        coded_width (:obj:`int`): The width of the pixels in the buffer, which must be positive.
        coded_height (:obj:`int`): The height of the pixels in the buffer, which must be positive.
        timestamp (:obj:`int`): The presentation time in microseconds.
        duration (:obj:`int`, optional): The duration in microseconds.
        layout (:obj:`list` of :obj:`webrtc.PlaneLayout`, optional): The offset and stride of each plane in the buffer.
            By default, the planes are tightly packed one after another.
        visible_rect (:obj:`webrtc.DOMRectInit`, optional): The part of the pixels to keep. Its coordinates are integers
            aligned to the chroma subsampling. All the pixels are kept by default.
        rotation (:obj:`float`, optional): The clockwise rotation to apply when showing the frame, rounded to the
            nearest multiple of 90.
        flip (:obj:`bool`, optional): Whether to mirror the frame horizontally when showing it, before rotating.
        display_width (:obj:`int`, optional): The width to show the frame at, given together with
            ``display_height``. By default, the display size is the visible size after rotation.
        display_height (:obj:`int`, optional): The height to show the frame at, given together with
            ``display_width``.
        color_space (:obj:`webrtc.VideoColorSpaceInit`, optional): The color space. By default, it's sRGB for RGB
            formats and BT.709 with a limited range for the others.
        metadata (:obj:`VideoFrameMetadata`, optional): Extra facts about the frame, deep-copied.
        transfer (:obj:`list` of bytes-like buffers, optional): Buffers to give up to the frame. The pixels are
            copied regardless. Transferred :obj:`memoryview` objects are released, but other buffers stay usable.
    """

    format: VideoPixelFormat | VideoPixelFormatValue
    coded_width: int
    coded_height: int
    timestamp: int
    duration: int | None = None
    layout: list[PlaneLayout] | None = None
    visible_rect: DOMRectInit | DOMRectReadOnly | None = None
    rotation: float = 0
    flip: bool = False
    display_width: int | None = None
    display_height: int | None = None
    color_space: VideoColorSpaceInit | VideoColorSpace | None = None
    metadata: VideoFrameMetadata | None = None
    transfer: list[Buffer] = field(default_factory=list)

    _nested_types: ClassVar[dict[str, type[Dictionary]]] = {
        'layout': PlaneLayout,
        'visible_rect': DOMRectInit,
        'color_space': VideoColorSpaceInit,
        'metadata': VideoFrameMetadata,
    }

    #: Alias for :attr:`coded_width`
    codedWidth: ClassVar[Alias[int]] = alias('coded_width')
    #: Alias for :attr:`coded_height`
    codedHeight: ClassVar[Alias[int]] = alias('coded_height')
    #: Alias for :attr:`visible_rect`
    visibleRect: ClassVar[Alias[DOMRectInit | DOMRectReadOnly | None]] = alias('visible_rect')
    #: Alias for :attr:`display_width`
    displayWidth: ClassVar[Alias[int | None]] = alias('display_width')
    #: Alias for :attr:`display_height`
    displayHeight: ClassVar[Alias[int | None]] = alias('display_height')
    #: Alias for :attr:`color_space`
    colorSpace: ClassVar[Alias[VideoColorSpaceInit | VideoColorSpace | None]] = alias('color_space')


@dataclass
class VideoFrameInit(Dictionary):
    """Options to create a :obj:`webrtc.VideoFrame` from another one. Anything left out is taken from the source frame.

    The new frame shares the pixels of the source and always keeps its color space.

    See :mdn:`VideoFrame/VideoFrame`.

    Args:
        timestamp (:obj:`int`, optional): The presentation time in microseconds.
        duration (:obj:`int`, optional): The duration in microseconds.
        alpha (:obj:`webrtc.AlphaOption`, optional): Whether to keep the alpha channel. With ``discard``, the frame
            switches to the matching format without alpha.
        visible_rect (:obj:`webrtc.DOMRectInit`, optional): The part of the source's coded pixels to show. Its
            coordinates are integers aligned to the chroma subsampling. Unless the display size is given, it's scaled
            to match.
        rotation (:obj:`float`, optional): A clockwise rotation added to the source's, rounded to the nearest
            multiple of 90.
        flip (:obj:`bool`, optional): Whether to mirror the frame horizontally. It toggles the source's flip.
        display_width (:obj:`int`, optional): The width to show the frame at, given together with
            ``display_height``.
        display_height (:obj:`int`, optional): The height to show the frame at, given together with
            ``display_width``.
        metadata (:obj:`VideoFrameMetadata`, optional): Extra facts that replace the source's, deep-copied.
    """

    timestamp: int | None = None
    duration: int | None = None
    alpha: AlphaOption | AlphaOptionValue = AlphaOption.keep
    visible_rect: DOMRectInit | DOMRectReadOnly | None = None
    rotation: float = 0
    flip: bool = False
    display_width: int | None = None
    display_height: int | None = None
    metadata: VideoFrameMetadata | None = None

    _nested_types: ClassVar[dict[str, type[Dictionary]]] = {'visible_rect': DOMRectInit, 'metadata': VideoFrameMetadata}

    #: Alias for :attr:`visible_rect`
    visibleRect: ClassVar[Alias[DOMRectInit | DOMRectReadOnly | None]] = alias('visible_rect')
    #: Alias for :attr:`display_width`
    displayWidth: ClassVar[Alias[int | None]] = alias('display_width')
    #: Alias for :attr:`display_height`
    displayHeight: ClassVar[Alias[int | None]] = alias('display_height')


@dataclass
class VideoFrameCopyToOptions(Dictionary):
    """Options for :meth:`webrtc.VideoFrame.copy_to` and :meth:`webrtc.VideoFrame.allocation_size`.

    See :mdn:`VideoFrame/copyTo`.

    Args:
        rect (:obj:`webrtc.DOMRectInit`, optional): The part of the coded pixels to copy. Its coordinates are integers
            aligned to the chroma subsampling. By default, the visible rectangle is copied.
        layout (:obj:`list` of :obj:`webrtc.PlaneLayout`, optional): Where to write each plane in the destination.
            By default, the planes are tightly packed one after another.
        format (:obj:`webrtc.VideoPixelFormat`, optional): The format to write. It's either the frame's own
            format, or one of ``RGBA``, ``RGBX``, ``BGRA`` and ``BGRX`` to convert to RGB.
        color_space (:obj:`webrtc.PredefinedColorSpace`, optional): The color space of an RGB conversion. Only
            ``srgb`` is supported, and it's the default.
    """

    rect: DOMRectInit | DOMRectReadOnly | None = None
    layout: list[PlaneLayout] | None = None
    format: VideoPixelFormat | VideoPixelFormatValue | None = None
    color_space: PredefinedColorSpace | PredefinedColorSpaceValue | None = None

    _nested_types: ClassVar[dict[str, type[Dictionary]]] = {'rect': DOMRectInit, 'layout': PlaneLayout}

    #: Alias for :attr:`color_space`
    colorSpace: ClassVar[Alias[PredefinedColorSpace | PredefinedColorSpaceValue | None]] = alias('color_space')
