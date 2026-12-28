#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Media encrypted and decrypted by the transforms of a real connection."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Union

import pytest

import webrtc
from tests.helpers.waiting import block_until_queued, delivered, wait_until
from tests.sframe.encrypted_call import (
    TIMEOUT,
    TWO_BYTE_COUNTER,
    Pair,
    advance,
    encrypted_call,
    new_encryptor,
    read_media,
    sframe_pair,
)
from tests.sframe.error_events import Errors
from tests.sframe.headers import parsed_header
from tests.sframe.keys import KEY, OTHER_KEY, UINT64_MAX

Frame = Union[webrtc.RTCEncodedVideoFrame, webrtc.RTCEncodedAudioFrame]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('kind', 'suite'),
    [
        ('video', webrtc.SFrameCipherSuite.AES_128_CTR_HMAC_SHA256_80),
        ('video', webrtc.SFrameCipherSuite.AES_256_GCM_SHA512_128),
        ('audio', webrtc.SFrameCipherSuite.AES_128_GCM_SHA256_128),
        ('audio', webrtc.SFrameCipherSuite.AES_256_CTR_HMAC_SHA512_32),
    ],
)
async def test_media_flows_encrypted(pair: Pair, kind: str, suite: webrtc.SFrameCipherSuite) -> None:
    caller, callee = pair
    encryptor, decryptor = sframe_pair(suite)
    await encryptor.set_encryption_key(KEY, 1)
    await decryptor.add_decryption_key(KEY, 1)
    errors = Errors(decryptor)

    sender, receiver = await encrypted_call(caller, callee, kind, encryptor=encryptor, receiver_transform=decryptor)

    assert sender.transform == encryptor
    assert isinstance(sender.transform, webrtc.RTCRtpSFrameEncryptor)
    assert receiver.transform == decryptor
    assert isinstance(receiver.transform, webrtc.RTCRtpSFrameDecryptor)

    await read_media(receiver.track, 20)

    assert errors.events == []


class Inspector:
    """A receiver worker reading the SFrame frames on the wire, and decrypting them with a decryptor stream."""

    def __init__(self, suite: webrtc.SFrameCipherSuite) -> None:
        self.decryptor = webrtc.SFrameDecryptorStream(webrtc.SFrameTransformOptions(suite))
        self.headers: list[tuple[int, int, int]] = []
        self.done: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def key_ids(self) -> set[int]:
        return {key_id for key_id, _, _ in self.headers}

    def counters(self) -> set[int]:
        return {counter for _, counter, _ in self.headers}

    def record(self, frame: Frame, controller: webrtc.TransformStreamDefaultController[Frame, Frame]) -> None:
        self.headers.append(parsed_header(frame.data))
        controller.enqueue(frame)

    async def __call__(self, event: webrtc.RTCTransformEvent) -> None:
        transformer = event.transformer
        inspect: webrtc.TransformStream[Frame, Frame] = webrtc.TransformStream({'transform': self.record})
        with contextlib.suppress(Exception):
            decrypted = transformer.readable.pipe_through(inspect).pipe_through(self.decryptor)
            await decrypted.pipe_to(transformer.writable)
        self.done.set_result(None)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['video', 'audio'])
async def test_frames_are_encrypted_on_the_wire(pair: Pair, kind: str) -> None:
    """Like WPT sframe-transform-in-worker: the receiver decrypts with a stream in its script transform."""
    caller, callee = pair
    suite = webrtc.SFrameCipherSuite.AES_128_CTR_HMAC_SHA256_64
    encryptor = new_encryptor(suite)
    await encryptor.set_encryption_key(KEY, 9)
    inspector = Inspector(suite)
    await inspector.decryptor.add_decryption_key(KEY, 9)
    errors = Errors(inspector.decryptor)
    script_transform = webrtc.RTCRtpScriptTransform(inspector)

    _, receiver = await encrypted_call(caller, callee, kind, encryptor=encryptor, receiver_transform=script_transform)
    await read_media(receiver.track, 10)
    await wait_until(lambda: len(inspector.counters()) >= 5, 'five distinct frames', TIMEOUT)

    # libwebrtc: repeated video packets may assemble a frame again, so counters may repeat and go back
    assert all(key_id == 9 for key_id in inspector.key_ids())
    assert len(inspector.counters()) >= 5
    assert errors.events == []


@pytest.mark.asyncio
async def test_frames_dont_decode_without_a_decryptor(pair: Pair) -> None:
    caller, callee = pair
    encryptor = new_encryptor()
    await encryptor.set_encryption_key(KEY, 1)
    _, receiver = await encrypted_call(caller, callee, 'video', encryptor=encryptor, receiver_transform=None)

    async def inbound() -> webrtc.RTCInboundRtpStreamStats | None:
        report = await receiver.get_stats()
        return next((stats for stats in report.values() if isinstance(stats, webrtc.RTCInboundRtpStreamStats)), None)

    async def frames_received() -> bool:
        stats = await inbound()
        return stats is not None and stats.frames_received is not None and stats.frames_received >= 5

    await wait_until(frames_received, 'five frames', TIMEOUT)

    stats = await inbound()
    assert stats is not None
    assert stats.frames_decoded in {None, 0}


