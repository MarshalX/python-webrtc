#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Which events a connection fires, and when: negotiation, ICE candidates and their errors, none once closed."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

import webrtc
from tests.helpers.negotiation import connect, exchange_offer_answer, wait_for_ice_gathering_complete
from tests.helpers.waiting import block_until_queued, delivered, wait_for_event

if TYPE_CHECKING:
    from tests.helpers.typed import CreatePC


@pytest.mark.asyncio
async def test_negotiation_needed_waits_for_the_operations_chain(pc: webrtc.RTCPeerConnection) -> None:
    """It fires once the operations chain is empty."""
    fired_after_offer: list[bool] = []
    pc.on('negotiationneeded', lambda _event: fired_after_offer.append(offering.done()))
    fired = wait_for_event(pc, 'negotiationneeded')
    offering = asyncio.ensure_future(pc.create_offer())
    pc.add_transceiver(webrtc.MediaType.audio)

    await fired

    assert fired_after_offer == [True]


@pytest.mark.asyncio
async def test_negotiation_needed_not_fired_once_negotiated(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Not fired when the negotiation makes it unneeded."""
    events: list[webrtc.Event] = []
    caller.on('negotiationneeded', events.append)
    caller.add_transceiver(webrtc.MediaType.audio)

    await exchange_offer_answer(caller, callee)
    await delivered()

    assert events == []


@pytest.mark.asyncio
async def test_unreachable_ice_server_fires_icecandidateerror(create_pc: CreatePC) -> None:
    """An unresolvable STUN host fires icecandidateerror with its URL."""
    pc = create_pc(webrtc.RTCConfiguration(ice_servers=[webrtc.RTCIceServer('stun:stun.invalid')]))
    pc.create_data_channel('gather')
    error = wait_for_event(pc, 'icecandidateerror')

    await pc.set_local_description()
    event = await error

    assert isinstance(event, webrtc.RTCPeerConnectionIceErrorEvent)
    assert event.target is pc
    assert event.error_code == 701
    assert event.url == 'stun:stun.invalid:3478'
    assert event.error_text != ''
    await wait_for_ice_gathering_complete(pc)


def test_an_ice_candidate_error_event_has_the_members_of_its_init() -> None:
    """The event has the members of its init, also from its JSON form."""
    init = webrtc.RTCPeerConnectionIceErrorEventInit.from_json({
        'errorCode': 701,
        'address': '192.0.2.1',
        'port': 50000,
        'url': 'stun:stun.example.org',
        'errorText': 'unreachable',
    })
    event = webrtc.RTCPeerConnectionIceErrorEvent('icecandidateerror', init)

    assert event.type == 'icecandidateerror'
    assert (event.address, event.port, event.url) == ('192.0.2.1', 50000, 'stun:stun.example.org')
    assert (event.error_code, event.error_text) == (701, 'unreachable')
    assert event.target is None

    unknown_init = webrtc.RTCPeerConnectionIceErrorEventInit(701)
    unknown = webrtc.RTCPeerConnectionIceErrorEvent('icecandidateerror', unknown_init)
    assert (unknown.address, unknown.port, unknown.url, unknown.error_text) == (None, None, '', '')


@pytest.mark.asyncio
async def test_closed_connection_emits_nothing(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Closing a connection changes its states without emitting their events."""
    events: list[str] = []

    def on_event(event: webrtc.Event) -> None:
        events.append(event.type)

    for name in ('connectionstatechange', 'iceconnectionstatechange', 'signalingstatechange'):
        caller.on(name, on_event)

    caller.create_data_channel('media')
    await connect(caller, callee)
    events.clear()

    caller.close()
    callee.close()
    await delivered()

    assert events == []
    assert caller.connection_state == webrtc.RTCPeerConnectionState.closed


@pytest.mark.asyncio
async def test_events_queued_before_close_do_not_fire_after_it(pc: webrtc.RTCPeerConnection) -> None:
    fired: list[webrtc.Event] = []
    pc.on('icegatheringstatechange', fired.append)
    pc.on('icecandidate', fired.append)
    pc.create_data_channel('gather')
    await pc.set_local_description()

    block_until_queued(1)
    fired_before_close = fired.copy()
    pc.close()
    await delivered()

    assert fired == fired_before_close


@pytest.mark.asyncio
async def test_candidates_are_parsed_and_gathering_ends_with_end_of_candidates(pc: webrtc.RTCPeerConnection) -> None:
    """Candidates are parsed, each transport ends with an empty one, and the final None adds a=end-of-candidates."""
    candidates: list[webrtc.RTCIceCandidate | None] = []

    def on_candidate(event: webrtc.RTCPeerConnectionIceEvent) -> None:
        candidates.append(event.candidate)

    def end_of_candidates(event: webrtc.Event) -> bool:
        assert isinstance(event, webrtc.RTCPeerConnectionIceEvent)
        return event.candidate is None

    pc.on('icecandidate', on_candidate)
    gathered = wait_for_event(pc, 'icecandidate', predicate=end_of_candidates)
    pc.add_transceiver(webrtc.MediaType.audio)

    await pc.set_local_description()
    await gathered

    host = [c for c in candidates if c is not None and c.candidate != '']
    assert len(host) > 0, candidates
    assert all(c.type is not None for c in host), candidates
    assert any(c is not None and c.candidate == '' for c in candidates), candidates
    assert pc.local_description is not None
    assert 'a=end-of-candidates' in pc.local_description.sdp, pc.local_description.sdp


@pytest.mark.asyncio
async def test_restart_ice_before_negotiation_needs_nothing(pc: webrtc.RTCPeerConnection) -> None:
    """restart_ice before the first negotiation doesn't fire negotiationneeded."""
    events: list[webrtc.Event] = []
    pc.on('negotiationneeded', events.append)

    pc.restart_ice()
    await delivered()

    assert events == []
