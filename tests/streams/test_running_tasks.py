#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The pipes and methods in progress go on when nothing references them."""

from __future__ import annotations

import asyncio
import gc
import weakref

import pytest

import webrtc
from tests.helpers.waiting import wait_progressing


class Woken:
    """An underlying source of 50 numbers, each pulled when what it waits for (known only weakly) is woken."""

    def __init__(self, waiting: weakref.WeakSet[asyncio.Future[None]]) -> None:
        self.waiting = waiting
        self.next = 0
        self.woken: asyncio.Future[None] | None = None

    def pull(self, controller: webrtc.ReadableStreamDefaultController) -> asyncio.Future[None]:
        woken = self.woken = asyncio.get_running_loop().create_future()
        self.waiting.add(woken)
        woken.add_done_callback(lambda _: self.deliver(controller))
        return woken

    def deliver(self, controller: webrtc.ReadableStreamDefaultController) -> None:
        if self.next == 50:
            controller.close()
        else:
            controller.enqueue(self.next)
            self.next += 1


def wake(waiting: weakref.WeakSet[asyncio.Future[None]]) -> None:
    for woken in list(waiting):
        if not woken.done():
            woken.set_result(None)


@pytest.mark.asyncio
async def test_pipe_goes_on_when_nothing_references_it() -> None:
    """A pipe nobody references goes on: a collected one errored its streams with GeneratorExit."""
    waiting: weakref.WeakSet[asyncio.Future[None]] = weakref.WeakSet()
    written: list[int] = []

    def write(chunk: int, _controller: webrtc.WritableStreamDefaultController) -> None:
        written.append(chunk)

    def start_two_pipes_and_reference_the_last() -> asyncio.Future[None]:
        source = webrtc.ReadableStream(Woken(waiting), webrtc.QueuingStrategy(high_water_mark=0))
        sink = webrtc.WritableStream({'write': write})
        return source.pipe_through(webrtc.TransformStream()).pipe_to(sink)

    done = start_two_pipes_and_reference_the_last()

    def collect_and_wake() -> int:
        gc.collect()
        wake(waiting)
        return len(written)

    await wait_progressing(collect_and_wake, done.done, 'the pipe', stall=5)
    await done

    assert written == list(range(50))


@pytest.mark.asyncio
async def test_pending_start_is_not_collected() -> None:
    """An unreferenced pending start survives gc."""

    class Source:
        def __init__(self) -> None:
            self.started = asyncio.Event()

        async def start(self, _controller: webrtc.ReadableStreamDefaultController) -> None:
            self.started.set()
            await asyncio.get_running_loop().create_future()

    def runs_source_start(task: asyncio.Task[object]) -> bool:
        return getattr(task.get_coro(), '__qualname__', '').endswith('Source.start')

    source = Source()
    stream = webrtc.ReadableStream(source)
    await source.started.wait()

    gc.collect()

    tasks = [task for task in asyncio.all_tasks() if runs_source_start(task)]
    assert len(tasks) == 1
    tasks[0].cancel()
    assert stream is not None
