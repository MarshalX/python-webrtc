#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The raw packetization and the dependency descriptor that SFrame video negotiates."""

from __future__ import annotations

import re

import pytest

import webrtc
from tests.helpers.negotiation import exchange_offer
from tests.sframe.encrypted_call import (
    TWO_BYTE_COUNTER,
    Pair,
    advance,
    encrypted_call,
    new_decryptor,
    new_encryptor,
    read_media,
    sframe_pair,
)
from tests.sframe.keys import KEY

DEPENDENCY_DESCRIPTOR = 'https://aomediacodec.github.io/av1-rtp-spec/#dependency-descriptor-rtp-header-extension'


@pytest.mark.asyncio
async def test_video_without_raw_packetization(pair: Pair) -> None:
    """A decryptor set after the answer has no raw packetization: the dependency descriptor still tells key frames."""
    caller, callee = pair
    encryptor, decryptor = sframe_pair()
    await encryptor.set_encryption_key(KEY, 1)
    advance(encryptor, TWO_BYTE_COUNTER)
    await decryptor.add_decryption_key(KEY, 1)

    _, receiver = await encrypted_call(caller, callee, 'video', encryptor=encryptor, receiver_transform=None)
    receiver.transform = decryptor

    (video,) = media_sections(callee.local_description)
    assert DEPENDENCY_DESCRIPTOR in video
    assert raw_payload_types(video) == set()
    await read_media(receiver.track, 5)


def media_sections(description: webrtc.RTCSessionDescription | None) -> list[str]:
    assert description is not None
    return description.sdp.split('\r\nm=')[1:]


def raw_payload_types(section: str) -> set[str]:
    return set(re.findall(r'^a=packetization:(\d+) raw\r?$', section, re.MULTILINE))


NON_MEDIA_CODECS = {'rtx', 'red', 'ulpfec', 'flexfec-03'}


def media_payload_types(section: str) -> set[str]:
    codecs: list[tuple[str, str]] = re.findall(r'^a=rtpmap:(\d+) ([^/]+)/', section, re.MULTILINE)
    return {payload_type for payload_type, name in codecs if name.lower() not in NON_MEDIA_CODECS}


def assert_raw_packetization(section: str) -> None:
    """Every media payload type of a section is raw, with the dependency descriptor."""
    media = media_payload_types(section)
    assert DEPENDENCY_DESCRIPTOR in section
    assert raw_payload_types(section) == media
    assert media != set()


@pytest.mark.asyncio
async def test_sframe_negotiates_raw_packetization(pair: Pair) -> None:
    """Only SFrame video negotiates raw packetization and the dependency descriptor."""
    caller, callee = pair
    # libwebrtc: a new transceiver copies the header extensions of the first one of its kind, so the plain one is first
    caller.add_transceiver('video')
    caller.add_transceiver('audio').sender.transform = new_encryptor()
    caller.add_transceiver('video', webrtc.RTCRtpTransceiverInit('recvonly')).receiver.transform = new_decryptor()
    caller.add_transceiver('video', webrtc.RTCRtpTransceiverInit('sendonly')).sender.transform = new_encryptor()

    await exchange_offer(caller, callee)
    _, audio, sending, receiving = callee.get_transceivers()
    audio.receiver.transform = new_decryptor()
    sending.sender.transform = new_encryptor()
    receiving.receiver.transform = new_decryptor()
    await callee.set_local_description()
    assert callee.local_description is not None
    await caller.set_remote_description(callee.local_description)

    for description in (caller.local_description, callee.local_description):
        plain_video, sframe_audio, *sframe_video = media_sections(description)
        for section in (plain_video, sframe_audio):
            assert DEPENDENCY_DESCRIPTOR not in section
            assert raw_payload_types(section) == set()
        for section in sframe_video:
            assert_raw_packetization(section)


@pytest.mark.asyncio
async def test_implicit_offer_negotiates_raw_packetization(pc: webrtc.RTCPeerConnection) -> None:
    pc.add_transceiver('video', webrtc.RTCRtpTransceiverInit('sendonly')).sender.transform = new_encryptor()

    await pc.set_local_description()

    assert pc.local_description is not None
    assert pc.local_description.type == webrtc.RTCSdpType.offer
    (video,) = media_sections(pc.local_description)
    assert_raw_packetization(video)
