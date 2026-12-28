#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Keys, headers and ciphertexts of RFC 9605, against its test vectors."""

from __future__ import annotations

from typing import NamedTuple

import pytest

import webrtc
import wrtc
from tests.sframe.headers import parsed_header


class Vector(NamedTuple):
    cipher_suite: int
    sframe_key: str
    sframe_salt: str
    nonce: str
    ct: str


# spec: RFC 9605 Appendix C.4 (suites 1 to 5) and draft-barnes-sframe-iana-256 Appendix A.2 (suites 6 to 8)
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
RFC_9605_APPENDIX_C1_HEADERS = [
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


def xor(left: bytes, right: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(left, right))


@pytest.mark.parametrize('vector', VECTORS, ids=[f'suite-{v.cipher_suite}' for v in VECTORS])
def test_ciphertexts_match_the_rfc_and_tampered_ones_do_not_decrypt(vector: Vector) -> None:
    suite = vector.cipher_suite
    expected_ciphertext = bytes.fromhex(vector.ct)
    tampered = bytearray(expected_ciphertext)
    tampered[-1] ^= 1

    key, salt = wrtc._sframeDerive(suite, VECTOR_BASE_KEY, VECTOR_KID)
    nonce = xor(salt, VECTOR_CTR.to_bytes(12, 'big'))
    ciphertext = wrtc._sframeEncrypt(suite, VECTOR_BASE_KEY, VECTOR_KID, VECTOR_CTR, VECTOR_METADATA, VECTOR_PT)

    assert key.hex() == vector.sframe_key
    assert salt.hex() == vector.sframe_salt
    assert nonce.hex() == vector.nonce
    assert ciphertext.hex() == vector.ct
    assert wrtc._sframeDecrypt(suite, VECTOR_BASE_KEY, VECTOR_METADATA, expected_ciphertext) == VECTOR_PT
    assert wrtc._sframeDecrypt(suite, VECTOR_BASE_KEY, b'', expected_ciphertext) is None
    assert wrtc._sframeDecrypt(suite, VECTOR_BASE_KEY, VECTOR_METADATA, tampered) is None


@pytest.mark.parametrize(('kid', 'ctr', 'encoded'), RFC_9605_APPENDIX_C1_HEADERS)
def test_headers_match_the_rfc_both_ways(kid: int, ctr: int, encoded: str) -> None:
    assert wrtc._sframeHeader(kid, ctr).hex() == encoded
    assert wrtc._sframeParseHeader(bytes.fromhex(encoded) + b'payload') == (kid, ctr, len(encoded) // 2)


def test_a_truncated_header_does_not_parse() -> None:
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
def test_a_cipher_suite_outside_the_rfc_derives_no_key(cipher_suite: int) -> None:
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
