#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

import asyncio
import collections
import ctypes
import dataclasses
from typing import TYPE_CHECKING, cast

import av
from av.packet import Packet

import webrtc
from webrtc.aiortc._utils import DEFAULT_SAMPLE_RATE, Resampler, logger
from webrtc.aiortc.mediastreams import MediaStreamError, MediaStreamTrack

if TYPE_CHECKING:
    from collections.abc import Iterable

    from av.frame import Frame
    from av.stream import Stream

    from webrtc.aiortc._utils import NativeMedia

_CORE_PIXEL_FORMATS = {
    'yuv420p': webrtc.VideoPixelFormat.I420,
    'nv12': webrtc.VideoPixelFormat.NV12,
    'rgba': webrtc.VideoPixelFormat.RGBA,
    'bgra': webrtc.VideoPixelFormat.BGRA,
    'rgb0': webrtc.VideoPixelFormat.RGBX,
    'bgr0': webrtc.VideoPixelFormat.BGRX,
}
_VIDEO_ORIENTATION = 'urn:3gpp:video-orientation'
_SENDABLE_CHANNELS = (1, 2)
_MIN_SAMPLE_RATE = 8000
_MAX_SAMPLE_RATE = 384000

_PYBUF_READ = 0x100
_VIEW_FROM_ADDRESS = ctypes.PYFUNCTYPE(ctypes.py_object, ctypes.c_void_p, ctypes.c_ssize_t, ctypes.c_int)
_view_without_copy = _VIEW_FROM_ADDRESS(('PyMemoryView_FromMemory', ctypes.pythonapi))


def _microseconds(frame: Frame) -> int:
    time = frame.time
    return round(time * 1_000_000) if time is not None else 0


def _native_video_frame(frame: av.VideoFrame) -> webrtc.VideoFrame:
    rows_are_bottom_up = any(plane.line_size < 0 for plane in frame.planes)
    if rows_are_bottom_up:
        copied_top_down = frame.reformat(format='rgb24')
        frame = copied_top_down

    format = _CORE_PIXEL_FORMATS.get(frame.format.name)
    if format is None:
        frame = frame.reformat(format='yuv420p')
        format = webrtc.VideoPixelFormat.I420

    addresses = [plane.buffer_ptr for plane in frame.planes]
    start = min(addresses)
    end = max(address + plane.buffer_size for address, plane in zip(addresses, frame.planes))
    planes_and_unread_gaps = cast('memoryview', _view_without_copy(start, end - start, _PYBUF_READ))

    layout = [webrtc.PlaneLayout(address - start, plane.line_size) for address, plane in zip(addresses, frame.planes)]
    init = webrtc.VideoFrameBufferInit(
        format=format,
        coded_width=frame.width,
        coded_height=frame.height,
        timestamp=_microseconds(frame),
        layout=layout,
    )
    return webrtc.VideoFrame(planes_and_unread_gaps, init)


def _native_audio_data(frame: av.AudioFrame) -> webrtc.AudioData:
    init = webrtc.AudioDataInit(
        format='s16',
        sample_rate=frame.sample_rate,
        number_of_frames=frame.samples,
        number_of_channels=len(frame.layout.channels),
        timestamp=_microseconds(frame),
        data=frame.planes[0],
    )
    return webrtc.AudioData(init)


async def _convert_slowly_off_loop(frame: av.VideoFrame) -> webrtc.VideoFrame:
    converting = asyncio.get_running_loop().run_in_executor(None, _native_video_frame, frame)
    try:
        return await asyncio.shield(converting)
    except asyncio.CancelledError:
        converting.add_done_callback(_close_unused_frame)
        raise


def _close_unused_frame(converting: asyncio.Future[webrtc.VideoFrame]) -> None:
    if not converting.cancelled() and converting.exception() is None:
        converting.result().close()


def _sendable_rate(rate: int) -> bool:
    has_whole_samples_in_10_ms = rate % 100 == 0
    return has_whole_samples_in_10_ms and _MIN_SAMPLE_RATE <= rate <= _MAX_SAMPLE_RATE


