#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The order callbacks, completions and the code they resume run in, and how many run in one iteration."""

from __future__ import annotations

import asyncio
import collections
import gc
import weakref
from typing import TYPE_CHECKING, Callable

import pytest

import webrtc
import wrtc
from tests.helpers.timing import seconds
from tests.helpers.waiting import called
from tests.loops.threads import in_thread
from webrtc.runtime.drain import Drain
from webrtc.runtime.loops import LoopState
from webrtc.runtime.ready_queue import ReadyQueue

if TYPE_CHECKING:
    from collections.abc import Coroutine

TIMEOUT = seconds(5)


def _new_uvloop() -> asyncio.AbstractEventLoop:
    uvloop = pytest.importorskip('uvloop')
    loop: asyncio.AbstractEventLoop = uvloop.new_event_loop()
    return loop


def _on_asyncio_and_uvloop(
    scenario: Callable[[], Coroutine[object, object, None]],
) -> Callable[[Callable[[], asyncio.AbstractEventLoop]], None]:
    @pytest.mark.parametrize('new_loop', [asyncio.new_event_loop, _new_uvloop], ids=['asyncio', 'uvloop'])
    def run(new_loop: Callable[[], asyncio.AbstractEventLoop]) -> None:
        loop = new_loop()
        try:
            loop.run_until_complete(asyncio.wait_for(scenario(), TIMEOUT))
        finally:
            loop.close()

    return run


async def _drains_of_callbacks_posted_at_once(state: LoopState, records: int) -> int:
    loop = asyncio.get_running_loop()
    ran: list[int] = []
    drains = 0
    done = loop.create_future()
    run_drain = Drain.__call__

    def counted(drain: Drain) -> None:
        nonlocal drains
        drains += 1
        run_drain(drain)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Drain, '__call__', counted)
        for i in range(records):
            state.post(lambda i=i: ran.append(i))
        state.post(lambda: done.set_result(None))
        await done

    assert ran == list(range(records))
    return drains


@_on_asyncio_and_uvloop
async def test_posted_callbacks_run_before_later_timers() -> None:
    """Callbacks posted before a timer run before it."""
    loop = asyncio.get_running_loop()
    state = LoopState.of(loop)
    order: list[int | str] = []
    for i in range(10):
        state.post(lambda i=i: order.append(i))
    wrtc._testing.dispatcher_idle()

    timer = loop.create_future()

    def on_timer() -> None:
        order.append('timer')
        timer.set_result(None)

    loop.call_later(0, on_timer)
    await timer

    assert order == [*range(10), 'timer']


@_on_asyncio_and_uvloop
async def test_completions_from_native_threads_settle_in_order() -> None:
    """Cross-thread completions settle in order."""
    state = LoopState.of(asyncio.get_running_loop())
    started = [state.start() for _ in range(10)]
    order: list[int] = []
    for i, (_, future) in enumerate(started):
        future.add_done_callback(lambda _future, i=i: order.append(i))

    def complete_all() -> None:
        for i, (token, _) in enumerate(started):
            wrtc._testing.complete(state.mailbox, token, i * 10)

    in_thread(complete_all)
    results = await asyncio.gather(*(future for _, future in started))

    assert results == [i * 10 for i in range(10)]
    assert order == list(range(10))
    assert state.pending == {}


@_on_asyncio_and_uvloop
async def test_microtasks_of_a_callback_run_before_the_next_one() -> None:
    """call_soon runs before the next posted callback."""
    loop = asyncio.get_running_loop()
    state = LoopState.of(loop)
    order: list[str] = []
    done = loop.create_future()

    def first() -> None:
        order.append('first')
        loop.call_soon(order.append, 'microtask')

    def second() -> None:
        order.append('second')
        done.set_result(None)

    state.post(first)
    state.post(second)
    await done

    assert order == ['first', 'microtask', 'second']


@_on_asyncio_and_uvloop
async def test_resumed_code_runs_before_the_next_callback_only() -> None:
    """Resumed code runs before the next callback."""
    loop = asyncio.get_running_loop()
    state = LoopState.of(loop)
    order: list[str] = []
    resumed = asyncio.Event()

    async def awaiting() -> None:
        await resumed.wait()
        order.append('resumed')
        await asyncio.sleep(0)
        order.append('resumed again')

    task = loop.create_task(awaiting())
    await asyncio.sleep(0)

    after_next = loop.create_future()
    state.post(resumed.set, resumes=True)
    state.post(lambda: order.append('next'))
    state.post(lambda: after_next.set_result(None))
    await task
    await after_next

    assert order == ['resumed', 'resumed again', 'next']

    timer = loop.create_future()
    state.post(lambda: order.append('later'))
    loop.call_later(0, timer.set_result, None)
    await timer

    assert order[-1] == 'later'


