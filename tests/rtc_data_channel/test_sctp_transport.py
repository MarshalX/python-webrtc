#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The limits of the SCTP transport: the max message size and the max number of channels."""

from __future__ import annotations

import asyncio
import math
import re
import threading

import pytest

import webrtc
from tests.helpers.negotiation import connect, exchange_answer, exchange_ice_candidates, exchange_offer
from tests.helpers.parking import parked
from tests.helpers.waiting import wait_until


def with_max_message_size(sdp: str, size: str | None) -> str:
    """The SDP with the max-message-size given, if any."""
    if size is None:
        return sdp
    return re.sub(r'a=max-message-size:\d+', f'a=max-message-size:{size}', sdp)


@pytest.mark.asyncio
async def test_max_message_size_before_an_answer(pc: webrtc.RTCPeerConnection) -> None:
    """The max message size is 65536 until an answer negotiates the max-message-size of the remote peer."""
    pc.create_data_channel('size')

    await pc.set_local_description()

    assert pc.sctp is not None
    assert pc.sctp.max_message_size == 65536


@pytest.mark.asyncio
async def test_max_message_size_kept_once_closed(pc: webrtc.RTCPeerConnection) -> None:
    """webrtc-pc: close() leaves [[MaxMessageSize]]."""
    pc.create_data_channel('size')
    await pc.set_local_description()
    sctp = pc.sctp
    assert sctp is not None
    size = sctp.max_message_size
    assert size is not None

    pc.close()

    assert sctp.max_message_size == size


@pytest.mark.asyncio
async def test_max_message_size_once_the_data_section_is_rejected(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A dropped transport keeps the max message size negotiated last."""
    caller.create_data_channel('size')
    await connect(caller, callee)
    sctp = callee.sctp
    assert sctp is not None
    assert sctp.max_message_size == 262144

    offer = await caller.create_offer()
    rejecting = re.sub(r'm=application \d+', 'm=application 0', offer.sdp)
    await callee.set_remote_description(webrtc.RTCSessionDescriptionInit('offer', rejecting))
    await callee.set_local_description()

    assert callee.sctp is None
    assert sctp.max_message_size == 262144


@pytest.mark.asyncio
async def test_max_channels_are_known_with_the_connected_statechange(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """The max number of channels is known once the connected statechange is delivered."""
    caller.create_data_channel('channels')
    exchange_ice_candidates(caller, callee)
    await exchange_offer(caller, callee)
    transports = (caller.sctp, callee.sctp)
    parks = threading.Event()

    def max_channels_before_the_event() -> list[int | None]:
        with parked('sctp.connected') as point:
            parks.set()
            point.wait_for_thread()
            return [transport.max_channels for transport in transports if transport is not None]

    def connected() -> bool:
        return all(t is not None and t.state == webrtc.RTCSctpTransportState.connected for t in transports)

    def has_max_channels(transport: webrtc.RTCSctpTransport | None) -> bool:
        return transport is not None and transport.max_channels is not None and transport.max_channels > 0

    reading_off_the_loop = asyncio.ensure_future(asyncio.to_thread(max_channels_before_the_event))
    await wait_until(parks.is_set, 'the point to be held')
    await exchange_answer(caller, callee)
    assert await reading_off_the_loop == [None, None]

    await wait_until(connected, 'SCTP to connect')
    assert all(has_max_channels(transport) for transport in transports)


@pytest.mark.asyncio
async def test_max_channels_are_known_once_connected(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """The max number of channels is known once SCTP is connected."""
    caller.create_data_channel('channels')
    await caller.set_local_description()
    assert caller.sctp is not None
    assert caller.sctp.max_channels is None

    await connect(caller, callee)

    def connected() -> bool:
        assert callee.sctp is not None
        return callee.sctp.state == webrtc.RTCSctpTransportState.connected

    await wait_until(connected, 'SCTP to connect')
    assert callee.sctp is not None
    assert callee.sctp.max_channels is not None
    assert callee.sctp.max_channels > 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('local', 'remote', 'expected'),
    [('1000', None, 1000), (None, '0', 262144), ('0', '1000', 1000), ('0', '0', math.inf)],
)
async def test_max_message_size_of_the_negotiated_descriptions(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    *,
    local: str | None,
    remote: str | None,
    expected: float,
) -> None:
    """The smaller of both sides' max-message-size, where 0 means no limit."""
    caller.create_data_channel('size')
    offer = await caller.create_offer()
    offer.sdp = with_max_message_size(offer.sdp, local)
    await caller.set_local_description(offer)
    await callee.set_remote_description(offer)
    answer = await callee.create_answer()
    answer.sdp = with_max_message_size(answer.sdp, remote)

    await caller.set_remote_description(answer)

    assert caller.sctp is not None
    assert caller.sctp.max_message_size == expected
