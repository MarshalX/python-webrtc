#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Native objects whose wrapper was dropped: their state stays, and they are wrapped again."""

from __future__ import annotations

import asyncio
import weakref

import pytest

import webrtc
import wrtc
from tests.helpers.native_objects import collect
from tests.helpers.negotiation import connect, exchange_offer_answer
from tests.helpers.waiting import wait_for_event, wait_until
from tests.lifetime.media import user_audio_stream
from webrtc.runtime import lifetime

pytestmark = pytest.mark.usefixtures('collected')


def test_dropped_track_wrappers_are_not_notified() -> None:
    """Toggling a track notifies its observers, a dropped wrapper must not be one of them."""
    streams = [user_audio_stream() for _ in range(50)]
    tracks = [stream.get_tracks()[0] for stream in streams]
    del tracks
    collect()

    for i in range(10):
        for stream in streams:
            stream.get_tracks()[0].enabled = bool(i % 2)


def test_destroyed_track_wrapper_is_not_notified() -> None:
    """A track wrapper dies while libwebrtc keeps the track alive in a sender."""
    pc = webrtc.RTCPeerConnection()
    stream = user_audio_stream()
    pc.add_track(stream.get_tracks()[0])
    del stream
    collect()

    for i in range(10):
        track = pc.get_senders()[0].track
        assert track is not None
        track.enabled = bool(i % 2)
        del track
        collect()

    pc.close()


def test_track_state_survives_gc() -> None:
    """The state of a track is kept by its native object, not by its wrapper."""
    stream = user_audio_stream()
    track = stream.get_tracks()[0]
    track.enabled = False
    track.stop()
    del track
    collect()

    track = stream.get_tracks()[0]
    assert track.ready_state == webrtc.MediaStreamTrackState.ended
    assert track.enabled is False


def test_track_state_survives_gc_of_all_python_references() -> None:
    """The state of a remote track survives when no wrapper of it is left."""
    pc = webrtc.RTCPeerConnection()
    pc.add_transceiver(webrtc.MediaType.audio)
    pc.get_transceivers()[0].receiver.track.stop()
    collect()

    assert pc.get_transceivers()[0].receiver.track.ready_state == webrtc.MediaStreamTrackState.ended

    pc.close()


def test_wrappers_dropped_and_fetched_many_times_stay_valid() -> None:
    """Wrappers dropped and fetched again, many times, stay valid."""
    pc = webrtc.RTCPeerConnection()
    pc.add_transceiver(webrtc.MediaType.audio)
    pc.add_transceiver(webrtc.MediaType.video)

    for _ in range(50):
        for transceiver in pc.get_transceivers():
            _ = transceiver.sender.track, transceiver.sender.transport
            _ = transceiver.receiver.track.ready_state, transceiver.receiver.transport
        for sender in pc.get_senders():
            _ = sender.track
        for receiver in pc.get_receivers():
            _ = receiver.track.enabled
        del transceiver, sender, receiver, _
        collect()

    pc.close()


