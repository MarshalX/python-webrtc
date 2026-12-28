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
from tests.helpers.typed import mistyped


def test_an_invalid_kind_is_a_type_error(pc: webrtc.RTCPeerConnection) -> None:
    """add_transceiver with string argument as invalid kind should throw TypeError."""
    assert hasattr(pc, 'add_transceiver')

    with pytest.raises(TypeError):
        pc.add_transceiver(mistyped('invalid'))


def _create_and_test_transceiver(pc: webrtc.RTCPeerConnection, kind: webrtc.MediaType) -> None:
    assert hasattr(pc, 'add_transceiver')

    transceiver = pc.add_transceiver(kind)

    assert isinstance(transceiver, webrtc.RTCRtpTransceiver), 'Expect transceiver to be instance of RTCRtpTransceiver'
    assert transceiver.mid is None
    assert transceiver.stopped is False
    assert transceiver.direction == webrtc.RTCRtpTransceiverDirection.sendrecv
    assert transceiver.current_direction is None
    assert [transceiver] == pc.get_transceivers(), (
        "Expect added transceiver to be the only element in connection's list of transceivers"
    )

    sender = transceiver.sender
    assert isinstance(sender, webrtc.RTCRtpSender), 'Expect sender to be instance of RTCRtpSender'
    assert sender.track is None
    assert [sender] == pc.get_senders(), "Expect added sender to be the only element in connection's list of senders"

    receiver = transceiver.receiver
    assert isinstance(receiver, webrtc.RTCRtpReceiver)
    track = receiver.track
    assert isinstance(track, webrtc.MediaStreamTrack)
    assert track.kind == kind
    assert track.ready_state == webrtc.MediaStreamTrackState.live
    assert [receiver] == pc.get_receivers(), (
        "Expect added receiver to be the only element in connection's list of receivers"
    )


def test_add_transceiver_of_audio(pc: webrtc.RTCPeerConnection) -> None:
    """add_transceiver('audio') should return an audio transceiver."""
    _create_and_test_transceiver(pc, webrtc.MediaType.audio)


def test_add_transceiver_of_video(pc: webrtc.RTCPeerConnection) -> None:
    """add_transceiver('video') should return a video transceiver."""
    _create_and_test_transceiver(pc, webrtc.MediaType.video)


def test_an_inactive_transceiver_is_inactive(pc: webrtc.RTCPeerConnection) -> None:
    """add_transceiver with direction inactive should have result transceiver.direction be the same."""
    init = webrtc.RTCRtpTransceiverInit(direction=webrtc.RTCRtpTransceiverDirection.inactive)
    transceiver = pc.add_transceiver(webrtc.MediaType.audio, init)

    assert transceiver.direction == webrtc.RTCRtpTransceiverDirection.inactive


def test_an_init_with_an_invalid_direction_can_not_be_created() -> None:
    """An init with an invalid direction can't be created, so add_transceiver can't get one."""
    with pytest.raises(ValueError, match='not a valid RTCRtpTransceiverDirection'):
        webrtc.RTCRtpTransceiverInit(direction=mistyped('invalid'))


