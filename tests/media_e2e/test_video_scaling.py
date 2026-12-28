#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Video scaled down for its encoder at a low bitrate."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

import webrtc
from tests.helpers.media import connect_track, reader_of, wait_until_unmuted, write_frames, write_video, writing
from tests.helpers.negotiation import connect
from tests.helpers.stats_reports import available_outgoing_bitrate
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_for_event, wait_until

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from tests.helpers.typed import CreatePC


TIMEOUT = seconds(20)
CHECKED_FRAMES = 10
SIZE_ABOVE_THE_BITRATE = (640, 480)
BLACK_FRAME = bytes(640 * 480 * 3 // 2)


async def send_at_low_bitrate(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    track: webrtc.MediaStreamTrack,
    *,
    preference: webrtc.RTCDegradationPreference,
) -> Awaitable[webrtc.Event]:
    """Sends the track at 100 kbps, too low a bitrate for 640x480, and returns the callee's coming track event."""
    init = webrtc.RTCRtpTransceiverInit(
        direction='sendonly', send_encodings=[webrtc.RTCRtpEncodingParameters(max_bitrate=100_000)]
    )
    sender = caller.add_transceiver(track, init).sender
    parameters = sender.get_parameters()
    parameters.degradation_preference = preference
    await sender.set_parameters(parameters)

    received = wait_for_event(callee, 'track', TIMEOUT)
    await connect(caller, callee, TIMEOUT)
    # libwebrtc: frames too large for the bitrate are dropped only if it is known before the first frame
    await wait_until(lambda: available_outgoing_bitrate(caller), 'a bandwidth estimate', TIMEOUT)
    return received


async def read_widths(track: webrtc.MediaStreamTrack, count: int) -> list[int]:
    """The widths of the next frames of the track."""
    reader = reader_of(track, max_buffer_size=1)
    widths: list[int] = []
    while len(widths) < count:
        frame = (await asyncio.wait_for(reader.read(), TIMEOUT)).value
        assert isinstance(frame, webrtc.VideoFrame)
        widths.append(frame.coded_width)
        frame.close()
    await reader.cancel()
    return widths


async def received_track(received: Awaitable[webrtc.Event]) -> webrtc.MediaStreamTrack:
    event = await received
    assert isinstance(event, webrtc.RTCTrackEvent)
    return event.track


async def received_widths(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    *,
    preference: webrtc.RTCDegradationPreference,
    format: webrtc.VideoPixelFormatValue = 'I420',
) -> list[int]:
    """The widths of frames received of 640x480 video sent at a low bitrate."""
    generator = webrtc.VideoTrackGenerator()
    received = await send_at_low_bitrate(caller, callee, generator.track, preference=preference)
    init = webrtc.VideoFrameBufferInit(
        format=format, coded_width=SIZE_ABOVE_THE_BITRATE[0], coded_height=SIZE_ABOVE_THE_BITRATE[1], timestamp=0
    )
    async with writing(write_frames, generator, BLACK_FRAME, init):
        widths = await read_widths(await received_track(received), CHECKED_FRAMES)
    generator.track.stop()
    return widths


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['I420', 'NV12'])
async def test_a_generator_scales_down_for_the_encoder(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, format: webrtc.VideoPixelFormatValue
) -> None:
    """Under maintain-framerate, the source sends the smaller frames the encoder asks for at a low bitrate."""
    widths = await received_widths(
        caller, callee, preference=webrtc.RTCDegradationPreference.maintain_framerate, format=format
    )
    assert all(width < 640 for width in widths)


@pytest.mark.asyncio
async def test_a_generator_keeps_its_size_under_maintain_resolution(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    widths = await received_widths(caller, callee, preference=webrtc.RTCDegradationPreference.maintain_resolution)
    assert widths == [640] * CHECKED_FRAMES


@pytest.mark.asyncio
async def test_a_sent_track_keeps_its_size_for_its_own_sinks(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A processor of a track and its settings see the frames of its source, not the smaller ones the encoder takes."""
    generator = webrtc.VideoTrackGenerator()
    received = await send_at_low_bitrate(
        caller, callee, generator.track, preference=webrtc.RTCDegradationPreference.maintain_framerate
    )
    async with writing(write_video, generator, BLACK_FRAME, SIZE_ABOVE_THE_BITRATE):
        remote_widths = await read_widths(await received_track(received), CHECKED_FRAMES)
        assert all(width < 640 for width in remote_widths)
        local = await read_widths(generator.track, CHECKED_FRAMES)
        settings = generator.track.get_settings()
    generator.track.stop()

    assert local == [640] * CHECKED_FRAMES
    assert (settings.width, settings.height) == SIZE_ABOVE_THE_BITRATE


@pytest.mark.asyncio
async def test_relayed_video_scales_down_for_the_encoder(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, create_pc: CreatePC
) -> None:
    """A remote track sent on at a low bitrate is sent in the smaller frames its encoder asks for."""
    relay, sink = create_pc(), create_pc()
    generator = webrtc.VideoTrackGenerator()
    async with writing(write_video, generator, BLACK_FRAME, SIZE_ABOVE_THE_BITRATE):
        remote = await connect_track(caller, callee, generator.track, timeout=TIMEOUT)
        await wait_until_unmuted(remote, TIMEOUT)
    # race: no frame reaches the relay's encoder before it knows its bitrate
    received = await send_at_low_bitrate(
        relay, sink, remote, preference=webrtc.RTCDegradationPreference.maintain_framerate
    )
    async with writing(write_video, generator, BLACK_FRAME, SIZE_ABOVE_THE_BITRATE):
        widths = await read_widths(await received_track(received), CHECKED_FRAMES)
    generator.track.stop()

    assert all(width < 640 for width in widths)
