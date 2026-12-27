#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""H.264 of the OS's VideoToolbox, sent and received over a loopback call."""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
from typing import TypeVar

import pytest

import webrtc
from tests.codecs.h264 import HEIGHT, WIDTH, Recorder, h264_codecs
from tests.helpers.isolation import isolated
from tests.helpers.media import write_video, writing
from tests.helpers.negotiation import connect
from tests.helpers.stats_reports import stats_of_type
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_for_event, wait_until

pytestmark = pytest.mark.skipif(sys.platform != 'darwin', reason='macOS only')

RECEIVED = 90
SAMPLES = range(10, RECEIVED, 10)

_RtpStats = TypeVar('_RtpStats', webrtc.RTCInboundRtpStreamStats, webrtc.RTCOutboundRtpStreamStats)


PSNR_OF_THE_RIGHT_FRAME = 30


@dataclasses.dataclass
class _Arrived:
    sizes: set[str]
    i420_pictures_by_rtp_timestamp: list[tuple[int | None, bytes]]


async def _arrived(track: webrtc.MediaStreamTrack) -> _Arrived:
    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track, max_buffer_size=RECEIVED))
    reader = processor.readable.get_reader()
    arrived = _Arrived(set(), [])
    options = webrtc.VideoFrameCopyToOptions(format='I420')

    for i in range(RECEIVED):
        frame = (await asyncio.wait_for(reader.read(), seconds(20))).value
        assert isinstance(frame, webrtc.VideoFrame)
        arrived.sizes.add(f'{frame.coded_width}x{frame.coded_height}')
        if i in SAMPLES:
            data = bytearray(frame.allocation_size(options))
            await frame.copy_to(data, options)
            arrived.i420_pictures_by_rtp_timestamp.append((frame.metadata().rtp_timestamp, bytes(data)))
        frame.close()

    await reader.cancel()
    return arrived


@dataclasses.dataclass
class _Implementations:
    codec: str | None
    encoder: str | None
    decoder: str | None


@dataclasses.dataclass
class _Sent:
    implementations: _Implementations
    profile: object
    range: object
    sizes: list[str]
    first_is_key: bool
    psnr: list[float]
    first_key_after_request: int | None


def _video_stats(report: webrtc.RTCStatsReport, stats_type: str, cls: type[_RtpStats]) -> _RtpStats | None:
    return next(
        (stats for stats in stats_of_type(report, stats_type) if isinstance(stats, cls) and stats.kind == 'video'),
        None,
    )


