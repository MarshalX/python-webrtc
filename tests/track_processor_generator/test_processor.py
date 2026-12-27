#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""MediaStreamTrackProcessor on local tracks."""

from __future__ import annotations

import asyncio
import time

import pytest

import webrtc
from tests.helpers.media import reader_of
from tests.helpers.timing import seconds
from tests.helpers.typed import mistyped
from tests.helpers.waiting import wait_until
from tests.track_processor_generator.frames import TIMEOUT, as_video_frame, read, read_frame


@pytest.mark.asyncio
async def test_video_frames_of_a_camera(video_stream: webrtc.MediaStream) -> None:
    """A processor of a video track reads its frames, and closes when the track stops."""
    track = video_stream.get_tracks()[0]
    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track))
    reader = processor.readable.get_reader()

    result = await read(reader)

    assert not result.done
    frame = result.value
    assert isinstance(frame, webrtc.VideoFrame)
    assert frame.format == webrtc.VideoPixelFormat.I420
    assert (frame.coded_width, frame.coded_height) == (640, 480)
    frame.close()

    track.stop()
    await asyncio.wait_for(reader.closed, TIMEOUT)
    assert (await reader.read()).done


FRAMES_BEYOND_THE_BUFFERS_OF_A_SOURCE = 24


async def i420_of(frame: webrtc.VideoFrame) -> bytes:
    options = webrtc.VideoFrameCopyToOptions(format='I420')
    data = bytearray(frame.allocation_size(options))
    await frame.copy_to(data, options)
    return bytes(data)


@pytest.mark.asyncio
async def test_held_camera_frames_keep_coming_and_keep_their_pixels(video_stream: webrtc.MediaStream) -> None:
    """The camera's buffers are recycled only once their frames are gone, and held frames don't stop it."""
    track = video_stream.get_tracks()[0]
    reader = reader_of(track, max_buffer_size=FRAMES_BEYOND_THE_BUFFERS_OF_A_SOURCE)

    held: list[tuple[webrtc.VideoFrame, bytes]] = []
    for _ in range(FRAMES_BEYOND_THE_BUFFERS_OF_A_SOURCE):
        frame = await read_frame(reader)
        held.append((frame, await i420_of(frame)))

    distinct_pictures = {pixels for _, pixels in held}
    assert len(distinct_pictures) == FRAMES_BEYOND_THE_BUFFERS_OF_A_SOURCE

    for frame, pixels in held:
        assert await i420_of(frame) == pixels
        frame.close()
    track.stop()


@pytest.mark.asyncio
async def test_audio_data_of_a_microphone(audio_stream: webrtc.MediaStream) -> None:
    """A processor of an audio track reads its samples, 10 ms at a time."""
    track = audio_stream.get_tracks()[0]
    reader = reader_of(track)

    audio = (await read(reader)).value

    assert isinstance(audio, webrtc.AudioData)
    assert audio.format == webrtc.AudioSampleFormat.s16
    assert (audio.sample_rate, audio.number_of_channels, audio.number_of_frames) == (48000, 1, 480)
    audio.close()

    track.stop()
    await asyncio.wait_for(reader.closed, TIMEOUT)


