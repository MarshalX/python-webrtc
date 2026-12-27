#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The options and events of SFrame transforms, and the senders and receivers they can be set on."""

from __future__ import annotations

import pytest

import webrtc
from tests.helpers.negotiation import exchange_offer_answer
from tests.helpers.typed import mistyped
from tests.sframe.encrypted_call import Pair, new_encryptor, sframe_pair


def test_options_take_only_known_values() -> None:
    from_json = webrtc.SFrameTransformOptions.from_json({'cipherSuite': 'AES_128_CTR_HMAC_SHA256_32'})

    assert webrtc.RTCRtpSFrameEncryptorOptions('AES_128_GCM_SHA256_128').type == webrtc.SFrameType.per_frame
    assert webrtc.SFrameTransformOptions('AES_256_GCM_SHA512_128').cipherSuite == 'AES_256_GCM_SHA512_128'
    assert from_json.cipher_suite == webrtc.SFrameCipherSuite.AES_128_CTR_HMAC_SHA256_32

    with pytest.raises(ValueError, match='AES_512'):
        webrtc.SFrameTransformOptions(mistyped('AES_512'))
    with pytest.raises(ValueError, match='per-byte'):
        webrtc.RTCRtpSFrameEncryptorOptions('AES_128_GCM_SHA256_128', mistyped('per-byte'))
    with pytest.raises(TypeError):
        webrtc.RTCRtpSFrameEncryptor(mistyped({'cipherSuite': 'AES_128_GCM_SHA256_128'}))
    with pytest.raises(webrtc.NotSupportedError):
        webrtc.RTCRtpSFrameEncryptor(webrtc.RTCRtpSFrameEncryptorOptions('AES_128_GCM_SHA256_128', 'per-packet'))


def test_an_error_event_has_the_members_of_its_init() -> None:
    frame = b'\x00'

    event = webrtc.SFrameTransformErrorEvent('error', webrtc.SFrameTransformErrorEventInit('keyID', frame, key_id=5))

    assert event.type == 'error'
    assert event.error_type == webrtc.SFrameTransformErrorEventType.key_id
    assert event.key_id == 5
    assert event.frame is frame


def test_a_sender_takes_only_an_encryptor_and_a_receiver_a_decryptor(pair: Pair) -> None:
    """Like WPT sframe-transform: an encryptor is for a sender, a decryptor for a receiver, each for one."""
    caller, _ = pair
    encryptor, decryptor = sframe_pair()
    encryptor_stream = webrtc.SFrameEncryptorStream(webrtc.SFrameTransformOptions('AES_128_GCM_SHA256_128'))
    audio = caller.add_transceiver('audio')
    video = caller.add_transceiver('video')

    with pytest.raises(TypeError):
        audio.sender.transform = mistyped(decryptor)
    with pytest.raises(TypeError):
        audio.receiver.transform = mistyped(encryptor)
    with pytest.raises(TypeError):
        audio.sender.transform = mistyped(encryptor_stream)

    audio.sender.transform = encryptor
    audio.receiver.transform = decryptor
    with pytest.raises(webrtc.InvalidStateError):
        video.sender.transform = encryptor
    with pytest.raises(webrtc.InvalidStateError):
        video.receiver.transform = decryptor

    audio.sender.transform = encryptor
    audio.receiver.transform = decryptor
    assert audio.sender.transform == encryptor
    assert audio.receiver.transform == decryptor

    audio.sender.transform = None
    audio.receiver.transform = None
    assert audio.sender.transform is None
    assert audio.receiver.transform is None


@pytest.mark.asyncio
async def test_encryptor_of_a_removed_transceiver(pair: Pair) -> None:
    """A removed transceiver's sender still takes an encryptor."""
    caller, callee = pair
    transceiver = caller.add_transceiver('video')
    await exchange_offer_answer(caller, callee)
    transceiver.stop()
    await exchange_offer_answer(caller, callee)
    assert caller.get_transceivers() == []
    encryptor = new_encryptor()

    transceiver.sender.transform = encryptor

    assert transceiver.sender.transform == encryptor