def test_add_transceiver_of_a_track_has_it_on_its_sender(
    pc: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """add_transceiver(track) should have result with sender.track be given track."""
    track, *_ = audio_stream.get_tracks()

    transceiver = pc.add_transceiver(track)

    sender = transceiver.sender
    receiver = transceiver.receiver
    assert isinstance(sender, webrtc.RTCRtpSender), 'Expect sender to be instance of RTCRtpSender'
    assert isinstance(receiver, webrtc.RTCRtpReceiver), 'Expect receiver to be instance of RTCRtpReceiver'
    assert sender.track == track, 'Expect sender.track should be the track that is added'

    receiver_track = receiver.track
    assert isinstance(receiver_track, webrtc.MediaStreamTrack), (
        'Expect receiver.track to be instance of MediaStreamTrack'
    )
    assert receiver_track.kind == webrtc.MediaType.audio, (
        "receiver.track should have the same kind as added track's kind"
    )
    assert receiver_track.ready_state == webrtc.MediaStreamTrackState.live

    assert [transceiver] == pc.get_transceivers(), (
        "Expect added transceiver to be the only element in connection's list of transceivers"
    )
    assert [sender] == pc.get_senders(), "Expect added sender to be the only element in connection's list of senders"
    assert [receiver] == pc.get_receivers(), (
        "Expect added receiver to be the only element in connection's list of receivers"
    )


def test_a_track_can_have_several_transceivers(pc: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream) -> None:
    """add_transceiver(track) multiple times should create multiple transceivers."""
    track, *_ = audio_stream.get_tracks()

    transceiver1 = pc.add_transceiver(track)
    transceiver2 = pc.add_transceiver(track)

    assert transceiver1 != transceiver2
    sender1 = transceiver1.sender
    sender2 = transceiver2.sender
    assert sender1 != sender2
    assert transceiver1.sender.track == track
    assert transceiver2.sender.track == track

    transceivers = pc.get_transceivers()
    assert len(transceivers) == 2
    assert transceiver1 in transceivers
    assert transceiver2 in transceivers

    senders = pc.get_senders()
    assert len(senders) == 2
    assert sender1 in senders
    assert sender2 in senders


def _init_with_rids(*rids: str) -> webrtc.RTCRtpTransceiverInit:
    encodings = [webrtc.RTCRtpEncodingParameters(rid=rid) for rid in rids]
    return webrtc.RTCRtpTransceiverInit(send_encodings=encodings)


@pytest.mark.parametrize('kind', [webrtc.MediaType.video, webrtc.MediaType.audio])
def test_a_rid_that_is_not_alphanumeric_is_a_type_error(pc: webrtc.RTCPeerConnection, kind: webrtc.MediaType) -> None:
    """add_transceiver with rid containing invalid non-alphanumeric characters should throw TypeError."""
    init = _init_with_rids('@Invalid!')

    with pytest.raises(TypeError, match='is not a valid rid'):
        pc.add_transceiver(kind, init)


@pytest.mark.parametrize('kind', [webrtc.MediaType.video, webrtc.MediaType.audio])
def test_a_rid_over_16_characters_is_a_type_error(pc: webrtc.RTCPeerConnection, kind: webrtc.MediaType) -> None:
    """add_transceiver with rid longer than 16 characters should throw TypeError."""
    init = _init_with_rids('a' * 17)

    with pytest.raises(TypeError, match='is not a valid rid'):
        pc.add_transceiver(kind, init)


@pytest.mark.parametrize('kind', [webrtc.MediaType.video, webrtc.MediaType.audio])
def test_a_valid_rid_is_accepted(pc: webrtc.RTCPeerConnection, kind: webrtc.MediaType) -> None:
    """add_transceiver with valid rid value should succeed."""
    pc.add_transceiver(kind, _init_with_rids('foo'))


def test_valid_send_encodings_are_accepted(pc: webrtc.RTCPeerConnection) -> None:
    """add_transceiver with valid sendEncodings should succeed (dtx and ptime of the original test aren't supported)."""
    encodings = [webrtc.RTCRtpEncodingParameters(active=False, max_bitrate=8, max_framerate=25, rid='foo')]
    init = webrtc.RTCRtpTransceiverInit(send_encodings=encodings)
    pc.add_transceiver(webrtc.MediaType.video, init)


def test_a_sendonly_transceiver_is_sendonly(pc: webrtc.RTCPeerConnection) -> None:
    """add_transceiver with direction sendonly should have result transceiver.direction be the same."""
    init = webrtc.RTCRtpTransceiverInit(direction=webrtc.RTCRtpTransceiverDirection.sendonly)
    transceiver = pc.add_transceiver(webrtc.MediaType.audio, init)

    assert transceiver.direction == webrtc.RTCRtpTransceiverDirection.sendonly


def test_several_rids_are_accepted(pc: webrtc.RTCPeerConnection) -> None:
    """add_transceiver with multiple rid values should succeed."""
    pc.add_transceiver(webrtc.MediaType.video, _init_with_rids('a', 'b'))


def test_scale_resolution_down_by_below_one_is_a_range_error(pc: webrtc.RTCPeerConnection) -> None:
    """Only video encodings scale; audio ignores it."""
    encodings = [webrtc.RTCRtpEncodingParameters(scale_resolution_down_by=0.5)]
    init = webrtc.RTCRtpTransceiverInit(send_encodings=encodings)

    with pytest.raises(webrtc.InvalidRangeError, match=r'scale_resolution_down_by must be >= 1\.0'):
        pc.add_transceiver(webrtc.MediaType.video, init)
    pc.add_transceiver(webrtc.MediaType.audio, init)

    assert [t.receiver.track.kind for t in pc.get_transceivers()] == [webrtc.MediaType.audio]


def test_unknown_scalability_mode_is_an_operation_error(pc: webrtc.RTCPeerConnection) -> None:
    encodings = [webrtc.RTCRtpEncodingParameters(scalability_mode='L9T9')]
    init = webrtc.RTCRtpTransceiverInit(send_encodings=encodings)

    with pytest.raises(webrtc.OperationError, match='scalabilityMode'):
        pc.add_transceiver(webrtc.MediaType.video, init)

    assert pc.get_transceivers() == []
