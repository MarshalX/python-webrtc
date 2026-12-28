#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Settings, capabilities, constraints and content hints of tracks."""

from __future__ import annotations

import asyncio

import pytest
from typing_extensions import TypedDict

import webrtc
from tests.helpers.isolation import isolated
from tests.helpers.media import capture_mode, connect_track, write_video, writing
from tests.helpers.timing import seconds
from tests.helpers.typed import mistyped
from tests.helpers.waiting import wait_until

C = webrtc.MediaTrackConstraints


class VideoConstraints(TypedDict, total=False, closed=True):
    """Constraints taken by both MediaTrackConstraints and get_user_media."""

    width: int | webrtc.ConstrainULongRange
    frame_rate: float | webrtc.ConstrainDoubleRange


@pytest.mark.asyncio
async def test_a_camera_track_has_what_its_camera_selected_and_can_do() -> None:
    """A camera track has the size and frame rate its camera selected, and the capabilities of the camera."""
    stream = await webrtc.media_devices.get_user_media(
        webrtc.MediaStreamConstraints(video=webrtc.MediaTrackConstraints(width=320, height=240, frame_rate=30))
    )
    track = stream.get_tracks()[0]

    await wait_until(lambda: track.get_settings().frame_rate is not None, 'the frame rate')
    settings = track.get_settings()
    assert (settings.width, settings.height, settings.aspect_ratio) == (320, 240, 320 / 240)
    assert settings.frame_rate is not None
    assert abs(settings.frame_rate - 30) < 5
    assert settings.device_id == 'synthetic-camera'
    assert settings.resize_mode == 'none'

    capabilities = track.get_capabilities()
    assert capabilities.width == webrtc.ULongRange(1, 4096)
    assert capabilities.frame_rate is not None
    assert capabilities.frame_rate.max is not None
    assert capabilities.frame_rate.max >= 60
    assert track.get_constraints() == webrtc.MediaTrackConstraints(width=320, height=240, frame_rate=30)
    track.stop()


@pytest.mark.asyncio
async def test_a_microphone_track_has_the_format_of_its_samples(audio_stream: webrtc.MediaStream) -> None:
    """A microphone track has the format of its samples, and no constraints."""
    track = audio_stream.get_tracks()[0]

    await wait_until(lambda: track.get_settings().sample_rate is not None, 'the audio format')

    settings = track.get_settings()
    assert (settings.sample_rate, settings.channel_count, settings.sample_size) == (48000, 1, 16)
    assert settings.echo_cancellation is False
    assert settings.device_id == 'synthetic-microphone'
    assert track.get_capabilities().sample_rate == webrtc.ULongRange(48000, 48000)
    assert track.get_constraints() == webrtc.MediaTrackConstraints()


@pytest.mark.asyncio
async def test_microphone_settings_are_the_format_of_its_samples(audio_stream: webrtc.MediaStream) -> None:
    track = audio_stream.get_tracks()[0]
    before = track.get_settings()
    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track))
    reader = processor.readable.get_reader()

    chunks_until_every_sink_saw_one = 2
    for _ in range(chunks_until_every_sink_saw_one):
        audio = (await asyncio.wait_for(reader.read(), seconds(5))).value
        assert isinstance(audio, webrtc.AudioData)
        sample_rate = audio.sample_rate
        channels = audio.number_of_channels
        audio.close()
    await reader.cancel()

    settings = track.get_settings()
    assert (settings.sample_rate, settings.channel_count) == (sample_rate, channels)
    assert settings == before


@pytest.mark.asyncio
async def test_apply_constraints_to_the_camera(video_stream: webrtc.MediaStream) -> None:
    """Constraints change the size and frame rate of the camera, and are kept by the track."""
    track = video_stream.get_tracks()[0]
    exact_height = webrtc.ConstrainULongRange(exact=120)
    max_frame_rate = webrtc.ConstrainDoubleRange(max=10)

    def slowed() -> bool:
        frame_rate = track.get_settings().frame_rate
        return frame_rate is None or frame_rate < 12

    await track.apply_constraints(C(width=160, height=exact_height, frame_rate=max_frame_rate))
    await wait_until(lambda: track.get_settings().width == 160, 'the new size')
    await wait_until(slowed, 'the new frame rate')

    assert track.get_settings().height == 120
    assert track.getConstraints().height == webrtc.ConstrainULongRange(exact=120)

    clone = track.clone()
    assert clone.get_settings().device_id == 'synthetic-camera'
    clone.stop()


