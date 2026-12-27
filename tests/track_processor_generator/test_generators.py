#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""VideoTrackGenerator and MediaStreamTrackGenerator, read by a processor of their track."""

from __future__ import annotations

import array
import asyncio

import pytest

import webrtc
from tests.helpers.media import reader_of
from tests.helpers.parking import parked
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_for_event, wait_until
from tests.track_processor_generator.frames import (
    I420_4X2,
    TIMEOUT,
    as_audio_data,
    as_video_frame,
    copied,
    i420,
    read,
    read_frame,
    silent_audio,
    video_frame,
)


@pytest.mark.asyncio
async def test_generator_forwards_frames_with_their_timestamps() -> None:
    """A frame written to a generator reaches a processor of its track, with its size and timestamp, and is closed."""
    generator = webrtc.VideoTrackGenerator()
    track = generator.track
    reader = reader_of(track, max_buffer_size=10)
    writer = generator.writable.get_writer()

    reads_before_the_frames = [reader.read() for _ in range(4)]
    for timestamp in range(4):
        frame = video_frame(timestamp * 1000)
        await writer.write(frame)
        assert frame.format is None, 'written frames are closed'

    results = await asyncio.wait_for(asyncio.gather(*reads_before_the_frames), TIMEOUT)
    frames = [as_video_frame(r.value) for r in results]
    assert [f.timestamp for f in frames] == [0, 1000, 2000, 3000]
    out = bytearray(12)
    await frames[0].copy_to(out)
    assert bytes(out) == i420(4, 2)

    for f in frames:
        f.close()
    track.stop()


@pytest.mark.asyncio
async def test_generator_sends_the_visible_rect() -> None:
    """A generator sends the visible rect of a frame, not its whole coded buffer."""
    generator = webrtc.VideoTrackGenerator()
    reader = reader_of(generator.track)
    rect = webrtc.DOMRectInit(x=2, y=0, width=2, height=2)
    init = webrtc.VideoFrameBufferInit(format='I420', coded_width=4, coded_height=2, timestamp=0)
    with webrtc.VideoFrame(I420_4X2, init) as source:
        cropped = webrtc.VideoFrame(source, webrtc.VideoFrameInit(visible_rect=rect))
    init.visible_rect = rect

    for frame in (webrtc.VideoFrame(I420_4X2, init), cropped):
        expected = await copied(frame)
        writer = generator.writable.get_writer()
        await writer.write(frame)
        writer.release_lock()
        with await read_frame(reader) as received:
            assert (received.coded_width, received.coded_height) == (2, 2)
            assert await copied(received) == expected

    generator.track.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('format', 'planes'),
    [
        ('I420P10', array.array('H', [1020] * 8 + [360] * 2 + [960] * 2).tobytes()),
        ('I422A', bytes([255] * 8 + [90] * 4 + [240] * 4 + [7] * 8)),
        ('I444A', bytes([255] * 8 + [90] * 8 + [240] * 8 + [7] * 8)),
    ],
)
async def test_generator_sends_other_formats_as_i420(format: webrtc.VideoPixelFormatValue, planes: bytes) -> None:
    """Frames libwebrtc has no buffer for are sent as 8-bit I420."""
    generator = webrtc.VideoTrackGenerator()
    reader = reader_of(generator.track)
    frame = webrtc.VideoFrame(
        planes, webrtc.VideoFrameBufferInit(format=format, coded_width=4, coded_height=2, timestamp=0)
    )

    await generator.writable.get_writer().write(frame)

    with await read_frame(reader) as received:
        assert received.format == webrtc.VideoPixelFormat.I420
        assert list(await copied(received)) == [255] * 8 + [90] * 2 + [240] * 2
    generator.track.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('format', 'width', 'height', 'size'),
    [
        ('I420A', 4, 2, 20),
        ('I422', 4, 2, 16),
        ('I444', 4, 2, 24),
        ('NV12', 4, 2, 12),
        ('NV12', 5, 3, 27),
    ],
)
async def test_generator_sends_formats_libwebrtc_has_as_they_are(
    *, format: webrtc.VideoPixelFormatValue, width: int, height: int, size: int
) -> None:
    generator = webrtc.VideoTrackGenerator()
    reader = reader_of(generator.track)
    planes = bytes(range(1, size + 1))
    frame = webrtc.VideoFrame(
        planes, webrtc.VideoFrameBufferInit(format=format, coded_width=width, coded_height=height, timestamp=0)
    )

    await generator.writable.get_writer().write(frame)

    with await read_frame(reader) as received:
        assert received.format == webrtc.VideoPixelFormat(format)
        assert bytes(await copied(received)) == planes
    generator.track.stop()


