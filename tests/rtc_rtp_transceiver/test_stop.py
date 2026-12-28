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
from tests.helpers.negotiation import exchange_offer_answer


@pytest.mark.asyncio
async def test_a_transceiver_stopped_before_the_first_offer_is_not_in_it(pc: webrtc.RTCPeerConnection) -> None:
    """A transceiver added and stopped before the initial offer should not get an m-section in it."""
    init = webrtc.RTCRtpTransceiverInit(direction=webrtc.RTCRtpTransceiverDirection.sendonly)
    audio = pc.add_transceiver(webrtc.MediaType.audio, init)
    pc.add_transceiver(webrtc.MediaType.video)
    audio.stop()

    offer = await pc.create_offer()

    assert 'm=audio' not in offer.sdp, 'offer should not contain an audio m-section'
    assert 'm=video' in offer.sdp, 'offer should contain a video m-section'


def test_a_never_negotiated_receiver_has_no_transport_before_or_after_stop(pc: webrtc.RTCPeerConnection) -> None:
    """A transceiver added and stopped should not crash when getting receiver's transport."""
    init = webrtc.RTCRtpTransceiverInit(direction=webrtc.RTCRtpTransceiverDirection.sendonly)
    pc.add_transceiver(webrtc.MediaType.audio, init)
    video = pc.add_transceiver(webrtc.MediaType.video)

    assert video.receiver.transport is None
    video.stop()
    assert video.receiver.transport is None


@pytest.mark.asyncio
async def test_a_transceiver_added_and_stopped_is_not_in_the_next_offer(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """During renegotiation, a transceiver added and stopped should not get an m-section in the offer."""
    audio = caller.add_transceiver(webrtc.MediaType.audio)
    await exchange_offer_answer(caller, callee)
    video = caller.add_transceiver(webrtc.MediaType.video)
    audio.stop()
    video.stop()

    offer = await caller.create_offer()

    assert 'm=audio' in offer.sdp, 'offer should contain an audio m-section'
    assert 'm=audio 0' in offer.sdp, 'The audio m-section should be rejected'
    assert 'm=video' not in offer.sdp, 'offer should not contain a video m-section'


async def _test_inactive_m_section(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, direction: webrtc.RTCRtpTransceiverDirection
) -> None:
    transceiver = caller.add_transceiver(webrtc.MediaType.audio)
    await exchange_offer_answer(caller, callee)
    transceiver.direction = direction
    transceiver.stop()

    offer = await caller.create_offer()

    assert 'a=inactive' in offer.sdp, 'The audio m-section should be inactive'


@pytest.mark.asyncio
async def test_a_stopped_sendonly_transceiver_is_offered_inactive(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A stopped sendonly transceiver should generate an inactive m-section in the offer."""
    await _test_inactive_m_section(caller, callee, webrtc.RTCRtpTransceiverDirection.sendonly)


@pytest.mark.asyncio
async def test_a_stopped_inactive_transceiver_is_offered_inactive(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A stopped inactive transceiver should generate an inactive m-section in the offer."""
    await _test_inactive_m_section(caller, callee, webrtc.RTCRtpTransceiverDirection.inactive)


@pytest.mark.asyncio
async def test_a_local_description_can_be_set_after_a_local_stop(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """If a transceiver is stopped locally, setting a locally generated answer should still work."""
    transceiver = caller.add_transceiver(webrtc.MediaType.audio)
    await exchange_offer_answer(caller, callee)
    transceiver.stop()
    await exchange_offer_answer(caller, callee)

    await caller.set_local_description(await caller.create_offer())


@pytest.mark.asyncio
async def test_a_local_description_can_be_set_after_a_remote_stop(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """If a transceiver is stopped remotely, setting a locally generated answer should still work."""
    caller.add_transceiver(webrtc.MediaType.audio)
    await exchange_offer_answer(caller, callee)
    callee.get_transceivers()[0].stop()
    await exchange_offer_answer(callee, caller)

    await caller.set_local_description(await caller.create_offer())


@pytest.mark.asyncio
async def test_a_stopped_transceiver_disappears_after_a_negotiation(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """If a transceiver is stopped, transceivers, senders and receivers should disappear after offer/answer."""
    transceiver = caller.add_transceiver(webrtc.MediaType.audio)
    await exchange_offer_answer(caller, callee)

    assert len(caller.get_transceivers()) == 1
    assert len(callee.get_transceivers()) == 1

    transceiver.stop()
    await exchange_offer_answer(caller, callee)

    assert len(caller.get_transceivers()) == 0
    assert len(callee.get_transceivers()) == 0
    assert len(caller.get_senders()) == 0, 'caller senders'
    assert len(callee.get_senders()) == 0, 'callee senders'
    assert len(caller.get_receivers()) == 0, 'caller receivers'
    assert len(callee.get_receivers()) == 0, 'callee receivers'


@pytest.mark.asyncio
async def test_a_stopped_transceiver_ends_up_stopped(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """If a transceiver is stopped, transceivers should end up in state stopped."""
    caller.add_transceiver(webrtc.MediaType.audio)
    await exchange_offer_answer(caller, callee)

    assert len(caller.get_transceivers()) == 1
    assert len(callee.get_transceivers()) == 1

    caller_transceiver = caller.get_transceivers()[0]
    callee_transceiver = callee.get_transceivers()[0]
    caller_transceiver.stop()
    await exchange_offer_answer(caller, callee)

    assert caller_transceiver.direction == webrtc.RTCRtpTransceiverDirection.stopped
    assert callee_transceiver.direction == webrtc.RTCRtpTransceiverDirection.stopped