@pytest.mark.asyncio
async def test_constraints_of_the_current_camera_mode(video_stream: webrtc.MediaStream) -> None:
    """Constraints the camera's mode already meets keep that mode."""
    track = video_stream.get_tracks()[0]
    settings = track.get_settings()
    assert settings.frame_rate is not None
    constraints = C(width=settings.width, height=settings.height, frame_rate=settings.frame_rate)

    await track.apply_constraints(constraints)

    assert track.get_settings() == settings
    assert track.get_constraints() == constraints


@pytest.mark.asyncio
async def test_a_constraint_out_of_reach_fails_and_changes_nothing(
    video_stream: webrtc.MediaStream, audio_stream: webrtc.MediaStream
) -> None:
    """A required constraint the source can't satisfy fails, leaving the track as it was."""
    video = video_stream.get_tracks()[0]
    await video.apply_constraints(C(width=320))

    with pytest.raises(webrtc.OverconstrainedError) as error:
        await video.apply_constraints(C(width=webrtc.ConstrainULongRange(min=100000)))
    assert error.value.constraint == 'width'
    assert video.get_constraints().width == 320

    audio = audio_stream.get_tracks()[0]
    with pytest.raises(webrtc.OverconstrainedError):
        await audio.apply_constraints(C(sample_rate=webrtc.ConstrainULongRange(exact=44100)))
    await audio.apply_constraints(C(width=webrtc.ConstrainULongRange(exact=640)))
    unsatisfied_ideals = C(sample_rate=44100, echo_cancellation=True)
    await audio.apply_constraints(unsatisfied_ideals)


@pytest.mark.asyncio
async def test_a_remote_track_has_the_settings_of_what_arrives(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, video_stream: webrtc.MediaStream
) -> None:
    """A remote track has the settings of what arrives, and no capabilities."""
    remote = await connect_track(caller, callee, video_stream.get_tracks()[0])
    await wait_until(lambda: remote.get_settings().width is not None, 'frames')

    settings = remote.get_settings()
    assert (settings.width, settings.height) == (640, 480)
    assert settings.device_id is None
    assert remote.get_capabilities() == webrtc.MediaTrackCapabilities()

    with pytest.raises(webrtc.OverconstrainedError):
        await remote.apply_constraints(C(width=webrtc.ConstrainULongRange(exact=100)))
    around_the_settings = C(width=webrtc.ConstrainULongRange(min=10, max=10000))
    await remote.apply_constraints(around_the_settings)
    for outside in (webrtc.ConstrainULongRange(min=10000), webrtc.ConstrainULongRange(max=10)):
        with pytest.raises(webrtc.OverconstrainedError):
            await remote.apply_constraints(C(width=outside))


