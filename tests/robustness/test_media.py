#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Hostile media input: buffers, sizes and formats that must be rejected rather than read, written or sent."""

from __future__ import annotations

import asyncio
import time
from typing import Callable

import pytest

import webrtc
import wrtc
from tests.helpers.isolation import isolated
from tests.helpers.media import codecs_of, connect_track, reader_of, write_video, writing
from tests.helpers.negotiation import connect
from tests.helpers.parking import parked
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_until

WIDTH, HEIGHT = 16, 16
I420_SIZE = WIDTH * HEIGHT * 3 // 2


def _i420_init() -> webrtc.VideoFrameBufferInit:
    return webrtc.VideoFrameBufferInit(format='I420', coded_width=WIDTH, coded_height=HEIGHT, timestamp=0)


def i420_frame() -> webrtc.VideoFrame:
    return webrtc.VideoFrame(bytes(I420_SIZE), _i420_init())


def reversed_view(size: int) -> memoryview:
    """A view of size bytes whose pointer is its last byte: read or written forward, it's out of its buffer."""
    return memoryview(bytearray(size))[::-1]


def strided_view(size: int) -> memoryview:
    return memoryview(bytearray(size * 2))[::2]


@pytest.mark.parametrize('view', [reversed_view, strided_view])
def test_frame_from_non_contiguous_buffer_is_rejected(view: Callable[[int], memoryview]) -> None:
    with pytest.raises(TypeError, match='contiguous'):
        webrtc.VideoFrame(view(I420_SIZE), _i420_init())


@pytest.mark.asyncio
@pytest.mark.parametrize('view', [reversed_view, strided_view])
@pytest.mark.parametrize('options', [None, webrtc.VideoFrameCopyToOptions(format='RGBA')])
async def test_frame_copy_to_non_contiguous_destination_is_rejected(
    view: Callable[[int], memoryview], options: webrtc.VideoFrameCopyToOptions | None
) -> None:
    frame = i420_frame()
    destination = view(frame.allocation_size(options))

    with pytest.raises(TypeError, match='contiguous'):
        await frame.copy_to(destination, options)

    frame.close()


@pytest.mark.parametrize('view', [reversed_view, strided_view])
def test_audio_copy_to_non_contiguous_destination_is_rejected(view: Callable[[int], memoryview]) -> None:
    init = webrtc.AudioDataInit(
        format='s16', sample_rate=48000, number_of_frames=480, number_of_channels=2, timestamp=0, data=bytes(1920)
    )
    data = webrtc.AudioData(init)

    with pytest.raises(TypeError, match='contiguous'):
        data.copy_to(view(1920), webrtc.AudioDataCopyToOptions(plane_index=0))

    data.close()


