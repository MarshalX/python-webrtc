#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""H.264 through OpenH264, each time in a process of its own: loading the library can't be undone."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import io
import sys

import webrtc
from tests.codecs.h264 import skip_if_openh264_is_unavailable
from tests.helpers.isolation import isolated
from tests.helpers.media import write_video, writing
from tests.helpers.negotiation import connect
from tests.helpers.stats_reports import stats_of_type
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_for_event

WIDTH, HEIGHT = 320, 240
_CHROMA = (WIDTH // 2) * (HEIGHT // 2)
RED = bytes([81] * (WIDTH * HEIGHT) + [90] * _CHROMA + [240] * _CHROMA)


def _h264() -> list[webrtc.RTCRtpCodec]:
    capabilities = webrtc.RTCRtpSender.get_capabilities('video')
    assert capabilities is not None
    return [c for c in capabilities.codecs if c.mime_type == 'video/H264']


def _h264_fmtps() -> set[str | None]:
    return {c.sdp_fmtp_line for c in _h264()}


async def _install() -> str:
    try:
        return await webrtc.openh264.install()
    except RuntimeError as e:
        skip_if_openh264_is_unavailable(e)


@dataclasses.dataclass
class _Received:
    version: str
    size: tuple[int, int]
    center: bytes
    codec: str
    encoder: str | None
    decoder: str | None
    decoded: int | None
    qp_sum: int | None


def _track(event: webrtc.Event) -> webrtc.MediaStreamTrack:
    assert isinstance(event, webrtc.RTCTrackEvent)
    return event.track


async def _center_pixel(frame: webrtc.VideoFrame) -> bytes:
    options = webrtc.VideoFrameCopyToOptions(format='RGBA')
    rgba = bytearray(frame.allocation_size(options))
    await frame.copy_to(rgba, options)
    center = (HEIGHT // 2 * WIDTH + WIDTH // 2) * 4
    return bytes(rgba[center : center + 4])


_MORE_FRAMES_THAN_A_DECODER_BUFFERS = 24


async def _last_of_held(track: webrtc.MediaStreamTrack) -> tuple[tuple[int, int], bytes]:
    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track, max_buffer_size=5))
    reader = processor.readable.get_reader()

    held: list[webrtc.VideoFrame] = []
    for _ in range(_MORE_FRAMES_THAN_A_DECODER_BUFFERS):
        frame = (await asyncio.wait_for(reader.read(), seconds(20))).value
        assert isinstance(frame, webrtc.VideoFrame)
        size = (frame.coded_width, frame.coded_height)
        center = await _center_pixel(frame)
        held.append(frame)

    for frame in held:
        frame.close()
    await reader.cancel()
    return size, center


async def _received(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    *,
    version: str,
    track: webrtc.MediaStreamTrack,
) -> _Received:
    size, center = await _last_of_held(track)

    outbound = stats_of_type(await caller.get_stats(), 'outbound-rtp')[0]
    stats = await callee.get_stats()
    inbound = stats_of_type(stats, 'inbound-rtp')[0]
    assert isinstance(outbound, webrtc.RTCOutboundRtpStreamStats)
    assert isinstance(inbound, webrtc.RTCInboundRtpStreamStats)
    assert inbound.codec_id is not None
    codec = stats[inbound.codec_id]
    assert isinstance(codec, webrtc.RTCCodecStats)

    return _Received(
        version=version,
        size=size,
        center=center,
        codec=codec.mime_type,
        encoder=outbound.encoder_implementation,
        decoder=inbound.decoder_implementation,
        decoded=inbound.frames_decoded,
        qp_sum=inbound.qp_sum,
    )