@pytest.mark.asyncio
async def test_generated_track_settings_measure_its_frames() -> None:
    generator = webrtc.VideoTrackGenerator()
    width, height = 64, 48
    data = bytes(width * height * 3 // 2)

    async with writing(write_video, generator, data, (width, height)):
        await wait_until(lambda: generator.track.get_settings().frame_rate is not None, 'the frame rate')
        settings = generator.track.get_settings()

    assert (settings.width, settings.height) == (width, height)
    assert settings.frame_rate is not None
    assert settings.frame_rate > 0
    assert settings.device_id is None
    generator.track.stop()


@pytest.mark.asyncio
async def test_a_remote_audio_track_has_the_format_that_arrives(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """A remote audio track has the format of the audio that arrives."""
    remote = await connect_track(caller, callee, audio_stream.get_tracks()[0])

    await wait_until(lambda: remote.get_settings().sample_rate is not None, 'audio')

    settings = remote.get_settings()
    assert settings.sample_rate is not None
    assert settings.sample_rate > 0
    assert settings.channel_count is not None
    assert settings.channel_count >= 1
    assert settings.sample_size == 16
    assert settings.device_id is None


def test_content_hints_of_the_other_kind_are_ignored(
    audio_stream: webrtc.MediaStream, video_stream: webrtc.MediaStream
) -> None:
    """Hints of the kind of the track are kept, others are ignored."""
    video = video_stream.get_tracks()[0]
    audio = audio_stream.get_tracks()[0]
    assert video.content_hint == ''
    assert audio.contentHint == ''

    video.content_hint = 'text'
    audio.content_hint = 'music'
    video.content_hint = 'speech'
    audio.content_hint = 'detail'
    assert (video.content_hint, audio.content_hint) == ('text', 'music')

    video.content_hint = 'motion'
    assert video.content_hint == 'motion'
    video.content_hint = ''
    assert video.content_hint == ''

    audio.content_hint = 'speaking'
    assert audio.content_hint == 'speaking'
    audio.content_hint = ''
    assert audio.content_hint == ''


@pytest.mark.asyncio
async def test_constraints_of_an_ended_track(video_stream: webrtc.MediaStream) -> None:
    """Constraints of an ended track are accepted, even ones it couldn't satisfy."""
    track = video_stream.get_tracks()[0]

    track.stop()

    await track.apply_constraints(C(width=webrtc.ConstrainULongRange(exact=100000)))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'constraints',
    [{'frame_rate': float('nan')}, {'frame_rate': float('inf')}, {'width': '1'}],
)
async def test_constraints_have_their_webidl_types(
    video_stream: webrtc.MediaStream, constraints: VideoConstraints
) -> None:
    """Unsigned longs and restricted doubles: other values are a TypeError."""
    with pytest.raises(TypeError):
        await video_stream.get_tracks()[0].apply_constraints(C(**constraints))
    with pytest.raises(TypeError):
        await webrtc.media_devices.get_user_media(
            webrtc.MediaStreamConstraints(video=webrtc.MediaTrackConstraints(**constraints))
        )


@pytest.mark.asyncio
async def test_invalid_unsigned_longs_are_reported_before_doubles(video_stream: webrtc.MediaStream) -> None:
    constraints = C(frame_rate=float('nan'), sample_rate=mistyped('1'))

    with pytest.raises(TypeError, match='sample_rate'):
        await video_stream.get_tracks()[0].apply_constraints(constraints)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('constraints', 'expected'),
    [
        ({'frame_rate': 10**9}, (640, 480, 120)),
        ({'frame_rate': 0}, (640, 480, 1)),
        ({'frame_rate': webrtc.ConstrainDoubleRange(ideal=-5)}, (640, 480, 1)),
        # spec: [Clamp] makes NaN and -Infinity 0
        ({'width': float('nan')}, (1, 480, 30)),
        ({'width': webrtc.ConstrainULongRange(ideal=mistyped(float('-inf')))}, (1, 480, 30)),
    ],
)
async def test_camera_stays_within_its_capabilities(
    video_stream: webrtc.MediaStream, constraints: VideoConstraints, expected: tuple[int, int, float]
) -> None:
    """Ideal values beyond the capabilities select the nearest ones."""
    track = video_stream.get_tracks()[0]
    await track.apply_constraints(C(**constraints))
    assert capture_mode(track) == expected

    stream = await webrtc.media_devices.get_user_media(
        webrtc.MediaStreamConstraints(video=webrtc.MediaTrackConstraints(**constraints))
    )
    assert capture_mode(stream.get_tracks()[0]) == expected


@pytest.mark.asyncio
async def test_camera_settings_are_its_mode_while_old_frames_are_recent(video_stream: webrtc.MediaStream) -> None:
    """A camera reconfigured reports its new mode at once, not the rate its last frames were captured at."""
    track = video_stream.get_tracks()[0]
    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track))
    reader = processor.readable.get_reader()
    for _ in range(3):
        frame = (await asyncio.wait_for(reader.read(), seconds(10))).value
        assert isinstance(frame, webrtc.VideoFrame)
        frame.close()

    await track.apply_constraints(C(frame_rate=1))

    assert capture_mode(track) == (640, 480, 1)
    reader.release_lock()
    track.stop()