class _NativeConverter:
    def __init__(self) -> None:
        self._resampler = Resampler()
        self._decoder: av.AudioCodecContext | av.VideoCodecContext | None = None

    async def convert(self, media: Frame | Packet[Stream]) -> list[NativeMedia]:
        if isinstance(media, Packet):
            frames = await asyncio.get_running_loop().run_in_executor(None, self._decode, media)
        else:
            frames = [media]

        converted: list[NativeMedia] = []
        try:
            for frame in frames:
                await self._convert_into(converted, frame)
        except BaseException:
            _close_all(converted)
            raise

        return converted

    async def _convert_into(self, converted: list[NativeMedia], frame: Frame) -> None:
        if isinstance(frame, av.VideoFrame) and frame.format.name in _CORE_PIXEL_FORMATS:
            converted.append(_native_video_frame(frame))
        elif isinstance(frame, av.VideoFrame):
            converted.append(await _convert_slowly_off_loop(frame))
        elif isinstance(frame, av.AudioFrame):
            converted.extend(_native_audio_data(chunk) for chunk in self._sendable_audio(frame))

    def _decode(self, packet: Packet[Stream]) -> list[Frame]:
        if self._decoder is None:
            self._decoder = _own_decoder(packet.stream)
        return cast('list[Frame]', self._decoder.decode(packet))

    def _sendable_audio(self, frame: av.AudioFrame) -> list[av.AudioFrame]:
        channels = len(frame.layout.channels)
        rate_is_sendable = _sendable_rate(frame.sample_rate)
        if frame.format.name == 's16' and channels in _SENDABLE_CHANNELS and rate_is_sendable:
            return [frame]

        layout = 'mono' if channels == 1 else 'stereo'
        rate = frame.sample_rate if rate_is_sendable else DEFAULT_SAMPLE_RATE
        return self._resampler.resample(frame, layout, rate, None)


def _own_decoder(stream: Stream) -> av.AudioCodecContext | av.VideoCodecContext:
    shared = stream.codec_context
    decoder = cast('av.AudioCodecContext | av.VideoCodecContext', av.CodecContext.create(shared.name, 'r'))
    decoder.extradata = shared.extradata
    if isinstance(shared, av.AudioCodecContext) and isinstance(decoder, av.AudioCodecContext):
        decoder.sample_rate = shared.sample_rate
        decoder.layout = shared.layout
    return decoder


def _close_all(chunks: Iterable[NativeMedia]) -> None:
    for chunk in chunks:
        chunk.close()


async def _write_all(writer: webrtc.WritableStreamDefaultWriter[NativeMedia], chunks: list[NativeMedia]) -> None:
    still_ours = collections.deque(chunks)
    try:
        while len(still_ours) > 0:
            await writer.write(still_ours.popleft())
    finally:
        _close_all(still_ours)


async def send_until_ended(
    track: MediaStreamTrack, writer: webrtc.WritableStreamDefaultWriter[NativeMedia], failure: str
) -> None:
    loop = asyncio.get_running_loop()
    converter = _NativeConverter()
    try:
        while True:
            chunks = await converter.convert(await track.recv())
            await _write_all(writer, chunks)
    except MediaStreamError:
        pass
    except Exception:
        dropped_with_its_loop = loop.is_closed()
        if dropped_with_its_loop:
            raise GeneratorExit from None
        logger.exception(failure)


def stop_orientation_extension(transceiver: webrtc.RTCRtpTransceiver) -> None:
    if transceiver.receiver.track.kind != 'video' or transceiver.direction == 'stopped':
        return

    extensions = transceiver.get_header_extensions_to_negotiate()
    if not any(e.uri == _VIDEO_ORIENTATION and e.direction != 'stopped' for e in extensions):
        return

    without_orientation = [
        dataclasses.replace(e, direction='stopped') if e.uri == _VIDEO_ORIENTATION else e for e in extensions
    ]
    transceiver.set_header_extensions_to_negotiate(without_orientation)
