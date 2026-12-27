#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The ICE servers of a connection, and the candidates its answer waits for because of them."""

from __future__ import annotations

import ipaddress
import itertools
import re
from typing import NamedTuple

import webrtc

_CANDIDATE = re.compile(r'^a=candidate:\S+ \d+ (\S+) \d+ (\S+) \d+ typ (\w+)', re.MULTILINE)


class _Candidate(NamedTuple):
    transport: str
    address: str
    type: str


def ice_servers_of(ice_servers: list[str] | list[webrtc.RTCIceServer] | None) -> list[webrtc.RTCIceServer]:
    if ice_servers is None:
        return []
    if all(isinstance(server, webrtc.RTCIceServer) for server in ice_servers):
        return [server for server in ice_servers if isinstance(server, webrtc.RTCIceServer)]
    if all(isinstance(server, str) for server in ice_servers):
        return [webrtc.RTCIceServer(urls=server) for server in ice_servers if isinstance(server, str)]

    msg = 'ice_servers must be a list of URLs or a list of IceServer'
    raise TypeError(msg)


def needed_candidate_types(ice_servers: list[webrtc.RTCIceServer]) -> set[str]:
    schemes = _schemes_of(ice_servers)
    needed = {'host'}
    if not schemes.isdisjoint({'stun', 'stuns'}):
        needed.add('srflx')
    if not schemes.isdisjoint({'turn', 'turns'}):
        needed.add('relay')
    return needed


def has_candidates(sdp: str) -> bool:
    return _CANDIDATE.search(sdp) is not None


def has_every_candidate(sdp: str, needed_types: set[str]) -> bool:
    candidates = list(itertools.starmap(_Candidate, _CANDIDATE.findall(sdp)))
    hosts = [candidate for candidate in candidates if candidate.type == 'host']
    udp_hosts = [host for host in hosts if host.transport.lower() == 'udp']

    # libwebrtc: gathers UDP on every interface before TCP
    every_host_gathered = len(hosts) > len(udp_hosts)

    gathered_types = {candidate.type for candidate in candidates}
    # libwebrtc: drops a server-reflexive candidate equal to a public host one
    if any(_is_public_ipv4(host.address) for host in udp_hosts):
        gathered_types.add('srflx')

    return every_host_gathered and needed_types <= gathered_types


def _schemes_of(ice_servers: list[webrtc.RTCIceServer]) -> set[str]:
    schemes: set[str] = set()
    for server in ice_servers:
        urls = [server.urls] if isinstance(server.urls, str) else server.urls
        schemes.update(url.split(':', 1)[0].lower() for url in urls)
    return schemes


def _is_public_ipv4(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return isinstance(ip, ipaddress.IPv4Address) and ip.is_global
