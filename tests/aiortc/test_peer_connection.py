#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The aiortc-shaped connection and data channels over loopback."""

from __future__ import annotations

import asyncio
import functools

import pytest

import webrtc
from tests.aiortc.test_media import CONFIGURATION_WITHOUT_STUN, TIMEOUT, close, local_description, negotiate, new_pair
from tests.helpers.typed import mistyped
from tests.helpers.waiting import called, wait_until
from webrtc.aiortc import (
    AudioStreamTrack,
    InvalidStateError,
    RTCDataChannel,
    RTCDtlsTransport,
    RTCIceCandidate,
    RTCIceGatherer,
    RTCPeerConnection,
    RTCSctpTransport,
    RTCSessionDescription,
    VideoStreamTrack,
)
from webrtc.aiortc.sdp import candidate_from_sdp


def connected(pc: RTCPeerConnection) -> asyncio.Event:
    """Set once the connection is connected."""
    event = asyncio.Event()

    def on_change() -> None:
        if pc.connectionState == 'connected':
            event.set()

    pc.on('connectionstatechange', on_change)
    return event


@pytest.mark.parametrize('of_channel', [False, True])
def test_a_refused_handler_is_not_registered(*, of_channel: bool) -> None:
    """One of another loop, for an event the native object isn't listened for yet."""
    first, second = asyncio.new_event_loop(), asyncio.new_event_loop()

    def create() -> tuple[RTCPeerConnection, RTCPeerConnection | RTCDataChannel, str]:
        pc = RTCPeerConnection(CONFIGURATION_WITHOUT_STUN)
        channel = pc.createDataChannel('chat')
        return (pc, channel, 'message') if of_channel else (pc, pc, 'iceconnectionstatechange')

    pc, emitter, event = first.run_until_complete(called(create))

    with pytest.raises(webrtc.InvalidStateError, match='belongs to the event loop that used it first'):
        second.run_until_complete(called(lambda: emitter.on(event, print)))
    assert emitter.listeners(event) == []

    first.run_until_complete(called(lambda: emitter.on(event, print)))
    assert emitter.listeners(event) == [print]

    first.run_until_complete(pc.close())
    first.close()
    second.close()


def test_a_refused_handler_of_a_channel_keeps_those_of_another() -> None:
    """The other one's handler was registered without a running loop, so it isn't listened for yet."""
    first, second = asyncio.new_event_loop(), asyncio.new_event_loop()

    def create() -> tuple[RTCPeerConnection, RTCPeerConnection, RTCDataChannel, RTCDataChannel]:
        caller, callee = new_pair()
        return caller, callee, caller.createDataChannel('chat'), caller.createDataChannel('other')

    caller, callee, chat, other = first.run_until_complete(called(create))
    received: list[str] = []
    chat.on('message', received.append)

    with pytest.raises(webrtc.InvalidStateError, match='belongs to the event loop that used it first'):
        second.run_until_complete(called(lambda: other.on('message', print)))

    async def receive() -> None:
        @callee.on('datachannel')
        def greet(channel: RTCDataChannel) -> None:
            channel.send(channel.label)

        try:
            await negotiate(caller, callee)
            await wait_until(lambda: received, 'the message')
        finally:
            await close(caller, callee)

    first.run_until_complete(receive())
    first.close()
    second.close()
    assert received == ['chat']


@pytest.mark.asyncio
async def test_offer_has_every_candidate() -> None:
    """The offer is complete once setLocalDescription returns."""
    pc = RTCPeerConnection(CONFIGURATION_WITHOUT_STUN)
    try:
        pc.createDataChannel('chat')
        await pc.setLocalDescription(await pc.createOffer())

        assert pc.iceGatheringState == 'complete'
        assert 'a=candidate:' in local_description(pc).sdp
        assert 'a=end-of-candidates' in local_description(pc).sdp
    finally:
        await pc.close()


@pytest.mark.asyncio
async def test_media_sections_end_with_their_dtls_role() -> None:
    """Applications read the role from the last line of a section."""
    caller, callee = new_pair()
    try:
        caller.addTransceiver('audio')
        caller.createDataChannel('chat')
        await negotiate(caller, callee)

        for description in (local_description(caller), local_description(callee)):
            _session, *sections = description.sdp.split('\r\nm=')
            last_lines = [section.splitlines()[-1] for section in sections]
            assert len(last_lines) == 2
            assert all(line.startswith('a=setup:') for line in last_lines)
    finally:
        await close(caller, callee)


