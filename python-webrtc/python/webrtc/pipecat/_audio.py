#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Audio between the tracks of a connection and the frames of a pipeline: 16-bit PCM."""

from __future__ import annotations

import asyncio
import collections
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import numpy as np
from loguru import logger
from pipecat.audio.utils import create_stream_resampler
from pipecat.frames.frames import InputAudioRawFrame

import webrtc
from webrtc.pipecat._decimator import Decimator
from webrtc.pipecat._tracks import read_track
from webrtc.utils.tasks import cancel_or_drop, settle

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from numpy.typing import NDArray
    from pipecat.audio.resamplers.base_audio_resampler import BaseAudioResampler

AUDIO_FRAME_MS = 20
# libwebrtc: takes audio in 10 ms chunks
SENT_AUDIO_FRAME_MS = 10

_SAMPLE_BYTES = 2
_MICROSECONDS = 1_000_000
# libwebrtc: a receiver's jitter buffer keeps a 1 s burst, but speeds through or flushes longer ones
_MAX_CATCH_UP_SECS = 1.0
# os: three of Windows' 15.6 ms timer ticks, which wake a 10 ms wait late every other time
SILENCE_SLACK_SECS = 0.05
_S16 = webrtc.AudioDataCopyToOptions(plane_index=0, format='s16')


