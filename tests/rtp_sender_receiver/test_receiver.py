#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Receivers: synchronization and contributing sources, and the jitter buffer target."""

from __future__ import annotations

import time

import pytest

import webrtc
import wrtc
from tests.helpers.negotiation import connect
from tests.helpers.stats_reports import stats_of_type
from tests.helpers.timing import seconds
from tests.helpers.waiting import next_task, wait_for_event, wait_until


async def _remote_receiver(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, stream: webrtc.MediaStream
) -> webrtc.RTCRtpReceiver:
    caller.add_track(stream.get_tracks()[0], stream)
    remote_track = wait_for_event(callee, 'track')
    await connect(caller, callee)
    track_event = await remote_track
    assert isinstance(track_event, webrtc.RTCTrackEvent)
    return track_event.receiver


@pytest.mark.asyncio
async def test_a_receiver_reports_the_source_it_decodes(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, video_stream: webrtc.MediaStream
) -> None:
    """A receiver reports the source of the media it decodes."""
    receiver = await _remote_receiver(caller, callee, video_stream)

    await wait_until(receiver.get_synchronization_sources, 'a synchronization source', timeout=seconds(5))
    [source] = receiver.get_synchronization_sources()
    inbound = stats_of_type(await receiver.get_stats(), 'inbound-rtp')[0]

    assert isinstance(inbound, webrtc.RTCInboundRtpStreamStats)
    assert isinstance(source, webrtc.RTCRtpSynchronizationSource)
    assert source.source == inbound.ssrc
    assert abs(source.timestamp - time.time() * 1000) < 5_000
    assert 0 <= source.rtp_timestamp < 2**32
    assert source.audio_level is None
    assert receiver.get_contributing_sources() == []


@pytest.mark.asyncio
async def test_synchronization_sources_of_audio_have_its_level(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """The audio level header extension gives the linear level."""
    receiver = await _remote_receiver(caller, callee, audio_stream)

    await wait_until(receiver.get_synchronization_sources, 'a synchronization source')
    [source] = receiver.get_synchronization_sources()

    assert source.audio_level is not None
    assert 0 <= source.audio_level <= 1


@pytest.mark.asyncio
async def test_sources_are_read_once_per_task(pc: webrtc.RTCPeerConnection, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both getters in one task share one read of the native sources, a later task reads them again."""
    receiver = pc.add_transceiver(webrtc.MediaType.audio).receiver
    reads = 0

    def counted(_native: wrtc.RTCRtpReceiver) -> list[tuple[bool, int, float, int, int | None]]:
        nonlocal reads
        reads += 1
        return [(True, reads, 0.0, 0, None), (False, reads, 0.0, 0, None)]

    monkeypatch.setattr(wrtc.RTCRtpReceiver, '_getSources', counted)

    [synchronization] = receiver.get_synchronization_sources()
    [contributing] = receiver.get_contributing_sources()
    assert reads == 1
    assert synchronization.source == contributing.source == 1

    await next_task()
    [synchronization] = receiver.get_synchronization_sources()
    assert reads == 2
    assert synchronization.source == 2


@pytest.mark.parametrize('value', [float('nan'), float('inf')])
def test_jitter_buffer_target_is_a_restricted_double(pc: webrtc.RTCPeerConnection, value: float) -> None:
    """A non-finite target raises TypeError."""
    receiver = pc.add_transceiver(webrtc.MediaType.audio).receiver

    with pytest.raises(TypeError):
        receiver.jitter_buffer_target = value


def test_jitter_buffer_target_keeps_the_value_set(pc: webrtc.RTCPeerConnection) -> None:
    """None by default, and kept until set to None."""
    receiver = pc.add_transceiver(webrtc.MediaType.audio).receiver
    assert receiver.jitter_buffer_target is None
    receiver.jitter_buffer_target = 250
    assert receiver.jitter_buffer_target == 250
    receiver.jitter_buffer_target = None
    assert receiver.jitter_buffer_target is None


@pytest.mark.parametrize('value', [-1, 4000.5])
def test_jitter_buffer_target_out_of_range(pc: webrtc.RTCPeerConnection, value: float) -> None:
    """A target outside 0 to 4000 ms raises InvalidRangeError."""
    receiver = pc.add_transceiver(webrtc.MediaType.audio).receiver
    receiver.jitter_buffer_target = 4000

    with pytest.raises(webrtc.InvalidRangeError):
        receiver.jitter_buffer_target = value
    assert receiver.jitter_buffer_target == 4000
