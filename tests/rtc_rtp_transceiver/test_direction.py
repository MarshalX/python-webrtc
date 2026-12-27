#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#
#  Ported from web-platform-tests, Copyright © web-platform-tests contributors,
#  under the 3-Clause BSD License in the THIRD_PARTY_LICENSES.md file in the root of the project.
#

from __future__ import annotations

import pytest

import webrtc
from tests.helpers.negotiation import generate_answer


def test_a_set_direction_is_the_direction(pc: webrtc.RTCPeerConnection) -> None:
    """Setting direction should change transceiver.direction."""
    transceiver = pc.add_transceiver(webrtc.MediaType.audio)

    assert transceiver.direction == webrtc.RTCRtpTransceiverDirection.sendrecv
    assert transceiver.current_direction is None

    transceiver.direction = webrtc.RTCRtpTransceiverDirection.recvonly

    assert transceiver.direction == webrtc.RTCRtpTransceiverDirection.recvonly
    assert transceiver.current_direction is None, 'Expect transceiver.currentDirection to not change'


def test_setting_the_same_direction_has_no_effect(pc: webrtc.RTCPeerConnection) -> None:
    """Setting direction with same direction should have no effect."""
    init = webrtc.RTCRtpTransceiverInit(direction=webrtc.RTCRtpTransceiverDirection.sendonly)
    transceiver = pc.add_transceiver(webrtc.MediaType.audio, init)

    assert transceiver.direction == webrtc.RTCRtpTransceiverDirection.sendonly

    transceiver.direction = webrtc.RTCRtpTransceiverDirection.sendonly

    assert transceiver.direction == webrtc.RTCRtpTransceiverDirection.sendonly


@pytest.mark.asyncio
async def test_a_set_direction_does_not_change_the_current_direction(pc: webrtc.RTCPeerConnection) -> None:
    """Setting direction should change transceiver.direction independent of transceiver.currentDirection."""
    init = webrtc.RTCRtpTransceiverInit(direction=webrtc.RTCRtpTransceiverDirection.recvonly)
    transceiver = pc.add_transceiver(webrtc.MediaType.audio, init)

    assert transceiver.direction == webrtc.RTCRtpTransceiverDirection.recvonly
    assert transceiver.current_direction is None

    offer = await pc.create_offer()
    await pc.set_local_description(offer)
    answer = await generate_answer(offer)
    await pc.set_remote_description(answer)

    assert transceiver.current_direction == webrtc.RTCRtpTransceiverDirection.inactive

    transceiver.direction = webrtc.RTCRtpTransceiverDirection.sendrecv

    assert transceiver.direction == webrtc.RTCRtpTransceiverDirection.sendrecv
    assert transceiver.current_direction == webrtc.RTCRtpTransceiverDirection.inactive


def test_setting_stopped_raises_type_error(pc: webrtc.RTCPeerConnection) -> None:
    """Setting stopped is a TypeError."""
    transceiver = pc.add_transceiver(webrtc.MediaType.audio)

    with pytest.raises(TypeError):
        transceiver.direction = webrtc.RTCRtpTransceiverDirection.stopped