def test_native_bounds_checks_do_not_overflow() -> None:
    """Offsets and strides near the top of size_t wrap around in naive bounds checks."""
    top = 2**64 - 1
    plane_offsets_and_strides = [(0, WIDTH), (WIDTH * HEIGHT, WIDTH // 2), (WIDTH * HEIGHT * 5 // 4, WIDTH // 2)]

    with pytest.raises(ValueError, match="layout doesn't fit"):
        wrtc.VideoFrameBuffer.fromData(
            'I420', WIDTH, HEIGHT, bytes(I420_SIZE), [(top, WIDTH), *plane_offsets_and_strides[1:]]
        )
    with pytest.raises(ValueError, match="layout doesn't fit"):
        wrtc.VideoFrameBuffer.fromData('I420', WIDTH, HEIGHT, bytes(I420_SIZE), [(0, 2**63)] * 3)
    with pytest.raises(ValueError, match='positive size'):
        wrtc.VideoFrameBuffer.fromData('I420', 2**31 - 1, 2**31 - 1, bytes(I420_SIZE), [(0, 2**31 - 1)] * 3)

    buffer = wrtc.VideoFrameBuffer.fromData('I420', WIDTH, HEIGHT, bytes(I420_SIZE), plane_offsets_and_strides)
    destination = bytearray(I420_SIZE)
    half = (0, 0, WIDTH // 2, HEIGHT // 2, 0, WIDTH // 2)
    with pytest.raises(ValueError, match='out of the bounds of the frame'):
        buffer.copyPlanes(destination, [(0, 0, WIDTH, HEIGHT, top - 100, 1), half, half])
    with pytest.raises(ValueError, match='out of the bounds of the frame'):
        buffer.copyPlanes(destination, [(0, top, WIDTH, 2, 0, WIDTH), half, half])
    with pytest.raises(ValueError, match='destination is too small'):
        buffer.convertTo(bytearray(16), 'RGBA', 0, 0, WIDTH, HEIGHT, top - 100, WIDTH * 4, '', fullRange=False)
    with pytest.raises(ValueError, match='rect is out of the bounds'):
        buffer.convertTo(bytearray(WIDTH * HEIGHT * 4), 'RGBA', 2**31 - 1, 0, 2, 1, 0, WIDTH * 4, '', fullRange=False)

    with pytest.raises(ValueError, match='out of the bounds of the samples'):
        wrtc.copyAudioSamples(bytes(16), 's16', 2**40, 2**40, bytearray(16), 's16', 0, 0, 1)
    with pytest.raises(ValueError, match='out of the bounds of the samples'):
        wrtc.copyAudioSamples(bytes(16), 's16', 1, 4, bytearray(16), 's16', 0, top, 2)
    with pytest.raises(ValueError, match='out of the bounds of the samples'):
        wrtc.copyAudioSamples(bytes(16), 's16', 0, 4, bytearray(16), 's16-planar', 0, 0, 1)


async def _capture(kind: str) -> webrtc.MediaStream:
    return await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(**{kind: True}))


def _ticks_beyond_the_pace_after_a_hold(kind: str, rate: int, held: float) -> float:
    stream = asyncio.run(_capture(kind))
    processor = wrtc.MediaStreamTrackProcessor(stream.get_tracks()[0]._native_obj, 1)
    mailbox = wrtc.Mailbox()
    assert processor._bind(mailbox)

    with parked('mailbox.post') as point:
        processor._ackWakeup()
        point.wait_for_thread()
        time.sleep(held)
        before = processor.totalFrames

    released = time.monotonic()
    time.sleep(0.2)
    ticks = processor.totalFrames - before
    return ticks - (time.monotonic() - released) * rate


@isolated
@pytest.mark.parametrize(('kind', 'rate'), [('audio', 100), ('video', 30)])
def test_a_source_held_for_long_skips_the_missed_ticks(kind: str, rate: int) -> None:
    """After a suspend, a microphone or camera goes on from now; it replayed the whole gap at once."""
    held = 2
    assert _ticks_beyond_the_pace_after_a_hold(kind, rate, held) < held * rate / 2


async def _next_frame(
    reader: webrtc.ReadableStreamDefaultReader[webrtc.VideoFrame | webrtc.AudioData],
) -> webrtc.VideoFrame:
    frame = (await asyncio.wait_for(reader.read(), seconds(10))).value
    assert isinstance(frame, webrtc.VideoFrame)
    return frame


async def _next_size(
    reader: webrtc.ReadableStreamDefaultReader[webrtc.VideoFrame | webrtc.AudioData],
) -> tuple[int, int]:
    with await _next_frame(reader) as frame:
        return frame.coded_width, frame.coded_height


async def _next_first_luma(reader: webrtc.ReadableStreamDefaultReader[webrtc.VideoFrame | webrtc.AudioData]) -> int:
    with await _next_frame(reader) as frame:
        data = bytearray(frame.allocation_size())
        await frame.copy_to(data)
        return data[0]


SIDE_WRAPPING_TO_64 = 2**16 + 64
BRIGHT = 200


@pytest.mark.asyncio
@pytest.mark.parametrize('size', [(SIDE_WRAPPING_TO_64, 2), (2, SIDE_WRAPPING_TO_64)])
async def test_a_frame_too_large_for_encoders_stays_local(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, size: tuple[int, int]
) -> None:
    """Such a frame reached the receiver with its side cut to 16 bits."""
    generator = webrtc.VideoTrackGenerator()
    remote = reader_of(await connect_track(caller, callee, generator.track))
    local = reader_of(generator.track)

    async with writing(write_video, generator, bytes(SIDE_WRAPPING_TO_64 * 4), size):
        for _ in range(10):
            assert await _next_size(local) == size
    async with writing(write_video, generator, bytes(128 * 128 * 3 // 2), (128, 128)):
        received = await _next_size(remote)

    assert received == (128, 128)
    generator.track.stop()


async def _connect_in_codec(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    track: webrtc.MediaStreamTrack,
    *,
    mime_type: str,
) -> webrtc.MediaStreamTrack:
    transceiver = caller.add_transceiver(track)
    transceiver.set_codec_preferences(codecs_of(mime_type))
    await connect(caller, callee)
    return callee.get_receivers()[0].track


async def _black_frames_of_a_disabled(
    generator: webrtc.VideoTrackGenerator, size: tuple[int, int], *, writes: int
) -> int:
    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(generator.track))
    writer = generator.writable.get_writer()
    width, height = size
    data = bytes([BRIGHT]) * (width * height * 3 // 2)
    before = processor.total_frames

    for i in range(writes):
        init = webrtc.VideoFrameBufferInit(format='I420', coded_width=width, coded_height=height, timestamp=i * 5000)
        await writer.write(webrtc.VideoFrame(data, init))
        await asyncio.sleep(0.005)

    writer.release_lock()
    return processor.total_frames - before


@pytest.mark.asyncio
@pytest.mark.parametrize('size', [(20000, 2), (SIDE_WRAPPING_TO_64, 2)])
async def test_a_disabled_track_keeps_its_size_for_local_readers(size: tuple[int, int]) -> None:
    generator = webrtc.VideoTrackGenerator()
    generator.track.enabled = False
    local = reader_of(generator.track, max_buffer_size=1)

    async with writing(write_video, generator, bytes([BRIGHT]) * (size[0] * size[1] * 2), size):
        assert await _next_size(local) == size
        assert await _next_first_luma(local) < BRIGHT // 4
    generator.track.stop()


@pytest.mark.asyncio
async def test_a_disabled_track_turns_black_at_its_pace_then_slows_down() -> None:
    generator = webrtc.VideoTrackGenerator()
    generator.track.enabled = False

    assert await _black_frames_of_a_disabled(generator, (64, 64), writes=6) == 6
    assert await _black_frames_of_a_disabled(generator, (64, 64), writes=60) < 20
    generator.track.stop()


@pytest.mark.asyncio
async def test_a_disabled_track_turns_black_promptly_as_its_frames_grow(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """The receiver kept the last real picture for about 4 seconds."""
    generator = webrtc.VideoTrackGenerator()
    remote_track = await _connect_in_codec(caller, callee, generator.track, mime_type='video/VP8')
    remote = reader_of(remote_track, max_buffer_size=1)
    async with writing(write_video, generator, bytes([BRIGHT]) * (128 * 128 * 3 // 2), (128, 128)):
        assert await _next_first_luma(remote) > BRIGHT // 2

    generator.track.enabled = False
    disabled = time.monotonic()
    async with writing(write_video, generator, bytes([BRIGHT]) * (1280 * 720 * 3 // 2), (1280, 720)):
        while await _next_first_luma(remote) >= BRIGHT // 4:
            pass

    assert time.monotonic() - disabled < 3
    generator.track.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('mime_type', 'size', 'black_size'),
    [
        ('video/VP8', (64, 96), (64, 96)),
        ('video/VP8', (16383, 2), (16383, 2)),
        ('video/VP8', (16400, 2), (8200, 2)),
        ('video/VP9', (16400, 2), (8200, 2)),
        ('video/VP8', (65536, 2), (13107, 2)),
    ],
)
async def test_a_disabled_track_turns_black_at_any_size(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    *,
    mime_type: str,
    size: tuple[int, int],
    black_size: tuple[int, int],
) -> None:
    """The receiver doesn't stay on the last real picture, even if no encoder takes the size of the frames."""
    generator = webrtc.VideoTrackGenerator()
    remote_track = await _connect_in_codec(caller, callee, generator.track, mime_type=mime_type)
    remote = reader_of(remote_track, max_buffer_size=1)

    async with writing(write_video, generator, bytes([BRIGHT]) * (128 * 128 * 3 // 2), (128, 128)):
        assert await _next_first_luma(remote) > BRIGHT // 2

    generator.track.enabled = False
    async with writing(write_video, generator, bytes([BRIGHT]) * (size[0] * size[1] * 2), size):

        async def black() -> bool:
            return await _next_first_luma(remote) < BRIGHT // 4

        await wait_until(black, 'a black frame')
        assert await _next_size(remote) == black_size
    generator.track.stop()
