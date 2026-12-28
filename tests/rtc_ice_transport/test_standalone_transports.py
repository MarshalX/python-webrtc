#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""ICE transports of their own (the WebRTC ICE extension): they gather, start and connect without a connection."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import sys
import time

import pytest

import webrtc
from tests.helpers.parking import parked
from tests.helpers.process import open_descriptors
from tests.helpers.timing import seconds
from tests.helpers.waiting import block_until_queued, delivered, wait_for_event, wait_until
from tests.rtc_ice_transport.transports import CANDIDATE, PASSWORD, local_parameters

ADDRESS_AFTER_FOUR_FIELDS = re.compile(r'^((?:\S+ ){4})\S+')
DOCUMENTATION_IPV6_ADDRESS = '2001:db8::1'
DISCARD_PORT = 9
RFC_4291_MARK_OF_A_MAC_ADDRESS = b'\xff\xfe'
MDNS_NAME = '4f1e9d2c-8a7b-4c5d-9e3f-0f3c1d7e6b5a.local'


def forward_candidates(source: webrtc.RTCIceTransport, destination: webrtc.RTCIceTransport) -> None:
    """Signals the candidates the source gathers to the destination."""

    def on_candidate(event: webrtc.RTCPeerConnectionIceEvent) -> None:
        if event.candidate is not None:
            destination.add_remote_candidate(event.candidate)

    source.on('icecandidate', on_candidate)


async def connect_transports(local: webrtc.RTCIceTransport, remote: webrtc.RTCIceTransport) -> None:
    """Gathers, starts the local transport controlling and the remote one controlled, and waits for both."""
    local.gather()
    remote.gather()
    local.start(local_parameters(remote), 'controlling')
    remote.start(local_parameters(local), 'controlled')

    def connected() -> bool:
        return local.state == remote.state == webrtc.RTCIceTransportState.connected

    await wait_until(connected, 'both transports to connect')


@pytest.mark.asyncio
async def test_two_transports_connect() -> None:
    """Two transports gather, start with each other's parameters and connect, one switching to the controlled role."""
    local, remote = webrtc.RTCIceTransport(), webrtc.RTCIceTransport()
    assert local.role is None
    assert local.state == webrtc.RTCIceTransportState.new
    assert local.get_local_parameters() is not None
    assert local.get_remote_parameters() is None
    assert local.get_selected_candidate_pair() is None

    forward_candidates(local, remote)
    forward_candidates(remote, local)
    connected = [wait_for_event(t, 'statechange') for t in (local, remote)]

    local.gather()
    remote.gather()
    gathering_or_done = local.gathering_state != webrtc.RTCIceGathererState.new
    assert gathering_or_done
    role_of_both = 'controlling'
    local.start(local_parameters(remote), role_of_both)
    remote.start(local_parameters(local), role_of_both)
    await asyncio.gather(*connected)

    assert local.state == remote.state == webrtc.RTCIceTransportState.connected
    assert {local.role, remote.role} == {webrtc.RTCIceRole.controlling, webrtc.RTCIceRole.controlled}
    pair = local.get_selected_candidate_pair()
    assert pair is not None
    assert pair.local.candidate in [c.candidate for c in local.get_local_candidates()]
    assert pair.remote.candidate in [c.candidate for c in local.get_remote_candidates()]

    local.stop()
    assert local.state == webrtc.RTCIceTransportState.closed
    assert local.get_selected_candidate_pair() is None
    with pytest.raises(webrtc.InvalidStateError):
        local.gather()
    remote.stop()


@pytest.mark.asyncio
async def test_connected_handler_sees_the_selected_pair() -> None:
    """The selected pair changes before the transport is connected, so the handler of that state can read it."""
    local, remote = webrtc.RTCIceTransport(), webrtc.RTCIceTransport()
    forward_candidates(local, remote)
    forward_candidates(remote, local)
    events: list[str] = []
    pairs_once_connected: list[webrtc.RTCIceCandidatePair | None] = []

    def on_state_change(_event: webrtc.Event) -> None:
        events.append(local.state.value)
        if local.state == webrtc.RTCIceTransportState.connected:
            pairs_once_connected.append(local.get_selected_candidate_pair())

    local.on('selectedcandidatepairchange', lambda _event: events.append('pair'))
    local.on('statechange', on_state_change)

    await connect_transports(local, remote)
    await delivered()

    assert events.index('pair') < events.index('connected')
    assert len(pairs_once_connected) > 0
    assert None not in pairs_once_connected
    local.stop()
    remote.stop()


