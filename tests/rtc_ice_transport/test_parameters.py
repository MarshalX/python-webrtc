#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The ICE parameters of a connection after a close or a rollback."""

from __future__ import annotations

import pytest

import webrtc
from tests.helpers.negotiation import exchange_offer_answer
from tests.rtc_ice_transport.transports import data_channel_ice_transport, local_parameters


@pytest.mark.asyncio
async def test_close_keeps_parameters(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    ice = await data_channel_ice_transport(caller, 'closed')
    await exchange_offer_answer(caller, callee)
    local = local_parameters(ice)
    remote = ice.get_remote_parameters()
    assert remote is not None

    caller.close()

    assert ice.state == webrtc.RTCIceTransportState.closed
    assert ice.get_local_parameters() == local
    assert ice.get_remote_parameters() == remote


@pytest.mark.asyncio
async def test_rollback_of_an_ice_restart_restores_parameters(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    ice = await data_channel_ice_transport(caller, 'restart')
    await exchange_offer_answer(caller, callee)
    local = local_parameters(ice)
    remote = ice.get_remote_parameters()

    await caller.set_local_description(await caller.create_offer(webrtc.RTCOfferOptions(ice_restart=True)))
    assert ice.get_local_parameters() != local
    assert ice.get_remote_parameters() == remote
    await caller.set_local_description(webrtc.RTCSessionDescriptionInit('rollback'))

    assert ice.get_local_parameters() == local
    assert ice.get_remote_parameters() == remote


@pytest.mark.asyncio
async def test_rollback_of_the_first_offer_clears_parameters(pc: webrtc.RTCPeerConnection) -> None:
    ice = await data_channel_ice_transport(pc, 'first')
    assert ice.get_local_parameters() is not None

    await pc.set_local_description(webrtc.RTCSessionDescriptionInit('rollback'))

    assert pc.local_description is None
    assert ice.get_local_parameters() is None


@pytest.mark.asyncio
async def test_invalid_offer_after_an_implicit_rollback_restores_parameters(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    ice = await data_channel_ice_transport(caller, 'implicit')
    await exchange_offer_answer(caller, callee)
    local = local_parameters(ice)
    await caller.set_local_description(await caller.create_offer(webrtc.RTCOfferOptions(ice_restart=True)))
    assert ice.get_local_parameters() != local

    with pytest.raises(webrtc.RTCError):
        await caller.set_remote_description(webrtc.RTCSessionDescriptionInit('offer', 'invalid'))

    assert caller.signaling_state == webrtc.RTCSignalingState.stable
    assert ice.get_local_parameters() == local
