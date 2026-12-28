#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The track of a sender and its streams: given, replaced or refused."""

from __future__ import annotations

import pytest

import webrtc
from tests.helpers.negotiation import exchange_offer


@pytest.mark.asyncio
async def test_a_track_is_replaced_only_by_one_of_its_kind_or_none(
    pc: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream, video_stream: webrtc.MediaStream
) -> None:
    """A track is replaced by one of the same kind, or by None."""
    [audio] = audio_stream.get_tracks()
    [video] = video_stream.get_tracks()
    sender = pc.add_transceiver(webrtc.MediaType.audio).sender

    await sender.replace_track(audio)
    assert sender.track == audio
    with pytest.raises(TypeError):
        await sender.replace_track(video)
    await sender.replace_track(None)
    assert sender.track is None


@pytest.mark.asyncio
async def test_sender_track_is_the_one_it_was_given(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """addTrack, addTransceiver and replaceTrack give a sender its track, removeTrack takes it, close() keeps it."""
    [audio] = audio_stream.get_tracks()
    other = audio.clone()
    sender = caller.add_track(audio, audio_stream)
    assert sender.track is audio
    await sender.replace_track(None)
    assert sender.track is None
    await sender.replace_track(other)
    assert sender.track is other
    caller.remove_track(sender)
    assert sender.track is None
    assert caller.add_transceiver(webrtc.MediaType.audio).sender.track is None
    assert caller.add_transceiver(other).sender.track is other

    await exchange_offer(caller, callee)
    created_by_the_remote_offer = callee.get_transceivers()[0].sender
    assert created_by_the_remote_offer.track is None
    reused = callee.add_track(audio)
    assert reused is created_by_the_remote_offer
    assert reused.track is audio

    callee.close()
    assert reused.track is audio
    other.stop()


@pytest.mark.asyncio
async def test_replace_track_of_a_stopped_transceiver(pc: webrtc.RTCPeerConnection) -> None:
    """The track of a stopped transceiver's sender can't be replaced."""
    transceiver = pc.add_transceiver(webrtc.MediaType.audio)
    transceiver.stop()

    with pytest.raises(webrtc.InvalidStateError):
        await transceiver.sender.replace_track(None)


def test_set_streams_on_a_closed_connection(pc: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream) -> None:
    """A sender of a closed connection can't set its streams."""
    sender = pc.add_transceiver(webrtc.MediaType.audio).sender
    sender.set_streams(audio_stream)
    pc.close()

    with pytest.raises(webrtc.InvalidStateError):
        sender.set_streams(audio_stream)