ROUNDING_OF_VECTORIZED_CONVERSIONS = 1


@pytest.mark.asyncio
@pytest.mark.parametrize(('format', 'pixel'), [('RGBA', [255, 0, 0, 7]), ('BGRX', [0, 0, 255, 0])])
async def test_generator_sends_rgb_as_i420(format: webrtc.VideoPixelFormatValue, pixel: list[int]) -> None:
    """The channel order is kept: red stays red."""
    generator = webrtc.VideoTrackGenerator()
    reader = reader_of(generator.track)
    frame = webrtc.VideoFrame(
        bytes(pixel * 8), webrtc.VideoFrameBufferInit(format=format, coded_width=4, coded_height=2, timestamp=0)
    )

    await generator.writable.get_writer().write(frame)

    with await read_frame(reader) as received:
        assert received.format == webrtc.VideoPixelFormat.I420
        out = await copied(received)
        expected = [82] * 8 + [90] * 2 + [239] * 2
        assert len(out) == len(expected)
        assert all(abs(got - want) <= ROUNDING_OF_VECTORIZED_CONVERSIONS for got, want in zip(out, expected))
    generator.track.stop()


@pytest.mark.asyncio
async def test_stopped_video_generator_drops_frames() -> None:
    """Frames are taken and closed, but not sent."""
    generator = webrtc.VideoTrackGenerator()
    writer = generator.writable.get_writer()
    generator.track.stop()
    frame = video_frame(0)

    await writer.write(frame)

    assert frame.format is None, 'written frame is closed'
    assert generator.track.ready_state == webrtc.MediaStreamTrackState.ended


@pytest.mark.asyncio
async def test_received_alpha_discarded_is_sent_as_i420() -> None:
    """An I420A frame without its alpha goes on as I420."""
    generator = webrtc.VideoTrackGenerator()
    reader = reader_of(generator.track)
    writer = generator.writable.get_writer()
    planes = bytes(range(1, 21))
    init = webrtc.VideoFrameBufferInit(format='I420A', coded_width=4, coded_height=2, timestamp=0)

    await writer.write(webrtc.VideoFrame(planes, init))
    with await read_frame(reader) as received:
        await writer.write(webrtc.VideoFrame(received, webrtc.VideoFrameInit(alpha='discard')))

    with await read_frame(reader) as opaque:
        assert opaque.format == webrtc.VideoPixelFormat.I420
        assert bytes(await copied(opaque)) == planes[:12]
    generator.track.stop()


@pytest.mark.asyncio
async def test_audio_generator_rejects_closed_data() -> None:
    """An audio generator takes open AudioData only."""
    generator = webrtc.MediaStreamTrackGenerator('audio')
    data = silent_audio()
    data.close()

    with pytest.raises(TypeError):
        await generator.writable.get_writer().write(data)

    generator.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('rate', [1, 10**6, 2**31, 2**40])
async def test_audio_generator_rejects_unsupported_rates(rate: int) -> None:
    """Rates past the native integer are unsupported too, rather than a TypeError."""
    generator = webrtc.MediaStreamTrackGenerator('audio')
    init = webrtc.AudioDataInit(
        format='s16', sample_rate=rate, number_of_frames=1, number_of_channels=1, timestamp=0, data=bytes(2)
    )

    with pytest.raises(webrtc.NotSupportedError):
        await generator.writable.get_writer().write(webrtc.AudioData(init))

    generator.stop()