def test_start_checks_the_parameters_and_the_role() -> None:
    """Start checks the remote parameters and the role, and other remote parameters restart the checks."""
    transport = webrtc.RTCIceTransport()
    with pytest.raises(webrtc.InvalidSyntaxError):
        transport.start(webrtc.RTCIceParameters('ab', PASSWORD))
    with pytest.raises(webrtc.InvalidSyntaxError):
        transport.start(webrtc.RTCIceParameters('abcd', 'short'))

    transport.start(webrtc.RTCIceParameters('abcd', PASSWORD))
    assert transport.role == webrtc.RTCIceRole.controlled
    with pytest.raises(webrtc.InvalidStateError):
        transport.start(webrtc.RTCIceParameters('abcd', PASSWORD), 'controlling')
    with pytest.raises(webrtc.OperationError):
        transport.add_remote_candidate(webrtc.RTCIceCandidate('invalid', sdp_mid=''))

    candidate = webrtc.RTCIceCandidate('candidate:1 1 udp 2113929471 203.0.113.100 10100 typ host', sdp_mid='')
    transport.add_remote_candidate(candidate)
    assert transport.state == webrtc.RTCIceTransportState.checking
    assert transport.get_remote_candidates() == [candidate]

    another_remote_agent = webrtc.RTCIceParameters('efgh', 'q' * 22)
    transport.start(another_remote_agent)
    assert transport.state == webrtc.RTCIceTransportState.new
    assert transport.get_remote_candidates() == []

    transport.stop()


@pytest.mark.asyncio
async def test_gathering_shows_new_until_gather_surfaces_it() -> None:
    ice = webrtc.RTCIceTransport()
    completed = wait_for_event(ice, 'gatheringstatechange')

    with parked('ice.gatheringstatechange') as point:
        gathering = asyncio.ensure_future(asyncio.to_thread(ice.gather))
        await point.thread_arrives()
        assert ice.gathering_state == webrtc.RTCIceGathererState.new
    await gathering
    assert ice.gathering_state != webrtc.RTCIceGathererState.new

    await completed
    assert ice.gathering_state == webrtc.RTCIceGathererState.complete
    ice.stop()


def test_gather_once_and_with_a_known_role() -> None:
    transport = webrtc.RTCIceTransport()
    transport.gather()

    with pytest.raises(webrtc.InvalidStateError, match='gathers its candidates already'):
        transport.gather()
    with pytest.raises(ValueError, match='controlling or controlled'):
        transport.start(webrtc.RTCIceParameters('abcd', PASSWORD), webrtc.RTCIceRole.unknown)

    transport.stop()


@pytest.mark.asyncio
async def test_events_queued_before_a_stop_are_dropped() -> None:
    """A stopped transport fires nothing, not even for candidates gathered before stop()."""
    transport = webrtc.RTCIceTransport()
    events: list[str] = []
    transport.on('gatheringstatechange', lambda event: events.append(event.type))
    transport.on('icecandidate', lambda event: events.append(event.type))

    transport.gather()
    gathering_and_a_candidate = 2
    block_until_queued(gathering_and_a_candidate)
    transport.stop()
    await delivered()

    assert events == []


@pytest.mark.asyncio
async def test_candidates_appear_on_the_loop_the_transport_is_created_on() -> None:
    """The loop delivers them even when no handler was ever added."""
    transport = webrtc.RTCIceTransport()

    transport.gather()
    gathering_and_a_candidate = 2
    block_until_queued(gathering_and_a_candidate)
    assert transport.get_local_candidates() == []
    await wait_until(transport.get_local_candidates, 'a candidate')

    transport.stop()


def has_usable_ipv6() -> bool:
    """A route to the global IPv6 internet from an address libwebrtc gathers on (not link-local nor MAC-based)."""
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as probe:
            # os: connecting a datagram socket only picks its source address, and sends nothing
            probe.connect((DOCUMENTATION_IPV6_ADDRESS, DISCARD_PORT))
            host: str = probe.getsockname()[0]
        address = ipaddress.IPv6Address(host.split('%', maxsplit=1)[0])
    except (OSError, ValueError):
        return False
    mac_based = address.packed[11:13] == RFC_4291_MARK_OF_A_MAC_ADDRESS
    return not (address.is_link_local or address.is_loopback or address.is_unspecified or mac_based)


