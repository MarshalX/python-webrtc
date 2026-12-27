#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Channels announced by the datachannel event, and what its handler can do with them."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import cast

import pytest

import webrtc
from tests.helpers.native_objects import collect
from tests.helpers.negotiation import connect, wait_for_ice_gathering_complete
from tests.helpers.parking import parked
from tests.helpers.stats_reports import stats_of_type
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_for_event, wait_until
from tests.rtc_data_channel.open_channels import open_pair


@pytest.mark.asyncio
async def test_closed_in_the_datachannel_handler_never_opens(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """The queued open event is dropped when the handler closes the channel."""
    channel = caller.create_data_channel('chat')
    events: list[str] = []
    closed: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def on_datachannel(event: webrtc.RTCDataChannelEvent) -> None:
        remote = event.channel
        remote.close()
        remote.on('open', lambda _event: events.append(remote.ready_state))
        remote.on('close', lambda _event: closed.set_result(None))

    callee.on('datachannel', on_datachannel)
    remote_closed = wait_for_event(channel, 'close')

    await connect(caller, callee)
    await closed
    await remote_closed

    assert events == []


@pytest.mark.asyncio
async def test_announced_channel_kept_for_its_open_event(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A remote channel reads open from its datachannel event on, and its open handler keeps it until the event."""
    states: list[webrtc.RTCDataChannelState] = []
    opened: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def collect_ahead_of_the_next_event() -> None:
        asyncio.get_running_loop().call_soon(collect)

    def on_channel(event: webrtc.RTCDataChannelEvent) -> None:
        states.append(event.channel.ready_state)
        event.channel.on('open', lambda _event: opened.set_result(None))
        collect_ahead_of_the_next_event()

    callee.on('datachannel', on_channel)
    caller.create_data_channel('announced')

    await connect(caller, callee)
    await asyncio.wait_for(opened, seconds(10))

    assert states == [webrtc.RTCDataChannelState.open]


@pytest.mark.asyncio
async def test_messages_sent_on_open_reach_a_handler_added_on_datachannel(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Messages that arrive before the remote channel is announced follow its datachannel event, in order."""
    channel = caller.create_data_channel('burst')
    count = 50
    received: list[str | bytes | webrtc.Blob] = []
    done: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def send_all(_event: webrtc.Event) -> None:
        for number in range(count):
            channel.send(str(number))

    def on_message(event: webrtc.MessageEvent) -> None:
        received.append(event.data)
        if len(received) == count:
            done.set_result(None)

    channel.on('open', send_all)
    callee.on('datachannel', lambda event: event.channel.on('message', on_message))

    await connect(caller, callee)
    await asyncio.wait_for(done, seconds(10))

    assert received == [str(number) for number in range(count)]


async def past_announcements(pc: webrtc.RTCPeerConnection) -> None:
    # race: stats are answered on the signaling thread, after the channels it's announcing
    await pc.get_stats()


async def negotiate_without_trickling(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    """Negotiates with the candidates in the descriptions, so none is added once the connections connect."""
    for local, remote in ((caller, callee), (callee, caller)):
        await local.set_local_description()
        await wait_for_ice_gathering_complete(local)
        description = local.local_description
        assert description is not None
        await remote.set_remote_description(description)


@pytest.mark.asyncio
async def test_sent_from_the_datachannel_handler_before_libwebrtc_opens_it(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A send from the datachannel handler arrives, though libwebrtc opens the channel later."""
    opened = wait_for_event(caller.create_data_channel('setup'), 'open')
    announced = wait_for_event(callee, 'datachannel')
    await negotiate_without_trickling(caller, callee)
    await asyncio.gather(opened, announced)
    await past_announcements(callee)

    sent: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def send(event: webrtc.RTCDataChannelEvent) -> None:
        event.channel.send('early')
        sent.set_result(None)

    async def received() -> bool:
        report = await caller.get_stats()
        channels = cast('list[webrtc.RTCDataChannelStats]', stats_of_type(report, 'data-channel'))
        return any(stats.label == 'early' and stats.messages_received == 1 for stats in channels)

    callee.on('datachannel', send)

    with parked('connection.datachannel'):
        creating_off_the_loop = asyncio.ensure_future(asyncio.to_thread(caller.create_data_channel, 'early'))
        await asyncio.wait_for(sent, seconds(10))
    await creating_off_the_loop
    await wait_until(received, 'the message')


@pytest.mark.asyncio
async def test_closed_by_the_datachannel_handler_after_a_send(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A message sent before libwebrtc opens the channel arrives though the handler closes the channel next."""
    await open_pair(caller, callee)
    await past_announcements(callee)
    closed: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    received: list[object] = []

    def answer(event: webrtc.RTCDataChannelEvent) -> None:
        event.channel.send('goodbye')
        event.channel.close()
        closed.set_result(None)

    callee.on('datachannel', answer)

    with ThreadPoolExecutor(1) as executor:
        with parked('connection.datachannel'):
            creating_off_the_loop = executor.submit(caller.create_data_channel, 'short')
            await asyncio.wait_for(closed, seconds(10))
        # race: this wait blocks the loop, which would deliver the message before it has a handler
        channel = creating_off_the_loop.result()
        channel.on('message', lambda event: received.append(event.data))

    await wait_until(lambda: channel.ready_state == webrtc.RTCDataChannelState.closed, 'the channel to close')
    assert received == ['goodbye']


@pytest.mark.asyncio
async def test_buffered_amount_of_a_channel_closed_before_it_opened(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A message that waits for the channel to open stays counted when the remote end closes the channel first."""
    remote = caller.create_data_channel('short')
    remote_closed = wait_for_event(remote, 'close')
    answered: asyncio.Future[webrtc.RTCDataChannel] = asyncio.get_running_loop().create_future()

    def answer(event: webrtc.RTCDataChannelEvent) -> None:
        event.channel.send('never sent')
        answered.set_result(event.channel)

    callee.on('datachannel', answer)

    with parked('connection.datachannel'):
        negotiating = asyncio.ensure_future(negotiate_without_trickling(caller, callee))
        channel = await asyncio.wait_for(answered, seconds(10))
        remote.close()
        await remote_closed

    await negotiating
    await wait_until(lambda: channel.ready_state == webrtc.RTCDataChannelState.closed, 'the channel to close')
    assert channel.buffered_amount == len('never sent')