@pytest.mark.asyncio
async def test_generator_rejects_what_it_cant_send() -> None:
    """A video generator takes open VideoFrames only."""
    generator = webrtc.VideoTrackGenerator()
    writer = generator.writable.get_writer()
    closed = video_frame(0)
    closed.close()

    with pytest.raises(TypeError):
        await writer.write(closed)
    with pytest.raises(TypeError):
        await webrtc.VideoTrackGenerator().writable.get_writer().write(b'frame')

    generator.track.stop()


@pytest.mark.asyncio
async def test_closing_the_generator_ends_its_track() -> None:
    """Closing the writable ends the track, which closes the processor."""
    generator = webrtc.VideoTrackGenerator()
    track = generator.track
    ended = wait_for_event(track, 'ended')
    reader = reader_of(track)

    await generator.writable.get_writer().close()
    await ended

    assert track.ready_state == webrtc.MediaStreamTrackState.ended
    await asyncio.wait_for(reader.closed, TIMEOUT)


@pytest.mark.asyncio
async def test_muted_generator_drops_frames() -> None:
    """A muted generator mutes its track and drops the frames written."""
    generator = webrtc.VideoTrackGenerator()
    track = generator.track
    muted = wait_for_event(track, 'mute')
    generator.muted = True
    await muted

    assert generator.muted
    assert track.muted

    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track, max_buffer_size=10))
    reader = processor.readable.get_reader()
    writer = generator.writable.get_writer()
    await writer.write(video_frame(1))
    unmuted = wait_for_event(track, 'unmute')
    generator.muted = False
    await unmuted
    await writer.write(video_frame(2))

    frame = await read_frame(reader)
    assert frame.timestamp == 2
    frame.close()
    track.stop()


@pytest.mark.asyncio
async def test_muted_changes_with_its_event() -> None:
    """A track that is being muted by another thread still reads as unmuted, until the mute event."""
    generator = webrtc.VideoTrackGenerator()
    track = generator.track
    muted = wait_for_event(track, 'mute')

    def mute() -> None:
        generator.muted = True

    with parked('track.mute') as point:
        muting = asyncio.ensure_future(asyncio.to_thread(mute))
        await point.thread_arrives()
        muted_before_the_event = track.muted
    await muting
    await muted

    assert not muted_before_the_event
    assert track.muted
    track.stop()


@pytest.mark.asyncio
async def test_mute_and_unmute_from_two_threads() -> None:
    """The events come in the order of the changes, so the last one agrees with the state."""
    generator = webrtc.VideoTrackGenerator()
    track = generator.track
    events: list[str] = []
    track.on('mute', lambda event: events.append(event.type))
    track.on('unmute', lambda event: events.append(event.type))

    def set_muted(*, muted: bool) -> None:
        generator.muted = muted

    with parked('track.mute') as point:
        muting = asyncio.ensure_future(asyncio.to_thread(set_muted, muted=True))
        await point.thread_arrives()

        unmuting = asyncio.ensure_future(asyncio.to_thread(set_muted, muted=False))
        await asyncio.wait({unmuting}, timeout=0.5)

    await asyncio.gather(muting, unmuting)
    await wait_until(lambda: len(events) == 2, 'both events')

    assert events == ['mute', 'unmute']
    assert not generator.muted
    assert not track.muted
    track.stop()