@pytest.mark.asyncio
async def test_wakeup_sent_before_the_listeners_is_not_lost(
    audio_stream: webrtc.MediaStream, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Media before binding is still read."""
    attach = webrtc.MediaStreamTrackProcessor._attach

    def attach_once_media_came(processor: webrtc.MediaStreamTrackProcessor) -> bool:
        deadline = time.monotonic() + 10
        while processor._native_obj.totalFrames == 0:
            assert time.monotonic() < deadline, 'no media came before binding'
            time.sleep(0.01)
        return attach(processor)

    monkeypatch.setattr(webrtc.MediaStreamTrackProcessor, '_attach', attach_once_media_came)
    reader = reader_of(audio_stream.get_tracks()[0], max_buffer_size=1)

    for _ in range(5):
        chunk = (await asyncio.wait_for(reader.read(), seconds(5))).value
        assert isinstance(chunk, webrtc.AudioData)
        chunk.close()
    await reader.cancel()


def test_the_processor_takes_its_init_or_its_json_form() -> None:
    """The processor takes its init, also from its JSON form, with a buffer size in range."""
    generator = webrtc.VideoTrackGenerator()
    track = generator.track
    inits = [
        webrtc.MediaStreamTrackProcessorInit(track, max_buffer_size=3),
        webrtc.MediaStreamTrackProcessorInit.from_json({'track': track, 'maxBufferSize': 3}),
    ]

    for init in inits:
        processor = webrtc.MediaStreamTrackProcessor(init)
        assert isinstance(processor.readable, webrtc.ReadableStream)
    with pytest.raises(TypeError):
        webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track, max_buffer_size=70000))

    track.stop()


@pytest.mark.asyncio
async def test_full_buffer_drops_the_oldest_frames(video_stream: webrtc.MediaStream) -> None:
    """Frames nobody reads are dropped once the buffer is full, oldest first, and counted."""
    track = video_stream.get_tracks()[0]
    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track, max_buffer_size=2))
    reader = processor.readable.get_reader()

    await wait_until(lambda: processor.total_frames >= 5, 'frames to arrive')

    # race: the total is read first, as frames keep arriving
    total = processor.total_frames
    queued_at_most = 2
    assert processor.discarded_frames >= total - queued_at_most
    first = await read_frame(reader)
    second = await read_frame(reader)
    assert first.timestamp < second.timestamp
    first.close()
    second.close()


@pytest.mark.asyncio
async def test_cancel_stops_reading(video_stream: webrtc.MediaStream) -> None:
    """Canceling the stream detaches the processor from the track."""
    track = video_stream.get_tracks()[0]
    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track))
    witness_of_later_frames = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track))
    _ = witness_of_later_frames.readable.get_reader()
    reader = processor.readable.get_reader()
    (await read_frame(reader)).close()

    await reader.cancel()
    total = processor.total_frames
    seen = witness_of_later_frames.total_frames
    await wait_until(lambda: witness_of_later_frames.total_frames >= seen + 3, 'later frames of the track')

    assert processor.total_frames == total
    assert (await reader.read()).done


@pytest.mark.asyncio
async def test_processor_of_an_ended_track(video_stream: webrtc.MediaStream) -> None:
    """The stream of an ended track is closed."""
    track = video_stream.get_tracks()[0]
    track.stop()

    reader = reader_of(track)

    assert (await read(reader)).done


@pytest.mark.parametrize('size', [65536, -1, 1.5, True])
def test_max_buffer_size_is_an_unsigned_short(size: object) -> None:
    """A size that isn't an integer from 0 to 65535 is a TypeError."""
    generator = webrtc.VideoTrackGenerator()

    with pytest.raises(TypeError):
        webrtc.MediaStreamTrackProcessor(
            webrtc.MediaStreamTrackProcessorInit(generator.track, max_buffer_size=mistyped(size))
        )

    generator.track.stop()


@pytest.mark.asyncio
async def test_frames_pipe_from_a_processor_to_a_generator(video_stream: webrtc.MediaStream) -> None:
    """The frames of a track are piped through a transform to a generator."""
    generator = webrtc.VideoTrackGenerator()
    reader = reader_of(generator.track)

    class Stamp:
        @staticmethod
        def transform(frame: webrtc.VideoFrame, controller: webrtc.TransformStreamDefaultController) -> None:
            controller.enqueue(webrtc.VideoFrame(frame, webrtc.VideoFrameInit(timestamp=42)))
            frame.close()

    source = webrtc.MediaStreamTrackProcessor(
        webrtc.MediaStreamTrackProcessorInit(video_stream.get_tracks()[0])
    ).readable
    pipe = asyncio.ensure_future(source.pipe_through(webrtc.TransformStream(Stamp())).pipe_to(generator.writable))

    frame = await read_frame(reader)

    assert frame.timestamp == 42
    assert frame.coded_width == 640
    frame.close()

    video_stream.get_tracks()[0].stop()
    await asyncio.wait_for(pipe, TIMEOUT)
    await wait_until(lambda: generator.track.ready_state == webrtc.MediaStreamTrackState.ended, 'the generator to end')


@pytest.mark.asyncio
async def test_frames_wait_in_the_native_queue_only(video_stream: webrtc.MediaStream) -> None:
    """Frames are taken from the processor for pending reads only: the rest stays in its buffer, where it's dropped."""
    processor = webrtc.MediaStreamTrackProcessor(
        webrtc.MediaStreamTrackProcessorInit(video_stream.get_tracks()[0], max_buffer_size=2)
    )
    reader = processor.readable.get_reader()

    frames = await asyncio.wait_for(asyncio.gather(*(reader.read() for _ in range(4))), TIMEOUT)
    for result in frames:
        as_video_frame(result.value).close()
    await wait_until(lambda: processor.discarded_frames > 0, 'frames to be dropped')

    assert len(processor.readable._controller._queue.entries) == 0


def test_processor_reads_in_a_second_loop(video_stream: webrtc.MediaStream) -> None:
    """Reads keep working in a later loop."""
    track = video_stream.get_tracks()[0]

    async def create() -> webrtc.MediaStreamTrackProcessor:  # ruff: ignore[unused-async]
        return webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track))

    async def read_frames(processor: webrtc.MediaStreamTrackProcessor, count: int) -> None:
        reader = processor.readable.get_reader()
        for _ in range(count):
            (await read_frame(reader)).close()
        reader.release_lock()

    loop = asyncio.new_event_loop()
    try:
        processor = loop.run_until_complete(create())
        loop.run_until_complete(read_frames(processor, 3))
        time.sleep(0.3)
    finally:
        loop.close()
    asyncio.run(read_frames(processor, 5))
