#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""RTCDTMFSender."""

from __future__ import annotations

import pytest

import webrtc
from tests.helpers.negotiation import connect, exchange_offer_answer
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_for_event


async def _connected_dtmf(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> webrtc.RTCDTMFSender:
    sender = caller.add_track(audio_stream.get_tracks()[0], audio_stream)
    await connect(caller, callee)
    dtmf = sender.dtmf
    assert dtmf is not None
    return dtmf


def _is_last_tone(event: webrtc.Event) -> bool:
    assert isinstance(event, webrtc.RTCDTMFToneChangeEvent)
    return event.tone == ''


@pytest.mark.asyncio
async def test_tones_are_normalized_and_announced_one_by_one(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """An audio sender plays tones, normalized and checked, announcing each one, then an empty one."""
    dtmf = await _connected_dtmf(caller, callee, audio_stream)
    assert dtmf.can_insert_dtmf

    tones: list[str] = []

    def on_tone_change(event: webrtc.RTCDTMFToneChangeEvent) -> None:
        tones.append(event.tone)

    dtmf.on('tonechange', on_tone_change)
    done = wait_for_event(dtmf, 'tonechange', timeout=seconds(5), predicate=_is_last_tone)

    with pytest.raises(webrtc.InvalidCharacterError):
        dtmf.insert_dtmf('12X')
    dtmf.insert_dtmf('1a#', duration=70, inter_tone_gap=50)
    assert dtmf.tone_buffer == '1A#'
    await done

    assert tones == ['1', 'A', '#', '']


def test_tones_need_a_negotiated_codec(pc: webrtc.RTCPeerConnection) -> None:
    """Tones need a negotiated telephone-event codec."""
    dtmf = pc.add_transceiver(webrtc.MediaType.audio).sender.dtmf
    assert dtmf is not None
    assert dtmf.tone_buffer == ''
    assert not dtmf.can_insert_dtmf
    with pytest.raises(webrtc.InvalidStateError):
        dtmf.insert_dtmf('1')


@pytest.mark.asyncio
async def test_dtmf_of_a_transceiver_that_stopped_sending(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """A transceiver negotiated not to send can't send tones."""
    dtmf = await _connected_dtmf(caller, callee, audio_stream)
    dtmf.insert_dtmf('')
    assert dtmf.tone_buffer == ''

    [transceiver] = caller.get_transceivers()
    transceiver.direction = webrtc.RTCRtpTransceiverDirection.recvonly
    await exchange_offer_answer(caller, callee)
    assert transceiver.current_direction == webrtc.RTCRtpTransceiverDirection.inactive
    with pytest.raises(webrtc.InvalidStateError, match="doesn't send"):
        dtmf.insert_dtmf('1')

    callee.get_transceivers()[0].direction = webrtc.RTCRtpTransceiverDirection.sendrecv
    await exchange_offer_answer(caller, callee)
    assert transceiver.current_direction == webrtc.RTCRtpTransceiverDirection.recvonly
    with pytest.raises(webrtc.InvalidStateError, match="doesn't send"):
        dtmf.insert_dtmf('1')

    transceiver.stop()
    await exchange_offer_answer(caller, callee)
    assert caller.get_transceivers() == []
    with pytest.raises(webrtc.InvalidStateError, match='stopped'):
        dtmf.insert_dtmf('1')


@pytest.mark.asyncio
async def test_an_empty_insert_cancels_the_tones_left(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """An empty insertDTMF() cancels the tones not played yet."""
    dtmf = await _connected_dtmf(caller, callee, audio_stream)
    done = wait_for_event(dtmf, 'tonechange', timeout=seconds(5), predicate=_is_last_tone)

    dtmf.insert_dtmf('123456789')
    assert dtmf.tone_buffer == '123456789'
    dtmf.insert_dtmf('')
    assert dtmf.tone_buffer == ''
    await done

    assert dtmf.tone_buffer == ''


@pytest.mark.asyncio
async def test_dtmf_of_a_negotiated_transceiver_stopped_since(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """stop() ends the tones of a negotiated sender at once, before any negotiation shows it."""
    dtmf = await _connected_dtmf(caller, callee, audio_stream)
    assert dtmf.can_insert_dtmf

    caller.get_transceivers()[0].stop()

    with pytest.raises(webrtc.InvalidStateError, match='stopped'):
        dtmf.insert_dtmf('1')


def test_dtmf_of_a_stopped_transceiver_checks_the_state_first(pc: webrtc.RTCPeerConnection) -> None:
    """Stopped beats bad tones."""
    transceiver = pc.add_transceiver(webrtc.MediaType.audio)
    dtmf = transceiver.sender.dtmf
    assert dtmf is not None

    transceiver.stop()

    with pytest.raises(webrtc.InvalidStateError):
        dtmf.insert_dtmf('1')
    with pytest.raises(webrtc.InvalidStateError):
        dtmf.insert_dtmf('XYZ')