@pytest.mark.asyncio
async def test_audio_generator_sends_10_ms_frames() -> None:
    """An audio generator is a track: it sends what's written in 10 ms frames, converted to 16 bits."""
    generator = webrtc.MediaStreamTrackGenerator('audio')
    assert isinstance(generator, webrtc.MediaStreamTrack)
    assert generator.kind == webrtc.MediaType.audio
    reader = reader_of(generator, max_buffer_size=100)
    writer = generator.writable.get_writer()

    two_and_a_half_frames = array.array('f', [0.5] * 1200).tobytes()
    data = webrtc.AudioData(
        webrtc.AudioDataInit(
            format='f32',
            sample_rate=48000,
            number_of_frames=1200,
            number_of_channels=1,
            timestamp=0,
            data=two_and_a_half_frames,
        )
    )
    await writer.write(data)

    assert data.format is None, 'written data is closed'
    received = [as_audio_data((await read(reader)).value) for _ in range(2)]
    for audio in received:
        assert (audio.number_of_frames, audio.sample_rate) == (480, 48000)
        out = array.array('h', [0] * 480)
        audio.copy_to(memoryview(out).cast('B'), webrtc.AudioDataCopyToOptions(plane_index=0))
        assert set(out) == {16384}
        audio.close()

    with pytest.raises(TypeError):
        await writer.write(video_frame(0))
    generator.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('rate', [11025, 22050, 16001, 44100])
async def test_audio_frames_keep_time_at_any_rate(rate: int) -> None:
    """At a rate not divisible by 100, frames differ in length and last 10 ms on average, with no sample lost."""
    generator = webrtc.MediaStreamTrackGenerator('audio')
    reader = reader_of(generator, max_buffer_size=1100)
    writer = generator.writable.get_writer()
    samples = array.array('h', (i % 30000 for i in range(rate * 10)))

    uneven_piece = 997
    for start in range(0, len(samples), uneven_piece):
        part = samples[start : start + uneven_piece]
        init = webrtc.AudioDataInit(
            format='s16',
            sample_rate=rate,
            number_of_frames=len(part),
            number_of_channels=1,
            timestamp=0,
            data=part.tobytes(),
        )
        await writer.write(webrtc.AudioData(init))

    received = array.array('h')
    lengths: set[int] = set()
    for _ in range(1000):
        with as_audio_data((await read(reader)).value) as audio:
            assert audio.sample_rate == rate
            lengths.add(audio.number_of_frames)
            out = bytearray(audio.allocation_size(webrtc.AudioDataCopyToOptions(plane_index=0)))
            audio.copy_to(out, webrtc.AudioDataCopyToOptions(plane_index=0))
            received.frombytes(out)

    assert received == samples
    assert lengths == {rate // 100, -(-rate // 100)}
    generator.stop()


@pytest.mark.asyncio
async def test_stopped_audio_generator_drops_data() -> None:
    """Data is taken and closed, but not sent."""
    generator = webrtc.MediaStreamTrackGenerator('audio')
    writer = generator.writable.get_writer()
    generator.stop()
    data = silent_audio()

    await writer.write(data)

    assert data.format is None, 'written data is closed'
    assert generator.ready_state == webrtc.MediaStreamTrackState.ended


def test_a_generator_takes_its_kind_as_a_string_or_an_init() -> None:
    """A MediaStreamTrackGenerator is created for a kind, as a string or an init."""
    assert webrtc.MediaStreamTrackGenerator('video').kind == webrtc.MediaType.video
    init = webrtc.MediaStreamTrackGeneratorInit.from_json({'kind': 'audio'})
    assert webrtc.MediaStreamTrackGenerator(init).kind == webrtc.MediaType.audio
    video_init = webrtc.MediaStreamTrackGeneratorInit(webrtc.MediaType.video)
    assert webrtc.MediaStreamTrackGenerator(video_init).kind == webrtc.MediaType.video
    with pytest.raises(TypeError):
        webrtc.MediaStreamTrackGenerator('data')


@pytest.mark.asyncio
async def test_clone_of_a_stopped_generator_track_gets_frames() -> None:
    """A live clone keeps receiving frames."""
    generator = webrtc.VideoTrackGenerator()
    clone = generator.track.clone()
    reader = reader_of(clone)

    generator.track.stop()

    assert clone.ready_state == webrtc.MediaStreamTrackState.live
    writer = generator.writable.get_writer()
    for timestamp in range(3):
        await writer.write(video_frame(timestamp))
    as_video_frame((await asyncio.wait_for(reader.read(), seconds(5))).value).close()
    clone.stop()
