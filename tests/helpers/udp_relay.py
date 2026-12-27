#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""A relay between two connections that delays or drops their packets."""

from __future__ import annotations

import asyncio
import functools
from typing import cast

from typing_extensions import override

import webrtc
from tests.helpers.negotiation import add_ice_candidate, exchange_offer_answer
from tests.helpers.waiting import wait_until

DTLS_HEADER_SIZE = 13
DTLS_HANDSHAKE = 22


class _RelaySocket(asyncio.DatagramProtocol):
    def __init__(self, relay: UdpRelay) -> None:
        self.relay = relay
        self.transport: asyncio.DatagramTransport | None = None
        self.peer: tuple[str, int] | None = None
        self.other: _RelaySocket | None = None

    @override
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = cast('asyncio.DatagramTransport', transport)

    @override
    def datagram_received(self, data: bytes, addr: object) -> None:
        if self.peer is None or self.other is None or self.other.transport is None:
            return

        if self.relay.paused:
            return

        self.relay.inspect(data)
        forward = self.other.transport.sendto
        asyncio.get_running_loop().call_later(self.relay.delay, forward, data, self.peer)


class UdpRelay:
    """Relays the packets of two connections through local sockets, which can delay them, or drop them while paused."""

    def __init__(self, delay: float = 0) -> None:
        self.delay = delay
        self.paused = False
        self.handshake_types_sent_alone: set[int] = set()
        self._sockets: list[_RelaySocket] = []

    async def connect(self, caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
        caller_candidates: list[webrtc.RTCIceCandidate] = []
        callee_candidates: list[webrtc.RTCIceCandidate] = []
        caller.on('icecandidate', functools.partial(_collect, caller_candidates))
        callee.on('icecandidate', functools.partial(_collect, callee_candidates))
        await exchange_offer_answer(caller, callee)
        for pc in (caller, callee):
            await wait_until(lambda pc=pc: pc.ice_gathering_state == 'complete', 'ICE gathering')

        for_callee, for_caller = await self.bridge(caller_candidates, callee_candidates)
        await add_ice_candidate(callee, for_callee)
        await add_ice_candidate(caller, for_caller)

    async def bridge(
        self, caller_candidates: list[webrtc.RTCIceCandidate], callee_candidates: list[webrtc.RTCIceCandidate]
    ) -> tuple[webrtc.RTCIceCandidate, webrtc.RTCIceCandidate]:
        """Opens the sockets between a candidate of each side: its loopback IPv4 one, or else its first IPv4 one.

        Returns:
            The caller's candidate moved to its socket, for the callee, and the callee's, for the caller.
        """
        caller_candidate = _loopback_or_first_ipv4(caller_candidates)
        callee_candidate = _loopback_or_first_ipv4(callee_candidates)
        for_caller = await self._open_socket(caller_candidate)
        for_callee = await self._open_socket(callee_candidate)
        for_caller.other = for_callee
        for_callee.other = for_caller
        return _moved(caller_candidate, for_caller), _moved(callee_candidate, for_callee)

    async def _open_socket(self, candidate: webrtc.RTCIceCandidate) -> _RelaySocket:
        address = cast('str', candidate.address)
        loop = asyncio.get_running_loop()
        _, socket = await loop.create_datagram_endpoint(lambda: _RelaySocket(self), local_addr=(address, 0))
        socket.peer = (address, cast('int', candidate.port))
        self._sockets.append(socket)
        return socket

    async def _let_delayed_packets_leave(self) -> None:
        await asyncio.sleep(self.delay + 0.05)

    async def reopen(self, outage: float) -> None:
        """Closes the sockets and opens them on the same ports later: meanwhile the system refuses the packets."""
        addresses: list[tuple[str, int]] = []
        for socket in self._sockets:
            assert socket.transport is not None
            addresses.append(socket.transport.get_extra_info('sockname'))

        self.paused = True
        await self._let_delayed_packets_leave()
        self.close()
        await asyncio.sleep(outage)

        loop = asyncio.get_running_loop()
        for socket, address in zip(self._sockets, addresses):
            _ = await loop.create_datagram_endpoint(lambda socket=socket: socket, local_addr=address)
        self.paused = False

    def close(self) -> None:
        for socket in self._sockets:
            if socket.transport is not None:
                socket.transport.close()

    def inspect(self, packet: bytes) -> None:
        is_dtls_handshake_in_clear = len(packet) > DTLS_HEADER_SIZE and packet[0] == DTLS_HANDSHAKE
        if is_dtls_handshake_in_clear:
            self.handshake_types_sent_alone.add(packet[DTLS_HEADER_SIZE])


def _collect(candidates: list[webrtc.RTCIceCandidate], event: webrtc.RTCPeerConnectionIceEvent) -> None:
    if event.candidate is not None:
        candidates.append(event.candidate)


def _is_ipv4_udp_host(candidate: webrtc.RTCIceCandidate) -> bool:
    is_udp_host = (candidate.protocol, candidate.type) == ('udp', 'host')
    return is_udp_host and candidate.address is not None and ':' not in candidate.address


def _loopback_or_first_ipv4(candidates: list[webrtc.RTCIceCandidate]) -> webrtc.RTCIceCandidate:
    ipv4 = [candidate for candidate in candidates if _is_ipv4_udp_host(candidate)]
    return next((candidate for candidate in ipv4 if candidate.address == '127.0.0.1'), ipv4[0])


def _moved(candidate: webrtc.RTCIceCandidate, socket: _RelaySocket) -> webrtc.RTCIceCandidate:
    assert socket.transport is not None
    address, port = socket.transport.get_extra_info('sockname')
    foundation, component, transport, priority, _address, _port, *rest = candidate.candidate.split()
    moved = ' '.join([foundation, component, transport, priority, address, str(port), *rest])
    return webrtc.RTCIceCandidate(moved, candidate.sdp_mid, candidate.sdp_m_line_index)
