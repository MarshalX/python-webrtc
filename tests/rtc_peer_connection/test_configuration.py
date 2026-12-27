#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""RTCConfiguration: its members, their limits, and changing it."""

from __future__ import annotations

import dataclasses
import re
from typing import TYPE_CHECKING

import pytest

import webrtc
from tests.helpers.typed import mistyped

if TYPE_CHECKING:
    from tests.helpers.typed import CreatePC


def configuration() -> webrtc.RTCConfiguration:
    return webrtc.RTCConfiguration(
        ice_servers=[
            webrtc.RTCIceServer('stun:stun.example.org'),
            webrtc.RTCIceServer(['turn:turn.example.org:3478?transport=tcp'], username='user', credential='pass'),
        ],
        ice_transport_policy=webrtc.RTCIceTransportPolicy.relay,
        bundle_policy='max-bundle',
        ice_candidate_pool_size=2,
        port_range=(40000, 40100),
    )


def test_a_connection_reports_the_configuration_it_was_created_with(create_pc: CreatePC) -> None:
    """A connection reports the configuration it was created with."""
    got = create_pc(configuration()).get_configuration()

    assert [server.urls for server in got.ice_servers] == [
        ['stun:stun.example.org'],
        ['turn:turn.example.org:3478?transport=tcp'],
    ]
    assert got.ice_servers[1].username == 'user'
    assert got.ice_servers[1].credential == 'pass'
    assert got.ice_transport_policy == webrtc.RTCIceTransportPolicy.relay
    assert got.bundle_policy == webrtc.RTCBundlePolicy.max_bundle
    assert got.ice_candidate_pool_size == 2
    assert got.port_range == (40000, 40100)


def test_members_not_given_to_set_configuration_get_their_defaults(create_pc: CreatePC) -> None:
    """Members set_configuration isn't given get their defaults, which may not change what can't be changed."""
    pc = create_pc(configuration())

    with pytest.raises(webrtc.InvalidModificationError):
        pc.set_configuration()
    pc.set_configuration(webrtc.RTCConfiguration(bundle_policy=webrtc.RTCBundlePolicy.max_bundle))

    assert pc.get_configuration().ice_servers == []


def test_tcp_listen_is_kept_and_can_not_change(create_pc: CreatePC) -> None:
    pc = create_pc(webrtc.RTCConfiguration(tcp_listen=True))

    configuration = pc.get_configuration()
    assert configuration.tcp_listen
    assert configuration.tcpListen
    pc.set_configuration(configuration)

    with pytest.raises(webrtc.InvalidModificationError):
        pc.set_configuration(dataclasses.replace(configuration, tcp_listen=False))
    assert not create_pc().get_configuration().tcp_listen


def test_set_configuration_of_closed_connection(pc: webrtc.RTCPeerConnection) -> None:
    """A closed connection can't be configured."""
    pc.close()

    with pytest.raises(webrtc.InvalidStateError):
        pc.set_configuration()


@pytest.mark.parametrize(
    'url',
    [
        '',
        'relative',
        'http://example.org',
        'stun:',
        'stun:example.org/path',
        'stun:user@example.org',
        'stun:example.org?transport=udp',
        'turn:example.org?transport=sctp',
        'stun:example.org:70000',
        'stun:2001:db8::1',
        'stun:[2001:db8::zz]',
    ],
)
def test_a_malformed_ice_server_url_is_a_syntax_error(url: str) -> None:
    """Malformed ICE server URLs are an InvalidSyntaxError."""
    configuration = webrtc.RTCConfiguration(ice_servers=[webrtc.RTCIceServer(url, 'u', 'p')])

    with pytest.raises(webrtc.InvalidSyntaxError):
        webrtc.RTCPeerConnection(configuration)


def test_ice_server_needs_credentials() -> None:
    """A TURN server needs a username and a credential."""
    configuration = webrtc.RTCConfiguration(ice_servers=[webrtc.RTCIceServer('turn:example.org')])

    with pytest.raises(webrtc.InvalidAccessError):
        webrtc.RTCPeerConnection(configuration)


