#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""RTCIceCandidate: parsing its line, and its fields."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

import webrtc
from tests.helpers.typed import mistyped

if TYPE_CHECKING:
    from tests.helpers.typed import CreatePC


def test_attributes_are_parsed_from_the_candidate_string() -> None:
    """The attributes of a candidate are parsed from its candidate string."""
    candidate = webrtc.RTCIceCandidate(
        'candidate:1 2 TCP 1845501695 192.168.0.1 4444 typ srflx raddr 10.0.0.1 rport 5555 tcptype active',
        sdp_mid='0',
    )

    assert candidate.foundation == '1'
    assert candidate.component == webrtc.RTCIceComponent.rtcp
    assert candidate.protocol == webrtc.RTCIceProtocol.tcp
    assert candidate.type == webrtc.RTCIceCandidateType.srflx
    assert candidate.tcp_type == webrtc.RTCIceTcpCandidateType.active
    assert (candidate.related_address, candidate.related_port) == ('10.0.0.1', 5555)
    assert candidate.to_json() == {
        'candidate': candidate.candidate,
        'sdpMid': '0',
        'sdpMLineIndex': None,
        'usernameFragment': None,
    }
    init = webrtc.RTCIceCandidateInit.from_json(candidate.to_json())
    assert webrtc.RTCIceCandidate(**vars(init)).candidate == candidate.candidate


def test_an_invalid_string_is_kept_but_an_m_line_is_required() -> None:
    """An invalid candidate string isn't validated, nor parsed, but a candidate needs an m-line."""
    invalid = webrtc.RTCIceCandidate(' candidate:1 1 udp 1 1.2.3.4 5 typ host', sdp_m_line_index=0)

    assert invalid.foundation is None
    assert invalid.port is None
    with pytest.raises(TypeError):
        webrtc.RTCIceCandidate('candidate:1 1 udp 1 1.2.3.4 5 typ host')


@pytest.mark.parametrize(
    'candidate',
    [
        'candidate:1 1 udp 1 1.2.3.4 5 typ',
        'candidate:1 1 udp 1x 1.2.3.4 5 typ host',
        'candidate:1 1 udp 0 1.2.3.4 5 typ host',
        'candidate:1 1 sctp 1 1.2.3.4 5 typ host',
        'candidate:1 1 udp 1 1.2.3.4 5 typ srflx raddr 10.0.0.1',
        'candidate:1 1 udp 1 1.2.3.4 5 typ srflx',
        'candidate:1 1 tcp 1 1.2.3.4 5 typ host tcptype',
        'candidate:1 1 tcp 1 1.2.3.4 5 typ host',
        'candidate:1 1 udp 1 1.2.3.4 5 typ host generation',
    ],
    ids=[
        'too few tokens',
        'priority not a number',
        'priority zero',
        'unknown protocol',
        'related address without port',
        'srflx without related address',
        'tcptype without value',
        'tcp host without tcptype',
        'extension without value',
    ],
)
def test_ice_candidate_that_does_not_parse(candidate: str) -> None:
    """A candidate breaking the RFC 8839 grammar has no parsed attributes."""
    parsed = webrtc.RTCIceCandidate(candidate, sdp_mid='0')

    assert (parsed.foundation, parsed.priority, parsed.type) == (None, None, None)


def test_ice_candidate_priority_relay_protocol_and_repr() -> None:
    """A relay protocol the enum doesn't have is None."""
    candidate = webrtc.RTCIceCandidate(
        'candidate:1 1 udp 2122260223 192.0.2.1 50000 typ host',
        sdp_mid='0',
        sdp_m_line_index=0,
        relay_protocol=mistyped('quic'),
    )

    assert candidate.priority == 2122260223
    assert candidate.relay_protocol is None
    assert repr(candidate) == (
        "RTCIceCandidate('candidate:1 1 udp 2122260223 192.0.2.1 50000 typ host', sdp_mid='0', sdp_m_line_index=0)"
    )


@pytest.mark.parametrize('line_break', ['', '\n', '\r\n'])
def test_ice_candidate_of_an_sdp_line(line_break: str) -> None:
    """A candidate prefixed with "a=" parses, with one line break at most."""
    candidate = webrtc.RTCIceCandidate(f'a=candidate:1 1 udp 1 1.2.3.4 5 typ host{line_break}', sdp_mid='0')

    assert candidate.foundation == '1'
    assert candidate.port == 5


def test_ice_candidate_of_two_lines() -> None:
    """A candidate of more than one line doesn't parse."""
    candidate = webrtc.RTCIceCandidate('candidate:1 1 udp 1 1.2.3.4 5 typ host\r\nx\r\n', sdp_mid='0')

    assert candidate.foundation is None


@pytest.mark.asyncio
async def test_add_ice_candidate_of_an_sdp_line(create_pc: CreatePC) -> None:
    """A candidate prefixed with "a=" is added."""
    caller = create_pc()
    callee = create_pc()
    caller.add_transceiver(webrtc.MediaType.audio)
    await callee.set_remote_description(await caller.create_offer())
    candidate = 'candidate:1 1 udp 2122260223 192.0.2.1 50000 typ host'

    await callee.add_ice_candidate(webrtc.RTCIceCandidateInit(f'a={candidate}', sdp_mid='0'))

    remote = callee.remote_description
    assert remote is not None
    assert f'a={candidate}' in remote.sdp


def test_a_ufrag_may_have_slashes_and_pluses() -> None:
    """A ufrag may have "/" and "+"."""
    host = webrtc.RTCIceCandidate('candidate:1 1 udp 2121940223 ::1 60645 typ host ufrag /h4t+', sdp_mid='0')

    assert host.type == webrtc.RTCIceCandidateType.host


def test_peer_reflexive_candidate_hides_its_address() -> None:
    """A remote peer-reflexive candidate, which the remote peer didn't signal, exposes no address."""
    # libwebrtc: a selected pair reports such a candidate with its address redacted
    candidate = webrtc.RTCIceCandidate._peer_reflexive({
        'candidate': 'candidate:1 1 udp 1853504767 redacted-ip.invalid 62341 typ prflx generation 0 ufrag a/b+',
        'sdp_mid': '0',
        'sdp_m_line_index': 0,
        'username_fragment': None,
        'url': None,
        'relay_protocol': None,
    })

    assert candidate.candidate == ''
    assert candidate.type == webrtc.RTCIceCandidateType.prflx
    assert candidate.address is None
    assert candidate.port == 62341
