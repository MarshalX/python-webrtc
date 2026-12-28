#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Open data channels of two connections, and their options."""

from __future__ import annotations

import asyncio

from typing_extensions import TypedDict, Unpack

import webrtc
from tests.helpers.negotiation import connect
from tests.helpers.waiting import wait_for_event


class ChannelOptions(TypedDict, total=False, closed=True):
    """Options of RTCDataChannelInit the tests set."""

    max_packet_life_time: int
    max_retransmits: int
    protocol: str
    negotiated: bool
    id: int


class Negotiation(TypedDict, total=False, closed=True):
    """Whether a channel is negotiated, and its id."""

    negotiated: bool
    id: int


async def open_pair(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, **options: Unpack[ChannelOptions]
) -> tuple[webrtc.RTCDataChannel, webrtc.RTCDataChannel]:
    """Opens a channel of the caller and returns it with its remote end."""
    init = webrtc.RTCDataChannelInit(**options)
    channel = caller.create_data_channel('chat', init)
    if init.negotiated:
        remote = callee.create_data_channel('chat', init)
        opened = [wait_for_event(channel, 'open'), wait_for_event(remote, 'open')]
        await connect(caller, callee)
        await asyncio.gather(*opened)
        return channel, remote

    opened = wait_for_event(channel, 'open')
    announced = wait_for_event(callee, 'datachannel')
    await connect(caller, callee)
    event = await announced
    assert isinstance(event, webrtc.RTCDataChannelEvent)
    remote = event.channel
    await opened
    return channel, remote


def max_message_size(pc: webrtc.RTCPeerConnection) -> float:
    """The max message size of the connection's SCTP transport."""
    assert pc.sctp is not None
    size = pc.sctp.max_message_size
    assert size is not None
    return size
