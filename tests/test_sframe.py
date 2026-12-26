#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""SFrame of WebRTC Encoded Transform: RFC 9605 vectors, the streams, and the transforms of a real connection."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import re
import time
from typing import TYPE_CHECKING, NamedTuple, Union

import pytest

import webrtc
import wrtc
from tests.helpers import (
    QUIET_PERIOD,
    connect,
    exchange_offer,
    exchange_offer_answer,
    mistyped,
    settled_alive,
    undelivered,
    wait_progressing,
    wait_until,
)
from tests.timing import seconds
from webrtc.utils.loops import LoopState

if TYPE_CHECKING:
    from collections.abc import Iterator

    from typing_extensions import Buffer

TIMEOUT = seconds(15)
SUITES = list(webrtc.SFrameCipherSuite)
KEY = bytes(range(16))
OTHER_KEY = bytes(range(1, 17))
QUEUED_ERRORS = 3
MAX_QUEUED_ERRORS = 60
UINT64_MAX = 2**64 - 1
DEPENDENCY_DESCRIPTOR = 'https://aomediacodec.github.io/av1-rtp-spec/#dependency-descriptor-rtp-header-extension'

Frame = Union[webrtc.RTCEncodedVideoFrame, webrtc.RTCEncodedAudioFrame]
Pair = tuple[webrtc.RTCPeerConnection, webrtc.RTCPeerConnection]


class Vector(NamedTuple):
    cipher_suite: int
    sframe_key: str
    sframe_salt: str
    nonce: str
    ct: str


# RFC 9605 Appendix C.4 (suites 1 to 5) and draft-barnes-sframe-iana-256 Appendix A.2 (6 to 8): KID 0x123,
# CTR 0x4567 and the same base key, metadata and plaintext
VECTORS = [
    Vector(
        1,
        '3f7d9a7c83ae8e1c8a11ae695ab59314b367e359fadac7b9c46b2bc6f81f46e16b96f0811868d59402b7e870102720b3',
        '50b29329a04dc0f184ac3168',
        '50b29329a04dc0f184ac740f',
        '9901234567449408b6f490086165b9d6f62b24ae1a59a56486b4ae8ed036b88912e24f11',
    ),
    Vector(
        2,
        'e2ec5c797540310483b16bf6e7a570d2a27d192fe869c7ccd8584a8d9dab91549fbe553f5113461ec6aa83bf3865553e',
        'e68ac8dd3d02fbcd368c5577',
        'e68ac8dd3d02fbcd368c1010',
        '99012345673f31438db4d09434e43afa0f8a2f00867a2be085046a9f5cb4f101d607',
    ),
    Vector(
        3,
        '2c5703089cbb8c583475e4fc461d97d18809df79b6d550f78eb6d50ffa80d89211d57909934f46f5405e38cd583c69fe',
        '38c16e4f5159700c00c7f350',
        '38c16e4f5159700c00c7b637',
        '990123456717fc8af28a5a695afcfc6c8df6358a17e26b2fcb3bae32e443',
    ),
    Vector(
        4,
        'd34f547f4ca4f9a7447006fe7fcbf768',
        '75234edefe07819026751816',
        '75234edefe07819026755d71',
        '9901234567b7412c2513a1b66dbb48841bbaf17f598751176ad847681a69c6d0b091c07018ce4adb34eb',
    ),
    Vector(
        5,
        'd3e27b0d4a5ae9e55df01a70e6d4d28d969b246e2936f4b7a5d9b494da6b9633',
        '84991c167b8cd23c93708ec7',
        '84991c167b8cd23c9370cba0',
        '990123456794f509d36e9beacb0e261d99c7d1e972f1fed787d4049f17ca21353c1cc24d56ceabced279',
    ),
    Vector(
        6,
        '3c343886ec1c79278836863e00fe934c8894460cfa367ebdc4856b0a9268a4f4fb99437876819394ef90b10ee12602d0'
        '23f7128ee50f2314c2cc3cff4c56616d2fe03ad2a254cc2ed29b2a4d3f2534c0dda9e7c391ad1917ea07aa221dd4b224',
        'e082f7ce012ad30c87c49e3f',
        'e082f7ce012ad30c87c4db58',
        '9901234567b369e03ec6467ad505ddc84914115069280c5c797555be6e32cde6ac25bc9e',
    ),
    Vector(
        7,
        '7271d6c6cbccd2e2343d480ebea65718a7bb379eefcf3f8d107c1e2a76e755293a497fd9e4e8291b965161987ef4ef24'
        '983eabb06cb0a392defaab18654780a39c106ffa4a47d4183a6e593cd0c1bcab2b9c6dcf049215845bfb7580c4dea80e',
        '46b4367993a314910d4d9f3d',
        '46b4367993a314910d4dda5a',
        '990123456797cb5644d8831ff8bdc080249990b24b569144cab2a87be22c20d97976',
    ),
    Vector(
        8,
        'afe92c81e0df8c00fab619e0559fe5aeefce1ef77789d4c728af1b1c1f2e3552c405d274415a5291ec075c2d9954c450'
        'fbd36682a4e978494808b703ce78b409f9fec29b91e6e703a75c4131377c80c9d51b8906088092452e2593eb142eea2d',
        'f6de647bac1263524cfb6533',
        'f6de647bac1263524cfb2054',
        '9901234567112a94a288b85b49ffef1d279f2830165c39d76cac8884011c',
    ),
]
VECTOR_KID = 0x123
VECTOR_CTR = 0x4567
VECTOR_BASE_KEY = bytes.fromhex('000102030405060708090a0b0c0d0e0f')
VECTOR_METADATA = bytes.fromhex('4945544620534672616d65205747')
VECTOR_PT = bytes.fromhex('64726166742d696574662d736672616d652d656e63')