@pytest.mark.asyncio
async def test_gathers_like_a_connection() -> None:
    """Without the 1 s waits between phases or passive TCP candidates, with IPv6 where the host has it."""
    transport = webrtc.RTCIceTransport()

    def complete(_: webrtc.Event) -> bool:
        return transport.gathering_state == webrtc.RTCIceGathererState.complete

    gathered = wait_for_event(transport, 'gatheringstatechange', predicate=complete)

    start = time.monotonic()
    transport.gather()
    await gathered
    elapsed = time.monotonic() - start
    candidates = transport.get_local_candidates()
    transport.stop()

    assert elapsed < seconds(1), elapsed
    assert any(c.protocol == webrtc.RTCIceProtocol.udp for c in candidates), candidates
    assert all(c.tcp_type in {None, webrtc.RTCIceTcpCandidateType.active} for c in candidates), candidates
    if has_usable_ipv6():
        assert any(c.address is not None and ':' in c.address for c in candidates), candidates


def test_remote_candidate_from_a_dictionary() -> None:
    transport = webrtc.RTCIceTransport()

    transport.add_remote_candidate(webrtc.RTCIceCandidateInit(CANDIDATE, sdp_mid='', username_fragment='abcd'))

    (candidate,) = transport.get_remote_candidates()
    assert isinstance(candidate, webrtc.RTCIceCandidate)
    assert (candidate.candidate, candidate.address, candidate.username_fragment) == (CANDIDATE, '192.0.2.1', 'abcd')
    transport.stop()


@pytest.mark.asyncio
async def test_unsignaled_remote_is_peer_reflexive() -> None:
    """It connects to the address the checks come from."""
    local, remote = webrtc.RTCIceTransport(), webrtc.RTCIceTransport()
    forward_candidates(remote, local)

    await connect_transports(local, remote)

    pair = remote.get_selected_candidate_pair()
    assert pair is not None
    assert pair.remote.candidate == ''
    assert pair.remote.type == webrtc.RTCIceCandidateType.prflx
    assert pair.remote.address is None

    for candidate in local.get_local_candidates():
        remote.add_remote_candidate(candidate)

    pair_once_signaled = remote.get_selected_candidate_pair()
    assert pair_once_signaled is not None
    assert pair_once_signaled.remote.type == webrtc.RTCIceCandidateType.host
    assert pair_once_signaled.remote.candidate in [c.candidate for c in local.get_local_candidates()]
    local.stop()
    remote.stop()


@pytest.mark.asyncio
async def test_remote_signaled_by_hostname_pairs_as_the_signaled_candidate() -> None:
    """An mDNS candidate connects from its address."""
    local, remote = webrtc.RTCIceTransport(), webrtc.RTCIceTransport()
    signaled: list[str] = []

    def on_local_candidate(event: webrtc.RTCPeerConnectionIceEvent) -> None:
        if event.candidate is not None and event.candidate.protocol == webrtc.RTCIceProtocol.udp:
            unresolvable = ADDRESS_AFTER_FOUR_FIELDS.sub(rf'\g<1>{MDNS_NAME}', event.candidate.candidate)
            signaled.append(unresolvable)
            remote.add_remote_candidate(webrtc.RTCIceCandidateInit(unresolvable, sdp_mid=''))

    local.on('icecandidate', on_local_candidate)
    forward_candidates(remote, local)

    await connect_transports(local, remote)

    pair = remote.get_selected_candidate_pair()
    assert pair is not None
    assert pair.remote.candidate in signaled
    assert pair.remote.type == webrtc.RTCIceCandidateType.host
    local.stop()
    remote.stop()


async def open_the_wake_descriptor() -> None:
    await delivered()


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == 'win32', reason='counts the descriptors in /dev/fd')
async def test_stop_closes_the_sockets() -> None:
    """A stopped transport the application still holds keeps no socket."""
    transport_keeping_the_engine = webrtc.RTCIceTransport()
    await open_the_wake_descriptor()
    transport = webrtc.RTCIceTransport()
    before = open_descriptors()
    transport.gather()
    await wait_until(
        lambda: transport.gathering_state == webrtc.RTCIceGathererState.complete, 'the candidates to be gathered'
    )
    assert open_descriptors() > before

    transport.stop()

    await wait_until(lambda: open_descriptors() <= before, 'the sockets to close')
    transport_keeping_the_engine.stop()
