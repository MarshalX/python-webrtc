#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Video between the tracks of a connection and the frames of a pipeline: RGB images."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from loguru import logger

import webrtc

if TYPE_CHECKING:
    from numpy.typing import NDArray
    from pipecat.frames.frames import OutputImageRawFrame

_MICROSECONDS = 1_000_000
_RGBX = webrtc.VideoFrameCopyToOptions(format='RGBX')


@dataclass(frozen=True)
class _ImageFormat:
    pixel_bytes: int
    sent_as: webrtc.VideoPixelFormat


_RGB = _ImageFormat(3, webrtc.VideoPixelFormat.RGBX)
_RGBA = _ImageFormat(4, webrtc.VideoPixelFormat.RGBA)
_IMAGE_FORMATS: dict[str | None, _ImageFormat] = {None: _RGB, 'RGB': _RGB, 'RGBA': _RGBA}


@dataclass(frozen=True)
class RgbImage:
    """An image of 3 bytes a pixel, row after row, and its width and height."""

    pixels: bytes
    size: tuple[int, int]


def video_image(frame: webrtc.VideoFrame) -> RgbImage:
    """The visible pixels of a frame as RGB, turned as it's shown.

    Args:
        frame: The frame, which stays open.

    Returns:
        The image.

    Raises:
        ValueError: If the frame is closed.
    """
    rect = frame.visible_rect
    if rect is None:
        msg = 'The frame is closed'
        raise ValueError(msg)
    width = int(rect.width)
    height = int(rect.height)

    rgbx = np.empty(frame.allocation_size(_RGBX), np.uint8)
    finished_copy = frame.copy_to(memoryview(rgbx), _RGBX)
    _ = finished_copy.result()
    rgb = _turned_as_shown(rgbx.reshape(height, width, 4)[:, :, :3], frame)

    shown_height, shown_width = rgb.shape[:2]
    return RgbImage(rgb.tobytes(), (shown_width, shown_height))


def _turned_as_shown(rgb: NDArray[np.uint8], frame: webrtc.VideoFrame) -> NDArray[np.uint8]:
    if frame.flip:
        rgb = rgb[:, ::-1]
    clockwise_turns = frame.rotation // 90
    return np.rot90(rgb, k=-clockwise_turns)


class VideoWriter:
    """Sends RGB or RGBA images on a generated video track, as written."""

    def __init__(self) -> None:
        self._generator = webrtc.VideoTrackGenerator()
        self._writer = self._generator.writable.get_writer()
        self._start: float | None = None
        self._rgbx_copied_by_each_frame: NDArray[np.uint8] | None = None
        self._closed = False

    @property
    def track(self) -> webrtc.MediaStreamTrack:
        """The track carrying the images."""
        return self._generator.track

    async def write(self, image: OutputImageRawFrame) -> bool:
        """Sends an image now.

        Args:
            image: ``RGB``, ``RGBA``, or no format for RGB.

        Returns:
            Whether it was sent: not once closed, or for another format or a size that doesn't fit.
        """
        if self._closed:
            return False
        width, height = image.size
        image_format = _IMAGE_FORMATS.get(image.format)
        if image_format is None or len(image.image) != width * height * image_format.pixel_bytes:
            logger.error('Not sending a {}x{} image of format {}', width, height, image.format)
            return False
        pixel_format = image_format.sent_as

        loop = asyncio.get_running_loop()
        if self._start is None:
            self._start = loop.time()
        timestamp = round((loop.time() - self._start) * _MICROSECONDS)

        init = webrtc.VideoFrameBufferInit(
            format=pixel_format, coded_width=width, coded_height=height, timestamp=timestamp
        )
        needs_fourth_bytes = pixel_format == webrtc.VideoPixelFormat.RGBX
        pixels = self._with_fourth_bytes(image.image, width, height) if needs_fourth_bytes else image.image
        await self._writer.write(webrtc.VideoFrame(pixels, init))
        return True

    def close(self) -> None:
        """Ends the track."""
        self._closed = True
        self._writer.release_lock()
        self.track.stop()

    def _with_fourth_bytes(self, rgb: bytes, width: int, height: int) -> NDArray[np.uint8]:
        if self._rgbx_copied_by_each_frame is None or self._rgbx_copied_by_each_frame.shape != (height, width, 4):
            self._rgbx_copied_by_each_frame = np.full((height, width, 4), 255, np.uint8)
        self._rgbx_copied_by_each_frame[:, :, :3] = np.frombuffer(rgb, np.uint8).reshape(height, width, 3)
        return self._rgbx_copied_by_each_frame
