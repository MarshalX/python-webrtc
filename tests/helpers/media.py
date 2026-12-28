#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Tracks and frames: sent, written, read and copied."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from typing import TYPE_CHECKING, Callable

import webrtc
from tests.helpers.negotiation import connect
from tests.helpers.timing import seconds
from tests.helpers.waiting import WAIT, wait_for_event

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable


def copy_frame(
    frame: webrtc.RTCEncodedVideoFrame | webrtc.RTCEncodedAudioFrame,
) -> webrtc.RTCEncodedVideoFrame | webrtc.RTCEncodedAudioFrame:
    """A copy of an encoded frame, by the constructor of its kind."""
    if isinstance(frame, webrtc.RTCEncodedVideoFrame):
        return webrtc.RTCEncodedVideoFrame(frame)
    return webrtc.RTCEncodedAudioFrame(frame)


async def wait_until_unmuted(track: webrtc.MediaStreamTrack, timeout: float = WAIT) -> None:
    """Waits until media arrives on a remote track, which may take longer than connecting."""
    if track.muted:
        await wait_for_event(track, 'unmute', timeout)


def capture_mode(track: webrtc.MediaStreamTrack) -> tuple[int | None, int | None, float | None]:
    """The width, height and frame rate a camera track captures at."""
    settings = track.get_settings()
    return settings.width, settings.height, settings.frame_rate


def reader_of(
    track: webrtc.MediaStreamTrack, max_buffer_size: int | None = None
) -> webrtc.ReadableStreamDefaultReader[webrtc.VideoFrame | webrtc.AudioData]:
    """A reader of a new processor of the track."""
    init = webrtc.MediaStreamTrackProcessorInit(track, max_buffer_size=max_buffer_size)
    return webrtc.MediaStreamTrackProcessor(init).readable.get_reader()


async def connect_track(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    track: webrtc.MediaStreamTrack,
    *,
    timeout: float = WAIT,
) -> webrtc.MediaStreamTrack:
    """Sends a track from the caller, connects, and returns the remote track of the callee."""
    caller.add_track(track)
    track_event = wait_for_event(callee, 'track', timeout)
    await connect(caller, callee, timeout)
    event = await track_event
    assert isinstance(event, webrtc.RTCTrackEvent)
    return event.track


async def write_video(
    generator: webrtc.VideoTrackGenerator,
    data: bytes,
    size: tuple[int, int],
    *,
    stop: asyncio.Event,
    interval: float = 1 / 30,
) -> None:
    """Writes I420 frames of the data and the size to a generator, one an interval, until stopped."""
    width, height = size
    init = webrtc.VideoFrameBufferInit(format='I420', coded_width=width, coded_height=height, timestamp=0)
    await write_frames(generator, data, init, stop=stop, interval=interval)


async def write_frames(
    generator: webrtc.VideoTrackGenerator,
    data: bytes,
    init: webrtc.VideoFrameBufferInit,
    *,
    stop: asyncio.Event,
    interval: float = 1 / 30,
) -> None:
    """Writes frames of the data and the init to a generator, one an interval and timed as such, until stopped."""
    writer = generator.writable.get_writer()
    timestamp = 0
    while not stop.is_set():
        await writer.write(webrtc.VideoFrame(data, dataclasses.replace(init, timestamp=timestamp)))
        timestamp += round(interval * 1_000_000)
        await asyncio.sleep(interval)

    writer.release_lock()


@contextlib.asynccontextmanager
async def writing(write: Callable[..., Awaitable[None]], *args: object, **kwargs: object) -> AsyncGenerator[None]:
    """Runs write(*args, stop=stop, **kwargs) in a task for the block, then stops it."""
    stop = asyncio.Event()
    task = asyncio.ensure_future(write(*args, stop=stop, **kwargs))
    try:
        yield
    finally:
        stop.set()
        await asyncio.wait_for(task, seconds(10))


def codecs_of(mime_type: str) -> list[webrtc.RTCRtpCodec]:
    kind = 'video' if mime_type.startswith('video/') else 'audio'
    capabilities = webrtc.RTCRtpSender.get_capabilities(kind)
    assert capabilities is not None
    return [codec for codec in capabilities.codecs if codec.mime_type == mime_type]