async def _implementations(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> _Implementations:
    outbound = _video_stats(await caller.get_stats(), 'outbound-rtp', webrtc.RTCOutboundRtpStreamStats)
    report = await callee.get_stats()
    inbound = _video_stats(report, 'inbound-rtp', webrtc.RTCInboundRtpStreamStats)
    assert outbound is not None
    assert inbound is not None
    assert inbound.codec_id is not None

    codec = report[inbound.codec_id]
    assert isinstance(codec, webrtc.RTCCodecStats)
    return _Implementations(codec.sdp_fmtp_line, outbound.encoder_implementation, inbound.decoder_implementation)


def _track(event: webrtc.Event) -> webrtc.MediaStreamTrack:
    assert isinstance(event, webrtc.RTCTrackEvent)
    return event.track


def _negotiate_only_h264_of(caller: webrtc.RTCPeerConnection, sender: webrtc.RTCRtpSender, profile: str) -> None:
    transceiver = next(t for t in caller.get_transceivers() if t.sender == sender)
    fmtp = f'profile-level-id={profile}'
    codecs = [codec for codec in h264_codecs() if codec.sdp_fmtp_line is not None and fmtp in codec.sdp_fmtp_line]
    transceiver.set_codec_preferences(codecs)


def _videotoolbox_sender(caller: webrtc.RTCPeerConnection, recorder: Recorder, profile: str) -> webrtc.RTCRtpSender:
    sender = caller.add_track(recorder.generator.track)
    _negotiate_only_h264_of(caller, sender, profile)
    sender.transform = webrtc.RTCRtpScriptTransform(recorder.tap)
    return sender


def _psnrs(recorder: Recorder, arrived: _Arrived) -> list[float]:
    written_by = {encoded.rtp_timestamp: encoded.written for encoded in recorder.encoded}
    return [
        min(recorder.best_psnr(picture, written_by[timestamp]), 99.0)
        for timestamp, picture in arrived.i420_pictures_by_rtp_timestamp
    ]


def _probe(ffprobe: str, stream: bytes) -> dict[str, object]:
    with tempfile.TemporaryDirectory() as directory:
        path = pathlib.Path(directory) / 'sent.h264'
        path.write_bytes(stream)
        shown = ['-show_entries', 'stream=profile,color_range', '-of', 'json']
        probed = subprocess.run([ffprobe, '-v', 'error', *shown, path], capture_output=True, text=True, check=True)
    probe: dict[str, object] = json.loads(probed.stdout)['streams'][0]
    return probe


async def _send(ffmpeg: str, ffprobe: str, profile: str, *, format: webrtc.VideoPixelFormatValue) -> _Sent:
    recorder = Recorder(ffmpeg, format)
    caller = webrtc.RTCPeerConnection()
    callee = webrtc.RTCPeerConnection()
    sender = _videotoolbox_sender(caller, recorder, profile)
    track_event = wait_for_event(callee, 'track', 20)

    async with writing(recorder.write):
        await connect(caller, callee, 20)
        arrived = await _arrived(_track(await track_event))
        first_key = await recorder.key_frame_on_request(sender)
        implementations = await _implementations(caller, callee)
    caller.close()
    callee.close()

    probe = _probe(ffprobe, b''.join(encoded.data for encoded in recorder.encoded))
    return _Sent(
        implementations=implementations,
        profile=probe.get('profile'),
        range=probe.get('color_range'),
        sizes=sorted(arrived.sizes),
        first_is_key=recorder.encoded[0].key,
        psnr=_psnrs(recorder, arrived),
        first_key_after_request=first_key,
    )


@isolated(timeout=seconds(120))
def _sent(ffmpeg: str, ffprobe: str, profile: str, *, format: webrtc.VideoPixelFormatValue) -> _Sent:
    return asyncio.run(_send(ffmpeg, ffprobe, profile, format=format))


@functools.cache
def result(profile: str, format: webrtc.VideoPixelFormatValue = 'I420') -> _Sent:
    ffmpeg = shutil.which('ffmpeg')
    ffprobe = shutil.which('ffprobe')
    if ffmpeg is None or ffprobe is None:
        pytest.skip('no ffmpeg and ffprobe')
    return _sent(ffmpeg, ffprobe, profile, format=format)


PROFILES = [
    # os: VideoToolbox encodes Constrained Baseline as Baseline, without the constraint flag in its SPS
    pytest.param('42e01f', 'Baseline', id='constrained-baseline'),
    pytest.param('640c1f', 'High', id='constrained-high'),
    pytest.param('64001f', 'High', id='high'),
]


@pytest.mark.parametrize(('profile', 'name'), PROFILES)
def test_arrives_close_to_its_source_in_the_negotiated_profile(profile: str, name: str) -> None:
    """Both ends use VideoToolbox, the stream is in the negotiated profile and arrives close to its source."""
    sent = result(profile)

    assert f'profile-level-id={profile}' in str(sent.implementations.codec)
    assert sent.implementations.encoder == 'VideoToolbox'
    assert sent.implementations.decoder == 'VideoToolbox'
    assert sent.profile == name
    full_range = 'pc'
    assert sent.range != full_range
    assert sent.sizes == [f'{WIDTH}x{HEIGHT}']
    assert sent.first_is_key
    assert min(sent.psnr) > PSNR_OF_THE_RIGHT_FRAME, sent.psnr


def test_nv12_arrives_as_close_to_its_source_as_i420() -> None:
    """NV12 frames go to VideoToolbox as they are and arrive as close to their source as I420 ones."""
    sent = result('640c1f', 'NV12')

    assert sent.implementations.encoder == 'VideoToolbox'
    assert sent.implementations.decoder == 'VideoToolbox'
    assert sent.sizes == [f'{WIDTH}x{HEIGHT}']
    assert min(sent.psnr) > PSNR_OF_THE_RIGHT_FRAME, sent.psnr


@pytest.mark.parametrize('profile', ['42e01f', '640c1f', '64001f'])
def test_a_requested_key_frame_comes_within_10_frames(profile: str) -> None:
    first = result(profile).first_key_after_request

    assert first is not None
    assert first < 10


async def _outbound(caller: webrtc.RTCPeerConnection) -> webrtc.RTCOutboundRtpStreamStats | None:
    return _video_stats(await caller.get_stats(), 'outbound-rtp', webrtc.RTCOutboundRtpStreamStats)


@pytest.mark.asyncio
@pytest.mark.parametrize('profile', ['42e01f', '640c1f', '64001f'])
async def test_sends_above_the_offered_level(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, profile: str
) -> None:
    """1080p exceeds level 3.1 of the SDP, VideoToolbox still encodes it, at its own level."""
    width, height = 1920, 1080
    gray = bytes([128]) * (width * height * 3 // 2)
    generator = webrtc.VideoTrackGenerator()
    sender = caller.add_track(generator.track)
    _negotiate_only_h264_of(caller, sender, profile)
    await connect(caller, callee, 20)
    parameters = sender.get_parameters()
    # libwebrtc: at the start bitrate, frames are scaled down unless the resolution is maintained
    parameters.degradation_preference = 'maintain-resolution'
    await sender.set_parameters(parameters)

    async def encoded() -> bool:
        outbound = await _outbound(caller)
        return outbound is not None and bool(outbound.frames_encoded)

    async with writing(write_video, generator, gray, (width, height)):
        await wait_until(encoded, 'an encoded 1080p frame', 20)
    outbound = await _outbound(caller)

    assert outbound is not None
    assert outbound.encoder_implementation == 'VideoToolbox'
    assert (outbound.frame_width, outbound.frame_height) == (width, height)


@pytest.mark.asyncio
@pytest.mark.parametrize('profile', ['42e01f', '640c1f', '64001f'])
async def test_an_encoder_without_hardware_sends_each_frame_at_once(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, profile: str
) -> None:
    stream = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(video=True))
    (track,) = stream.get_tracks()
    _negotiate_only_h264_of(caller, caller.add_track(track), profile)
    await connect(caller, callee)
    seconds_per_frame: list[float] = []

    async def thirty_frames_encoded() -> bool:
        stats = await _outbound(caller)
        if stats is None or stats.total_encode_time is None or stats.frames_encoded is None:
            return False
        if stats.frames_encoded < 30:
            return False
        seconds_per_frame.append(stats.total_encode_time / stats.frames_encoded)
        return True

    await wait_until(thirty_frames_encoded, 'thirty encoded frames', seconds(20))

    assert seconds_per_frame[0] < seconds(0.25)