@pytest.mark.asyncio
async def test_a_browser_gets_every_track_in_one_stream() -> None:
    caller = RTCPeerConnection(CONFIGURATION_WITHOUT_STUN)
    browser = webrtc.RTCPeerConnection(webrtc.RTCConfiguration(ice_servers=[]))
    stream_ids: list[list[str]] = []
    browser.on('track', lambda event: stream_ids.append([stream.id for stream in event.streams]))
    try:
        caller.addTrack(AudioStreamTrack())
        caller.addTransceiver(VideoStreamTrack())
        offer = await caller.createOffer()

        await browser.set_remote_description(webrtc.RTCSessionDescriptionInit(webrtc.RTCSdpType.offer, offer.sdp))
        await wait_until(lambda: len(stream_ids) == 2, 'both tracks', TIMEOUT)

        [audio_streams, video_streams] = stream_ids
        assert len(audio_streams) == 1
        assert audio_streams == video_streams
    finally:
        browser.close()
        await caller.close()


@pytest.mark.asyncio
async def test_messages_round_trip() -> None:
    """Text, binary and empty messages arrive as sent; a remote channel never emits open."""
    caller, callee = new_pair()
    try:
        channel = caller.createDataChannel('chat')
        opened = asyncio.Event()
        received: asyncio.Queue[str | bytes] = asyncio.Queue()
        remote_opens: list[RTCDataChannel] = []
        channel.on('open', opened.set)

        @channel.on('message')
        async def on_message(message: str | bytes) -> None:
            await received.put(message)

        @callee.on('datachannel')
        def echo(remote: RTCDataChannel) -> None:
            assert remote.readyState == 'open'
            remote.on('open', functools.partial(remote_opens.append, remote))
            remote.on('message', remote.send)

        await negotiate(caller, callee)
        await asyncio.wait_for(opened.wait(), TIMEOUT)

        for message in ['text', '', b'\x00binary', b'']:
            channel.send(message)
            echoed = await asyncio.wait_for(received.get(), TIMEOUT)
            assert type(echoed) is type(message)
            assert echoed == message
        assert remote_opens == []
    finally:
        await close(caller, callee)


@pytest.mark.asyncio
async def test_an_exception_of_a_handler_is_emitted_as_error() -> None:
    """An exception of a message handler is emitted as 'error', and later handlers still run."""
    caller, callee = new_pair()
    errors: list[Exception] = []
    try:
        channel = caller.createDataChannel('chat')
        opened = asyncio.Event()
        received = asyncio.Event()
        channel.on('open', opened.set)

        def fail(message: str | bytes) -> None:
            raise ValueError(message)

        def receive(_message: str | bytes) -> None:
            received.set()

        def send(remote: RTCDataChannel) -> None:
            remote.send('boom')

        channel.on('message', fail)
        channel.on('message', receive)
        channel.on('error', errors.append)
        callee.on('datachannel', send)

        await negotiate(caller, callee)
        await asyncio.wait_for(asyncio.gather(opened.wait(), received.wait()), TIMEOUT)

        assert [str(e) for e in errors] == ['boom']
    finally:
        await close(caller, callee)


@pytest.mark.asyncio
async def test_state_events_and_transports() -> None:
    """State handlers take no arguments and see aiortc's states, and the transports follow."""
    caller, callee = new_pair()
    connection_states: list[str] = []
    ice_states: list[str] = []
    try:
        caller.on('connectionstatechange', lambda: connection_states.append(caller.connectionState))
        caller.on('iceconnectionstatechange', lambda: ice_states.append(caller.iceConnectionState))
        caller_connected = connected(caller)
        callee_connected = connected(callee)
        caller.createDataChannel('chat')

        sctp = caller.sctp
        assert sctp is not None
        assert sctp.state == 'new'
        assert sctp.transport is None

        await negotiate(caller, callee)
        await asyncio.wait_for(asyncio.gather(caller_connected.wait(), callee_connected.wait()), TIMEOUT)

        assert connection_states == ['connecting', 'connected']
        assert ice_states == ['checking', 'completed']
        dtls = sctp.transport
        assert dtls is not None
        assert dtls.state == 'connected'
        assert dtls.transport.state == 'completed'
        assert dtls.transport.iceGatherer.state == 'completed'
        assert len(dtls.getLocalParameters().fingerprints) == 1
    finally:
        await close(caller, callee)


@pytest.mark.asyncio
async def test_a_repeated_close_emits_the_closed_states_once() -> None:
    """close() can be repeated and emits the closed states once, and the remote peer closes too."""
    caller, callee = new_pair()
    events: list[str] = []
    try:
        channel = caller.createDataChannel('chat')
        opened = asyncio.Event()
        closed = asyncio.Event()
        remote_closed = asyncio.Event()
        channel.on('open', opened.set)
        channel.on('close', closed.set)
        await negotiate(caller, callee)
        await asyncio.wait_for(opened.wait(), TIMEOUT)

        def on_remote_change() -> None:
            if callee.connectionState == 'closed':
                remote_closed.set()

        callee.on('connectionstatechange', on_remote_change)
        for name in ('signalingstatechange', 'iceconnectionstatechange', 'connectionstatechange'):
            caller.on(name, functools.partial(events.append, name))

        await caller.close()
        await caller.close()

        assert events == ['signalingstatechange', 'iceconnectionstatechange', 'connectionstatechange']
        assert caller.signalingState == caller.iceConnectionState == caller.connectionState == 'closed'
        assert closed.is_set()
        await asyncio.wait_for(remote_closed.wait(), TIMEOUT)
    finally:
        await close(caller, callee)


