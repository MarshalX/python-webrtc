#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Capabilities, and the codecs and header extensions negotiated from them."""

from __future__ import annotations

import pytest

import webrtc
from tests.helpers.negotiation import exchange_offer_answer


def test_both_kinds_have_codecs_and_header_extensions() -> None:
    """Senders and receivers of audio and video have codecs and header extensions, of data none."""
    audio = webrtc.RTCRtpSender.get_capabilities(webrtc.MediaType.audio)
    assert audio is not None
    assert any(codec.mime_type == 'audio/opus' for codec in audio.codecs)
    assert len(audio.header_extensions) > 0

    video = webrtc.RTCRtpReceiver.get_capabilities('video')
    assert video is not None
    assert len(video.codecs) > 0
    assert webrtc.RTCRtpSender.get_capabilities('data') is None


@pytest.mark.asyncio
async def test_codecs_are_listed_only_once_negotiated(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Codecs are listed once negotiated, none before."""
    transceiver = caller.add_transceiver(webrtc.MediaType.audio)
    assert transceiver.receiver.get_parameters().codecs == []

    await exchange_offer_answer(caller, callee)

    assert len(transceiver.sender.get_parameters().codecs) > 0
    assert len(callee.get_transceivers()[0].receiver.get_parameters().codecs) > 0


def test_receiver_capabilities_of_another_kind() -> None:
    """Receivers of data have no capabilities."""
    assert webrtc.RTCRtpReceiver.get_capabilities('data') is None


def test_codec_preferences_and_header_extensions(pc: webrtc.RTCPeerConnection) -> None:
    """Codec preferences take supported codecs only, and header extensions to negotiate can be stopped."""
    transceiver = pc.add_transceiver(webrtc.MediaType.audio)
    capabilities = webrtc.RTCRtpReceiver.get_capabilities('audio')
    assert capabilities is not None
    opus = [c for c in capabilities.codecs if c.mime_type == 'audio/opus']
    transceiver.set_codec_preferences(opus)
    transceiver.set_codec_preferences([])
    with pytest.raises(webrtc.InvalidModificationError):
        transceiver.set_codec_preferences([webrtc.RTCRtpCodec('audio/nonsense', 8000)])

    extensions = transceiver.get_header_extensions_to_negotiate()
    extensions[-1].direction = webrtc.RTCRtpTransceiverDirection.stopped
    transceiver.set_header_extensions_to_negotiate(extensions)
    assert transceiver.get_header_extensions_to_negotiate()[-1].direction == webrtc.RTCRtpTransceiverDirection.stopped
    extensions[0].uri = ''
    with pytest.raises(TypeError, match='must not be empty'):
        transceiver.set_header_extensions_to_negotiate(extensions)


def test_transceiver_changes_the_engine_refuses(pc: webrtc.RTCPeerConnection) -> None:
    """Resiliency codecs, header extension changes, and a stopped direction."""
    transceiver = pc.add_transceiver(webrtc.MediaType.video)
    capabilities = webrtc.RTCRtpReceiver.get_capabilities('video')
    assert capabilities is not None
    rtx = [c for c in capabilities.codecs if c.mime_type == 'video/rtx']
    with pytest.raises(webrtc.InvalidModificationError, match='non RTX'):
        transceiver.set_codec_preferences(rtx)

    extensions = transceiver.get_header_extensions_to_negotiate()
    with pytest.raises(webrtc.InvalidModificationError, match='does not match'):
        transceiver.set_header_extensions_to_negotiate(extensions[:-1])
    with pytest.raises(webrtc.InvalidModificationError, match='Reordering'):
        transceiver.set_header_extensions_to_negotiate(extensions[::-1])
    with_an_unimplemented_one = [
        *extensions[:-1],
        webrtc.RTCRtpHeaderExtensionCapability('urn:example:with_an_unimplemented_one'),
    ]
    with pytest.raises(webrtc.InvalidModificationError):
        transceiver.set_header_extensions_to_negotiate(with_an_unimplemented_one)

    transceiver.stop()
    with pytest.raises(webrtc.InvalidStateError, match='stopping'):
        transceiver.direction = webrtc.RTCRtpTransceiverDirection.sendrecv


def test_set_direction_stopped_once_stopping(pc: webrtc.RTCPeerConnection) -> None:
    """A stopping transceiver takes no direction at all, so it's the state that is wrong and not the value."""
    transceiver = pc.add_transceiver(webrtc.MediaType.audio)
    transceiver.stop()

    with pytest.raises(webrtc.InvalidStateError):
        transceiver.direction = webrtc.RTCRtpTransceiverDirection.stopped


@pytest.mark.asyncio
async def test_only_offered_extensions_that_are_not_stopped_are_negotiated(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Only offered, non-stopped extensions are negotiated."""
    transceiver = caller.add_transceiver(webrtc.MediaType.audio)
    stopped = webrtc.RTCRtpTransceiverDirection.stopped
    negotiated = transceiver.get_negotiated_header_extensions()
    assert len(negotiated) > 0
    assert all(e.direction == stopped for e in negotiated)

    extensions = transceiver.get_header_extensions_to_negotiate()
    offered = [e for e in extensions if e.direction != stopped]
    audio_level = next(e for e in offered if e.uri == 'urn:ietf:params:rtp-hdrext:ssrc-audio-level')
    audio_level.direction = stopped
    transceiver.set_header_extensions_to_negotiate(extensions)
    await exchange_offer_answer(caller, callee)

    directions = {e.uri: e.direction for e in transceiver.get_negotiated_header_extensions()}
    assert directions.pop(audio_level.uri) == stopped
    assert {directions[e.uri] for e in offered if e is not audio_level} == {webrtc.RTCRtpTransceiverDirection.sendrecv}


def _with_unknown_audio_codec_first(sdp: str) -> str:
    m_line = next(line for line in sdp.split('\r\n') if line.startswith('m=audio'))
    with_payload_type = sdp.replace(m_line, m_line + ' 125')
    return with_payload_type.replace('\r\na=rtpmap:', '\r\na=rtpmap:125 flarglblurp/8000/2\r\na=rtpmap:', 1)


@pytest.mark.asyncio
async def test_sender_codecs_leave_out_unknown_remote_codecs(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """The codecs of a sender are the negotiated ones it knows, and are read-only."""
    sender = caller.add_transceiver(webrtc.MediaType.audio).sender
    await caller.set_local_description()
    assert caller.local_description is not None
    await callee.set_remote_description(caller.local_description)
    await callee.set_local_description()
    assert callee.local_description is not None
    sdp = _with_unknown_audio_codec_first(callee.local_description.sdp)
    await caller.set_remote_description(webrtc.RTCSessionDescriptionInit('answer', sdp))

    parameters = sender.get_parameters()
    assert len(parameters.codecs) > 0
    assert all('flarglblurp' not in codec.mime_type for codec in parameters.codecs)
    await sender.set_parameters(parameters)


@pytest.mark.asyncio
async def test_the_receiver_of_simulcast_has_what_was_negotiated(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """The receiver of simulcast has the negotiated codecs and header extensions."""
    encodings = [webrtc.RTCRtpEncodingParameters(rid='a'), webrtc.RTCRtpEncodingParameters(rid='b')]
    caller.add_transceiver(webrtc.MediaType.video, webrtc.RTCRtpTransceiverInit(send_encodings=encodings))

    await exchange_offer_answer(caller, callee)

    parameters = callee.get_transceivers()[0].receiver.get_parameters()
    assert len(parameters.codecs) > 0
    assert len(parameters.header_extensions) > 0
