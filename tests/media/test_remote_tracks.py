#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Remote tracks: their ids and labels, their events and streams, and ending with their transceiver."""

from __future__ import annotations

import asyncio
import gc
import re
import weakref

import pytest

import webrtc
from tests.helpers.media import wait_until_unmuted
from tests.helpers.native_objects import collect
from tests.helpers.negotiation import connect, exchange_offer, exchange_offer_answer
from tests.helpers.waiting import delivered, wait_for_event


async def remote_tracks(
    pc: webrtc.RTCPeerConnection, offer: webrtc.RTCSessionDescription
) -> list[webrtc.MediaStreamTrack]:
    """The tracks of the transceivers a remote offer adds."""
    await pc.set_remote_description(offer)
    return [transceiver.receiver.track for transceiver in pc.get_transceivers()]


@pytest.mark.asyncio
async def test_remote_tracks_have_their_own_id_and_label(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, callee2: webrtc.RTCPeerConnection
) -> None:
    """Every connection receiving the same description has other tracks, labeled by their kind."""
    caller.add_transceiver(webrtc.MediaType.audio)
    caller.add_transceiver(webrtc.MediaType.video)
    await caller.set_local_description()
    offer = caller.local_description
    assert offer is not None

    tracks = await remote_tracks(callee, offer)
    other_tracks = await remote_tracks(callee2, offer)

    assert [track.label for track in tracks] == ['remote audio', 'remote video']
    assert {track.id for track in tracks}.isdisjoint(track.id for track in other_tracks)
    assert tracks[0].clone().label == 'remote audio'


@pytest.mark.asyncio
async def test_stopped_transceiver_ends_the_track_with_its_event(pc: webrtc.RTCPeerConnection) -> None:
    """The track of a stopped transceiver ends when its ended event is delivered."""
    transceiver = pc.add_transceiver(webrtc.MediaType.audio)
    track = transceiver.receiver.track
    ended = wait_for_event(track, 'ended')

    transceiver.stop()
    assert track.ready_state == webrtc.MediaStreamTrackState.live

    await ended
    assert track.ready_state == webrtc.MediaStreamTrackState.ended


async def drain_events_queued_before_a_completion(pc: webrtc.RTCPeerConnection) -> None:
    _ = await pc.get_stats()


@pytest.mark.asyncio
async def test_stop_drops_a_queued_ended_event(pc: webrtc.RTCPeerConnection) -> None:
    """A track stopped while its ended event is queued fires no event: stop() ended it first."""
    transceiver = pc.add_transceiver(webrtc.MediaType.audio)
    track = transceiver.receiver.track
    calls: list[str] = []
    track.on('ended', lambda event: calls.append(event.type))

    transceiver.stop()
    track.stop()
    await drain_events_queued_before_a_completion(pc)

    assert calls == []
    assert track.ready_state == webrtc.MediaStreamTrackState.ended


