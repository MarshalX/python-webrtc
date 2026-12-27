#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The field trials of UDP sockets: their receive buffers and connected siblings."""

from __future__ import annotations

import asyncio
import contextlib
import signal
import socket
import sys

import pytest

import webrtc
import wrtc
from tests.helpers.isolation import isolated
from tests.helpers.negotiation import connect
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_for_event, wait_until


@isolated
def _receive_buffer_with(trials: dict[str, str]) -> int:
    webrtc.field_trials.update(trials)
    return wrtc._testing.udp_receive_buffer()


def _receive_buffer_the_kernel_gives(requested: int | None = None) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        if requested is not None:
            with contextlib.suppress(OSError):
                udp.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, requested)
        return udp.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)


def test_udp_sockets_receive_into_8_mb_by_default() -> None:
    assert _receive_buffer_with({}) == _receive_buffer_the_kernel_gives(8 << 20)


@pytest.mark.parametrize('group', ['Disabled', 'Enabled-1024'])
def test_receive_buffer_trial_replaces_the_default(group: str) -> None:
    """The engine applies the trial itself, to a connection's sockets."""
    assert _receive_buffer_with({'WebRTC-SetSocketReceiveBuffer': group}) == _receive_buffer_the_kernel_gives()


async def _flood(count: int) -> None:
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    channel = caller.create_data_channel('flood')
    announced = wait_for_event(callee, 'datachannel')
    await connect(caller, callee)
    event = await announced
    assert isinstance(event, webrtc.RTCDataChannelEvent)
    remote = event.channel
    await wait_until(lambda: channel.ready_state == webrtc.RTCDataChannelState.open, 'the channel to open')

    received = 0
    all_received = asyncio.Event()

    def on_message(_event: webrtc.MessageEvent) -> None:
        nonlocal received
        received += 1
        if received == count:
            all_received.set()

    remote.on('message', on_message)
    for _ in range(count):
        channel.send(bytes(1024))
    await asyncio.wait_for(all_received.wait(), seconds(10))

    caller.close()
    callee.close()


@isolated
def _siblings_after_a_flood(trials: dict[str, str]) -> int:
    webrtc.field_trials.update(trials)
    asyncio.run(_flood(1000))
    return wrtc._testing.sibling_sockets()


@pytest.mark.skipif(sys.platform == 'win32', reason='Windows keeps one socket per address')
def test_a_flooded_connection_gets_connected_sibling_sockets() -> None:
    assert _siblings_after_a_flood({}) > 0


def test_connected_sockets_trial_turns_siblings_off() -> None:
    assert _siblings_after_a_flood({'PythonWebRTC-ConnectedSockets': 'Disabled'}) == 0


@pytest.mark.skipif(sys.platform == 'win32', reason='Windows keeps one socket per address')
@isolated
def test_a_flood_survives_its_sibling_sockets_being_shut_down() -> None:
    """Stands in for macOS's firewall by shutting every sibling down for sending.

    The flood still arrives, over the original socket, and the failed sends raise no SIGPIPE, which the default
    handler, restored here as some applications do, would die of.
    """
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    wrtc._testing.park('sibling.shutdown')
    asyncio.run(_flood(1000))

    made = wrtc._testing.sibling_sockets()
    assert made > 0
    assert wrtc._testing.abandoned_sibling_sockets() == made
