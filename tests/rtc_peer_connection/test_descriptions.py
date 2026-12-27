#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The descriptions of a connection: created, set, provisional and refused."""

from __future__ import annotations

import pytest

import webrtc
from tests.helpers.negotiation import exchange_answer, exchange_offer


@pytest.mark.asyncio
async def test_an_answer_without_an_offer_and_invalid_sdp_are_refused(pc: webrtc.RTCPeerConnection) -> None:
    """An answer without an offer is in the wrong state, and invalid SDP is an RTCError of its syntax."""
    with pytest.raises(webrtc.InvalidStateError):
        await pc.set_remote_description(webrtc.RTCSessionDescriptionInit('answer', 'invalid'))
    with pytest.raises(webrtc.RTCError) as info:
        await pc.set_remote_description(webrtc.RTCSessionDescription('offer', 'v=0\r\nnonsense'))
    assert info.value.error_detail == webrtc.RTCErrorDetailType.sdp_syntax_error


@pytest.mark.asyncio
async def test_a_created_description_is_accepted_unless_its_fingerprint_changed(pc: webrtc.RTCPeerConnection) -> None:
    """Created descriptions can be set as local ones, but not with another fingerprint."""
    pc.add_transceiver(webrtc.MediaType.audio)
    offer = await pc.create_offer()
    assert isinstance(offer, webrtc.RTCSessionDescriptionInit)
    assert offer.to_json() == {'type': 'offer', 'sdp': offer.sdp}

    fingerprint = next(line for line in offer.sdp.split('\r\n') if line.startswith('a=fingerprint:'))
    other = 'a=fingerprint:sha-256 ' + ':'.join(['00'] * 32)
    refingerprinted = webrtc.RTCSessionDescriptionInit('offer', offer.sdp.replace(fingerprint, other))
    with pytest.raises(webrtc.InvalidModificationError):
        await pc.set_local_description(refingerprinted)

    await pc.set_local_description(offer)
    assert pc.pending_local_description is not None
    assert pc.local_description is not None
    # race: a candidate gathered between two reads changes the description, and so its object
    assert pc.pending_local_description.type == pc.local_description.type == offer.type
    assert pc.current_local_description is None


@pytest.mark.asyncio
async def test_current_remote_description_and_trickle(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Trickle ICE is known from the first remote description."""
    caller.add_transceiver(webrtc.MediaType.audio)
    assert (callee.current_remote_description, callee.can_trickle_ice_candidates) == (None, None)

    await exchange_offer(caller, callee)
    assert callee.current_remote_description is None
    assert callee.pending_remote_description is not None
    assert (callee.can_trickle_ice_candidates, caller.can_trickle_ice_candidates) == (True, None)

    await exchange_answer(caller, callee)
    assert callee.pending_remote_description is None
    assert callee.current_remote_description is not None
    assert callee.current_remote_description.type == webrtc.RTCSdpType.offer
    assert caller.current_remote_description is not None
    assert caller.current_remote_description.type == webrtc.RTCSdpType.answer
    assert caller.can_trickle_ice_candidates is True


@pytest.mark.asyncio
async def test_provisional_and_final_answers_can_be_set_without_sdp(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A provisional answer, and the final answer after it, are set without SDP."""
    caller.add_transceiver(webrtc.MediaType.audio)
    await exchange_offer(caller, callee)

    await callee.set_local_description(webrtc.RTCSessionDescriptionInit('pranswer'))
    assert callee.signaling_state == webrtc.RTCSignalingState.have_local_pranswer
    assert callee.pending_local_description is not None
    assert callee.pending_local_description.type == webrtc.RTCSdpType.pranswer
    await callee.set_local_description()
    assert callee.signaling_state == webrtc.RTCSignalingState.stable
    assert callee.current_local_description is not None
    assert callee.current_local_description.type == webrtc.RTCSdpType.answer
