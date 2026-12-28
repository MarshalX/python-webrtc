#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Operations refused on another loop than that of their connection, or by a state its events haven't shown yet."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Callable, NamedTuple

import pytest

import webrtc
from tests.helpers.isolation import isolated
from tests.helpers.negotiation import generate_answer, remote_offer
from tests.helpers.timing import seconds
from tests.helpers.waiting import called, wait_until
from webrtc.runtime.loops import LoopState

if TYPE_CHECKING:
    from collections.abc import Awaitable, Iterator

    from webrtc.runtime.operations import Operation

NEGOTIATIONS = 10
TIMEOUT = seconds(10)


async def connection_with_events_on_the_running_loop() -> webrtc.RTCPeerConnection:  # ruff: ignore[unused-async]
    return webrtc.RTCPeerConnection()


class IdleEvents(NamedTuple):
    """A connection whose events run only as the test runs their loop; it doesn't belong to the other one."""

    pc: webrtc.RTCPeerConnection
    events: asyncio.AbstractEventLoop
    other: asyncio.AbstractEventLoop


@pytest.fixture
def idle_events() -> Iterator[IdleEvents]:
    """A connection whose events wait on a loop only the test runs."""
    events, other = asyncio.new_event_loop(), asyncio.new_event_loop()
    pc = events.run_until_complete(connection_with_events_on_the_running_loop())
    yield IdleEvents(pc, events, other)
    pc.close()
    events.close()
    other.close()


def _offer(pc: webrtc.RTCPeerConnection) -> Awaitable[object]:
    return pc.create_offer()


def _set_local_description(pc: webrtc.RTCPeerConnection) -> Awaitable[object]:
    return pc.set_local_description()


def _get_stats(pc: webrtc.RTCPeerConnection) -> Awaitable[object]:
    return pc.get_stats()


def _replace_track(pc: webrtc.RTCPeerConnection) -> Awaitable[object]:
    return pc.get_senders()[0].replace_track(None)


def _get_sender_stats(pc: webrtc.RTCPeerConnection) -> Awaitable[object]:
    return pc.get_senders()[0].get_stats()


@pytest.mark.parametrize('operate', [_offer, _set_local_description, _get_stats, _replace_track, _get_sender_stats])
def test_an_operation_of_another_loop_raises(
    idle_events: IdleEvents, operate: Callable[[webrtc.RTCPeerConnection], Awaitable[object]]
) -> None:
    """Until the loop of the connection is closed."""
    pc, events, other = idle_events
    pc.add_transceiver(webrtc.MediaType.audio)

    async def operation() -> None:
        _ = await operate(pc)

    with pytest.raises(webrtc.InvalidStateError, match='belongs to the event loop that used it first'):
        other.run_until_complete(operation())
    assert pc.signaling_state == webrtc.RTCSignalingState.stable
    assert pc._loop() is events

    events.close()
    other.run_until_complete(operation())


async def cancelled_once_called(operation: Awaitable[None]) -> None:
    """Cancels an operation once it called the engine."""
    state = LoopState.of(asyncio.get_running_loop())
    earlier = set(state.pending)
    task = asyncio.ensure_future(operation)
    steps_up_to_the_native_call = 2
    for _ in range(steps_up_to_the_native_call):
        await asyncio.sleep(0)
    assert len(set(state.pending) - earlier) > 0, 'the operation has not called the engine yet'
    _ = task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def signaling_changes(pc: webrtc.RTCPeerConnection, count: int) -> Awaitable[list[webrtc.RTCSignalingState]]:  # ruff: ignore[unused-async]
    states: list[webrtc.RTCSignalingState] = []
    done: asyncio.Future[list[webrtc.RTCSignalingState]] = asyncio.get_running_loop().create_future()

    def on_change(_event: webrtc.Event) -> None:
        states.append(pc.signaling_state)
        if len(states) == count:
            done.set_result(states)

    pc.on('signalingstatechange', on_change)
    return asyncio.wait_for(done, TIMEOUT)


def test_negotiations_show_every_state_and_the_last_descriptions(idle_events: IdleEvents) -> None:
    """Unapplied negotiations show the last descriptions once fired."""
    pc, events, _other = idle_events
    changes = events.run_until_complete(signaling_changes(pc, 2 * NEGOTIATIONS))

    async def negotiate() -> None:
        offer = await remote_offer()
        for _ in range(NEGOTIATIONS):
            await cancelled_once_called(pc.set_remote_description(offer))
            await cancelled_once_called(pc.set_local_description())

    events.run_until_complete(negotiate())

    states = events.run_until_complete(changes)

    assert states == [webrtc.RTCSignalingState.have_remote_offer, webrtc.RTCSignalingState.stable] * NEGOTIATIONS
    assert pc.local_description is not None
    assert pc.local_description.type == webrtc.RTCSdpType.answer
    assert pc.remote_description is not None
    assert pc.remote_description.type == webrtc.RTCSdpType.offer