def test_ice_server_urls_are_parsed_before_the_credentials_are_checked() -> None:
    """A malformed URL is reported first, even after a TURN one without credentials."""
    server = webrtc.RTCIceServer(['turn:example.org', 'stun:'])

    with pytest.raises(webrtc.InvalidSyntaxError):
        webrtc.RTCPeerConnection(webrtc.RTCConfiguration(ice_servers=[server]))


def test_a_turn_username_over_509_bytes_is_refused() -> None:
    """At most 509 bytes, as a STUN USERNAME."""
    server = webrtc.RTCIceServer('turn:example.org', username='u' * 510, credential='p')

    with pytest.raises(webrtc.InvalidAccessError, match='longer than 509'):
        webrtc.RTCPeerConnection(webrtc.RTCConfiguration(ice_servers=[server]))


@pytest.mark.parametrize('port_range', [(2, 1), (-1, 10), (0, 65536)])
def test_a_port_range_goes_from_low_to_high(port_range: tuple[int, int]) -> None:
    """A port range is two ports, from low to high."""
    with pytest.raises(ValueError, match='port_range must be two ports from low to high'):
        webrtc.RTCPeerConnection(webrtc.RTCConfiguration(port_range=port_range))


def test_ice_server_needs_urls() -> None:
    """An ICE server needs at least one URL."""
    with pytest.raises(webrtc.InvalidSyntaxError):
        webrtc.RTCPeerConnection(webrtc.RTCConfiguration(ice_servers=[webrtc.RTCIceServer([])]))


def test_ice_candidate_pool_size_range() -> None:
    """The candidate pool has at most 255 candidates."""
    with pytest.raises(ValueError, match='from 0 to 255'):
        webrtc.RTCPeerConnection(webrtc.RTCConfiguration(ice_candidate_pool_size=256))


def test_ice_server_of_ipv6_address(create_pc: CreatePC) -> None:
    """An IPv6 address of an ICE server is in brackets."""
    create_pc(webrtc.RTCConfiguration(ice_servers=[webrtc.RTCIceServer('stun:[2001:db8::1]:3478')]))


def test_ice_server_credential_type_is_ignored(create_pc: CreatePC) -> None:
    """A credentialType is ignored, so an 'oauth' one with a password is a password."""
    server = webrtc.RTCIceServer.from_json({
        'urls': 'turns:turn.example.org',
        'username': 'user',
        'credential': 'cred',
        'credentialType': 'oauth',
    })

    pc = create_pc(webrtc.RTCConfiguration(ice_servers=[server]))

    assert server == webrtc.RTCIceServer('turns:turn.example.org', 'user', 'cred')
    assert pc.get_configuration().ice_servers[0].credential == 'cred'


def test_the_rtcp_mux_policy_can_not_be_changed(create_pc: CreatePC) -> None:
    """The policy may be 'negotiate', which is deprecated, and can't be changed."""
    with pytest.warns(DeprecationWarning, match='negotiate'):
        pc = create_pc(webrtc.RTCConfiguration(rtcp_mux_policy='negotiate'))

    assert pc.get_configuration().rtcp_mux_policy == webrtc.RTCRtcpMuxPolicy.negotiate
    with pytest.raises(webrtc.InvalidModificationError):
        pc.set_configuration(webrtc.RTCConfiguration(rtcp_mux_policy=webrtc.RTCRtcpMuxPolicy.require))


