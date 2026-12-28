#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""SFrameEncryptorStream and SFrameDecryptorStream, without a connection."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

import webrtc
import wrtc
from tests.helpers.typed import mistyped
from tests.helpers.waiting import QUIET_PERIOD
from tests.sframe.encrypted_call import TIMEOUT
from tests.sframe.error_events import Errors
from tests.sframe.headers import parsed_header
from tests.sframe.keys import KEY, OTHER_KEY, UINT64_MAX
from webrtc.interfaces import sframe_transform

if TYPE_CHECKING:
    from typing_extensions import Buffer

SUITES = list(webrtc.SFrameCipherSuite)


def options(suite: webrtc.SFrameCipherSuite) -> webrtc.SFrameTransformOptions:
    return webrtc.SFrameTransformOptions(suite)


async def through(stream: webrtc.SFrameEncryptorStream | webrtc.SFrameDecryptorStream, chunk: Buffer) -> object:
    """Writes a chunk and reads what comes out."""
    writer = stream.writable.get_writer()
    reader = stream.readable.get_reader()
    try:
        written = writer.write(chunk)
        result = await asyncio.wait_for(reader.read(), TIMEOUT)
        await written
        return result.value
    finally:
        writer.release_lock()
        reader.release_lock()


@pytest.mark.asyncio
@pytest.mark.parametrize('suite', SUITES)
async def test_chunks_encrypt_and_decrypt_to_themselves(suite: webrtc.SFrameCipherSuite) -> None:
    encryptor = webrtc.SFrameEncryptorStream(options(suite))
    decryptor = webrtc.SFrameDecryptorStream(options(suite))
    await encryptor.set_encryption_key(KEY, 300)
    await decryptor.add_decryption_key(KEY, 300)
    errors = Errors(decryptor)

    plaintexts = [b'', b'x', bytes(range(256)) * 40]

    for counter, plaintext in enumerate(plaintexts):
        ciphertext = await through(encryptor, plaintext)
        assert isinstance(ciphertext, bytes)
        key_id, header_counter, header_size = parsed_header(ciphertext)
        assert (key_id, header_counter) == (300, counter)
        if len(plaintext) > 0:
            assert ciphertext[header_size : header_size + len(plaintext)] != plaintext
        assert await through(decryptor, ciphertext) == plaintext

    assert errors.events == []


@pytest.mark.asyncio
async def test_streams_take_any_buffer() -> None:
    """Like WPT sframe-transform-buffer-source: views of the same bytes encrypt the same."""
    results: list[object] = []
    data = bytes(range(10))
    padded = bytearray(11)
    padded[1:] = data

    for chunk in (data, bytearray(data), memoryview(padded)[1:]):
        stream = webrtc.SFrameEncryptorStream(options(webrtc.SFrameCipherSuite.AES_128_CTR_HMAC_SHA256_80))
        await stream.set_encryption_key(KEY, 0)
        results.append(await through(stream, chunk))

    assert results[0] == results[1] == results[2]


@pytest.mark.asyncio
async def test_stream_errors_on_other_chunks() -> None:
    stream = webrtc.SFrameDecryptorStream(options(webrtc.SFrameCipherSuite.AES_128_GCM_SHA256_128))
    writer = stream.writable.get_writer()
    read_relieving_the_backpressure = asyncio.ensure_future(stream.readable.get_reader().read())

    with pytest.raises(TypeError):
        await writer.write(mistyped({}))
    with pytest.raises(TypeError):
        await writer.closed
    with pytest.raises(TypeError):
        await read_relieving_the_backpressure


@pytest.mark.asyncio
async def test_encryptor_stream_without_a_key_drops() -> None:
    stream = webrtc.SFrameEncryptorStream(options(webrtc.SFrameCipherSuite.AES_128_GCM_SHA256_128))

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(through(stream, b'clear'), QUIET_PERIOD)


@pytest.mark.asyncio
async def test_encryptor_never_reuses_a_counter() -> None:
    """No encryption once the last counter is used (RFC 9605 9.4)."""
    stream = webrtc.SFrameEncryptorStream(options(webrtc.SFrameCipherSuite.AES_128_GCM_SHA256_128))
    await stream.set_encryption_key(KEY, 0)
    wrtc._testing.sframe_skip_counters(stream._native_obj, UINT64_MAX)

    ciphertext = await through(stream, b'last')

    assert isinstance(ciphertext, bytes)
    key_id, counter, _ = parsed_header(ciphertext)
    assert (key_id, counter) == (0, UINT64_MAX)
    assert stream._native_obj.encrypt(b'more') is None

    await stream.set_encryption_key(OTHER_KEY, 1)

    assert stream._native_obj.encrypt(b'more') is None


class Probe:
    """Writes to a decryptor stream with a read pending, which relieves backpressure and only plaintext fulfills."""

    def __init__(self, decryptor: webrtc.SFrameDecryptorStream) -> None:
        self.errors = Errors(decryptor)
        self.writer = decryptor.writable.get_writer()
        self.reader = decryptor.readable.get_reader()
        self.read = asyncio.ensure_future(self.reader.read())

    async def error_of(self, chunk: bytes) -> webrtc.SFrameTransformErrorEvent:
        self.errors.events.clear()
        await self.writer.write(chunk)
        return await self.errors.wait()

    async def plaintext_of(self, chunk: bytes) -> object:
        await self.writer.write(chunk)
        result = await asyncio.wait_for(self.read, TIMEOUT)
        self.read = asyncio.ensure_future(self.reader.read())
        return result.value