async def _send_red() -> _Received:
    offered_without_openh264 = _h264_fmtps()
    version = await _install()

    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    generator = webrtc.VideoTrackGenerator()
    sender = caller.add_track(generator.track)
    transceiver = next(t for t in caller.get_transceivers() if t.sender == sender)
    openh264_codecs = [codec for codec in _h264() if codec.sdp_fmtp_line not in offered_without_openh264]
    transceiver.set_codec_preferences(openh264_codecs)

    async with writing(write_video, generator, RED, (WIDTH, HEIGHT)):
        track_event = wait_for_event(callee, 'track', 20)
        await connect(caller, callee, 20)
        received = await _received(caller, callee, version=version, track=_track(await track_event))

    generator.track.stop()
    caller.close()
    callee.close()
    return received


@isolated(timeout=seconds(120))
def _received_red() -> _Received:
    return asyncio.run(_send_red())


def test_h264_frames_arrive_in_their_color_and_size() -> None:
    """Frames encoded by Cisco's OpenH264 arrive in their color and size."""
    result = _received_red()

    assert result.version == webrtc.openh264.VERSION
    assert result.codec == 'video/H264'
    assert result.encoder == 'OpenH264'
    # os: VideoToolbox decodes every H.264 profile
    assert result.decoder == ('VideoToolbox' if sys.platform == 'darwin' else 'OpenH264')
    assert result.decoded is not None
    assert result.decoded >= _MORE_FRAMES_THAN_A_DECODER_BUFFERS
    assert result.size == (320, 240)
    r, g, b, a = result.center
    assert r > 230
    assert g < 25
    assert b < 25
    assert a == 255


@isolated(timeout=seconds(120))
def _received_red_in_software() -> _Received:
    # libwebrtc: under this trial a decoder with a software fallback starts on it
    webrtc.field_trials['WebRTC-Video-ForcedSwDecoderFallback'] = 'Enabled'
    return asyncio.run(_send_red())


def test_decodes_in_software_with_qp() -> None:
    """OpenH264 decodes (on macOS, taking over from VideoToolbox) and reports the QP of what it decodes."""
    result = _received_red_in_software()

    assert result.decoder == ('OpenH264 (fallback from: VideoToolbox)' if sys.platform == 'darwin' else 'OpenH264')
    assert result.decoded is not None
    assert result.decoded >= _MORE_FRAMES_THAN_A_DECODER_BUFFERS
    assert result.qp_sum is not None
    assert result.qp_sum > 0
    assert result.size == (320, 240)
    assert result.center[0] > 230


@dataclasses.dataclass
class _Toggled:
    states: list[tuple[bool, bool]]
    versions: list[str]
    printed: str
    printed_quietly: str


async def _install_twice() -> list[str]:
    return list(await asyncio.gather(_install(), _install()))


@isolated
def _toggled() -> _Toggled:
    offered_without_openh264 = _h264_fmtps()

    def state() -> tuple[bool, bool]:
        return webrtc.openh264.is_enabled(), len(_h264_fmtps() - offered_without_openh264) > 0

    states = [state()]
    printed = io.StringIO()
    printed_quietly = io.StringIO()

    with contextlib.redirect_stdout(printed):
        versions = asyncio.run(_install_twice())
    states.append(state())

    webrtc.openh264.disable()
    states.append(state())

    with contextlib.redirect_stdout(printed_quietly):
        asyncio.run(webrtc.openh264.install(print_notice=False))
    states.append(state())

    return _Toggled(states, versions, printed.getvalue(), printed_quietly.getvalue())


def test_offered_only_between_install_and_disable() -> None:
    """OpenH264 is offered only between install() and disable(), as Cisco's license requires users can control it."""
    result = _toggled()

    assert result.states == [(False, False), (True, True), (False, False), (True, True)]
    concurrent_installs = 2
    assert result.printed.count(webrtc.openh264.NOTICE) == concurrent_installs
    assert webrtc.openh264.NOTICE not in result.printed_quietly
    assert result.versions == [webrtc.openh264.VERSION, webrtc.openh264.VERSION]


def test_notice_is_the_text_the_license_requires() -> None:
    assert webrtc.openh264.NOTICE == 'OpenH264 Video Codec provided by Cisco Systems, Inc.'
