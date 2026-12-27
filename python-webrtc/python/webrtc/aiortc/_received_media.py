#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

import fractions
from typing import TYPE_CHECKING, Literal, NamedTuple, cast

import av

import webrtc
from webrtc.aiortc._utils import Resampler
from webrtc.aiortc.mediastreams import AUDIO_PTIME, VIDEO_CLOCK_RATE, VIDEO_TIME_BASE

if TYPE_CHECKING:
    from av.frame import Frame
    from typing_extensions import TypeAlias

    from webrtc.aiortc._utils import NativeMedia

    _VideoClock: TypeAlias = Literal['rtp', 'capture']

_RTP_TIMESTAMP_RANGE = 1 << 32
_AV_PIXEL_FORMATS = {
    'I420': 'yuv420p',
    'I420A': 'yuva420p',
    'I422': 'yuv422p',
    'I444': 'yuv444p',
    'I420P10': 'yuv420p10le',
    'I422P10': 'yuv422p10le',
    'I444P10': 'yuv444p10le',
    'NV12': 'nv12',
    'RGBA': 'rgba',
    'RGBX': 'rgb0',
    'BGRA': 'bgra',
    'BGRX': 'bgr0',
}
_S16 = webrtc.AudioDataCopyToOptions(plane_index=0, format='s16')
_S16_BYTES = 2


class _DecoderOutput(NamedTuple):
    layout: str
    rate: int


_OUTPUT_OF_OPUS = _DecoderOutput('stereo', 48000)
_OUTPUT_OF_G722 = _DecoderOutput('mono', 16000)
_FORMATS_WITHOUT_AUDIO = {'red', 'cn', 'telephone-event'}


class AvVideoConverter:
    def __init__(self) -> None:
        self._origin: int | None = None
        self._last_timestamp = 0
        self._next_pts = 0
        self._clock: _VideoClock = 'rtp'

    def convert(self, media: NativeMedia) -> list[Frame]:
        frame = cast('webrtc.VideoFrame', media)
        with frame:
            converted = _av_video_frame(frame)
            rtp_timestamp = frame.metadata().rtp_timestamp
            capture_time = frame.timestamp * VIDEO_CLOCK_RATE // 1_000_000
        if rtp_timestamp is None:
            self.follow_clock('capture')
            converted.pts = self.pts_of(capture_time)
        else:
            self.follow_clock('rtp')
            converted.pts = self.pts_of(rtp_timestamp)
        converted.time_base = VIDEO_TIME_BASE
        return [converted]

    def follow_clock(self, clock: _VideoClock) -> None:
        if clock != self._clock:
            self._clock = clock
            self._origin = None

    def pts_of(self, timestamp: int) -> int:
        wrapped = timestamp < self._last_timestamp
        if self._origin is None:
            self._origin = timestamp - self._next_pts
        elif wrapped:
            self._origin -= _RTP_TIMESTAMP_RANGE

        self._last_timestamp = timestamp
        pts = timestamp - self._origin
        self._next_pts = pts + 1
        return pts


def _av_video_frame(frame: webrtc.VideoFrame) -> av.VideoFrame:
    plan = frame._plan_copy(None)
    width = int(plan.rect.width)
    height = int(plan.rect.height)
    converted = av.VideoFrame(width, height, _AV_PIXEL_FORMATS[plan.format.value])
    for index, plane in enumerate(converted.planes):
        plan.copy_plane(index, plane, stride=plane.line_size)
    return converted


class AvAudioConverter:
    def __init__(self, layout: str, rate: int) -> None:
        self._layout = layout
        self._channels = len(av.AudioLayout(layout).channels)
        self._rate = rate
        self._frame_size = int(rate * AUDIO_PTIME)
        self._time_base = fractions.Fraction(1, rate)
        self._resampler = Resampler()
        self._mono = memoryview(bytearray(self._frame_size * _S16_BYTES)).cast('h')

        self._partial: av.AudioFrame | None = None
        self._partial_size = 0

        self._next_pts = 0
        self._origin: int | None = None
        self._was_cut = False

    def convert(self, media: NativeMedia) -> list[Frame]:
        data = cast('webrtc.AudioData', media)
        with data:
            self._follow_clock_after_cut(data.timestamp)
            if data.sample_rate == self._rate and data.number_of_channels in {1, self._channels}:
                return self._fill_frames(data)

            self._partial = None
            chunk = av.AudioFrame(format='s16', layout=f'{data.number_of_channels}c', samples=data.number_of_frames)
            data.copy_to(memoryview(chunk.planes[0]), _S16)
            chunk.sample_rate = int(data.sample_rate)
        resampled = self._resampler.resample(chunk, self._layout, self._rate, self._frame_size)
        return [self._stamped(frame) for frame in resampled]

    def drop_partial(self) -> None:
        self._partial = None
        self._was_cut = True

    def _fill_frames(self, data: webrtc.AudioData) -> list[Frame]:
        frames: list[Frame] = []
        offset = 0
        available = data.number_of_frames
        while offset < available:
            if self._partial is None:
                self._partial = av.AudioFrame(format='s16', layout=self._layout, samples=self._frame_size)
                self._partial_size = 0

            count = min(available - offset, self._frame_size - self._partial_size)
            self._append(self._partial, data, offset, count)
            offset += count
            self._partial_size += count
            if self._partial_size == self._frame_size:
                frames.append(self._stamped(self._partial))
                self._partial = None
        return frames

    def _append(self, partial: av.AudioFrame, data: webrtc.AudioData, offset: int, count: int) -> None:
        options = webrtc.AudioDataCopyToOptions(plane_index=0, frame_offset=offset, frame_count=count, format='s16')
        plane = memoryview(partial.planes[0])
        start = self._partial_size * self._channels
        end = start + count * self._channels

        if data.number_of_channels == self._channels:
            data.copy_to(plane[start * _S16_BYTES :], options)
            return

        data.copy_to(self._mono, options)
        interleaved = plane.cast('h')
        for channel in range(self._channels):
            interleaved[start + channel : end : self._channels] = self._mono[:count]

    def _follow_clock_after_cut(self, timestamp: int) -> None:
        if self._origin is None:
            self._origin = timestamp
        elif self._was_cut:
            pts_by_clock = round((timestamp - self._origin) * self._rate / 1_000_000)
            self._next_pts = max(self._next_pts, pts_by_clock)
            self._resampler = Resampler()
        self._was_cut = False

    def _stamped(self, frame: av.AudioFrame) -> av.AudioFrame:
        frame.pts = self._next_pts
        frame.sample_rate = self._rate
        frame.time_base = self._time_base
        self._next_pts += frame.samples
        return frame


def decoder_output(receiver: webrtc.RTCRtpReceiver | None) -> _DecoderOutput:
    codecs: list[webrtc.RTCRtpCodecParameters] = []
    if receiver is not None:
        codecs = receiver.get_parameters().codecs

    for codec in codecs:
        name = codec.mime_type.split('/')[1].lower()
        if name in _FORMATS_WITHOUT_AUDIO:
            continue
        if name == 'opus':
            return _OUTPUT_OF_OPUS
        if name == 'g722':
            return _OUTPUT_OF_G722
        return _DecoderOutput('mono', codec.clock_rate)
    return _OUTPUT_OF_OPUS
