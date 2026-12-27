#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Closing a data channel, by either end or with its connection, and sends that race it."""

from __future__ import annotations

import asyncio
import sys

import pytest

import webrtc
from tests.helpers.parking import parked
from tests.helpers.waiting import block_until_queued, wait_for_event
from tests.rtc_data_channel.open_channels import open_pair

RFC_9260_USER_INITIATED_ABORT = 12


@pytest.mark.asyncio
async def test_close_is_closing_at_once_and_closes_both_ends(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Closing a channel makes it closing at once; the remote end fires closing then close, the local end nothing."""
    channel, remote = await open_pair(caller, callee)
    remote_events: list[tuple[str, webrtc.RTCDataChannelState]] = []

    def on_remote_closing(_event: webrtc.Event) -> None:
        remote_events.append(('closing', remote.ready_state))

    remote.on('closing', on_remote_closing)
    remote_closed = wait_for_event(remote, 'close')
    local_closing: list[webrtc.Event] = []
    channel.on('closing', local_closing.append)

    channel.close()

    assert channel.ready_state == webrtc.RTCDataChannelState.closing
    await remote_closed

    assert remote_events == [('closing', webrtc.RTCDataChannelState.closing)]
    assert remote.ready_state == webrtc.RTCDataChannelState.closed
    assert local_closing == []
    with pytest.raises(webrtc.InvalidStateError):
        channel.send('late')


@pytest.mark.asyncio
async def test_remote_connection_closed_fires_error(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """The remote close aborts the association with sctp-failure."""
    channel, _remote = await open_pair(caller, callee)
    events: list[webrtc.Event] = []
    channel.on('error', events.append)
    closed = wait_for_event(channel, 'close')

    callee.close()
    events.append(await closed)

    error_event, close_event = events
    assert isinstance(error_event, webrtc.RTCErrorEvent)
    assert error_event.type == 'error'
    assert isinstance(error_event.error, webrtc.RTCError)
    assert error_event.error.error_detail == webrtc.RTCErrorDetailType.sctp_failure
    assert error_event.error.sctp_cause_code == RFC_9260_USER_INITIATED_ABORT
    assert repr(error_event).startswith("RTCErrorEvent(type='error', error=RTCError(")
    assert close_event.type == 'close'
    assert channel.ready_state == webrtc.RTCDataChannelState.closed


@pytest.mark.asyncio
async def test_a_channel_closed_before_it_is_observed_fires_close(caller: webrtc.RTCPeerConnection) -> None:
    """Libwebrtc tells of no change that came before the observer, which is registered after the constructor."""
    with parked('datachannel.observed') as point:
        channel = caller.create_data_channel('brief')
        await point.thread_arrives()
        closed = wait_for_event(channel, 'close')
        channel.close()
        assert channel.ready_state == webrtc.RTCDataChannelState.closing

    _ = await closed
    assert channel.ready_state == webrtc.RTCDataChannelState.closed


races_remote_close = pytest.mark.skipif(
    sys.platform == 'win32', reason="libwebrtc's Windows socket server runs posted tasks after pending socket events"
)


def send_racing_remote_close(
    channel: webrtc.RTCDataChannel, remote: webrtc.RTCDataChannel, messages: list[str | bytes]
) -> None:
    """Sends once libwebrtc has the channel closing by the remote end, while it still reads open in Python."""
    with parked('datachannel.closing') as point:
        remote.close()
        point.wait_for_thread()
        for message in messages:
            channel.send(message)


@races_remote_close
@pytest.mark.asyncio
async def test_send_racing_a_remote_close_fires_error(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A send libwebrtc fails as the remote end closes fires error with data-channel-failure, then close."""
    channel, remote = await open_pair(caller, callee)
    unraisable: list[sys.UnraisableHookArgs] = []
    monkeypatch.setattr(sys, 'unraisablehook', unraisable.append)
    loop = asyncio.get_running_loop()
    reported: list[dict[str, object]] = []
    loop.set_exception_handler(lambda _loop, context: reported.append(context))
    try:
        events: list[webrtc.Event] = []
        channel.on('error', events.append)
        closed = wait_for_event(channel, 'close')

        send_racing_remote_close(channel, remote, ['late'])
        events.append(await closed)
    finally:
        loop.set_exception_handler(None)

    error_event, close_event = events
    assert isinstance(error_event, webrtc.RTCErrorEvent)
    assert isinstance(error_event.error, webrtc.RTCError)
    assert error_event.error.error_detail == webrtc.RTCErrorDetailType.data_channel_failure
    assert close_event.type == 'close'
    assert channel.ready_state == webrtc.RTCDataChannelState.closed
    assert reported == []
    assert unraisable == []


@races_remote_close
@pytest.mark.asyncio
async def test_buffered_amount_when_sends_race_a_remote_close(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """The bytes of sends libwebrtc fails stay in bufferedAmount, which libwebrtc never reports sent."""
    channel, remote = await open_pair(caller, callee)
    channel.send(b'drained')
    await wait_for_event(channel, 'bufferedamountlow')
    assert channel.buffered_amount == 0

    observed: list[tuple[str, int]] = []

    def observe(event: webrtc.Event) -> None:
        observed.append((event.type, channel.buffered_amount))

    for name in ('bufferedamountlow', 'closing', 'error'):
        channel.on(name, observe)
    closed = wait_for_event(channel, 'close')
    messages: list[str | bytes] = ['late', bytes(1000), 'é']
    pending = len('late') + 1000 + len('é'.encode())

    send_racing_remote_close(channel, remote, messages)
    assert channel.buffered_amount == pending
    observe(await closed)

    assert observed == [('closing', pending), ('error', pending), ('close', pending)]


@pytest.mark.asyncio
async def test_closing_a_closing_channel_does_nothing(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Closing a closing channel does nothing."""
    channel, _ = await open_pair(caller, callee)

    channel.close()
    channel.close()

    assert channel.ready_state == webrtc.RTCDataChannelState.closing


@pytest.mark.asyncio
async def test_message_queued_before_a_close_is_dropped(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A closing channel delivers no messages, not even one that arrived before close()."""
    channel, remote = await open_pair(caller, callee)
    received: list[str | bytes | webrtc.Blob] = []
    channel.on('message', lambda event: received.append(event.data))
    closed = wait_for_event(channel, 'close')

    remote.send('late')
    message_and_its_sending = 2
    block_until_queued(message_and_its_sending)
    channel.close()
    await closed

    assert received == []


def test_send_lone_surrogate_on_closed_channel(pc: webrtc.RTCPeerConnection) -> None:
    """A closed channel raises InvalidStateError."""
    channel = pc.create_data_channel('chat')
    pc.close()

    with pytest.raises(webrtc.InvalidStateError):
        channel.send('a\ud800b')
