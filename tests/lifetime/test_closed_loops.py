#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Objects whose event loop closed with work still queued for it."""

from __future__ import annotations

import asyncio
import contextlib
from typing import cast

import pytest

import webrtc
from tests.helpers.dispatcher import undelivered
from tests.helpers.isolation import isolated
from tests.helpers.negotiation import connect, exchange_offer_answer, start_adding
from tests.helpers.timing import seconds
from tests.helpers.waiting import called, wait_for_event, wait_until
from webrtc.runtime import loops

pytestmark = pytest.mark.usefixtures('collected')


@isolated(timeout=seconds(60))
def test_states_show_the_engine_once_their_loop_is_gone() -> None:
    """Loop closed with queued changes shows engine state."""

    async def scenario() -> tuple[webrtc.RTCPeerConnection, webrtc.RTCPeerConnection, webrtc.RTCDataChannel]:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        channel = caller.create_data_channel('states')
        opened = wait_for_event(channel, 'open')
        announced = wait_for_event(callee, 'datachannel')
        await connect(caller, callee)
        await opened
        remote = cast('webrtc.RTCDataChannelEvent', await announced).channel

        until_the_loop_closed.enter_context(undelivered())
        remote.close()
        return caller, callee, channel

    with contextlib.ExitStack() as until_the_loop_closed:
        caller, callee, channel = asyncio.run(scenario())

    try:
        asyncio.run(
            wait_until(lambda: channel.ready_state == webrtc.RTCDataChannelState.closed, 'the channel to close')
        )
    except TimeoutError as e:
        native = channel._native_obj
        msg = f'{e}: {channel.ready_state=} {native._bound=} {caller.connection_state=}'
        raise TimeoutError(msg) from e

    caller.close()
    callee.close()


def test_a_loop_closed_before_its_drain_runs_is_released() -> None:
    """No wake comes for the records behind it."""

    def schedule() -> loops.LoopState:
        state = loops.LoopState.of(asyncio.get_running_loop())
        state.post(lambda: None)
        return state

    assert asyncio.run(called(schedule)).mailbox.closed


@pytest.mark.asyncio
async def test_a_candidate_coming_as_the_loop_closes_keeps_no_connection(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """The task adding a candidate, which never starts, is dropped by the leak check that follows the test."""
    caller.create_data_channel('chat')
    gathered = wait_for_event(caller, 'icecandidate')
    await exchange_offer_answer(caller, callee)
    event = await gathered
    assert isinstance(event, webrtc.RTCPeerConnectionIceEvent)
    assert event.candidate is not None
    candidate = event.candidate
    assert callee.sctp is not None

    loop = asyncio.get_running_loop()
    close = loop.close

    def add_and_close() -> None:
        asyncio.set_event_loop(loop)
        start_adding(callee, candidate)
        asyncio.set_event_loop(None)
        close()

    vars(loop)['close'] = add_and_close