@_on_asyncio_and_uvloop
async def test_code_awaiting_a_completion_runs_before_the_next_record() -> None:
    """Awaiter resumes before later records."""
    loop = asyncio.get_running_loop()
    state = LoopState.of(loop)
    order: list[str] = []
    token, future = state.start()

    async def awaiting() -> None:
        order.append(f'result {await future}')
        await asyncio.sleep(0)
        order.append('resumed again')

    task = loop.create_task(awaiting())
    await asyncio.sleep(0)

    in_thread(lambda: wrtc._testing.complete(state.mailbox, token, 1))
    after_next = loop.create_future()
    state.post(lambda: order.append('next'))
    state.post(lambda: after_next.set_result(None))
    await task
    await after_next

    assert order == ['result 1', 'resumed again', 'next']


@_on_asyncio_and_uvloop
async def test_code_started_by_a_callback_runs_before_the_next_one() -> None:
    """Every step of a task runs before the next callback, whatever was ready before."""
    loop = asyncio.get_running_loop()
    state = LoopState.of(loop)
    order: list[str] = []
    tasks: list[asyncio.Task[None]] = []
    done = loop.create_future()

    async def steps() -> None:
        for i in range(3):
            order.append(f'step {i}')
            await asyncio.sleep(0)

    state.post(lambda: tasks.append(loop.create_task(steps())))
    state.post(lambda: order.append('next'))
    state.post(lambda: done.set_result(None))
    loop.call_later(0, lambda: None)
    await done

    assert order == ['step 0', 'step 1', 'step 2', 'next']


@_on_asyncio_and_uvloop
async def test_a_completion_waits_for_code_that_is_running() -> None:
    loop = asyncio.get_running_loop()
    state = LoopState.of(loop)
    order: list[str] = []
    token, future = state.start()
    future.add_done_callback(lambda _future: order.append('completed'))

    async def steps() -> None:
        for i in range(3):
            order.append(f'step {i}')
            await asyncio.sleep(0)

    in_thread(lambda: wrtc._testing.complete(state.mailbox, token, 1))
    wrtc._testing.dispatcher_idle()
    await asyncio.gather(steps(), future)

    assert order == ['step 0', 'step 1', 'step 2', 'completed']


@_on_asyncio_and_uvloop
async def test_a_stream_of_records_runs_in_batches() -> None:
    state = LoopState.of(asyncio.get_running_loop())
    batches = 3

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Drain, 'MAX_BATCH', 10)
        drains = await _drains_of_callbacks_posted_at_once(state, batches * Drain.MAX_BATCH)

    assert batches <= drains <= batches + 2


@pytest.mark.asyncio
async def test_records_run_one_per_iteration_on_a_loop_with_an_unknown_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    def unknown(_queue: ReadyQueue) -> None:
        return None

    monkeypatch.setattr(ReadyQueue, 'callbacks', unknown)
    state = LoopState.of(asyncio.get_running_loop())

    assert await _drains_of_callbacks_posted_at_once(state, 10) >= 10


def test_the_ready_queue_of_uvloop_is_told_from_other_queues_and_not_kept() -> None:
    loop = _new_uvloop()
    vars(loop)['others'] = collections.deque()
    state = loop.run_until_complete(called(lambda: LoopState.of(asyncio.get_running_loop())))
    assert loop.run_until_complete(_drains_of_callbacks_posted_at_once(state, 10)) < 10
    ready = state.progress.ready
    assert ready is not None
    queue = ready.callbacks()
    assert queue is not None
    assert queue is not vars(loop)['others']

    loop_ref = weakref.ref(loop)
    loop.close()
    del loop, queue
    gc.collect()

    assert loop_ref() is None
    assert ready.callbacks() is None


@pytest.mark.asyncio
async def test_completion_of_an_unknown_call_is_skipped() -> None:
    """The records after it still run."""
    state = LoopState.of(asyncio.get_running_loop())
    token, future = state.start()
    in_thread(lambda: wrtc._testing.complete(state.mailbox, token + 1000, 1))
    in_thread(lambda: wrtc._testing.complete(state.mailbox, token, 2))

    assert await asyncio.wait_for(future, TIMEOUT) == 2
    assert state.pending == {}


def test_an_interrupted_drain_runs_again() -> None:
    """Ctrl-C as the loop starts to deliver doesn't stop its later deliveries."""
    loop = asyncio.new_event_loop()

    async def stats() -> webrtc.RTCStatsReport:
        return await asyncio.wait_for(pc.get_stats(), seconds(5))

    def interrupted(_drain: Drain, _ready: ReadyQueue) -> bool:
        patch.undo()
        raise KeyboardInterrupt

    patch = pytest.MonkeyPatch()
    pc = loop.run_until_complete(called(webrtc.RTCPeerConnection))
    try:
        assert len(loop.run_until_complete(stats())) > 0
        patch.setattr(Drain, '_waits_for_other_code', interrupted)
        with pytest.raises(KeyboardInterrupt):
            loop.run_until_complete(stats())

        assert len(loop.run_until_complete(stats())) > 0
    finally:
        pc.close()
        loop.close()