@pytest.mark.asyncio
async def test_transports_dropped_and_fetched_many_times_stay_shared(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """Transports dropped and fetched again, many times, stay valid and shared."""
    caller.add_track(audio_stream.get_tracks()[0])
    await exchange_offer_answer(caller, callee)

    transport = caller.get_senders()[0].transport
    assert transport is not None
    ice_transport = transport.ice_transport
    del transport, ice_transport

    for _ in range(50):
        for pc in (caller, callee):
            read_transports(pc)
        del pc
        collect()

    assert caller.get_senders()[0].transport == caller.get_transceivers()[0].receiver.transport
    sender_transport = caller.get_senders()[0].transport
    receiver_transport = caller.get_receivers()[0].transport
    assert sender_transport is not None
    assert receiver_transport is not None
    assert sender_transport.ice_transport == receiver_transport.ice_transport


@pytest.mark.asyncio
async def test_transports_outlive_closed_connection(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """Transports kept after their connection is closed and collected report closed."""
    caller.add_track(audio_stream.get_tracks()[0])
    await exchange_offer_answer(caller, callee)

    transport = caller.get_senders()[0].transport
    assert transport is not None
    ice_transport = transport.ice_transport

    caller.close()
    callee.close()
    collect()

    assert transport.state == webrtc.RTCDtlsTransportState.closed
    assert ice_transport.state == webrtc.RTCIceTransportState.closed


def read_transports(pc: webrtc.RTCPeerConnection) -> None:
    for transceiver in pc.get_transceivers():
        for transport in (transceiver.sender.transport, transceiver.receiver.transport):
            if transport is not None:
                _ = transport.state, transport.ice_transport.state, transport.ice_transport.gathering_state


def test_generator_track_stays_ended_without_its_wrapper() -> None:
    """A generator whose stopped track is collected keeps dropping what's written."""
    generator = wrtc.TrackGenerator('video')
    track = generator.track
    assert generator.live

    track.stop()
    del track
    collect()

    assert not generator.live
    assert webrtc.MediaStreamTrack._wrap(generator.track).ready_state == webrtc.MediaStreamTrackState.ended


def test_stream_keeps_the_state_of_its_tracks() -> None:
    """The native stream keeps its tracks weakly, the Python one keeps them: a stopped track stays stopped."""
    stream = webrtc.MediaStream(
        asyncio.run(
            webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(audio=True, video=True))
        ).get_tracks()
    )
    for track in stream.get_tracks():
        track.stop()
    del track
    collect()

    assert all(track.ready_state == webrtc.MediaStreamTrackState.ended for track in stream.get_tracks())
    assert len(stream.get_audio_tracks()) == len(stream.get_video_tracks()) == 1


@pytest.mark.asyncio
async def test_replace_track_runs_in_the_chain_of_its_connection(
    pc: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """replace_track() waits for chained operations."""
    sender = pc.add_track(audio_stream.get_tracks()[0])
    connection = wrtc.RTCPeerConnection._connectionOf(sender._native_obj)
    assert connection is not None
    assert webrtc.RTCPeerConnection._wrap(connection) is pc

    pending = asyncio.ensure_future(pc.set_local_description())
    await asyncio.sleep(0)
    await sender.replace_track(None)

    assert pending.done()


@pytest.mark.unclosed
@pytest.mark.asyncio
async def test_replace_track_when_the_wrapper_of_the_connection_was_collected(audio_stream: webrtc.MediaStream) -> None:
    """The connection gets a new wrapper, and the track is replaced as usual."""
    track = audio_stream.get_tracks()[0]

    def connection_of_no_loop() -> tuple[wrtc.RTCPeerConnection, wrtc.RTCRtpSender]:
        connection = webrtc.RTCPeerConnection()
        return connection._native_obj, connection.add_track(track)._native_obj

    native_connection, native_sender = await asyncio.to_thread(connection_of_no_loop)
    collect()
    assert lifetime.find(native_connection) is None

    sender = webrtc.RTCRtpSender._wrap(native_sender)
    assert sender.track is track
    await sender.replace_track(None)
    assert sender.track is None

    connection = webrtc.RTCPeerConnection._wrap(native_connection)
    connection.close()
    with pytest.raises(webrtc.InvalidStateError):
        await sender.replace_track(track)


@pytest.mark.asyncio
async def test_data_queued_in_a_dropped_channel_is_sent(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A channel without handlers isn't kept for its queue: the connection sends it."""
    messages, size = 20, 100_000
    received: list[int] = []
    remotes: list[webrtc.RTCDataChannel] = []

    def on_channel(event: webrtc.RTCDataChannelEvent) -> None:
        remotes.append(event.channel)
        event.channel.on('message', lambda message: received.append(len(message.data)))

    callee.on('datachannel', on_channel)
    channel = caller.create_data_channel('dropped')
    opened = wait_for_event(channel, 'open')
    await connect(caller, callee)
    await opened
    channel.off()

    for _ in range(messages):
        channel.send(bytes(size))
    assert channel.buffered_amount > 0
    dropped = weakref.ref(channel)
    del channel
    collect()
    assert dropped() is None

    await wait_until(lambda: len(received) == messages, 'every message')
    assert sum(received) == messages * size