# RFC 9605 Appendix C.1, a sample of each size of KID and CTR
HEADERS = [
    (0, 0, '00'),
    (0, 7, '07'),
    (0, 255, '08ff'),
    (0, 256, '090100'),
    (0, 0xFFFFFFFFFFFFFFFF, '0fffffffffffffffff'),
    (1, 0, '10'),
    (1, 65536, '1a010000'),
    (255, 1, '81ff'),
    (255, 72057594037927935, '8effffffffffffffff'),
    (256, 256, '9901000100'),
    (65535, 16777216, '9bffff01000000'),
    (65536, 4294967296, 'ac0100000100000000'),
    (16777215, 0, 'a0ffffff'),
    (4294967296, 1099511627775, 'cc0100000000ffffffffff'),
    (281474976710656, 281474976710655, 'ed01000000000000ffffffffffff'),
    (72057594037927936, 72057594037927936, 'ff01000000000000000100000000000000'),
    (0xFFFFFFFFFFFFFFFF, 0xFFFFFFFFFFFFFFFF, 'ffffffffffffffffffffffffffffffffff'),
]


@pytest.mark.parametrize('vector', VECTORS, ids=[f'suite-{v.cipher_suite}' for v in VECTORS])
def test_rfc_vectors(vector: Vector) -> None:
    suite = vector.cipher_suite
    expected_ciphertext = bytes.fromhex(vector.ct)
    tampered = bytearray(expected_ciphertext)
    tampered[-1] ^= 1

    key, salt = wrtc._sframeDerive(suite, VECTOR_BASE_KEY, VECTOR_KID)
    # nonce = salt XOR CTR
    nonce = bytes(a ^ b for a, b in zip(salt, VECTOR_CTR.to_bytes(12, 'big')))
    ciphertext = wrtc._sframeEncrypt(suite, VECTOR_BASE_KEY, VECTOR_KID, VECTOR_CTR, VECTOR_METADATA, VECTOR_PT)

    assert key.hex() == vector.sframe_key
    assert salt.hex() == vector.sframe_salt
    assert nonce.hex() == vector.nonce
    assert ciphertext.hex() == vector.ct
    assert wrtc._sframeDecrypt(suite, VECTOR_BASE_KEY, VECTOR_METADATA, expected_ciphertext) == VECTOR_PT
    assert wrtc._sframeDecrypt(suite, VECTOR_BASE_KEY, b'', expected_ciphertext) is None
    assert wrtc._sframeDecrypt(suite, VECTOR_BASE_KEY, VECTOR_METADATA, tampered) is None