@pytest.mark.asyncio
async def test_a_wrong_or_missing_key_fires_an_error_until_the_key_is_added(pair: Pair) -> None:
    caller, callee = pair
    encryptor, decryptor = sframe_pair()
    await encryptor.set_encryption_key(KEY, 1)
    await decryptor.add_decryption_key(OTHER_KEY, 1)
    errors = Errors(decryptor)

    sender, receiver = await encrypted_call(caller, callee, 'video', encryptor=encryptor, receiver_transform=decryptor)
    event = await errors.wait()

    assert event.error_type == webrtc.SFrameTransformErrorEventType.authentication
    assert event.key_id is None
    assert isinstance(event.frame, webrtc.RTCEncodedVideoFrame)
    assert event.frame.get_metadata().synchronization_source is not None
    assert event.target == decryptor

    await encryptor.set_encryption_key(KEY, UINT64_MAX)
    await errors.wait_for(webrtc.SFrameTransformErrorEventType.key_id, UINT64_MAX)

    await decryptor.add_decryption_key(KEY, UINT64_MAX)
    await read_media(receiver.track, 5)

    assert sender.transform == encryptor


@pytest.mark.asyncio
async def test_removed_decryptor_fires_no_queued_errors(pair: Pair) -> None:
    """The errors waiting in the mailbox of the loop don't reach the handlers once the transform is removed."""
    encryptor, decryptor = sframe_pair()
    await encryptor.set_encryption_key(KEY, 1)
    await decryptor.add_decryption_key(OTHER_KEY, 1)
    errors: list[webrtc.SFrameTransformErrorEvent] = []
    decryptor.on('error', errors.append)
    _, receiver = await encrypted_call(*pair, 'audio', encryptor=encryptor, receiver_transform=decryptor)
    await wait_until(lambda: len(errors) > 0, 'an error')

    block_until_queued(3)
    fired_before = len(errors)
    receiver.transform = None
    await delivered()

    assert len(errors) == fired_before


def counter_of(frame: Frame) -> int:
    _, counter, _ = parsed_header(frame.data)
    return counter


@pytest.mark.asyncio
@pytest.mark.parametrize('mime_type', ['video/VP8', 'video/VP9', 'video/AV1', 'video/H264'])
@pytest.mark.parametrize('counter', [0, TWO_BYTE_COUNTER], ids=['one-byte-counter', 'two-byte-counter'])
async def test_video_recovers_once_decrypted(pair: Pair, mime_type: str, counter: int) -> None:
    """A receiver that decrypted nothing yet decodes once it gets the key."""
    caller, callee = pair
    encryptor, decryptor = sframe_pair()
    await encryptor.set_encryption_key(KEY, 1)
    advance(encryptor, counter)
    await decryptor.add_decryption_key(OTHER_KEY, 1)
    errors = Errors(decryptor)

    _, receiver = await encrypted_call(caller, callee, mime_type, encryptor=encryptor, receiver_transform=decryptor)
    frame = (await errors.wait()).frame

    assert isinstance(frame, webrtc.RTCEncodedVideoFrame)
    assert counter_of(frame) >= counter

    await decryptor.add_decryption_key(KEY, 1)
    await read_media(receiver.track, 5)


@pytest.mark.asyncio
async def test_media_flows_on_when_the_key_changes(pair: Pair) -> None:
    caller, callee = pair
    encryptor, decryptor = sframe_pair(webrtc.SFrameCipherSuite.AES_128_CTR_HMAC_SHA256_80)
    await encryptor.set_encryption_key(KEY, 1)
    await decryptor.add_decryption_key(KEY, 1)
    await decryptor.add_decryption_key(OTHER_KEY, 2)
    errors = Errors(decryptor)
    _, receiver = await encrypted_call(caller, callee, 'audio', encryptor=encryptor, receiver_transform=decryptor)
    await read_media(receiver.track, 10)
    key_id_error = webrtc.SFrameTransformErrorEventType.key_id

    await encryptor.set_encryption_key(OTHER_KEY, 2)
    await decryptor.remove_decryption_key(1)
    await read_media(receiver.track, 10)

    only_frames_sent_before_the_key_change_failed = all(
        event.error_type == key_id_error and event.key_id == 1 for event in errors.events
    )
    assert only_frames_sent_before_the_key_change_failed

    await decryptor.remove_decryption_key(2)
    await errors.wait_for(key_id_error, 2)

    assert all(isinstance(event.frame, webrtc.RTCEncodedAudioFrame) for event in errors.events)


@pytest.mark.asyncio
async def test_encryptor_without_a_key_sends_nothing(pair: Pair) -> None:
    caller, callee = pair
    encryptor, decryptor = sframe_pair()
    await decryptor.add_decryption_key(KEY, 0)
    errors = Errors(decryptor)

    _, receiver = await encrypted_call(caller, callee, 'audio', encryptor=encryptor, receiver_transform=decryptor)
    await asyncio.sleep(1)

    assert errors.events == []
    assert receiver.track.muted

    await encryptor.set_encryption_key(KEY, 0)
    await read_media(receiver.track, 5)