def test_get_user_media_rejects_what_the_camera_cannot_do() -> None:
    too_wide = webrtc.MediaStreamConstraints(video=C(width=webrtc.ConstrainULongRange(exact=5000)))
    too_fast = webrtc.MediaStreamConstraints(video=C(frame_rate=webrtc.ConstrainDoubleRange(min=500)))

    with pytest.raises(webrtc.OverconstrainedError):
        asyncio.run(webrtc.media_devices.get_user_media(too_wide))
    with pytest.raises(webrtc.OverconstrainedError):
        asyncio.run(webrtc.media_devices.get_user_media(too_fast))


async def _modes_selected_for_impossible_sizes() -> list[tuple[int, int, float] | None]:
    cameras: list[tuple[int, int, float] | None] = []
    impossible_sizes = (
        C(width=-1),
        C(height=webrtc.ConstrainULongRange(ideal=-5)),
        C(width=10**6, height=webrtc.ConstrainULongRange(ideal=10**6)),
        C(width=0, height=0),
    )

    stream = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(video=True))
    track = stream.get_tracks()[0]
    for impossible in impossible_sizes:
        await track.apply_constraints(impossible)
        cameras.append(track._native_obj._camera())
    track.stop()

    constraints = webrtc.MediaStreamConstraints(video=C(width=0, height=0))
    (track,) = (await webrtc.media_devices.get_user_media(constraints)).get_tracks()
    cameras.append(track._native_obj._camera())
    return cameras


@isolated
def test_impossible_camera_sizes_are_clamped() -> None:
    """A camera of no size, a negative one or a huge one aborted the process."""
    cameras = asyncio.run(_modes_selected_for_impossible_sizes())

    assert cameras.count((4096, 4096, 30.0)) == 1, cameras
    assert cameras.count((1, 480, 30.0)) == 1, cameras
    assert cameras.count((1, 1, 30.0)) == 3, cameras


def test_constraints_come_from_their_json_form() -> None:
    """The JSON form of constraints has nested constraints of each type, which are converted too."""
    constraints = C.from_json({
        'width': {'exact': 320},
        'frameRate': {'ideal': 15, 'max': 30},
        'deviceId': ['a', 'b'],
        'resizeMode': {'exact': 'none'},
        'echoCancellation': {'ideal': 'all'},
        'autoGainControl': {'exact': False},
        'height': 240,
        'advanced': [{'width': {'min': 100}}, {'aspectRatio': 1.5}],
        'unknown': 1,
    })

    assert constraints == C(
        width=webrtc.ConstrainULongRange(exact=320),
        frame_rate=webrtc.ConstrainDoubleRange(max=30, ideal=15),
        device_id=['a', 'b'],
        resize_mode=webrtc.ConstrainDOMStringParameters(exact='none'),
        echo_cancellation=webrtc.ConstrainBooleanOrDOMStringParameters(ideal='all'),
        auto_gain_control=webrtc.ConstrainBooleanParameters(exact=False),
        height=240,
        advanced=[
            webrtc.MediaTrackConstraintSet(width=webrtc.ConstrainULongRange(min=100)),
            webrtc.MediaTrackConstraintSet(aspect_ratio=1.5),
        ],
    )


@pytest.mark.asyncio
async def test_exact_list_of_resize_modes() -> None:
    """An exact list of resize modes matches."""
    stream = await webrtc.media_devices.get_user_media(
        webrtc.MediaStreamConstraints(
            video=C(resize_mode=webrtc.ConstrainDOMStringParameters(exact=['none', 'crop-and-scale']))
        )
    )
    track = stream.get_video_tracks()[0]

    assert track.get_settings().resize_mode == 'none'
    track.stop()


@pytest.mark.asyncio
async def test_clone_keeps_constraints(video_stream: webrtc.MediaStream) -> None:
    """A clone keeps the constraints."""
    video = video_stream.get_tracks()[0]
    await video.apply_constraints(C(width=320))

    clone = video.clone()

    assert clone.get_constraints() == video.get_constraints()
    clone.stop()
