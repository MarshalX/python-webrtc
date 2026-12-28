#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Video through a connection: its pixels and timestamps, sent on by a relay, and its end."""

from __future__ import annotations

import asyncio
import gc
import weakref
from typing import TYPE_CHECKING, cast

import pytest

import webrtc
from tests.helpers.media import connect_track, reader_of, write_frames, write_video, writing
from tests.helpers.timing import seconds
from tests.media_e2e.solid_frames import BT601_LIMITED_GRAY, BT601_LIMITED_RED, HEIGHT, WIDTH, solid_i420, solid_nv12

if TYPE_CHECKING:
    from collections.abc import Callable

    from typing_extensions import TypeAlias

    from tests.helpers.typed import CreatePC

    Reader: TypeAlias = webrtc.ReadableStreamDefaultReader[webrtc.VideoFrame | webrtc.AudioData]

TIMEOUT = seconds(20)
FRAMES_IN_A_SECOND = 30
REPORTS_FOR_AN_NTP_ESTIMATE = 2
ENCODING_NOISE = 25
SECONDS_WITHOUT_FRAMES_ONCE_STOPPED = 0.5


async def close_next_frame(reader: Reader, timeout: float) -> None:
    cast('webrtc.VideoFrame', (await asyncio.wait_for(reader.read(), timeout)).value).close()


def center_pixel(rgba: bytearray) -> bytearray:
    """The RGBA of the pixel at the center of a frame."""
    center = (HEIGHT // 2 * WIDTH + WIDTH // 2) * 4
    return rgba[center : center + 4]


async def read_frames(reader: Reader, count: int) -> tuple[list[int], bytearray]:
    """Reads frames of the size, returns their timestamps and the last one in RGBA."""
    timestamps: list[int] = []
    for _ in range(count):
        frame = (await asyncio.wait_for(reader.read(), TIMEOUT)).value
        assert isinstance(frame, webrtc.VideoFrame)
        assert (frame.coded_width, frame.coded_height) == (WIDTH, HEIGHT)
        rtp_timestamp = frame.metadata().rtp_timestamp
        assert rtp_timestamp is not None
        assert rtp_timestamp > 0
        timestamps.append(frame.timestamp)
        rgba = bytearray(frame.allocation_size(webrtc.VideoFrameCopyToOptions(format='RGBA')))
        await frame.copy_to(rgba, webrtc.VideoFrameCopyToOptions(format='RGBA'))
        frame.close()
    return timestamps, rgba


@pytest.mark.asyncio
@pytest.mark.parametrize(('format', 'solid'), [('I420', solid_i420), ('NV12', solid_nv12)])
async def test_frames_arrive_in_their_color_and_size_with_increasing_timestamps(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    *,
    format: webrtc.VideoPixelFormatValue,
    solid: Callable[[int, int, int], bytes],
) -> None:
    """Frames of one color arrive in that color, at their size, with increasing timestamps."""
    generator = webrtc.VideoTrackGenerator()
    init = webrtc.VideoFrameBufferInit(format=format, coded_width=WIDTH, coded_height=HEIGHT, timestamp=0)

    async with writing(write_frames, generator, solid(*BT601_LIMITED_RED), init):
        remote = await connect_track(caller, callee, generator.track, timeout=TIMEOUT)
        reader = reader_of(remote, max_buffer_size=5)
        timestamps, rgba = await read_frames(reader, 10)
        await reader.cancel()
    generator.track.stop()

    r, g, b, a = center_pixel(rgba)
    assert r > 255 - ENCODING_NOISE
    assert g < ENCODING_NOISE
    assert b < ENCODING_NOISE
    assert a == 255
    assert timestamps == sorted(set(timestamps))


async def sender_reports(pc: webrtc.RTCPeerConnection) -> int:
    report = await pc.get_stats()
    return sum(
        stats.reports_sent
        for stats in report.values()
        if isinstance(stats, webrtc.RTCRemoteOutboundRtpStreamStats) and stats.reports_sent is not None
    )


@pytest.mark.asyncio
async def test_relayed_video_outlasts_the_sender_reports(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, create_pc: CreatePC
) -> None:
    """A remote video track sent on another connection keeps sending once its RTCP sender reports arrive."""
    relay, sink = create_pc(), create_pc()
    generator = webrtc.VideoTrackGenerator()
    async with writing(write_video, generator, solid_i420(*BT601_LIMITED_GRAY), (WIDTH, HEIGHT)):
        remote = await connect_track(caller, callee, generator.track, timeout=TIMEOUT)
        relayed = await connect_track(relay, sink, remote, timeout=TIMEOUT)
        reader = reader_of(relayed, max_buffer_size=5)

        deadline = asyncio.get_running_loop().time() + TIMEOUT
        while await sender_reports(callee) < REPORTS_FOR_AN_NTP_ESTIMATE:
            assert asyncio.get_running_loop().time() < deadline, 'no RTCP sender reports arrived'
            for _ in range(10):
                await close_next_frame(reader, TIMEOUT)

        for _ in range(FRAMES_IN_A_SECOND):
            await close_next_frame(reader, seconds(1))
        await reader.cancel()
    generator.track.stop()


@pytest.mark.asyncio
async def test_a_remote_video_track_has_one_sender_a_connection(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, create_pc: CreatePC
) -> None:
    """Adding a remote video track again is refused, also through a new wrapper of it."""
    generator = webrtc.VideoTrackGenerator()
    remote = await connect_track(caller, callee, generator.track, timeout=TIMEOUT)
    relay = create_pc()
    clone = remote.clone()
    sender = relay.add_track(clone)

    with pytest.raises(webrtc.InvalidAccessError):
        relay.add_track(clone)

    wrapper = weakref.ref(clone)
    del clone
    _ = gc.collect()
    assert wrapper() is None

    again = sender.track
    assert again is not None
    with pytest.raises(webrtc.InvalidAccessError):
        relay.add_track(again)
    generator.track.stop()


@pytest.mark.asyncio
async def test_remote_track_end_closes_the_processor(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """The processor of a remote track closes when the remote peer stops sending it."""
    generator = webrtc.VideoTrackGenerator()
    async with writing(write_video, generator, solid_i420(*BT601_LIMITED_GRAY), (WIDTH, HEIGHT)):
        remote = await connect_track(caller, callee, generator.track, timeout=TIMEOUT)
        reader = reader_of(remote)
        frame = (await asyncio.wait_for(reader.read(), TIMEOUT)).value
        assert isinstance(frame, webrtc.VideoFrame)
        frame.close()

        callee.close()
        await asyncio.wait_for(reader.closed, TIMEOUT)
    generator.track.stop()


@pytest.mark.asyncio
async def test_stopped_camera_track_stops_sending(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A stopped camera track stops sending camera frames."""
    stream = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(video=True))
    track = stream.get_video_tracks()[0]
    remote = await connect_track(caller, callee, track, timeout=TIMEOUT)
    reader = reader_of(remote)
    for _ in range(5):
        await close_next_frame(reader, TIMEOUT)

    track.stop()
    await asyncio.sleep(1)

    drained = 0
    while drained < 100:
        try:
            await close_next_frame(reader, SECONDS_WITHOUT_FRAMES_ONCE_STOPPED)
        except asyncio.TimeoutError:
            break
        drained += 1
    assert drained < 100
