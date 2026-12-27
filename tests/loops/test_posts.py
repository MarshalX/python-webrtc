#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Callbacks posted to a loop run on it, or their drop handlers run once it is released."""

from __future__ import annotations

import asyncio
import gc
import threading
import time
import weakref
from typing import Callable

import pytest

import wrtc
from tests.helpers.timing import seconds
from tests.helpers.typed import mistyped
from tests.loops.threads import in_thread
from webrtc.runtime.drain import Drain
from webrtc.runtime.loops import LoopState

TIMEOUT = seconds(5)
MORE_THAN_THE_ALLOCATIONS_OF_A_POST = 40


def _post_expecting(use: str, state: LoopState, ran: list[str]) -> list[str]:
    if use == 'post':
        state.post(lambda: ran.append('posted'))
        return []
    state.post(lambda: ran.append('posted'), dropped=lambda: ran.append('dropped'))
    return ['dropped']


def test_post_from_another_thread_runs_on_the_loop() -> None:
    """A callback posted from another thread runs on the loop's thread; its drop handler doesn't."""
    ran: list[str] = []

    async def schedule() -> None:
        state = LoopState.of(asyncio.get_running_loop())
        done = asyncio.Event()

        def callback() -> None:
            ran.append(threading.current_thread().name)
            done.set()

        loop_thread = threading.current_thread().name
        in_thread(lambda: state.post(callback, dropped=lambda: ran.append('dropped')))
        await asyncio.wait_for(done.wait(), TIMEOUT)

        assert ran == [loop_thread]

    asyncio.run(schedule())


def test_post_of_a_released_loop_runs_the_drop_handler_instead() -> None:
    """A callback queued when its loop is released never runs; its drop handler runs once, a later one drops at once."""
    loop = asyncio.new_event_loop()
    state = LoopState.of(loop)
    ran: list[str] = []
    state.post(lambda: ran.append('queued'), dropped=lambda: ran.append('queued dropped'))

    loop.close()
    state.release()
    state.release()
    state.post(lambda: ran.append('late'), dropped=lambda: ran.append('late dropped'))

    assert ran == ['queued dropped', 'late dropped']


def _ran_by_a_post_to_a_closed_loop(*, allocations_until_collection: int) -> list[str]:
    loop = asyncio.new_event_loop()
    state = LoopState.of(loop)
    ran: list[str] = []
    thresholds = gc.get_threshold()
    gc.collect()
    loop.close()

    gc.set_threshold(gc.get_count()[0] + allocations_until_collection)
    try:
        state.post(lambda: ran.append('posted'), dropped=lambda: ran.append('dropped'))
    finally:
        gc.set_threshold(*thresholds)
    state.release()
    return ran


def test_a_collection_that_releases_the_loop_amid_a_post_does_not_lose_it() -> None:
    ran = [
        _ran_by_a_post_to_a_closed_loop(allocations_until_collection=count)
        for count in range(1, MORE_THAN_THE_ALLOCATIONS_OF_A_POST)
    ]

    assert ran == [['dropped']] * len(ran)


def test_post_held_at_release_runs_its_drop_handler() -> None:
    """A posted callback held behind a completion when its loop is released runs its drop handler, never itself."""
    loop = asyncio.new_event_loop()
    state = LoopState.of(loop)
    ran: list[str] = []
    token, _ = state.start()
    wrtc._testing.complete(state.mailbox, token, 1)
    state.post(lambda: ran.append('posted'), after_ready=True, dropped=lambda: ran.append('dropped'))

    Drain(state)()
    assert state.progress.held is not None

    loop.close()
    state.release()

    assert ran == ['dropped']


def _wait_for_other_threads(done: Callable[[], bool]) -> None:
    deadline = time.monotonic() + TIMEOUT
    while not done():
        assert time.monotonic() < deadline
        time.sleep(0)


class _LoopWithoutACycle:
    def __init__(self) -> None:
        self.closed = False

    def is_closed(self) -> bool:
        return self.closed


@pytest.mark.parametrize('use', ['post', 'post with a drop handler'])
def test_a_state_outliving_its_loop_is_released_by_its_next_use(use: str) -> None:
    """Posts and calls are dropped, and new calls fail."""
    loop = _LoopWithoutACycle()
    state = LoopState.of(mistyped(loop))
    gone = weakref.ref(loop)
    del loop
    _wait_for_other_threads(lambda: gone() is None)
    ran: list[str] = []

    expected = _post_expecting(use, state, ran)
    _wait_for_other_threads(lambda: state.mailbox.closed and ran == expected)

    assert state._posted == {}
    with pytest.raises(RuntimeError, match='the loop of the state is gone'):
        state.start()


@pytest.mark.parametrize('use', ['post', 'post with a drop handler'])
def test_a_post_to_a_closed_loop_releases_its_state(use: str) -> None:
    """Only the drop handler runs."""
    loop = asyncio.new_event_loop()
    state = LoopState.of(loop)
    loop.close()
    ran: list[str] = []

    expected = _post_expecting(use, state, ran)
    _wait_for_other_threads(lambda: state.mailbox.closed and ran == expected)

    assert LoopState.find(state.mailbox.id) is None
    state.post(lambda: ran.append('late'))
    assert state._posted == {}
    assert ran == expected


def test_post_released_before_it_runs_runs_the_drop_handler_only() -> None:
    ran: list[str] = []

    async def release() -> None:
        state = LoopState.of(asyncio.get_running_loop())
        state.post(lambda: ran.append('posted'), dropped=lambda: ran.append('dropped'))
        state.release()
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(release())

    assert ran == ['dropped']