async def _offer_behind_a_remote_offer(pc: webrtc.RTCPeerConnection) -> Awaitable[object]:
    await cancelled_once_called(pc.set_remote_description(await remote_offer()))
    return pc.create_offer()


async def _own_offer_behind_a_remote_offer(pc: webrtc.RTCPeerConnection) -> Awaitable[object]:
    own = await pc.create_offer()
    await cancelled_once_called(pc.set_remote_description(await remote_offer()))
    return pc.set_local_description(own)


async def _answer_behind_an_answer(pc: webrtc.RTCPeerConnection) -> Awaitable[object]:
    await pc.set_remote_description(await remote_offer())
    await cancelled_once_called(pc.set_local_description())
    return pc.create_answer()


async def _remote_answer_behind_a_rollback(pc: webrtc.RTCPeerConnection) -> Awaitable[object]:
    pc.add_transceiver(webrtc.MediaType.audio)
    await pc.set_local_description()
    assert pc.local_description is not None
    answer = await generate_answer(webrtc.RTCSessionDescriptionInit('offer', pc.local_description.sdp))
    await cancelled_once_called(pc.set_local_description(webrtc.RTCSessionDescriptionInit('rollback')))
    return pc.set_remote_description(answer)


@pytest.mark.parametrize(
    'refused_behind',
    [
        _offer_behind_a_remote_offer,
        _own_offer_behind_a_remote_offer,
        _answer_behind_an_answer,
        _remote_answer_behind_a_rollback,
    ],
)
@pytest.mark.asyncio
async def test_operations_meet_the_actual_state(
    pc: webrtc.RTCPeerConnection,
    refused_behind: Callable[[webrtc.RTCPeerConnection], Awaitable[Awaitable[object]]],
) -> None:
    """The state shown before the event of a change lets them through; the engine's state refuses them."""
    refused = await refused_behind(pc)

    with pytest.raises(webrtc.InvalidStateError):
        _ = await refused


async def _started_operation(pc: webrtc.RTCPeerConnection) -> Operation:
    operation = pc._operation()
    await operation.__aenter__()  # ruff: ignore[unnecessary-dunder-call]
    return operation


@pytest.mark.parametrize('ends_on_a_loop', [True, False])
def test_deferred_negotiationneeded_fires_on_the_loop_wherever_the_operation_ends(
    idle_events: IdleEvents, *, ends_on_a_loop: bool
) -> None:
    """An operation collected with its task ends on no loop."""
    pc, events, _other = idle_events
    fired: list[asyncio.AbstractEventLoop] = []

    events.run_until_complete(
        called(lambda: pc.on('negotiationneeded', lambda _: fired.append(asyncio.get_running_loop())))
    )
    operation = events.run_until_complete(_started_operation(pc))
    pc.add_transceiver(webrtc.MediaType.audio)
    events.run_until_complete(wait_until(lambda: pc._deferred_negotiation_id is not None, 'the event to be held back'))
    assert fired == []

    if ends_on_a_loop:
        events.run_until_complete(called(operation._end))
    else:
        operation._end()
    events.run_until_complete(wait_until(lambda: len(fired) > 0, 'negotiationneeded'))

    assert fired == [events]


async def _answer_a_glare_as_the_source_changes(mode: str) -> None:
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    first, second, third = (webrtc.VideoTrackGenerator() for _ in range(3))
    sender = caller.add_track(first.track)
    if mode == 'transform':
        sender.transform = webrtc.RTCRtpSFrameEncryptor(webrtc.RTCRtpSFrameEncryptorOptions('AES_128_GCM_SHA256_128'))
    callee.add_track(second.track)
    await caller.set_local_description()
    await callee.set_local_description()

    if mode == 'explicit':
        await caller.set_local_description(webrtc.RTCSessionDescriptionInit(type=webrtc.RTCSdpType.rollback))
    offer = callee.local_description
    assert offer is not None
    await caller.set_remote_description(offer)
    if mode == 'hint':
        first.track.content_hint = 'detail'
    else:
        await sender.replace_track(third.track)
    await caller.set_local_description()
    answer = caller.local_description
    assert answer is not None
    await callee.set_remote_description(answer)

    assert caller.signaling_state == callee.signaling_state == webrtc.RTCSignalingState.stable
    caller.close()
    callee.close()


@pytest.mark.parametrize('mode', ['implicit', 'explicit', 'hint', 'transform'])
@isolated(timeout=seconds(30))
def test_a_source_changed_after_a_rollback_does_not_abort(mode: str) -> None:
    """A rolled back sender forgets its streams, so changing its source doesn't abort the process."""
    asyncio.run(_answer_a_glare_as_the_source_changes(mode))
