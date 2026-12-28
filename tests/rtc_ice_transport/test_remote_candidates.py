#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Remote candidates signaled to a connection: which are taken, ignored or rejected."""

from __future__ import annotations

import pytest

import webrtc
from tests.helpers.negotiation import exchange_answer, exchange_offer
from tests.rtc_ice_transport.transports import CANDIDATE


async def offered_audio(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> webrtc.RTCIceTransport:
    """The callee's ICE transport of an offered audio section."""
    caller.add_transceiver(webrtc.MediaType.audio)
    await callee.set_remote_description(await caller.create_offer())
    await callee.set_local_description()

    transport = callee.get_transceivers()[0].receiver.transport
    assert transport is not None
    return transport.ice_transport


@pytest.mark.asyncio
async def test_candidate_signaled_by_the_index_of_its_media_section(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A candidate with only sdp_m_line_index goes to that section."""
    ice = await offered_audio(caller, callee)

    await callee.add_ice_candidate(webrtc.RTCIceCandidateInit(CANDIDATE, sdp_m_line_index=0))

    remote = callee.remote_description
    assert remote is not None
    assert f'a={CANDIDATE}' in remote.sdp
    assert [(c.address, c.port) for c in ice.get_remote_candidates()] == [('192.0.2.1', 50000)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('candidate', 'message'),
    [
        (webrtc.RTCIceCandidateInit(CANDIDATE, sdp_mid='unknown'), 'media section of the candidate was not found'),
        (webrtc.RTCIceCandidateInit(CANDIDATE, sdp_m_line_index=1), 'media section of the candidate was not found'),
        (
            webrtc.RTCIceCandidateInit(CANDIDATE, sdp_mid='0', username_fragment='unknown'),
            "usernameFragment doesn't match the remote description",
        ),
        (webrtc.RTCIceCandidateInit('candidate:1 1 udp', sdp_mid='0'), 'Failed to parse the ICE candidate'),
    ],
)
async def test_candidate_rejected_with_operation_error(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    *,
    candidate: webrtc.RTCIceCandidateInit,
    message: str,
) -> None:
    """A candidate for no media section, or that doesn't parse."""
    ice = await offered_audio(caller, callee)

    with pytest.raises(webrtc.OperationError, match=message):
        await callee.add_ice_candidate(candidate)

    assert ice.get_remote_candidates() == []


RESTARTS_REUSING_A_FREED_ADDRESS = 20


@pytest.mark.asyncio
async def test_end_of_candidates_is_for_one_remote_description(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Remote descriptions after an ICE restart don't show the end of candidates of an earlier one."""
    caller.add_transceiver(webrtc.MediaType.audio)
    await exchange_offer(caller, callee)
    await callee.add_ice_candidate()
    await exchange_answer(caller, callee)

    current = callee.current_remote_description
    assert current is not None
    assert 'a=end-of-candidates' in current.sdp

    # libwebrtc: a new description may take the address of a freed one, which takes some rounds to happen
    for _ in range(RESTARTS_REUSING_A_FREED_ADDRESS):
        caller.restart_ice()
        await exchange_offer(caller, callee)
        pending = callee.pending_remote_description
        assert pending is not None
        assert 'a=end-of-candidates' not in pending.sdp

        await exchange_answer(caller, callee)
        current = callee.current_remote_description
        assert current is not None
        assert 'a=end-of-candidates' not in current.sdp


@pytest.mark.asyncio
async def test_candidate_without_media_section_is_a_type_error(pc: webrtc.RTCPeerConnection) -> None:
    """Checked before the state."""
    with pytest.raises(TypeError, match='sdp_mid and sdp_m_line_index are both None'):
        await pc.add_ice_candidate(webrtc.RTCIceCandidateInit(CANDIDATE))


async def offer_with_candidates(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, *candidates: str
) -> None:
    """Signals an audio offer with the candidates in its media section."""
    caller.add_transceiver(webrtc.MediaType.audio)
    offer = await caller.create_offer()
    lines = ''.join(f'a={candidate}\r\n' for candidate in candidates)
    offer.sdp = offer.sdp.replace('a=mid:0\r\n', f'a=mid:0\r\n{lines}')
    await callee.set_remote_description(offer)


@pytest.mark.asyncio
async def test_candidates_of_blocked_ports_are_ignored(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """TCP candidates for blocked ports are dropped."""
    blocked = 'candidate:2 1 tcp 1518280447 192.0.2.2 22 typ host tcptype passive'
    await offer_with_candidates(caller, callee, blocked, CANDIDATE)

    await callee.add_ice_candidate(webrtc.RTCIceCandidateInit(blocked.replace('192.0.2.2', '192.0.2.3'), sdp_mid='0'))

    remote = callee.remote_description
    assert remote is not None
    assert f'a={CANDIDATE}' in remote.sdp
    assert ' 22 typ host' not in remote.sdp


@pytest.mark.asyncio
async def test_active_tcp_candidates_on_the_discard_port_are_kept(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """An active candidate is never connected to, so its port 9 (RFC 6544) isn't blocked."""
    active = 'candidate:2 1 tcp 1518280447 192.0.2.2 9 typ host tcptype active'
    await offer_with_candidates(caller, callee, active)

    await callee.add_ice_candidate(webrtc.RTCIceCandidateInit(active.replace('192.0.2.2', '192.0.2.3'), sdp_mid='0'))

    remote = callee.remote_description
    assert remote is not None
    assert f'a={active}' in remote.sdp
    assert ' 192.0.2.3 9 typ host tcptype active' in remote.sdp