@pytest.mark.asyncio
@pytest.mark.filterwarnings('ignore::DeprecationWarning')
@pytest.mark.parametrize('policy', list(webrtc.RTCRtcpMuxPolicy))
async def test_an_offer_without_rtcp_mux_needs_the_negotiate_policy(
    create_pc: CreatePC, policy: webrtc.RTCRtcpMuxPolicy
) -> None:
    """An offer without RTCP multiplexing is only accepted with the 'negotiate' policy."""
    caller = create_pc()
    caller.add_transceiver(webrtc.MediaType.audio)
    offer = await caller.create_offer()
    offer.sdp = re.sub(r'a=(rtcp-mux|group:BUNDLE .*)\r\n', '', offer.sdp)
    callee = create_pc(webrtc.RTCConfiguration(rtcp_mux_policy=policy))

    if policy == webrtc.RTCRtcpMuxPolicy.require:
        with pytest.raises(webrtc.InvalidAccessError):
            await callee.set_remote_description(offer)
    else:
        await callee.set_remote_description(offer)
        remote = callee.remote_description
        assert remote is not None
        assert 'a=rtcp-mux\r\n' not in remote.sdp


def test_a_configuration_comes_from_its_nested_json_form() -> None:
    """Nested dictionaries are converted, with camelCase names."""
    configuration = webrtc.RTCConfiguration.from_json({
        'iceServers': [
            {'urls': 'stun:stun.example.org'},
            {'urls': ['turns:turn.example.org'], 'username': 'user', 'credential': 'pass'},
        ],
        'iceTransportPolicy': 'relay',
    })

    stun, turn = configuration.ice_servers
    assert stun == webrtc.RTCIceServer('stun:stun.example.org')
    assert turn == webrtc.RTCIceServer(['turns:turn.example.org'], 'user', 'pass')
    assert configuration.ice_transport_policy == 'relay'


@pytest.mark.parametrize('value', [[('iceTransportPolicy', 'relay')], '{"iceTransportPolicy": "relay"}', None])
def test_configuration_from_json_takes_a_mapping(value: object) -> None:
    with pytest.raises(TypeError, match='RTCConfiguration is created from a mapping'):
        webrtc.RTCConfiguration.from_json(mistyped(value))


@pytest.mark.asyncio
async def test_always_negotiate_data_channels_and_header_encryption(create_pc: CreatePC) -> None:
    """As configured, an offer always has a data section and encrypts header extensions; neither can change."""
    pc = create_pc(
        webrtc.RTCConfiguration(
            always_negotiate_data_channels=True,
            rtp_header_encryption_policy=webrtc.RTCRtpHeaderEncryptionPolicy.require,
        )
    )
    configuration = pc.get_configuration()
    assert configuration.always_negotiate_data_channels
    assert configuration.rtp_header_encryption_policy == webrtc.RTCRtpHeaderEncryptionPolicy.require

    offer = await pc.create_offer()
    assert offer.sdp.count('m=application') == 1
    assert 'a=cryptex' in offer.sdp

    pc.set_configuration(configuration)
    changes = [
        dataclasses.replace(configuration, always_negotiate_data_channels=False),
        dataclasses.replace(configuration, rtp_header_encryption_policy='negotiate'),
    ]
    for changed in changes:
        with pytest.raises(webrtc.InvalidModificationError):
            pc.set_configuration(changed)


@pytest.mark.asyncio
async def test_disabled_header_encryption_offers_no_cryptex(create_pc: CreatePC) -> None:
    """A disabled policy doesn't offer cryptex."""
    pc = create_pc(webrtc.RTCConfiguration(rtp_header_encryption_policy='disable'))
    pc.add_transceiver(webrtc.MediaType.audio)

    offer = await pc.create_offer()

    assert pc.get_configuration().rtp_header_encryption_policy == webrtc.RTCRtpHeaderEncryptionPolicy.disable
    assert 'a=cryptex' not in offer.sdp


def test_closed_connection_keeps_its_transceivers(pc: webrtc.RTCPeerConnection) -> None:
    """The transceivers of a closed connection are stopped, but still there."""
    pc.add_transceiver(webrtc.MediaType.audio)

    pc.close()

    [transceiver] = pc.get_transceivers()
    assert pc.get_senders() == pc.get_receivers() == []
    with pytest.raises(webrtc.InvalidStateError):
        transceiver.stop()