def parsed_header(ciphertext: Buffer) -> tuple[int, int, int]:
    """The key id, the counter and the size of the SFrame header of a ciphertext."""
    header = wrtc._sframeParseHeader(ciphertext)
    assert header is not None
    return header


@pytest.mark.parametrize(('kid', 'ctr', 'encoded'), HEADERS)
def test_rfc_headers(kid: int, ctr: int, encoded: str) -> None:
    assert wrtc._sframeHeader(kid, ctr).hex() == encoded
    assert wrtc._sframeParseHeader(bytes.fromhex(encoded) + b'payload') == (kid, ctr, len(encoded) // 2)


def test_truncated_headers() -> None:
    assert wrtc._sframeParseHeader(b'') is None
    assert wrtc._sframeParseHeader(bytes.fromhex('9901')) is None
    assert wrtc._sframeParseHeader(bytes.fromhex('0f01')) is None


def test_malformed_ciphertexts_dont_decrypt() -> None:
    """No header, or a header without room for the tag, decrypts to nothing."""
    ciphertext = wrtc._sframeEncrypt(1, VECTOR_BASE_KEY, VECTOR_KID, VECTOR_CTR, b'', b'')
    _, _, header_size = parsed_header(ciphertext)

    assert wrtc._sframeDecrypt(1, VECTOR_BASE_KEY, b'', ciphertext) == b''
    assert wrtc._sframeDecrypt(1, VECTOR_BASE_KEY, b'', ciphertext[:-1]) is None
    assert wrtc._sframeDecrypt(1, VECTOR_BASE_KEY, b'', ciphertext[:header_size]) is None
    assert wrtc._sframeDecrypt(1, VECTOR_BASE_KEY, b'', b'') is None


@pytest.mark.parametrize('cipher_suite', [0, 9])
def test_unknown_cipher_suites(cipher_suite: int) -> None:
    """Only the suites of the RFC derive keys."""
    with pytest.raises(ValueError, match='Unknown SFrame cipher suite'):
        wrtc._sframeDerive(cipher_suite, VECTOR_BASE_KEY, VECTOR_KID)


def test_the_suites_are_numbered_like_rfc() -> None:
    names = [suite.value for suite in webrtc.SFrameCipherSuite]

    assert names == [
        'AES_128_CTR_HMAC_SHA256_80',
        'AES_128_CTR_HMAC_SHA256_64',
        'AES_128_CTR_HMAC_SHA256_32',
        'AES_128_GCM_SHA256_128',
        'AES_256_GCM_SHA512_128',
        'AES_256_CTR_HMAC_SHA512_80',
        'AES_256_CTR_HMAC_SHA512_64',
        'AES_256_CTR_HMAC_SHA512_32',
    ]


class Errors:
    """Records the error events of a decryptor."""

    def __init__(self, target: webrtc.RTCRtpSFrameDecryptor | webrtc.SFrameDecryptorStream) -> None:
        self.events: list[webrtc.SFrameTransformErrorEvent] = []
        self._waiters: list[asyncio.Future[None]] = []
        target.on('error', self._on_error)

    def _on_error(self, event: webrtc.SFrameTransformErrorEvent) -> None:
        self.events.append(event)
        for waiter in self._waiters:
            if not waiter.done():
                waiter.set_result(None)

    async def wait(self) -> webrtc.SFrameTransformErrorEvent:
        if len(self.events) == 0:
            waiter = asyncio.get_running_loop().create_future()
            self._waiters.append(waiter)
            await asyncio.wait_for(waiter, TIMEOUT)
        return self.events[-1]

    async def wait_for(self, error_type: webrtc.SFrameTransformErrorEventType, key_id: int) -> None:
        """Waits for an error of a type and key id, as errors of frames sent before a key change may come first."""

        def arrived() -> bool:
            return any(event.error_type == error_type and event.key_id == key_id for event in self.events)

        await wait_until(arrived, f'a {error_type.value} error of key {key_id}', TIMEOUT)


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
async def test_streams_round_trip(suite: webrtc.SFrameCipherSuite) -> None:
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
    # a pending read relieves the backpressure of the readable side
    read = asyncio.ensure_future(stream.readable.get_reader().read())

    with pytest.raises(TypeError):
        await writer.write(mistyped({}))
    with pytest.raises(TypeError):
        await writer.closed
    with pytest.raises(TypeError):
        await read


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
async def test_decryptor_stream_errors() -> None:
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
async def test_decryptor_stream_keys() -> None:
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
async def test_key_validation() -> None:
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

    # any length: the base key of RFC 9605 is the input of HKDF
    await encryptor.set_encryption_key(b'', 1)
    await encryptor.set_encryption_key(bytes(100), 1)


def test_options() -> None:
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


def test_error_event() -> None:
    frame = b'\x00'

    event = webrtc.SFrameTransformErrorEvent('error', webrtc.SFrameTransformErrorEventInit('keyID', frame, key_id=5))

    assert event.type == 'error'
    assert event.error_type == webrtc.SFrameTransformErrorEventType.key_id
    assert event.key_id == 5
    assert event.frame is frame


@pytest.fixture
def pair() -> Iterator[Pair]:
    caller = webrtc.RTCPeerConnection()
    callee = webrtc.RTCPeerConnection()
    yield caller, callee
    caller.close()
    callee.close()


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
    # audio playout conceals missing packets, so decoded audio doesn't mean frames arrived yet
    await wait_until(lambda: len(inspector.counters()) >= 5, 'five frames', TIMEOUT)

    assert all(key_id == 9 for key_id in inspector.key_ids())
    # retransmitted packets may assemble a received frame again, out of order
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
async def test_decryption_errors(pair: Pair) -> None:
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


def queued(mailbox: wrtc.Mailbox, count: int) -> bool:
    """Whether a mailbox holds count records within the timeout, waiting without a loop."""
    deadline = time.monotonic() + TIMEOUT
    while len(mailbox) < count and time.monotonic() < deadline:
        time.sleep(0.05)
    return len(mailbox) >= count


def alive_encoded_frames() -> int:
    """The native encoded frames alive, once releases on helper threads are done."""
    alive, _ = settled_alive()
    return alive['RTCEncodedFrame']


async def failing_call(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, kind: str = 'video'
) -> wrtc.Mailbox:
    """Connects with the wrong decryption key, and returns the mailbox of the loop once an error arrives."""
    encryptor, decryptor = sframe_pair()
    await encryptor.set_encryption_key(KEY, 1)
    await decryptor.add_decryption_key(OTHER_KEY, 1)
    failed = asyncio.get_running_loop().create_future()

    # keeps no event, so only the queued records hold frames
    def on_error(_event: webrtc.SFrameTransformErrorEvent) -> None:
        if not failed.done():
            failed.set_result(None)

    decryptor.on('error', on_error)
    await encrypted_call(caller, callee, kind, encryptor=encryptor, receiver_transform=decryptor)
    await asyncio.wait_for(failed, TIMEOUT)
    return LoopState.of(asyncio.get_running_loop()).mailbox


@pytest.mark.asyncio
async def test_errors_waiting_for_a_blocked_loop_are_limited(pair: Pair) -> None:
    mailbox = await failing_call(*pair, 'audio')

    def block_until_full() -> int:
        """Holds the loop until the errors reach the limit and half a second longer, 25 packets."""
        assert queued(mailbox, MAX_QUEUED_ERRORS)
        time.sleep(0.5)
        _ = gc.collect()
        return wrtc._testing.alive_counts()['RTCEncodedFrame']

    one_taken_by_the_loop = 1
    expected = {MAX_QUEUED_ERRORS, MAX_QUEUED_ERRORS + one_taken_by_the_loop}
    assert block_until_full() in expected
    await wait_until(lambda: len(mailbox) == 0, 'the errors to be handled')
    assert block_until_full() in expected


def test_error_frames_of_a_closed_loop_are_released_with_its_mailbox() -> None:
    """Errors queued for a closed loop drop their frames on the thread releasing it, while the Dispatcher is held."""
    baseline = alive_encoded_frames()
    caller = webrtc.RTCPeerConnection()
    callee = webrtc.RTCPeerConnection()
    loop = asyncio.new_event_loop()

    try:
        try:
            mailbox = loop.run_until_complete(failing_call(caller, callee))
            # the loop doesn't run any more, so errors queue in its mailbox
            assert queued(mailbox, QUEUED_ERRORS)
        finally:
            caller.close()
            callee.close()
        assert alive_encoded_frames() > baseline

        with undelivered():
            loop.close()
            # a collection releases the closed loop's state, which closes its mailbox
            gc.collect()
            assert mailbox.closed
            assert wrtc._testing.alive_counts()['RTCEncodedFrame'] == baseline
    finally:
        loop.close()


def counter_of(frame: Frame) -> int:
    _, counter, _ = parsed_header(frame.data)
    return counter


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
async def test_video_without_raw_packetization(pair: Pair) -> None:
    """Without raw packetization, the dependency descriptor still tells key frames."""
    caller, callee = pair
    encryptor, decryptor = sframe_pair()
    await encryptor.set_encryption_key(KEY, 1)
    advance(encryptor, TWO_BYTE_COUNTER)
    await decryptor.add_decryption_key(KEY, 1)

    _, receiver = await encrypted_call(caller, callee, 'video', encryptor=encryptor, receiver_transform=None)
    # set after the answer, so it has no raw packetization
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
    # plain video goes first, as libwebrtc gives later transceivers the header extensions enabled before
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


@pytest.mark.asyncio
async def test_key_rotation(pair: Pair) -> None:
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

    # only frames sent before the key change may fail, with the key removed
    assert all(event.error_type == key_id_error and event.key_id == 1 for event in errors.events)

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


def test_transform_attribute_types(pair: Pair) -> None:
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


def released_to(baseline: int) -> bool:
    """Whether the native SFrame transforms are back to the baseline, polled without blocking the loop."""
    gc.collect()
    return wrtc._alive()['SFrameTransform'] <= baseline


def alive_transforms() -> int:
    """The native SFrame transforms alive, once releases on helper threads are done."""
    alive, _ = settled_alive()
    return alive['SFrameTransform']


@pytest.mark.asyncio
async def test_closing_releases_transforms() -> None:
    baseline = alive_transforms()

    async def session() -> None:
        caller = webrtc.RTCPeerConnection()
        callee = webrtc.RTCPeerConnection()
        encryptor, decryptor = sframe_pair()
        await encryptor.set_encryption_key(KEY, 1)
        await decryptor.add_decryption_key(OTHER_KEY, 1)
        errors = Errors(decryptor)

        await encrypted_call(caller, callee, 'video', encryptor=encryptor, receiver_transform=decryptor)
        await errors.wait()
        # the right key stops the errors, which every frame makes
        await decryptor.add_decryption_key(KEY, 1)
        stream = webrtc.SFrameDecryptorStream(webrtc.SFrameTransformOptions('AES_128_GCM_SHA256_128'))
        Errors(stream)
        caller.close()
        callee.close()

    await session()
    await wait_progressing(
        lambda: -wrtc._alive()['SFrameTransform'],
        lambda: released_to(baseline),
        'the transforms released',
        stall=TIMEOUT,
    )
