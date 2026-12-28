#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Video: the synthetic camera of get_user_media, video sources and remote video tracks."""

from __future__ import annotations

import asyncio

import pytest

import webrtc
from tests.helpers.media import capture_mode
from tests.helpers.negotiation import connect
from tests.helpers.waiting import wait_for_event


def camera(constraints: webrtc.MediaTrackConstraints) -> webrtc.MediaStream:
    """A stream of the camera, from get_user_media run in a loop of its own."""
    return asyncio.run(webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(video=constraints)))


def test_a_stream_of_video_only_has_one_video_track() -> None:
    """A stream of video only has one video track."""
    stream = camera(webrtc.MediaTrackConstraints(width=320, height=240))

    (track,) = stream.get_tracks()

    assert track.kind == webrtc.MediaType.video
    assert stream.get_video_tracks() == [track]
    track.stop()


def test_get_user_media_needs_audio_or_video() -> None:
    """A stream of nothing isn't a request."""
    with pytest.raises(TypeError):
        asyncio.run(webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints()))


@pytest.mark.parametrize(
    ('constraints', 'error'),
    [
        (
            webrtc.MediaTrackConstraints(width=webrtc.ConstrainULongRange(exact=0)),
            webrtc.OverconstrainedError,
        ),
        (
            webrtc.MediaTrackConstraints(frame_rate=webrtc.ConstrainDoubleRange(max=0)),
            webrtc.OverconstrainedError,
        ),
        (webrtc.MediaTrackConstraints(width=webrtc.ConstrainULongRange(min=0, max=-1)), webrtc.OverconstrainedError),
    ],
    ids=['exact', 'max', 'negative'],
)
def test_get_user_media_constraint_beyond_the_camera(
    constraints: webrtc.MediaTrackConstraints, error: type[Exception]
) -> None:
    """A required value the camera can't have is overconstrained; a negative size clamps to 0."""
    with pytest.raises(error):
        camera(constraints)


def test_get_user_media_ideal_beyond_the_camera() -> None:
    """An ideal value selects the nearest one the camera can have."""
    stream = camera(webrtc.MediaTrackConstraints(height=webrtc.ConstrainULongRange(ideal=0)))

    (track,) = stream.get_tracks()

    assert capture_mode(track) == (640, 1, 30)
    track.stop()


def test_positive_constraints_are_accepted() -> None:
    """Constraints that select a positive value are accepted."""
    constraints = webrtc.MediaTrackConstraints(
        width=webrtc.ConstrainULongRange(ideal=320),
        height=webrtc.ConstrainULongRange(min=100, max=240),
        frame_rate=webrtc.ConstrainDoubleRange(exact=15),
    )

    stream = camera(constraints)

    for track in stream.get_tracks():
        track.stop()


def test_a_stream_is_made_of_tracks_or_a_stream_or_empty(
    audio_stream: webrtc.MediaStream, video_stream: webrtc.MediaStream
) -> None:
    """A stream is created from tracks or from another stream, which it copies, or empty."""
    tracks = [*audio_stream.get_tracks(), *video_stream.get_tracks()]

    stream = webrtc.MediaStream(tracks)
    assert len(stream.get_tracks()) == 2

    copy = webrtc.MediaStream(stream)
    assert copy.id != stream.id
    assert len(copy.get_tracks()) == 2

    assert webrtc.MediaStream().get_tracks() == []


@pytest.mark.asyncio
async def test_a_remote_video_track_has_its_kind_and_stream(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, video_stream: webrtc.MediaStream
) -> None:
    """The remote end of a video track has its kind and stream."""
    caller.add_track(video_stream.get_tracks()[0], video_stream)
    track_event = wait_for_event(callee, 'track')

    await connect(caller, callee)
    event = await track_event

    assert isinstance(event, webrtc.RTCTrackEvent)
    assert event.track.kind == webrtc.MediaType.video
    assert [stream.id for stream in event.streams] == [video_stream.id]
    assert event.transceiver.receiver == event.receiver
