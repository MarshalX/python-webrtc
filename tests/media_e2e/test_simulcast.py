#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Simulcast sends every layer, in every codec."""

from __future__ import annotations

import contextlib
import dataclasses
import re

import pytest

import webrtc
from tests.helpers.media import write_video, writing
from tests.helpers.negotiation import exchange_ice_candidates, exchange_offer
from tests.helpers.stats_reports import stats_of_type
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_until

TIMEOUT = seconds(20)
LAYER_SIZES_BY_RID = {'q': (320, 180), 'h': (640, 360), 'f': (1280, 720)}
KILOBITS_FOR_EVERY_LAYER = 5000


@dataclasses.dataclass
class _Layer:
    codec: str | None
    size: tuple[int | None, int | None]


async def sent_layers(caller: webrtc.RTCPeerConnection) -> dict[str, _Layer]:
    """The codec and frame size of each outbound layer that encoded a frame."""
    report = await caller.get_stats()
    layers: dict[str, _Layer] = {}
    for stats in stats_of_type(report, 'outbound-rtp'):
        assert isinstance(stats, webrtc.RTCOutboundRtpStreamStats)
        if stats.rid is None or stats.frames_encoded in {None, 0} or stats.codec_id is None:
            continue
        codec = report[stats.codec_id]
        assert isinstance(codec, webrtc.RTCCodecStats)
        layers[stats.rid] = _Layer(codec.mime_type, (stats.frame_width, stats.frame_height))
    return layers


def simulcast_lines() -> str:
    """The SDP lines that receive the layers."""
    rids = ''.join(f'a=rid:{rid} recv\r\n' for rid in LAYER_SIZES_BY_RID)
    return rids + f'a=simulcast:recv {";".join(LAYER_SIZES_BY_RID)}\r\n'


async def keep_the_layer_sizes(sender: webrtc.RTCRtpSender) -> None:
    parameters = sender.get_parameters()
    parameters.degradation_preference = 'maintain-resolution'
    await sender.set_parameters(parameters)


def with_start_bitrate(sdp: str, kilobits: int) -> str:
    """The SDP with a start bitrate for every video codec, as a slow machine takes long to find the bandwidth."""
    lines: list[str] = []
    for line in sdp.split('\r\n'):
        lines.append(line)
        codec = re.match(r'a=rtpmap:(\d+) \S+/90000', line)
        if codec is not None:
            lines.append(f'a=fmtp:{codec[1]} x-google-start-bitrate={kilobits}')
    return '\r\n'.join(lines)


async def send_simulcast(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    track: webrtc.MediaStreamTrack,
    *,
    mime_type: str,
) -> None:
    """Negotiates sending the track in the layers, in the codec only."""
    capabilities = webrtc.RTCRtpSender.get_capabilities('video')
    assert capabilities is not None
    codecs = [c for c in capabilities.codecs if c.mime_type == mime_type]
    if len(codecs) == 0:
        pytest.skip(f'no {mime_type} encoder')

    # libwebrtc: without a scalability mode, VP9 and AV1 layers are sent as one stream
    mode = 'L1T1' if mime_type in {'video/VP9', 'video/AV1'} else None
    encodings = [
        webrtc.RTCRtpEncodingParameters(rid=rid, scale_resolution_down_by=1280 / width, scalability_mode=mode)
        for rid, (width, _) in LAYER_SIZES_BY_RID.items()
    ]
    init = webrtc.RTCRtpTransceiverInit(direction='sendonly', send_encodings=encodings)
    transceiver = caller.add_transceiver(track, init)
    transceiver.set_codec_preferences(codecs)

    exchange_ice_candidates(caller, callee)
    await exchange_offer(caller, callee)
    answer = await callee.create_answer()
    await callee.set_local_description(answer)
    sdp = with_start_bitrate(answer.sdp, KILOBITS_FOR_EVERY_LAYER) + simulcast_lines()
    await caller.set_remote_description(webrtc.RTCSessionDescriptionInit('answer', sdp))

    await keep_the_layer_sizes(transceiver.sender)


@pytest.mark.asyncio
@pytest.mark.parametrize('mime_type', ['video/VP8', 'video/VP9', 'video/AV1', 'video/H264'])
async def test_simulcast_sends_every_layer(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, mime_type: str
) -> None:
    """Each rid is a stream of the negotiated codec, at its scaled size, whether or not its encoder does simulcast."""
    generator = webrtc.VideoTrackGenerator()
    await send_simulcast(caller, callee, generator.track, mime_type=mime_type)

    async def all_sent() -> bool:
        return len(await sent_layers(caller)) == len(LAYER_SIZES_BY_RID)

    async with writing(write_video, generator, bytes(1280 * 720 * 3 // 2), (1280, 720)):
        with contextlib.suppress(TimeoutError):
            await wait_until(all_sent, 'every layer encoded', TIMEOUT)
        layers = await sent_layers(caller)
    generator.track.stop()

    assert layers == {rid: _Layer(mime_type, size) for rid, size in LAYER_SIZES_BY_RID.items()}
