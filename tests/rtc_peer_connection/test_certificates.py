#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Certificates: generated, configured and expired."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

import pytest

import webrtc
from tests.helpers.typed import mistyped

if TYPE_CHECKING:
    from tests.helpers.typed import CreatePC

TOO_SHORT_RSA_KEY = 512


@pytest.mark.asyncio
async def test_an_ecdsa_certificate_expires_later_and_has_a_fingerprint() -> None:
    """An ECDSA certificate expires in the future and has a SHA-256 fingerprint."""
    certificate = await webrtc.RTCPeerConnection.generate_certificate('ECDSA')

    assert certificate.expires > time.time() * 1000
    assert not certificate._expired()
    (fingerprint,) = certificate.get_fingerprints()
    assert fingerprint.algorithm == 'sha-256'
    assert fingerprint.value is not None
    assert len(fingerprint.value.split(':')) == 32


@pytest.mark.asyncio
async def test_an_rsa_certificate_is_generated_from_webcrypto_parameters() -> None:
    """An RSA certificate is generated from WebCrypto parameters."""
    parameters = webrtc.RsaHashedKeyGenParams(
        'RSASSA-PKCS1-v1_5', modulus_length=1024, public_exponent=b'\x01\x00\x01', hash='SHA-256'
    )

    rsa = await webrtc.RTCPeerConnection.generate_certificate(parameters)

    assert not rsa._expired()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'algorithm',
    [
        'nonsense',
        webrtc.Algorithm('RSASSA-PKCS1-v1_5'),
        webrtc.EcKeyGenParams('ECDSA', named_curve='P-384'),
        webrtc.RsaHashedKeyGenParams.from_json({
            'name': 'RSASSA-PKCS1-v1_5',
            'modulusLength': 2048,
            'publicExponent': bytes([3]),
            'hash': {'name': 'SHA-1'},
        }),
        webrtc.RsaHashedKeyGenParams(
            'RSASSA-PKCS1-v1_5', modulus_length=TOO_SHORT_RSA_KEY, public_exponent=b'\x01\x00\x01', hash='SHA-256'
        ),
    ],
)
async def test_other_algorithms_are_not_supported(algorithm: str | webrtc.Algorithm) -> None:
    """Algorithms other than ECDSA and RSASSA-PKCS1-v1_5 with SHA-256 and the exponent 65537 aren't supported."""
    with pytest.raises(webrtc.NotSupportedError):
        await webrtc.RTCPeerConnection.generate_certificate(algorithm)


@pytest.mark.asyncio
async def test_the_offer_has_the_fingerprint_of_the_configured_certificate(create_pc: CreatePC) -> None:
    """The certificate of a configuration is the one of the connection, whose offer has its fingerprint."""
    certificate = await webrtc.RTCPeerConnection.generate_certificate('ECDSA')
    (fingerprint,) = certificate.get_fingerprints()
    pc = create_pc(webrtc.RTCConfiguration(certificates=[certificate]))
    pc.add_transceiver(webrtc.MediaType.audio)

    offer = await pc.create_offer()

    assert fingerprint.value is not None
    assert fingerprint.value.upper() in offer.sdp
    certificates = pc.get_configuration().certificates
    assert certificates is not None
    assert certificates[0].get_fingerprints() == [fingerprint]


@pytest.mark.asyncio
async def test_certificates_can_not_change(create_pc: CreatePC) -> None:
    """A configuration without certificates keeps the ones of the connection, other ones aren't allowed."""
    ecdsa = await webrtc.RTCPeerConnection.generate_certificate('ECDSA')
    other = await webrtc.RTCPeerConnection.generate_certificate('ECDSA')
    pc = create_pc(webrtc.RTCConfiguration(certificates=[ecdsa]))

    pc.set_configuration(webrtc.RTCConfiguration())

    with pytest.raises(webrtc.InvalidModificationError):
        pc.set_configuration(webrtc.RTCConfiguration(certificates=[other]))


@pytest.mark.asyncio
async def test_a_connection_can_not_have_an_expired_certificate() -> None:
    """A connection can't be created with an expired certificate."""
    expires_at_once = webrtc.Algorithm('ECDSA', expires=0)
    expired = await webrtc.RTCPeerConnection.generate_certificate(expires_at_once)
    await asyncio.sleep(0.01)

    with pytest.raises(webrtc.InvalidAccessError):
        webrtc.RTCPeerConnection(webrtc.RTCConfiguration(certificates=[expired]))


@pytest.mark.asyncio
@pytest.mark.parametrize('expires', [-1, 1.5, True])
async def test_expires_must_be_an_unsigned_long_long(expires: object) -> None:
    """Expires is an unsigned long long, which WebIDL converts with [EnforceRange]."""
    algorithm = webrtc.Algorithm('ECDSA', expires=mistyped(expires))

    with pytest.raises(TypeError):
        await webrtc.RTCPeerConnection.generate_certificate(algorithm)


def test_the_expires_member_is_part_of_the_algorithm_in_json() -> None:
    """The expires member of RTCCertificateExpiration is one of the algorithm."""
    algorithm = webrtc.EcKeyGenParams.from_json({'name': 'ECDSA', 'namedCurve': 'P-256', 'expires': 1000})

    assert algorithm == webrtc.EcKeyGenParams('ECDSA', 'P-256', expires=1000)
    assert isinstance(algorithm, webrtc.RTCCertificateExpiration)
