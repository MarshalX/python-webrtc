#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The state of a loop is released with it, or once it closed, with the calls and records it had."""

from __future__ import annotations

import asyncio
import gc
import weakref

import wrtc
from tests.helpers.dispatcher import undrained_event, wait_for_dispatcher_collections
from tests.helpers.isolation import isolated
from tests.helpers.parking import parked
from tests.helpers.timing import seconds
from tests.helpers.typed import mistyped
from tests.helpers.waiting import called
from webrtc.runtime.loops import LoopState

COLLECT_IN_EVERY_LOCKED_REGION = 1


def test_states_are_kept_by_their_loop() -> None:
    loop = asyncio.new_event_loop()
    try:
        state = LoopState.of(loop)
        assert LoopState.of(loop) is state
    finally:
        loop.close()


def test_loops_are_collected_with_what_they_had_queued() -> None:
    """Closed loop is collected with its state."""

    class Held:
        loop: asyncio.AbstractEventLoop

    refs: list[weakref.ref[object]] = []
    for _ in range(5):
        loop = asyncio.new_event_loop()
        held = Held()
        held.loop = loop
        state = LoopState.of(loop)
        _, future = state.start()
        state.post(lambda _held=held: None)
        loop.close()
        refs.extend(weakref.ref(obj) for obj in (loop, held, state, future, state.mailbox))
        del loop, held, state, future

    wait_for_dispatcher_collections()
    gc.collect()

    assert [ref for ref in refs if ref() is not None] == []


def test_closed_loop_held_by_the_user_is_released_on_collection() -> None:
    """Held closed loop's state is released."""
    loop = asyncio.new_event_loop()
    state = LoopState.of(loop)
    _, future = state.start()

    wait_for_dispatcher_collections()
    with undrained_event(state.mailbox):
        loop.close()
        assert not state.mailbox.closed

        gc.collect()

    assert state.mailbox.closed
    assert state.mailbox.dropped == 1
    assert state.pending == {}
    # cpython: a closed loop can't run the callbacks of a cancelled future
    assert not future.cancelled()

    other = asyncio.new_event_loop()
    try:
        released = LoopState.of(other)
        other.close()
        _ = LoopState.of(asyncio.new_event_loop()).mailbox
        assert released.mailbox.closed
    finally:
        other.close()


@isolated(timeout=seconds(60))
def test_collections_under_the_locks_of_the_states_do_not_wait_for_them() -> None:
    """GC sweeps under the state locks without waiting."""
    thresholds = gc.get_threshold()
    gc.set_threshold(COLLECT_IN_EVERY_LOCKED_REGION)
    try:
        for _ in range(10):
            loop = asyncio.new_event_loop()
            state = LoopState.of(loop)
            state.post(lambda: None)
            loop.close()
            state.release()
        wrtc._testing.dispatcher_idle()
    finally:
        gc.set_threshold(*thresholds)


def test_wake_of_a_closed_loop_releases_its_state() -> None:
    loop = asyncio.new_event_loop()
    state = LoopState.of(loop)
    loop.close()

    wrtc._testing.post(state.mailbox, 'event', 1)
    wrtc._testing.dispatcher_idle()

    assert state.mailbox.closed
    assert state.mailbox.dropped == 1


def test_pending_call_at_loop_close_is_released() -> None:
    """Pending operation is released with the loop."""

    async def start_and_leave() -> tuple[weakref.ref[object], weakref.ref[object], wrtc.Mailbox]:
        state = LoopState.of(asyncio.get_running_loop())
        _, future = state.start()
        wrtc._testing.post(state.mailbox, 'event', 1)
        wrtc._testing.post(state.mailbox, 'event', 2)
        await asyncio.sleep(0)
        return weakref.ref(state), weakref.ref(future), state.mailbox

    with parked('dispatcher.wake'):
        state_ref, future_ref, mailbox = asyncio.run(start_and_leave())
        gc.collect()
        assert state_ref() is None
        assert future_ref() is None
        assert mailbox.closed
        assert mailbox.dropped == 2
        assert len(mailbox) == 0

    wrtc._testing.dispatcher_idle()


class _LoopWithoutADict:
    __slots__ = ('__weakref__', 'closed')

    def __init__(self) -> None:
        self.closed = False

    def is_closed(self) -> bool:
        return self.closed


def test_states_of_loops_without_a_dict_are_released_with_them() -> None:
    loop = _LoopWithoutADict()
    state = LoopState.of(mistyped(loop))
    assert LoopState.of(mistyped(loop)) is state
    mailbox = state.mailbox
    state_ref = weakref.ref(state)

    del state, loop
    gc.collect()

    assert state_ref() is None
    assert mailbox.closed


def test_release_of_a_running_loop_cancels_its_calls() -> None:
    """Release while running cancels calls on the loop."""

    def release() -> tuple[LoopState, asyncio.Future[object]]:
        state = LoopState.of(asyncio.get_running_loop())
        _, future = state.start()
        state.release()
        return state, future

    state, future = asyncio.run(called(release))

    assert future.cancelled()
    assert state.pending == {}
