#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The ICE transports of a connection: role, states, component and selected pair."""

from __future__ import annotations

import asyncio
from typing import cast

import pytest

import webrtc
from tests.helpers.negotiation import connect, wait_for_ice_gathering_complete
from tests.helpers.parking import parked
from tests.helpers.waiting import wait_until
from tests.rtc_ice_transport.transports import CANDIDATE, PASSWORD, data_channel_ice_transport, local_parameters


@pytest.mark.asyncio
async def test_a_transport_has_the_signaled_parameters_and_learns_its_role(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A connection's transport learns its role from the answer, and has the signaled parameters and candidates."""
    ice = await data_channel_ice_transport(caller, 'ice')
    assert ice.role == webrtc.RTCIceRole.unknown
    assert ice.get_remote_parameters() is None

    await connect(caller, callee)
    await wait_until(lambda: ice.role == webrtc.RTCIceRole.controlling, 'the controlling role')

    assert callee.sctp is not None
    remote_ice = callee.sctp.transport.ice_transport
    local = ice.get_local_parameters()
    remote = ice.get_remote_parameters()
    assert isinstance(local, webrtc.RTCIceParameters)
    assert local.username_fragment != ''
    assert local.password != ''
    assert remote is not None
    assert remote.username_fragment == local_parameters(remote_ice).username_fragment
    assert len(ice.get_local_candidates()) > 0
    assert all(c.candidate for c in ice.get_local_candidates())
    assert {c.candidate for c in ice.get_remote_candidates()} <= {
        c.candidate for c in remote_ice.get_local_candidates()
    }


@pytest.mark.asyncio
async def test_once_handles_the_first_state_change_only(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    ice = await data_channel_ice_transport(caller, 'once')
    first: list[webrtc.RTCIceTransportState] = []
    every: list[webrtc.RTCIceTransportState] = []
    ice.once('statechange', lambda _event: first.append(ice.state))
    ice.on('statechange', lambda _event: every.append(ice.state))

    await connect(caller, callee)
    await wait_until(lambda: webrtc.RTCIceTransportState.connected in every, 'the connected ICE transport')

    assert len(every) > 1
    assert first == every[:1]


@pytest.mark.asyncio
async def test_the_component_is_rtp(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    """RTP and RTCP are multiplexed on the transport of the RTP component."""
    transceiver = caller.add_transceiver(webrtc.MediaType.audio)

    await connect(caller, callee)

    assert transceiver.sender.transport is not None
    assert transceiver.sender.transport.ice_transport.component == webrtc.RTCIceComponent.rtp


@pytest.mark.asyncio
async def test_close_keeps_gathering_state(pc: webrtc.RTCPeerConnection) -> None:
    """Closing a connection closes its transports, it doesn't complete their gathering."""
    transceiver = pc.add_transceiver(webrtc.MediaType.audio)
    await pc.set_local_description()
    assert transceiver.sender.transport is not None
    ice = transceiver.sender.transport.ice_transport
    state = ice.gathering_state

    pc.close()

    assert ice.state == webrtc.RTCIceTransportState.closed
    assert ice.gathering_state == state


async def set_descriptions_with_their_candidates(
    offerer: webrtc.RTCPeerConnection, answerer: webrtc.RTCPeerConnection
) -> None:
    """Leaves setting the answer to the offerer, which connects without trickling a candidate."""
    await offerer.set_local_description()
    await wait_for_ice_gathering_complete(offerer)
    await answerer.set_remote_description(cast('webrtc.RTCSessionDescription', offerer.local_description))
    await answerer.set_local_description()
    await wait_for_ice_gathering_complete(answerer)


@pytest.mark.asyncio
async def test_selected_pair_changes_with_its_event(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A transport's selected pair changes once Python sees its selectedcandidatepairchange event."""
    caller.create_data_channel('pair')
    await set_descriptions_with_their_candidates(caller, callee)

    assert caller.sctp is not None
    assert callee.sctp is not None
    transports = (caller.sctp.transport.ice_transport, callee.sctp.transport.ice_transport)
    pairs_at_the_last_event = [transport.get_selected_candidate_pair() for transport in transports]

    def show_on_change(index: int, transport: webrtc.RTCIceTransport) -> None:
        def on_change(_event: webrtc.Event) -> None:
            pairs_at_the_last_event[index] = transport.get_selected_candidate_pair()

        transport.on('selectedcandidatepairchange', on_change)

    for index, transport in enumerate(transports):
        show_on_change(index, transport)

    with parked('ice.pairchanged') as point:
        answering = asyncio.ensure_future(
            caller.set_remote_description(cast('webrtc.RTCSessionDescription', callee.local_description))
        )
        await point.thread_arrives()
        assert [transport.get_selected_candidate_pair() for transport in transports] == pairs_at_the_last_event
    await answering
    await wait_until(lambda: pairs_at_the_last_event[0] is not None, 'the selected pair')
    ice = transports[0]

    caller.close()

    assert ice.get_selected_candidate_pair() is None


@pytest.mark.asyncio
async def test_standalone_methods_reject_a_transport_of_a_connection(pc: webrtc.RTCPeerConnection) -> None:
    """Gather, start, stop and remote candidates are standalone-only."""
    ice = await data_channel_ice_transport(pc, 'ice')
    calls = [
        ice.gather,
        lambda: ice.start(webrtc.RTCIceParameters('abcd', PASSWORD)),
        lambda: ice.add_remote_candidate(webrtc.RTCIceCandidateInit(CANDIDATE, sdp_mid='')),
        ice.stop,
    ]

    for call in calls:
        with pytest.raises(webrtc.InvalidStateError, match='belongs to an RTCPeerConnection'):
            call()
