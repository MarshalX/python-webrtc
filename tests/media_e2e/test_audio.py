#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Audio through a connection: its frequency, and its timestamps after a pause."""

from __future__ import annotations

import array
import asyncio
import math

import pytest

import webrtc
from tests.helpers.media import connect_track, reader_of, writing
from tests.helpers.stats_reports import stats_of_type
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_until
from tests.media_e2e.pace import sleep_until

TIMEOUT = seconds(20)
PAUSE_SECONDS = 1.5
RFC_3550_JITTER_GAIN = 1 / 16
SAMPLE_RATE = 48000
SAMPLES_IN_10_MS = 480
CHUNKS_FILLING_THE_JITTER_BUFFER = 50
PACKETS_IN_HALF_A_SECOND = 25


def sine(frequency: float, first: int, count: int) -> array.array[int]:
    """16-bit samples of a sine, from the sample at the index."""
    return array.array(
        'h', (int(12000 * math.sin(2 * math.pi * frequency * (first + i) / SAMPLE_RATE)) for i in range(count))
    )


async def write_sine(generator: webrtc.MediaStreamTrackGenerator, frequency: float, *, stop: asyncio.Event) -> None:
    """Writes a sine of 48 kHz mono in 10 ms frames, at the pace of real time."""
    writer = generator.writable.get_writer()
    start = asyncio.get_running_loop().time()
    written = 0
    while not stop.is_set():
        audio = webrtc.AudioData(
            webrtc.AudioDataInit(
                format='s16',
                sample_rate=SAMPLE_RATE,
                number_of_frames=SAMPLES_IN_10_MS,
                number_of_channels=1,
                timestamp=written * 1_000_000 // SAMPLE_RATE,
                data=sine(frequency, written, SAMPLES_IN_10_MS).tobytes(),
            )
        )
        await writer.write(audio)
        written += SAMPLES_IN_10_MS
        await sleep_until(start + written / SAMPLE_RATE)


def dominant_frequency(samples: list[float], rate: int) -> float:
    """The frequency of a sine, from its rising zero crossings."""
    crossings = [i for i in range(1, len(samples)) if samples[i - 1] < 0 <= samples[i]]
    return (len(crossings) - 1) * rate / (crossings[-1] - crossings[0])


@pytest.mark.asyncio
async def test_a_sine_arrives_at_its_frequency(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A sine arrives as a sine of the same frequency, decoded at 48 kHz."""
    generator = webrtc.MediaStreamTrackGenerator('audio')
    async with writing(write_sine, generator, 440):
        remote = await connect_track(caller, callee, generator, timeout=TIMEOUT)
        reader = reader_of(remote, max_buffer_size=100)
        samples: list[float] = []
        for chunk in range(150):
            audio = (await asyncio.wait_for(reader.read(), TIMEOUT)).value
            assert isinstance(audio, webrtc.AudioData)
            assert audio.sample_rate == SAMPLE_RATE

            plane = array.array('f', [0.0] * audio.number_of_frames)
            options = webrtc.AudioDataCopyToOptions(plane_index=0, format='f32-planar')
            audio.copy_to(memoryview(plane).cast('B'), options)
            audio.close()
            if chunk >= CHUNKS_FILLING_THE_JITTER_BUFFER:
                samples.extend(plane)
        await reader.cancel()
    generator.stop()

    assert max(samples) > 0.1, 'the sine arrived, not silence'
    assert abs(dominant_frequency(samples, SAMPLE_RATE) - 440) < 5


async def inbound_rtp(receiver: webrtc.RTCRtpReceiver) -> webrtc.RTCInboundRtpStreamStats | None:
    stats = stats_of_type(await receiver.get_stats(), 'inbound-rtp')
    if len(stats) == 0:
        return None
    assert isinstance(stats[0], webrtc.RTCInboundRtpStreamStats)
    return stats[0]


async def packets_received(receiver: webrtc.RTCRtpReceiver) -> int:
    stats = await inbound_rtp(receiver)
    if stats is None or stats.packets_received is None:
        return 0
    return stats.packets_received


async def set_active(sender: webrtc.RTCRtpSender, *, active: bool) -> None:
    parameters = sender.get_parameters()
    # libwebrtc: only this stops and starts the send stream, replacing the track doesn't
    parameters.encodings[0].active = active
    await sender.set_parameters(parameters)


@pytest.mark.asyncio
async def test_audio_resumes_after_a_send_pause(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """After a pause the RTP timestamps skip ahead with the capture time, so the jitter doesn't jump."""
    generator = webrtc.MediaStreamTrackGenerator('audio')
    async with writing(write_sine, generator, 440):
        await connect_track(caller, callee, generator, timeout=TIMEOUT)
        (sender,) = caller.get_senders()
        (receiver,) = callee.get_receivers()

        async def arriving() -> bool:
            return await packets_received(receiver) > 0

        await wait_until(arriving, 'packets to arrive', TIMEOUT)
        await set_active(sender, active=False)
        await asyncio.sleep(PAUSE_SECONDS)
        paused = await packets_received(receiver)
        await set_active(sender, active=True)

        jitter_without_the_skip = PAUSE_SECONDS * RFC_3550_JITTER_GAIN
        jitters: list[float] = []

        async def resumed() -> bool:
            stats = await inbound_rtp(receiver)
            assert stats is not None
            assert stats.jitter is not None
            assert stats.packets_received is not None
            jitters.append(stats.jitter)
            return stats.packets_received > paused + PACKETS_IN_HALF_A_SECOND

        await wait_until(resumed, 'packets after the pause', TIMEOUT)
        assert max(jitters) < jitter_without_the_skip / 2, jitters
    generator.stop()