@pytest.mark.asyncio
async def test_a_second_close_waits_for_the_first() -> None:
    """A second close() waits for the first, which ends signaling before stopping the tracks."""
    caller, callee = new_pair()
    try:
        track = VideoStreamTrack()
        caller.addTrack(track)
        ready = connected(caller)
        await negotiate(caller, callee)
        await asyncio.wait_for(ready.wait(), TIMEOUT)

        events: list[tuple[str, str]] = []
        caller.on('signalingstatechange', lambda: events.append((caller.signalingState, track.readyState)))
        caller.on('connectionstatechange', lambda: events.append((caller.connectionState, track.readyState)))

        first = asyncio.ensure_future(caller.close())
        await asyncio.sleep(0)
        await caller.close()

        assert first.done()
        assert events == [('closed', 'live'), ('closed', 'ended')]
    finally:
        await close(caller, callee)


def test_created_outside_a_loop() -> None:
    """A connection and its channel can be created, and handled, before a loop runs."""
    caller = RTCPeerConnection(CONFIGURATION_WITHOUT_STUN)
    channel = caller.createDataChannel('chat')
    opens: list[str] = []
    channel.on('open', functools.partial(opens.append, 'open'))

    async def run() -> None:
        callee = RTCPeerConnection(CONFIGURATION_WITHOUT_STUN)
        try:
            opened = asyncio.Event()
            channel.on('open', opened.set)
            await negotiate(caller, callee)
            await asyncio.wait_for(opened.wait(), TIMEOUT)
        finally:
            await close(caller, callee)

    asyncio.run(run())
    assert opens == ['open']


@pytest.mark.asyncio
async def test_early_candidates_are_kept_and_unknown_sections_ignored() -> None:
    """Candidates added before the remote description are kept, and unknown media sections are ignored."""
    caller, callee = new_pair()
    try:
        callee_connected = connected(callee)
        caller.createDataChannel('chat')
        await caller.setLocalDescription(await caller.createOffer())
        lines = local_description(caller).sdp.splitlines(keepends=True)
        candidates = [line.strip().removeprefix('a=candidate:') for line in lines if line.startswith('a=candidate:')]
        stripped = ''.join(line for line in lines if not line.startswith(('a=candidate:', 'a=end-of-candidates')))

        for sdp in candidates:
            candidate = candidate_from_sdp(sdp)
            candidate.sdpMLineIndex = 0
            await callee.addIceCandidate(candidate)
        await callee.addIceCandidate(None)
        await callee.setRemoteDescription(RTCSessionDescription(stripped, 'offer'))
        await callee.setLocalDescription(await callee.createAnswer())
        await caller.setRemoteDescription(local_description(callee))
        await asyncio.wait_for(callee_connected.wait(), TIMEOUT)

        unknown = candidate_from_sdp(candidates[0])
        unknown.sdpMid = 'unknown'
        await callee.addIceCandidate(unknown)
        unknown.sdpMid = None
        with pytest.raises(ValueError, match='sdpMid or sdpMLineIndex'):
            await callee.addIceCandidate(unknown)
    finally:
        await close(caller, callee)


@pytest.mark.asyncio
async def test_bad_options_and_calls_raise_the_errors_of_aiortc() -> None:
    """Bad options and calls raise aiortc's errors."""
    pc = RTCPeerConnection(CONFIGURATION_WITHOUT_STUN)
    try:
        with pytest.raises(ValueError, match='both'):
            pc.createDataChannel('chat', maxPacketLifeTime=1, maxRetransmits=1)
        with pytest.raises(ValueError, match='negotiated'):
            pc.createDataChannel('chat', negotiated=True)
        with pytest.raises(ValueError, match='unsupported data type'):
            pc.createDataChannel('chat').send(mistyped(1))
        with pytest.raises(ValueError, match="got 'bogus'"):
            RTCSessionDescription('v=0\r\n', 'bogus')
        with pytest.raises(InvalidStateError, match='Cannot create answer in signaling state "stable"'):
            await pc.createAnswer()
        await pc.close()
        with pytest.raises(InvalidStateError, match='RTCPeerConnection is closed'):
            await pc.createOffer()
    finally:
        await pc.close()


def test_ortc_constructors_raise() -> None:
    """The transports and channels below ICE only come from a connection."""
    with pytest.raises(NotImplementedError):
        RTCIceGatherer()
    with pytest.raises(NotImplementedError):
        RTCDtlsTransport(mistyped(None), [])
    with pytest.raises(NotImplementedError):
        RTCSctpTransport(mistyped(None))
    with pytest.raises(NotImplementedError):
        RTCDataChannel(mistyped(None), mistyped(None))
    assert isinstance(candidate_from_sdp('1 1 udp 1 127.0.0.1 9 typ host'), RTCIceCandidate)
