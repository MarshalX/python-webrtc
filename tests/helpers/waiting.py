#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Waits for a condition, an event, or what libwebrtc queued so far."""

from __future__ import annotations

import asyncio
import inspect
import time
from typing import TYPE_CHECKING, Callable, Protocol, TypeVar, cast

from typing_extensions import Never

import wrtc
from tests.helpers.timing import seconds
from webrtc.runtime import loops

if TYPE_CHECKING:
    from collections.abc import Awaitable

    import webrtc

_T = TypeVar('_T')
WAIT = seconds(10)
QUIET_PERIOD = 0.3


async def called(function: Callable[[], _T | Awaitable[_T]]) -> _T:
    """Calls the function, awaiting an awaitable result."""
    result = function()
    return await result if inspect.isawaitable(result) else result


async def wait_until(predicate: Callable[[], object], what: str, timeout: float = WAIT) -> None:
    """Polls until the predicate (a function or a coroutine function) is true.

    Raises:
        TimeoutError: The predicate isn't true in time, the message names what it waited for.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not bool(await called(predicate)):
        if loop.time() > deadline:
            msg = f'Timed out waiting for {what}'
            raise TimeoutError(msg)
        await asyncio.sleep(0.05)


async def wait_progressing(
    progress: Callable[[], float | Awaitable[float]],
    done: Callable[[], object],
    what: str,
    *,
    stall: float = 10,
) -> None:
    """Polls until ``done()`` while ``progress()`` (a function or a coroutine function) grows.

    A slow run goes on, one stuck ``stall`` seconds fails.

    Raises:
        TimeoutError: Nothing progressed for ``stall`` seconds; the message names what it waited for.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + stall
    last = await called(progress)
    while not bool(done()):
        # race: one poll may outlast the deadline on a busy loop, so progress counts before it
        current = await called(progress)
        if current > last:
            deadline = loop.time() + stall
            last = current
        if loop.time() > deadline:
            msg = f'Timed out waiting for {what}: no progress for {stall} s, at {last}'
            raise TimeoutError(msg)
        await asyncio.sleep(0.05)


def block_until_queued(count: int, mailbox: wrtc.Mailbox | None = None, timeout: float | None = None) -> None:
    """Blocks the loop until that many events wait in its mailbox (the running loop's), so none is delivered."""
    if mailbox is None:
        mailbox = loops.LoopState.of(asyncio.get_running_loop()).mailbox
    deadline = time.monotonic() + (seconds(5) if timeout is None else timeout)
    while len(mailbox) < count and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(mailbox) >= count


async def delivered() -> None:
    """Returns once the events libwebrtc's threads queued so far were delivered on this loop, handlers called.

    A deterministic stand-in for sleeping until nothing more happens: queued events go before it.
    """
    wrtc._testing.flush()
    loop = asyncio.get_running_loop()
    done: asyncio.Future[None] = loop.create_future()
    loops.LoopState.of(loop).post(lambda: done.set_result(None))
    await done
    await next_task()


def report_first_exception(reported: asyncio.Future[dict[str, object]]) -> None:
    """Sets the running loop's exception handler to set the future to the first context it gets."""

    def handle(_loop: asyncio.AbstractEventLoop, context: dict[str, object]) -> None:
        if not reported.done():
            reported.set_result(context)

    asyncio.get_running_loop().set_exception_handler(handle)


class NamedEvents(Protocol):
    """An event target with untyped names."""

    def on(self, name: str, handler: Callable[[webrtc.Event], object], /) -> object: ...

    def off(self, name: str, handler: Callable[[webrtc.Event], object], /) -> None: ...


def wait_for_event(
    target: webrtc.EventTarget[Never],
    name: str,
    timeout: float = WAIT,
    *,
    predicate: Callable[[webrtc.Event], bool] | None = None,
) -> Awaitable[webrtc.Event]:
    """Registers for the next event of a type (the next one the predicate accepts, if given) right away.

    Returns:
        An awaitable of the event.
    """
    future = asyncio.get_running_loop().create_future()
    events = cast('NamedEvents', target)

    def on_event(event: webrtc.Event) -> None:
        if not future.done() and (predicate is None or predicate(event)):
            events.off(name, on_event)
            future.set_result(event)

    _ = events.on(name, on_event)
    return asyncio.wait_for(future, timeout)


def run_one_iteration(loop: asyncio.AbstractEventLoop) -> None:
    """Runs what is ready, but not the callbacks that adds, and stops the loop."""
    _ = loop.call_soon(loop.stop)
    loop.run_forever()


async def next_task() -> None:
    """Lets the current task end, like awaiting a timer.

    What a task keeps until it ends (like the parameters of a sender) expires, and callbacks posted meanwhile run.
    asyncio.sleep(0) doesn't end it: the code it resumes is like a microtask of the same task.
    On uvloop a timer without a delay is a ready callback too, so there only delivered() ends it.
    """
    loop = asyncio.get_running_loop()
    timer = loop.create_future()
    loop.call_later(0, timer.set_result, None)
    await timer
