#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Which candidates an answer waits for."""

from __future__ import annotations

import pytest

from webrtc.pipecat._candidates import has_every_candidate  # ruff: ignore[import-private-name]

PRIVATE_HOST = '1 1 udp 2122260223 192.168.1.20 50000 typ host generation 0'
PUBLIC_HOST = '2 1 udp 2122260223 8.8.8.8 50001 typ host generation 0'
PUBLIC_IPV6_HOST = '3 1 udp 2122265343 2606:4700::1111 50002 typ host generation 0'
PUBLIC_TCP_HOST = '4 1 tcp 1518280447 8.8.8.8 9 typ host tcptype passive generation 0'
MDNS_HOST = '5 1 udp 2122260223 2d4bd8a3-84b4-4b9a-a1e8-2ac5c5a8a6e1.local 50003 typ host generation 0'
SRFLX = '6 1 udp 1686052607 8.8.4.4 50000 typ srflx raddr 192.168.1.20 rport 50000 generation 0'
# libwebrtc: gathers TCP hosts after the UDP ones of every interface
TCP_HOST = '7 1 tcp 1518280447 192.168.1.20 9 typ host tcptype passive generation 0'
IPV6_TCP_HOST = '8 1 tcp 1518285567 2606:4700::1111 9 typ host tcptype passive generation 0'


def sdp_with(*candidates: str) -> str:
    lines = ['v=0', 'm=audio 9 UDP/TLS/RTP/SAVPF 111', 'a=mid:0', *(f'a=candidate:{c}' for c in candidates)]
    return '\r\n'.join(lines) + '\r\n'


@pytest.mark.parametrize(
    'candidates',
    [[PRIVATE_HOST, TCP_HOST], [PUBLIC_TCP_HOST], [PUBLIC_IPV6_HOST, IPV6_TCP_HOST]],
    ids=['UDP and TCP', 'TCP only', 'IPv6 only'],
)
def test_host_candidates_are_all_there_once_tcp_ones_come(candidates: list[str]) -> None:
    assert has_every_candidate(sdp_with(*candidates), {'host'})


@pytest.mark.parametrize(
    'candidates', [[PRIVATE_HOST], [PRIVATE_HOST, PUBLIC_HOST], [PUBLIC_IPV6_HOST]], ids=['one', 'two', 'IPv6 only']
)
def test_udp_host_candidates_may_miss_an_interface(candidates: list[str]) -> None:
    assert not has_every_candidate(sdp_with(*candidates), {'host'})


@pytest.mark.parametrize(
    'candidates',
    [[PRIVATE_HOST, TCP_HOST, SRFLX], [PUBLIC_HOST, TCP_HOST]],
    ids=['private host and srflx', 'public host'],
)
def test_a_public_ipv4_host_stands_for_a_stun_candidate(candidates: list[str]) -> None:
    assert has_every_candidate(sdp_with(*candidates), {'host', 'srflx'})


@pytest.mark.parametrize(
    'candidates',
    [
        [PRIVATE_HOST, TCP_HOST],
        [PRIVATE_HOST, PUBLIC_IPV6_HOST, IPV6_TCP_HOST],
        [PUBLIC_TCP_HOST],
        [MDNS_HOST, TCP_HOST],
    ],
    ids=['private host', 'public IPv6 host', 'public TCP host', 'mDNS host'],
)
def test_other_hosts_stand_for_no_stun_candidate(candidates: list[str]) -> None:
    assert not has_every_candidate(sdp_with(*candidates), {'host', 'srflx'})


def test_a_public_ipv4_host_stands_for_no_relay_candidate() -> None:
    assert not has_every_candidate(sdp_with(PUBLIC_HOST, TCP_HOST), {'host', 'srflx', 'relay'})
