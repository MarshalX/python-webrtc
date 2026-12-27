#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""How long a client that pinged may stay disconnected before the connection closes, and closing while it waits."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

import pytest

import webrtc
from tests.helpers.timing import seconds
from tests.helpers.udp_relay import UdpRelay
from tests.helpers.waiting import wait_until
from tests.pipecat._client import BrowserClient, connect_through
from tests.pipecat._stun import stun_server
from webrtc.pipecat.connection import SmallWebRTCConnection

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

UNREACHABLE = 'candidate:1 1 udp 2122260223 127.0.0.1 9 typ host'


@contextlib.asynccontextmanager
async def disconnected_client() -> AsyncGenerator[tuple[SmallWebRTCConnection, BrowserClient], None]:
    """A client that pinged once, and whose packets stopped arriving."""
    connection = SmallWebRTCConnection()
    client = BrowserClient()
    relay = UdpRelay()
    try:
        offer = await client.offer()
        await connection.initialize(sdp=offer['sdp'], type=offer['type'])
        await connect_through(relay, connection, client)
        await client.wait_channel_open()
        client.ping()
        await wait_until(lambda: connection._last_ping is not None, 'the ping')

        relay.paused = True
        await wait_until(
            lambda: connection._timeouts.ever_started('pings stopped'), 'the disconnection', timeout=seconds(20)
        )
        yield connection, client
    finally:
        client.close()
        await connection.disconnect()
        relay.close()


def running_timeout(connection: SmallWebRTCConnection) -> asyncio.Task[None]:
    timeout = connection._timeouts._tasks['pings stopped']
    assert not timeout.done()
    return timeout


async def assert_canceled(timeout: asyncio.Task[None]) -> None:
    _ = await asyncio.wait({timeout}, timeout=seconds(1))
    assert timeout.cancelled()


@pytest.mark.asyncio
async def test_a_candidate_gives_a_disconnected_client_its_time_again() -> None:
    async with disconnected_client() as (connection, _client):
        timeout = running_timeout(connection)

        await connection.add_ice_candidate(webrtc.RTCIceCandidateInit(candidate=UNREACHABLE, sdp_mid='0'))

        await assert_canceled(timeout)
        assert running_timeout(connection) is not timeout


@pytest.mark.asyncio
async def test_a_disconnected_client_does_not_time_out_while_its_offer_waits() -> None:
    async with disconnected_client() as (connection, client):
        timeout = running_timeout(connection)
        client.pc.restart_ice()
        offer = await client.offer()

        answering_an_earlier_offer = connection._negotiation
        async with answering_an_earlier_offer:
            answering = asyncio.ensure_future(connection.renegotiate(sdp=offer['sdp'], type=offer['type']))
            await assert_canceled(timeout)
            assert connection._timeouts._tasks['pings stopped'] is timeout

        await answering
        assert running_timeout(connection) is not timeout


@pytest.mark.asyncio
async def test_closing_ends_the_wait_for_candidates() -> None:
    async with stun_server(silent=True) as silent:
        connection = SmallWebRTCConnection([silent.url], ice_gathering_timeout_secs=seconds(30))
        client = BrowserClient()
        try:
            offer = await client.offer()
            not_waited_for = connection._answer_may_be_ready
            answering = asyncio.ensure_future(connection.initialize(sdp=offer['sdp'], type=offer['type']))
            await wait_until(lambda: connection._answer_may_be_ready is not not_waited_for, 'the answer to wait')

            await connection.disconnect()

            await asyncio.wait_for(answering, connection.ice_gathering_timeout_secs / 2)
        finally:
            client.close()
            await connection.disconnect()