async def sealed(suite: webrtc.SFrameCipherSuite, key_id: int, plaintext: bytes) -> bytes:
    encryptor = webrtc.SFrameEncryptorStream(options(suite))
    await encryptor.set_encryption_key(KEY, key_id)
    ciphertext = await through(encryptor, plaintext)
    assert isinstance(ciphertext, bytes)
    return ciphertext


@pytest.mark.asyncio
async def test_a_decryptor_tells_a_missing_key_a_wrong_key_and_a_broken_header_apart() -> None:
    suite = webrtc.SFrameCipherSuite.AES_128_CTR_HMAC_SHA256_32
    ciphertext = await sealed(suite, 7, b'secret')
    decryptor = webrtc.SFrameDecryptorStream(options(suite))
    probe = Probe(decryptor)

    event = await probe.error_of(ciphertext)
    assert event.error_type == webrtc.SFrameTransformErrorEventType.key_id
    assert event.errorType == 'keyID'
    assert event.key_id == 7
    assert event.keyID == 7
    assert event.frame == ciphertext
    assert event.target == decryptor

    await decryptor.add_decryption_key(OTHER_KEY, 7)
    event = await probe.error_of(ciphertext)
    assert event.error_type == webrtc.SFrameTransformErrorEventType.authentication
    assert event.key_id is None

    for chunk in (b'', bytes.fromhex('9901'), ciphertext[:4]):
        event = await probe.error_of(chunk)
        assert event.error_type == webrtc.SFrameTransformErrorEventType.syntax

    assert not probe.read.done()
    probe.read.cancel()


@pytest.mark.asyncio
async def test_decryptor_stream_errors_fire_after_the_transform(monkeypatch: pytest.MonkeyPatch) -> None:
    """The error event has a task of its own, so its handler doesn't run inside the transform of the chunk."""
    order: list[str] = []
    transform = sframe_transform._FrameTransformer.transform

    def transform_then_record(
        self: sframe_transform._FrameTransformer,
        chunk: object,
        controller: webrtc.TransformStreamDefaultController[sframe_transform.SFrameInput, sframe_transform.SFrameChunk],
    ) -> None:
        transform(self, chunk, controller)
        order.append('transformed')

    monkeypatch.setattr(sframe_transform._FrameTransformer, 'transform', transform_then_record)
    decryptor = webrtc.SFrameDecryptorStream(options(webrtc.SFrameCipherSuite.AES_128_GCM_SHA256_128))
    decryptor.on('error', lambda _: order.append('error'))
    probe = Probe(decryptor)

    _ = await probe.error_of(b'malformed')

    assert order == ['transformed', 'error']
    probe.read.cancel()


@pytest.mark.asyncio
async def test_a_decryptor_uses_its_keys_as_they_are_replaced_and_removed() -> None:
    suite = webrtc.SFrameCipherSuite.AES_256_GCM_SHA512_128
    ciphertext = await sealed(suite, UINT64_MAX, b'secret')
    decryptor = webrtc.SFrameDecryptorStream(options(suite))
    probe = Probe(decryptor)

    await decryptor.add_decryption_key(OTHER_KEY, UINT64_MAX)
    event = await probe.error_of(ciphertext)
    assert event.error_type == webrtc.SFrameTransformErrorEventType.authentication

    await decryptor.add_decryption_key(KEY, UINT64_MAX)
    assert await probe.plaintext_of(ciphertext) == b'secret'

    await decryptor.remove_decryption_key(UINT64_MAX)
    event = await probe.error_of(ciphertext)
    assert event.error_type == webrtc.SFrameTransformErrorEventType.key_id
    assert event.key_id == UINT64_MAX

    probe.read.cancel()


@pytest.mark.asyncio
async def test_keys_are_bytes_and_their_ids_64_bit_integers() -> None:
    encryptor = webrtc.SFrameEncryptorStream(options(webrtc.SFrameCipherSuite.AES_128_GCM_SHA256_128))
    decryptor = webrtc.RTCRtpSFrameDecryptor(options(webrtc.SFrameCipherSuite.AES_128_GCM_SHA256_128))

    for key_id in (0, 1, UINT64_MAX):
        await encryptor.setEncryptionKey(KEY, key_id)
        await decryptor.addDecryptionKey(KEY, key_id)
        await decryptor.removeDecryptionKey(key_id)

    for key_id in (-1, UINT64_MAX + 1):
        with pytest.raises(webrtc.InvalidRangeError, match='Not a 64 bits integer'):
            await encryptor.set_encryption_key(KEY, key_id)
        with pytest.raises(webrtc.InvalidRangeError):
            await decryptor.add_decryption_key(KEY, key_id)
        with pytest.raises(webrtc.InvalidRangeError):
            await decryptor.remove_decryption_key(key_id)

    for key_id in ('1', 1.0, True, None):
        with pytest.raises(TypeError):
            await encryptor.set_encryption_key(KEY, mistyped(key_id))
        with pytest.raises(TypeError):
            await decryptor.remove_decryption_key(mistyped(key_id))

    for key in ('key', 1, None):
        with pytest.raises(TypeError):
            await encryptor.set_encryption_key(mistyped(key), 1)
        with pytest.raises(TypeError):
            await decryptor.add_decryption_key(mistyped(key), 1)

    for key_of_any_length in (b'', bytes(100)):
        await encryptor.set_encryption_key(key_of_any_length, 1)
