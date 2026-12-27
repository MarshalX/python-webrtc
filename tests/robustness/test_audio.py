#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Audio that encoders refuse, or do not take as it is: rejected, or sent without a change of its pace."""

from __future__ import annotations

import array
import asyncio
import math

import pytest

import webrtc
from tests.helpers.isolation import isolated
from tests.helpers.media import codecs_of
from tests.helpers.negotiation import connect
from tests.helpers.waiting import QUIET_PERIOD, wait_until


@pytest.mark.parametrize('rate', [float('inf'), float('nan'), 0, -1])
def test_audio_data_sample_rate_is_positive_and_finite(rate: float) -> None:
    with pytest.raises(TypeError):
        webrtc.AudioData(
            webrtc.AudioDataInit(
                format='s16', sample_rate=rate, number_of_frames=1, number_of_channels=1, timestamp=0, data=bytes(2)
            )
        )


MOST_FRAMES_PER_WRITE = 4800


async def _sends_audio(rate: float, channels: int) -> bool:
    generator = webrtc.MediaStreamTrackGenerator('audio')
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    caller.add_track(generator)
    await connect(caller, callee)

    writer = generator.writable.get_writer()
    frames_of_10_ms = int(rate) // 100
    frames = max(1, min(frames_of_10_ms, MOST_FRAMES_PER_WRITE))
    try:
        for i in range(10):
            init = webrtc.AudioDataInit(
                format='s16',
                sample_rate=rate,
                number_of_frames=frames,
                number_of_channels=channels,
                timestamp=i * 10000,
                data=bytes(frames * channels * 2),
            )
            await writer.write(webrtc.AudioData(init))
            await asyncio.sleep(0.01)
    except webrtc.NotSupportedError:
        return False
    finally:
        caller.close()
        callee.close()
    return True


@isolated
def test_generator_rejects_audio_libwebrtc_cannot_send() -> None:
    """Audio beyond libwebrtc's frames or resampler is rejected, it aborted the process."""
    rejected = [(1000, 1), (150, 1), (0.5, 1), (2**40, 1), (1000000, 1), (48000, 24), (384000, 16)]
    sent = [(8000, 1), (48000, 16), (384000, 2), (44100, 2)]

    async def send_each() -> dict[tuple[float, int], bool]:
        return {(rate, channels): await _sends_audio(rate, channels) for rate, channels in rejected + sent}

    assert asyncio.run(send_each()) == {**dict.fromkeys(rejected, False), **dict.fromkeys(sent, True)}


@pytest.mark.asyncio
@pytest.mark.parametrize(('rate', 'channels'), [(48000, 3), (48000, 5), (48000, 16), (384000, 2), (11025, 3)])
async def test_audio_no_encoder_takes_as_is_is_sent(rate: int, channels: int) -> None:
    """Channel layouts and rates the encoders don't take are converted, not dropped silently."""
    generator = webrtc.MediaStreamTrackGenerator('audio')
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    sender = caller.add_track(generator)
    await connect(caller, callee)
    writer = generator.writable.get_writer()
    frames = rate // 100

    async def sent() -> bool:
        init = webrtc.AudioDataInit(
            format='s16',
            sample_rate=rate,
            number_of_frames=frames,
            number_of_channels=channels,
            timestamp=0,
            data=bytes(frames * channels * 2),
        )
        await writer.write(webrtc.AudioData(init))
        report = await sender.get_stats()
        return any(
            isinstance(s, webrtc.RTCOutboundRtpStreamStats) and s.packets_sent is not None and s.packets_sent > 0
            for s in report.values()
        )

    await wait_until(sent, 'a packet to be sent')

    generator.stop()
    caller.close()
    callee.close()


TONE = 1000
PCMU_RATE = 8000
LEADING_SILENCE = 1000
SECONDS_ENDING_MID_FRAME = 0.025


