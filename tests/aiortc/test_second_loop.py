#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Calls of the aiortc-shaped API from a second event loop, which are refused and change nothing."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Callable

import pytest

import webrtc
from tests.aiortc.test_media import CONFIGURATION_WITHOUT_STUN, TIMEOUT, close, negotiate, new_pair
from tests.helpers.waiting import called, wait_until
from webrtc.aiortc import (
    AudioStreamTrack,
    MediaStreamTrack,
    RTCDataChannel,
    RTCDataChannelParameters,
    RTCPeerConnection,
    RTCSctpTransport,
    RTCSessionDescription,
)

if TYPE_CHECKING:
    from collections.abc import Generator

REFUSED = 'belongs to the event loop that used it first'

Call = Callable[[RTCPeerConnection], object]


class Loops:
    """The loop that owns the connections, and a second one."""

    def __init__(self) -> None:
        self.owner = asyncio.new_event_loop()
        self.second = asyncio.new_event_loop()

    def refuses(self, call: Callable[[], object]) -> None:
        """Makes the call on the second loop, and checks that it raises."""
        with pytest.raises(webrtc.InvalidStateError, match=REFUSED):
            self.second.run_until_complete(called(call))


@pytest.fixture
def loops() -> Generator[Loops, None, None]:
    both = Loops()
    yield both
    both.owner.close()
    both.second.close()


class Media:
    """A caller that sends audio to a callee, which reads it."""

    caller: RTCPeerConnection
    callee: RTCPeerConnection
    sent: AudioStreamTrack
    received: MediaStreamTrack

    async def start(self) -> None:
        self.caller, self.callee = new_pair()
        self.sent = AudioStreamTrack()
        self.caller.addTrack(self.sent)
        tracks: list[MediaStreamTrack] = []
        self.callee.on('track', tracks.append)

        await negotiate(self.caller, self.callee)
        await wait_until(lambda: tracks, 'the track')
        self.received = tracks[0]
        await self.flows()

    async def flows(self) -> None:
        """Reads audio, which the caller still sends from its track."""
        sender = self.caller.getSenders()[0]
        await wait_until(lambda: sender._own_pump is not None, 'the sending')
        assert sender.track is self.sent
        for _ in range(3):
            await asyncio.wait_for(self.received.recv(), TIMEOUT)

    async def stop(self) -> None:
        await close(self.caller, self.callee)


@pytest.fixture
def media(loops: Loops) -> Generator[Media, None, None]:
    flowing = Media()
    loops.owner.run_until_complete(flowing.start())
    yield flowing
    loops.owner.run_until_complete(flowing.stop())


CREATIONS: dict[str, Call] = {
    'createDataChannel': lambda pc: pc.createDataChannel('chat'),
    'RTCDataChannel': lambda pc: RTCDataChannel(RTCSctpTransport._of(pc), RTCDataChannelParameters('chat')),
    'addTrack': lambda pc: pc.addTrack(AudioStreamTrack()),
    'addTransceiver': lambda pc: pc.addTransceiver(AudioStreamTrack()),
}


@pytest.mark.parametrize('name', CREATIONS)
def test_nothing_is_created(loops: Loops, name: str) -> None:
    create = CREATIONS[name]
    negotiations: list[webrtc.Event] = []

    async def connection() -> RTCPeerConnection:  # ruff: ignore[unused-async]
        pc = RTCPeerConnection(CONFIGURATION_WITHOUT_STUN)
        pc._native.on('negotiationneeded', negotiations.append)
        return pc

    pc = loops.owner.run_until_complete(connection())
    loops.refuses(lambda: create(pc))

    offer = loops.owner.run_until_complete(pc.createOffer())
    assert negotiations == []
    assert '\nm=' not in offer.sdp
    assert pc.getTransceivers() == []
    assert pc.sctp is None
    assert pc._channels == []

    async def create_on_the_owner() -> None:
        create(pc)
        await wait_until(lambda: negotiations, 'the negotiation')
        await pc.close()

    loops.owner.run_until_complete(create_on_the_owner())


def test_an_offer_leaves_the_orientation_extension(loops: Loops) -> None:
    async def with_video() -> RTCPeerConnection:  # ruff: ignore[unused-async]
        pc = RTCPeerConnection(CONFIGURATION_WITHOUT_STUN)
        pc.addTransceiver('video')
        return pc

    pc = loops.owner.run_until_complete(with_video())
    native = pc.getTransceivers()[0]._native
    before = native.get_header_extensions_to_negotiate()

    loops.refuses(pc.createOffer)

    assert native.get_header_extensions_to_negotiate() == before
    loops.owner.run_until_complete(pc.close())


@pytest.mark.parametrize('described', [False, True])
def test_the_end_of_candidates_is_not_taken(loops: Loops, *, described: bool) -> None:
    async def with_offer() -> tuple[RTCPeerConnection, RTCPeerConnection]:
        caller, callee = new_pair()
        caller.createDataChannel('chat')
        offer = await caller.createOffer()
        if described:
            await callee.setRemoteDescription(RTCSessionDescription(offer.sdp, 'offer'))
        return caller, callee

    caller, callee = loops.owner.run_until_complete(with_offer())
    loops.refuses(lambda: callee.addIceCandidate(None))

    assert callee._early_candidates == []
    assert not callee._remote_candidates_ended
    loops.owner.run_until_complete(close(caller, callee))


STOPS_OF_THE_CALLER: dict[str, Call] = {
    'replaceTrack': lambda pc: pc.getSenders()[0].replaceTrack(AudioStreamTrack()),
    'replaceTrack-None': lambda pc: pc.getSenders()[0].replaceTrack(None),
    'sender.stop': lambda pc: pc.getSenders()[0].stop(),
    'transceiver.stop': lambda pc: pc.getTransceivers()[0].stop(),
    'close': lambda pc: pc.close(),
}


@pytest.mark.parametrize('name', STOPS_OF_THE_CALLER)
def test_the_caller_keeps_sending(loops: Loops, media: Media, name: str) -> None:
    loops.refuses(lambda: STOPS_OF_THE_CALLER[name](media.caller))

    assert media.caller.connectionState == 'connected'
    assert not media.caller.getTransceivers()[0].stopped
    loops.owner.run_until_complete(media.flows())


STOPS_OF_THE_CALLEE: dict[str, Call] = {
    'receiver.stop': lambda pc: pc.getReceivers()[0].stop(),
    'transceiver.stop': lambda pc: pc.getTransceivers()[0].stop(),
    'close': lambda pc: pc.close(),
}


@pytest.mark.parametrize('name', STOPS_OF_THE_CALLEE)
def test_the_callee_keeps_receiving(loops: Loops, media: Media, name: str) -> None:
    loops.refuses(lambda: STOPS_OF_THE_CALLEE[name](media.callee))

    assert media.callee.connectionState == 'connected'
    assert media.received.readyState == 'live'
    loops.owner.run_until_complete(media.flows())


def test_the_owner_closes_after_a_refused_close(loops: Loops, media: Media) -> None:
    states: list[str] = []
    media.caller.on('connectionstatechange', lambda: states.append(media.caller.connectionState))

    loops.refuses(media.caller.close)
    assert states == []

    loops.owner.run_until_complete(media.caller.close())
    assert states == ['closed']
    assert media.sent.readyState == 'ended'


def test_a_connection_of_a_closed_loop_can_be_closed(loops: Loops) -> None:
    pc = loops.owner.run_until_complete(called(lambda: RTCPeerConnection(CONFIGURATION_WITHOUT_STUN)))
    loops.owner.close()

    loops.second.run_until_complete(pc.close())
    assert pc.connectionState == 'closed'