class AudioReader:
    """Turns a microphone track into 20 ms frames of 16-bit PCM at a rate and channel count.

    Args:
        sample_rate: The rate of the frames.
        channels: The channels of the frames, interleaved.
    """

    def __init__(self, sample_rate: int, channels: int) -> None:
        self._sample_rate = sample_rate
        self._channels = channels
        self._frame_bytes = sample_rate * AUDIO_FRAME_MS // 1000 * channels * _SAMPLE_BYTES
        self._input = bytearray()
        self._output = bytearray()
        self._input_rate: int | None = None
        self._decimators: list[Decimator] = []
        self._resamplers: list[BaseAudioResampler] = []

    async def read(self, track: webrtc.MediaStreamTrack, push: Callable[[InputAudioRawFrame], Awaitable[None]]) -> None:
        """Pushes the frames of a track until it ends.

        Args:
            track: The microphone track.
            push: Takes each frame.
        """
        self._input_rate = None

        async def handle(media: webrtc.AudioData | webrtc.VideoFrame) -> None:
            if not isinstance(media, webrtc.AudioData):
                return
            rate = int(media.sample_rate)
            if rate != self._input_rate:
                self._start_over_at(rate)
            self._input += _with_channels(_samples_by_frame_and_channel(media), self._channels).tobytes()

            input_bytes = rate * AUDIO_FRAME_MS // 1000 * self._channels * _SAMPLE_BYTES
            while len(self._input) >= input_bytes:
                samples = np.frombuffer(self._input[:input_bytes], np.int16).reshape(-1, self._channels)
                del self._input[:input_bytes]
                self._output += await self._converted(samples, rate)

            while len(self._output) >= self._frame_bytes:
                audio = bytes(self._output[: self._frame_bytes])
                del self._output[: self._frame_bytes]
                await push(InputAudioRawFrame(audio=audio, sample_rate=self._sample_rate, num_channels=self._channels))

        await read_track(track, handle)

    def _start_over_at(self, rate: int) -> None:
        self._input_rate = rate
        self._input.clear()
        self._output.clear()
        self._decimators = []
        self._resamplers = []
        if rate == self._sample_rate:
            return
        if rate % self._sample_rate == 0:
            self._decimators = [Decimator(rate // self._sample_rate) for _ in range(self._channels)]
        else:
            self._resamplers = [create_stream_resampler() for _ in range(self._channels)]

    async def _converted(self, samples: NDArray[np.int16], rate: int) -> bytes:
        if rate == self._sample_rate:
            return samples.tobytes()

        equally_long_channels: list[NDArray[np.int16]] = []
        for channel in range(self._channels):
            if len(self._decimators) > 0:
                equally_long_channels.append(self._decimators[channel].decimate(samples[:, channel]))
            else:
                resampled = await self._resamplers[channel].resample(
                    samples[:, channel].tobytes(), rate, self._sample_rate
                )
                equally_long_channels.append(np.frombuffer(resampled, np.int16))
        return np.column_stack(equally_long_channels).tobytes()


def _samples_by_frame_and_channel(data: webrtc.AudioData) -> NDArray[np.int16]:
    buffer = bytearray(data.allocation_size(_S16))
    data.copy_to(buffer, _S16)
    return np.frombuffer(buffer, np.int16).reshape(-1, data.number_of_channels)


def _with_channels(samples: NDArray[np.int16], channels: int) -> NDArray[np.int16]:
    source_channels = int(samples.shape[1])
    if source_channels == channels:
        return samples
    if channels == 1:
        mono_mix = samples.mean(axis=1, keepdims=True)
        return mono_mix.astype(np.int16)

    last_repeated_or_rest_cut = [min(channel, source_channels - 1) for channel in range(channels)]
    return samples[:, last_repeated_or_rest_cut]


async def _cancel_and_wait(task: asyncio.Task[None]) -> None:
    can_be_awaited = cancel_or_drop(task)
    if can_be_awaited:
        _ = await asyncio.wait({task})


@dataclass
class _Write:
    audio: memoryview
    channels: int
    done: asyncio.Future[bool]
    offset: int = field(default=0)


class AudioPacer:
    """Sends 16-bit PCM on a generated track in 10 ms frames at real time; a write returns once it's sent.

    Args:
        sample_rate: The rate of the audio written.
        auto_silence: Whether silence is sent while nothing is written; without it, the track pauses.
    """

    def __init__(self, sample_rate: int, *, auto_silence: bool) -> None:
        self.track = webrtc.MediaStreamTrackGenerator('audio')
        self._writer = self.track.writable.get_writer()
        self._sample_rate = sample_rate
        self._frame_samples = sample_rate * SENT_AUDIO_FRAME_MS // 1000
        self._auto_silence = auto_silence

        self._writes: collections.deque[_Write] = collections.deque()
        self._written = asyncio.Event()
        self._silence_channels = 1
        self._samples_sent = 0
        self._interrupted = False
        self._refuses_writes = False
        self._close_called = False
        self._task = asyncio.ensure_future(self._run())

    async def write(self, audio: bytes, channels: int) -> bool:
        """Sends audio after the audio written before it.

        Args:
            audio: Interleaved 16-bit samples at the pacer's rate.
            channels: The channels of the samples.

        Returns:
            Whether all of it was sent; :obj:`False` if the pacer closed first.
        """
        if self._refuses_writes:
            return False

        done: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._writes.append(_Write(memoryview(audio), channels, done))
        self._written.set()
        return await done

    def interrupt(self) -> None:
        """Stops catching up on a stall, since the pipeline dropped that audio."""
        self._interrupted = True

    async def close(self) -> None:
        """Stops sending and ends the track; writes waiting return :obj:`False`."""
        if self._close_called:
            return
        self._close_called = True
        self._refuses_writes = True

        await _cancel_and_wait(self._task)
        self._end_writes()
        self._writer.release_lock()
        self.track.stop()

    async def _run(self) -> None:
        try:
            await self._pace()
        except Exception:  # ruff: ignore[blind-except]
            logger.exception('Sending audio failed, the bot is silent from now on')
            self._refuses_writes = True
            self._end_writes()

    async def _pace(self) -> None:
        loop = asyncio.get_running_loop()
        frame_secs = self._frame_samples / self._sample_rate
        next_time = loop.time()
        while True:
            waited = await self._wait_for_write_unless_silence_fills_gaps()
            if waited:
                next_time = loop.time()

            self._drop_abandoned_writes()
            # libwebrtc: a receiver's jitter buffer grows when frames arrive off their RTP timestamps
            if len(self._writes) > 0:
                samples_per_channel = await self._send_frame_of_oldest_write()
                next_time += samples_per_channel / self._sample_rate
                if self._interrupted:
                    self._interrupted = False
                    next_time = max(next_time, loop.time())
                next_time = self._at_most_catch_up_behind(next_time, loop.time())
            elif self._auto_silence:
                await self._send_silence()
                oldest_silence_to_send = loop.time() - SILENCE_SLACK_SECS
                next_time = max(next_time + frame_secs, oldest_silence_to_send)

            delay_less_the_late_wake = next_time - loop.time()
            await asyncio.sleep(max(delay_less_the_late_wake, 0))

    @staticmethod
    def _at_most_catch_up_behind(next_time: float, now: float) -> float:
        if next_time >= now - _MAX_CATCH_UP_SECS:
            return next_time
        logger.debug(
            'Audio out fell {:.0f} ms behind, catching up the last {:.0f} ms',
            (now - next_time) * 1000,
            _MAX_CATCH_UP_SECS * 1000,
        )
        return now - _MAX_CATCH_UP_SECS

    def _end_writes(self) -> None:
        for write in self._writes:
            settle(write.done, result=False)
        self._writes.clear()

    def _drop_abandoned_writes(self) -> None:
        while len(self._writes) > 0 and self._writes[0].done.done():
            _ = self._writes.popleft()

    async def _wait_for_write_unless_silence_fills_gaps(self) -> bool:
        if self._auto_silence or len(self._writes) > 0:
            return False
        self._written.clear()
        _ = await self._written.wait()
        return True

    async def _send_silence(self) -> None:
        silence = bytes(self._frame_samples * self._silence_channels * _SAMPLE_BYTES)
        _ = await self._send(silence, self._silence_channels)

    async def _send_frame_of_oldest_write(self) -> int:
        write = self._writes[0]
        frame_bytes = self._frame_samples * write.channels * _SAMPLE_BYTES
        chunk = write.audio[write.offset : write.offset + frame_bytes]
        write.offset += frame_bytes
        self._silence_channels = write.channels
        samples_per_channel = await self._send(chunk, write.channels)

        if write.offset >= len(write.audio):
            _ = self._writes.popleft()
            settle(write.done, result=True)
        return samples_per_channel

    async def _send(self, samples: bytes | memoryview, channels: int) -> int:
        frames = len(samples) // (channels * _SAMPLE_BYTES)
        if frames == 0:
            return 0

        init = webrtc.AudioDataInit(
            format='s16',
            sample_rate=self._sample_rate,
            number_of_frames=frames,
            number_of_channels=channels,
            timestamp=self._samples_sent * _MICROSECONDS // self._sample_rate,
            data=samples,
        )
        self._samples_sent += frames
        await self._writer.write(webrtc.AudioData(init))
        return frames