@pytest.mark.asyncio
async def test_ended_track_is_not_kept_by_its_handlers(
    pc: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """Ended track fires no events and isn't kept alive."""
    calls: list[str] = []
    remote = pc.add_transceiver(webrtc.MediaType.audio)
    remote_track = remote.receiver.track
    remote_track.on('mute', lambda event: calls.append(event.type))
    ended = wait_for_event(remote_track, 'ended')

    remote.stop()
    await ended

    assert remote_track.listeners('mute') != []
    ref = weakref.ref(remote_track)
    del remote_track
    # cpython: the step of the task that awaited the event still refers to it, and so to the track
    await asyncio.sleep(0)
    collect()
    assert ref() is None

    local_track = audio_stream.get_tracks()[0]
    local_track.on('mute', lambda event: calls.append(event.type))

    local_track.stop()
    local_track.on('ended', lambda event: calls.append(event.type))

    assert local_track.listeners('ended') != []
    await delivered()
    assert calls == []


@pytest.mark.asyncio
async def test_rollback_ends_the_track_of_a_removed_transceiver(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A rollback ends the track of the transceiver it removes, with its event, even if first used after that."""
    caller.add_transceiver(webrtc.MediaType.audio)
    await exchange_offer(caller, callee)
    [transceiver] = callee.get_transceivers()

    await callee.set_remote_description(webrtc.RTCSessionDescriptionInit('rollback'))

    track = transceiver.receiver.track
    assert track.ready_state == webrtc.MediaStreamTrackState.live
    await wait_for_event(track, 'ended')
    assert track.ready_state == webrtc.MediaStreamTrackState.ended


@pytest.mark.asyncio
async def test_track_ended_before_its_wrapper_ends_with_its_event(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A remote track that ended before Python first used it ends with its event, like any other."""
    without_a_track_event = webrtc.RTCRtpTransceiverInit(direction='recvonly')
    stopped = caller.add_transceiver(webrtc.MediaType.audio, without_a_track_event)
    await exchange_offer_answer(caller, callee)

    stopped.stop()
    await exchange_offer(caller, callee)

    [transceiver] = callee.get_transceivers()
    track = transceiver.receiver.track
    await wait_for_event(track, 'ended')
    assert track.ready_state == webrtc.MediaStreamTrackState.ended


def test_remove_track_of_another_connection(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    """A connection can't remove a sender of another one."""
    sender = callee.add_transceiver(webrtc.MediaType.audio).sender

    with pytest.raises(webrtc.InvalidAccessError):
        caller.remove_track(sender)


@pytest.mark.asyncio
async def test_remove_track_of_a_negotiated_stopped_transceiver(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Removing a stopped sender does nothing."""
    transceiver = caller.add_transceiver(webrtc.MediaType.audio)
    await exchange_offer_answer(caller, callee)
    transceiver.stop()
    await exchange_offer_answer(caller, callee)
    assert transceiver.current_direction == webrtc.RTCRtpTransceiverDirection.stopped

    caller.remove_track(transceiver.sender)


def test_remove_track_of_a_stopping_transceiver(pc: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream) -> None:
    """A stopped transceiver not negotiated yet keeps its track."""
    track = audio_stream.get_tracks()[0]
    sender = pc.add_track(track, audio_stream)
    [transceiver] = pc.get_transceivers()
    transceiver.stop()
    assert transceiver.direction == webrtc.RTCRtpTransceiverDirection.stopped

    pc.remove_track(sender)

    assert sender.track is track
    assert pc.get_senders() == [sender]


@pytest.mark.asyncio
async def test_remove_track_of_a_rolled_back_transceiver(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Removing a rolled back sender does nothing."""
    caller.add_transceiver(webrtc.MediaType.audio)
    await exchange_offer(caller, callee)
    [transceiver] = callee.get_transceivers()
    await callee.set_remote_description(webrtc.RTCSessionDescriptionInit('rollback'))

    callee.remove_track(transceiver.sender)


@pytest.mark.asyncio
async def test_track_event_when_remote_streams_change(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """The event fires again before the description is set."""
    events: list[webrtc.RTCTrackEvent] = []
    callee.on('track', events.append)
    transceiver = caller.add_transceiver(webrtc.MediaType.audio)

    await exchange_offer_answer(caller, callee)

    assert len(events) == 1
    assert events[0].streams == []

    stream = webrtc.MediaStream()
    transceiver.sender.set_streams(stream, stream)
    await exchange_offer_answer(caller, callee)

    assert len(events) == 2
    assert [remote.id for remote in events[1].streams] == [stream.id]
    assert events[1].track == events[0].track


@pytest.mark.asyncio
async def test_rejected_media_section_fires_no_track_event(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A rejected section (port 0) negotiates no track."""
    caller.add_transceiver(webrtc.MediaType.audio)
    caller.add_transceiver(webrtc.MediaType.video)
    offer = await caller.create_offer()
    events: list[webrtc.RTCTrackEvent] = []
    callee.on('track', events.append)

    rejected = re.sub(r'^m=video \d+', 'm=video 0', offer.sdp, flags=re.MULTILINE)
    await callee.set_remote_description(webrtc.RTCSessionDescriptionInit('offer', rejected))

    assert [event.track.kind for event in events] == [webrtc.MediaType.audio]


@pytest.mark.asyncio
async def test_replace_track_is_chained_after_remove_track(
    pc: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream, audio_stream2: webrtc.MediaStream
) -> None:
    """replace_track is an operation of the connection: called before remove_track, it replaces the track after it."""
    (first,) = audio_stream.get_tracks()
    (second,) = audio_stream2.get_tracks()
    sender = pc.add_track(first)

    replacing = asyncio.ensure_future(sender.replace_track(second))
    await asyncio.sleep(0)
    pc.remove_track(sender)
    await replacing

    assert sender.track == second


@pytest.mark.asyncio
async def test_remote_track_mute_and_stream_events(
    *,
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    audio_stream: webrtc.MediaStream,
    video_stream: webrtc.MediaStream,
) -> None:
    """A remote track that no longer receives media is removed from its stream and muted."""
    (audio,) = audio_stream.get_tracks()
    (video,) = video_stream.get_tracks()
    stream = webrtc.MediaStream([audio, video])
    caller.add_track(audio, stream)
    transceiver = caller.add_transceiver(video, webrtc.RTCRtpTransceiverInit(streams=[stream]))
    events: list[webrtc.RTCTrackEvent] = []
    callee.on('track', events.append)
    await connect(caller, callee)

    remote_stream = events[0].streams[0]
    assert len(remote_stream.get_tracks()) == 2
    removed = wait_for_event(remote_stream, 'removetrack')
    remote_video = next(event.track for event in events if event.track.kind == webrtc.MediaType.video)
    await wait_until_unmuted(remote_video)
    muted = wait_for_event(remote_video, 'mute')

    transceiver.direction = webrtc.RTCRtpTransceiverDirection.inactive
    await exchange_offer(caller, callee)

    removed_event = await removed
    assert isinstance(removed_event, webrtc.MediaStreamTrackEvent)
    assert removed_event.track == remote_video
    await muted
    assert remote_video.muted


def test_remote_track_keeps_its_id_after_close(pc: webrtc.RTCPeerConnection) -> None:
    """A kept remote track keeps its id."""
    track = pc.add_transceiver(webrtc.MediaType.audio).receiver.track
    before = track.id

    pc.close()
    gc.collect()
    _ = pc.get_transceivers()

    assert (track.id, track.label) == (before, 'remote audio')


@pytest.mark.parametrize(('kind', 'hint'), [(webrtc.MediaType.audio, 'speech'), (webrtc.MediaType.video, 'detail')])
def test_clone_copies_enabled_and_content_hint(pc: webrtc.RTCPeerConnection, kind: webrtc.MediaType, hint: str) -> None:
    """Clones keep enabled and content hint."""
    track = pc.add_transceiver(kind).receiver.track
    track.enabled = False
    track.content_hint = hint

    clones = [track.clone(), webrtc.MediaStream([track]).clone().get_tracks()[0]]

    assert [(clone.enabled, clone.content_hint) for clone in clones] == [(False, hint)] * 2


def test_stream_is_active_until_all_its_tracks_end(
    audio_stream: webrtc.MediaStream, video_stream: webrtc.MediaStream
) -> None:
    """A stream is active while a track hasn't ended."""
    (audio,) = audio_stream.get_tracks()
    (video,) = video_stream.get_tracks()
    assert webrtc.MediaStream().active is False

    stream = webrtc.MediaStream([audio, video])
    assert stream.get_track_by_id(video.id) == video
    assert stream.get_track_by_id('missing') is None

    active = [stream.active]
    audio.stop()
    active.append(stream.active)
    video.stop()
    active.append(stream.active)
    assert active == [True, True, False]
    assert stream.get_track_by_id(audio.id) == audio


@pytest.mark.asyncio
async def test_a_stream_keeps_two_tracks_with_one_native_id(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A track and the one received from it share a native id, and a stream takes and keeps both."""
    local = webrtc.VideoTrackGenerator().track
    caller.add_track(local, webrtc.MediaStream())
    await exchange_offer(caller, callee)
    remote = callee.get_receivers()[0].track
    stream = webrtc.MediaStream([local])

    stream.add_track(remote)
    assert set(stream.get_tracks()) == {local, remote}

    stream.remove_track(local)
    assert stream.get_tracks() == [remote]

    stream.add_track(local)
    stream.remove_track(remote)
    assert stream.get_tracks() == [local]


@pytest.mark.asyncio
async def test_local_track_in_a_remote_stream_does_not_belong_to_its_connection(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    (sent,) = audio_stream.get_tracks()
    caller.add_track(sent, audio_stream)
    events: list[webrtc.RTCTrackEvent] = []
    callee.on('track', events.append)
    await connect(caller, callee)
    remote_stream = events[0].streams[0]
    local = sent.clone()

    remote_stream.add_track(local)

    assert set(remote_stream.get_tracks()) == {events[0].track, local}
    assert events[0].track._connection is callee
    assert local._connection is None
