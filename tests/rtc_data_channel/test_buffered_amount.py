#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The bytes a data channel has buffered to send, and the limits of a send."""

from __future__ import annotations

import asyncio
import gc
import time

import pytest

import webrtc
from tests.helpers.timing import seconds
from tests.helpers.waiting import delivered, wait_for_event
from tests.rtc_data_channel.open_channels import max_message_size, open_pair
from webrtc.runtime.drain import Drain
from webrtc.runtime.loops import LoopState

SEND_QUEUE_LIMIT_BYTES = 16 * 1024 * 1024


@pytest.mark.asyncio
async def test_buffered_amount_and_low_event(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A message sent is buffered until it's handed to SCTP, then bufferedamountlow is fired."""
    channel, _ = await open_pair(caller, callee)
    channel.buffered_amount_low_threshold = 0

    channel.send('hello')

    assert channel.buffered_amount == 5
    await wait_for_event(channel, 'bufferedamountlow')
    assert channel.buffered_amount == 0


@pytest.mark.asyncio
async def test_low_event_fires_in_the_task_of_the_decrease(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Nothing else runs between the decrease and the event."""
    channel, _ = await open_pair(caller, callee)
    amounts_at_event: list[int] = []
    channel.on('bufferedamountlow', lambda _: amounts_at_event.append(channel.buffered_amount))
    channel.send('hello')

    async def look_in_every_iteration_until_the_decrease() -> None:
        while channel.buffered_amount > 0:
            assert amounts_at_event == []
            await asyncio.sleep(0)

    await asyncio.wait_for(look_in_every_iteration_until_the_decrease(), seconds(5))
    assert amounts_at_event == [0]


def test_the_low_threshold_is_0_until_set(pc: webrtc.RTCPeerConnection) -> None:
    """0 by default; keeps the value set."""
    channel = pc.create_data_channel('x')
    assert channel.buffered_amount_low_threshold == 0

    channel.buffered_amount_low_threshold = 1024
    assert channel.buffered_amount_low_threshold == 1024

    for value in (-1, 2**64):
        with pytest.raises(ValueError, match='buffered_amount_low_threshold'):
            channel.buffered_amount_low_threshold = value
    assert channel.buffered_amount_low_threshold == 1024


@pytest.mark.asyncio
async def test_send_past_the_send_queue_limit(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """The send fails and the channel stays open."""
    channel, _ = await open_pair(caller, callee)
    message = bytes(int(max_message_size(caller)))
    # race: the queue only drains in event loop tasks
    fitting = SEND_QUEUE_LIMIT_BYTES // len(message)
    for _ in range(fitting):
        channel.send(message)

    with pytest.raises(webrtc.OperationError, match='send queue'):
        channel.send(message)
    assert channel.buffered_amount == fitting * len(message)
    assert channel.ready_state == webrtc.RTCDataChannelState.open


@pytest.mark.asyncio
async def test_send_larger_than_max_message_size(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A message larger than the negotiated max message size isn't sent, and the channel stays open."""
    channel, _ = await open_pair(caller, callee)
    size = max_message_size(caller)
    assert size > 65536

    with pytest.raises(TypeError, match='larger than the maxMessageSize'):
        channel.send(bytes(int(size) + 1))
    assert channel.buffered_amount == 0
    assert channel.ready_state == webrtc.RTCDataChannelState.open


def wait_for_an_undelivered_event(state: LoopState) -> None:
    deadline = time.monotonic() + seconds(5)
    while len(state.mailbox) == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(state.mailbox) > 0


@pytest.mark.asyncio
async def test_buffered_amount_stays_once_the_connection_closes(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """The bytes counted at close() stay counted, even if they were sent and only the event was still queued."""
    channel, _ = await open_pair(caller, callee)
    channel.send('last')
    wait_for_an_undelivered_event(LoopState.of(asyncio.get_running_loop()))

    caller.close()
    assert channel.buffered_amount == len('last')

    await delivered()
    assert channel.buffered_amount == len('last')


def takes_ahead_of_handling(state: LoopState) -> bool:
    return Drain(state)._take() is not None


@pytest.mark.parametrize('taken', [False, True], ids=['queued', 'taken'])
def test_buffered_amount_drops_after_its_loop_closes(*, taken: bool) -> None:
    """A sent message whose event the loop never handles isn't counted forever."""
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    loop = asyncio.new_event_loop()
    channel, _ = loop.run_until_complete(open_pair(caller, callee))
    state = LoopState.of(loop)

    channel.send('last')
    wait_for_an_undelivered_event(state)
    assert channel.buffered_amount == len('last')
    if taken:
        assert takes_ahead_of_handling(state)
    loop.close()

    del state
    gc.collect()
    assert channel.buffered_amount == 0

    caller.close()
    callee.close()
