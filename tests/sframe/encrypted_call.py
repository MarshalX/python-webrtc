#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Calls whose media goes through SFrame transforms."""

from __future__ import annotations

import asyncio

import pytest

import webrtc
from tests.helpers.negotiation import connect
from tests.helpers.timing import seconds

TIMEOUT = seconds(15)
Pair = tuple[webrtc.RTCPeerConnection, webrtc.RTCPeerConnection]


async def local_track(kind: str) -> webrtc.MediaStreamTrack:
    stream = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(**{kind: True}))
    return stream.get_tracks()[0]


async def encrypted_call(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    media: str,
    *,
    encryptor: webrtc.RTCRtpSFrameEncryptor,
    receiver_transform: webrtc.RTCRtpSFrameDecryptor | webrtc.RTCRtpScriptTransform | None,
) -> tuple[webrtc.RTCRtpSender, webrtc.RTCRtpReceiver]:
    """Sends a track of a kind or a video MIME type, with transforms set before negotiation, and connects."""
    kind = media.partition('/')[0]
    transceiver = caller.add_transceiver(await local_track(kind))
    if media != kind:
        transceiver.set_codec_preferences([video_codec(media)])
    sender = transceiver.sender
    sender.transform = encryptor

    receivers: list[webrtc.RTCRtpReceiver] = []

    def on_track(event: webrtc.RTCTrackEvent) -> None:
        receivers.append(event.receiver)
        if receiver_transform is not None:
            event.receiver.transform = receiver_transform

    callee.on('track', on_track)
    await connect(caller, callee)

    assert len(receivers) == 1
    return sender, receivers[0]


async def read_media(track: webrtc.MediaStreamTrack, count: int) -> list[object]:
    """Reads decoded frames (or audio data) of a remote track."""
    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track, max_buffer_size=10))
    reader = processor.readable.get_reader()
    chunks: list[object] = []

    try:
        while len(chunks) < count:
            chunk = (await asyncio.wait_for(reader.read(), TIMEOUT)).value
            assert isinstance(chunk, (webrtc.VideoFrame, webrtc.AudioData))
            chunks.append(chunk)
            chunk.close()
    finally:
        await reader.cancel()
    return chunks


DEFAULT_SUITE = webrtc.SFrameCipherSuite.AES_128_GCM_SHA256_128


def new_encryptor(suite: webrtc.SFrameCipherSuite = DEFAULT_SUITE) -> webrtc.RTCRtpSFrameEncryptor:
    return webrtc.RTCRtpSFrameEncryptor(webrtc.RTCRtpSFrameEncryptorOptions(suite))


def new_decryptor(suite: webrtc.SFrameCipherSuite = DEFAULT_SUITE) -> webrtc.RTCRtpSFrameDecryptor:
    return webrtc.RTCRtpSFrameDecryptor(webrtc.SFrameTransformOptions(suite))


def sframe_pair(
    suite: webrtc.SFrameCipherSuite = DEFAULT_SUITE,
) -> tuple[webrtc.RTCRtpSFrameEncryptor, webrtc.RTCRtpSFrameDecryptor]:
    return new_encryptor(suite), new_decryptor(suite)


def video_codec(mime_type: str) -> webrtc.RTCRtpCodec:
    """The codec of a MIME type both sent and received here, or a skip."""
    sent = webrtc.RTCRtpSender.get_capabilities('video')
    received = webrtc.RTCRtpReceiver.get_capabilities('video')
    assert sent is not None
    assert received is not None

    for codec in sent.codecs:
        if codec.mime_type == mime_type and any(codec == c for c in received.codecs):
            return codec
    pytest.skip(f'{mime_type} is not available here')


TWO_BYTE_COUNTER = 256


def advance(encryptor: webrtc.RTCRtpSFrameEncryptor, frames: int) -> None:
    """Moves the frame counter on by encrypting outside the call."""
    for _ in range(frames):
        assert encryptor._native_obj.encrypt(b'\0') is not None