def _tone(rate: int, start: int, count: int) -> bytes:
    samples = (round(10000 * math.sin(2 * math.pi * TONE * i / rate)) for i in range(start, start + count))
    return array.array('h', samples).tobytes()


def _decoded_pcmu(octet: int) -> int:
    inverted = ~octet & 0xFF
    magnitude = (((inverted & 0x0F) << 3) + 0x84) << ((inverted & 0x70) >> 4)
    return 0x84 - magnitude if inverted >= 0x80 else magnitude - 0x84


def _noise_to_tone_ratio(samples: list[int]) -> float:
    angles = [2 * math.pi * TONE * i / PCMU_RATE for i in range(len(samples))]
    sine = 2 / len(samples) * sum(s * math.sin(a) for s, a in zip(samples, angles))
    cosine = 2 / len(samples) * sum(s * math.cos(a) for s, a in zip(samples, angles))
    fitted = [sine * math.sin(a) + cosine * math.cos(a) for a in angles]
    noise = sum((s - f) ** 2 for s, f in zip(samples, fitted))
    return noise / sum(f**2 for f in fitted)


class _ToneWriter:
    def __init__(self, generator: webrtc.MediaStreamTrackGenerator, rate: int) -> None:
        self._writer = generator.writable.get_writer()
        self._rate = rate
        self._written = 0

    async def write(self, count: int) -> None:
        init = webrtc.AudioDataInit(
            format='s16',
            sample_rate=self._rate,
            number_of_frames=count,
            number_of_channels=1,
            timestamp=0,
            data=_tone(self._rate, self._written, count),
        )
        await self._writer.write(webrtc.AudioData(init))
        self._written += count


async def _connect_recording_sent_pcmu(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, track: webrtc.MediaStreamTrack
) -> list[webrtc.RTCEncodedAudioFrame]:
    frames: list[webrtc.RTCEncodedAudioFrame] = []

    async def record(event: webrtc.RTCTransformEvent) -> None:
        async for frame in event.transformer.readable:
            assert isinstance(frame, webrtc.RTCEncodedAudioFrame)
            frames.append(frame)

    transceiver = caller.add_transceiver(track)
    transceiver.set_codec_preferences(codecs_of('audio/PCMU'))
    transceiver.sender.transform = webrtc.RTCRtpScriptTransform(record)
    await connect(caller, callee)
    return frames


@pytest.mark.asyncio
@pytest.mark.parametrize('rate', [11025, 22050, 16001, 44100])
async def test_sent_audio_keeps_time_at_any_rate(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, rate: int
) -> None:
    """A tone at a rate not divisible by 100 is sent at its pitch, for as long as it lasts, without clicks."""
    generator = webrtc.MediaStreamTrackGenerator('audio')
    tone = _ToneWriter(generator, rate)
    await tone.write(round(rate * SECONDS_ENDING_MID_FRAME))
    frames = await _connect_recording_sent_pcmu(caller, callee, generator)

    seconds_written = 10
    for tenth in range(seconds_written * 10):
        await tone.write(rate * (tenth + 1) // 10 - rate * tenth // 10)
        await asyncio.sleep(0.01)

    packet = PCMU_RATE // 50
    expected = seconds_written * PCMU_RATE
    await wait_until(lambda: sum(len(frame.data) for frame in frames) >= expected - packet, 'the audio to be sent')
    await asyncio.sleep(QUIET_PERIOD)

    audio = b''.join(frame.data for frame in frames)
    assert abs(len(audio) - expected) <= packet
    timestamps: list[int] = []
    for frame in frames:
        timestamp = frame.get_metadata().rtp_timestamp
        assert timestamp is not None
        timestamps.append(timestamp)
    steps = {(after - before) % 2**32 for before, after in zip(timestamps, timestamps[1:])}
    assert steps == {packet}
    assert _noise_to_tone_ratio([_decoded_pcmu(octet) for octet in audio[LEADING_SILENCE:]]) < 0.001
    generator.stop()
