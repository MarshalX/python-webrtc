#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""call_native and mailbox completions."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from typing import Callable

import pytest

import webrtc
import wrtc
from tests.helpers.isolation import isolated
from tests.helpers.timing import seconds
from webrtc.runtime import loops
from webrtc.runtime.loops import LoopState
from webrtc.runtime.native_calls import call_native


def _in_thread(target: Callable[[], None]) -> None:
    thread = threading.Thread(target=target)
    thread.start()
    thread.join()


@pytest.mark.asyncio
async def test_a_native_call_returns_its_result() -> None:
    def method(mailbox: wrtc.Mailbox, token: int, *numbers: int) -> None:
        _in_thread(lambda: wrtc._testing.complete(mailbox, token, sum(numbers)))

    result = await call_native(method, 1, 2)

    assert result == 3


@pytest.mark.asyncio
async def test_failure_is_raised_as_python_error() -> None:
    def method(mailbox: wrtc.Mailbox, token: int) -> None:
        _in_thread(lambda: wrtc._testing.fail(mailbox, token))

    with pytest.raises(webrtc.RTCException, match='The operation failed'):
        await call_native(method)


@pytest.mark.asyncio
async def test_abandoned_completion_raises_invalid_state_error() -> None:
    """Dropped completion fails the call."""

    def method(mailbox: wrtc.Mailbox, token: int) -> None:
        wrtc._testing.abandon(mailbox, token)

    with pytest.raises(webrtc.InvalidStateError, match='abandoned'):
        await call_native(method)


@pytest.mark.asyncio
async def test_late_completion_after_cancel_is_dropped() -> None:
    """Late completion after cancel is silent."""
    loop = asyncio.get_running_loop()
    errors: list[dict[str, object]] = []
    loop.set_exception_handler(lambda _, context: errors.append(context))
    state = LoopState.of(loop)
    tokens: list[int] = []

    def method(_mailbox: wrtc.Mailbox, token: int) -> None:
        tokens.append(token)

    task = loop.create_task(call_native(method))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    await loop.run_in_executor(None, wrtc._testing.complete, state.mailbox, tokens[0], 1)
    drained_after_the_completion = loop.create_future()
    state.post(lambda: drained_after_the_completion.set_result(None))
    await drained_after_the_completion

    assert errors == []
    assert state.pending == {}


@isolated
def test_exit_cancels_the_calls_of_a_loop_of_another_thread_on_that_thread() -> None:
    """Exit cancels calls on the loop's own thread."""
    started = threading.Event()
    cancelled = threading.Event()

    async def awaiting() -> None:
        state = LoopState.of(asyncio.get_running_loop())
        _, future = state.start()
        started.set()
        with contextlib.suppress(asyncio.CancelledError):
            await future
        cancelled.set()

    # cpython: a loop in debug mode raises when another thread touches it
    thread = threading.Thread(target=asyncio.run, args=(awaiting(),), kwargs={'debug': True}, daemon=True)
    thread.start()
    assert started.wait(seconds(5))

    loops._release_every_state_at_exit()

    assert cancelled.wait(seconds(5))
    thread.join(seconds(5))
    assert not thread.is_alive()


@isolated
def test_calls_at_exit_are_cancelled_and_later_ones_fail_right_away() -> None:
    """Exit cancels calls; later calls fail."""
    loop = asyncio.new_event_loop()
    try:
        state = LoopState.of(loop)
        _, future = state.start()

        loops._release_every_state_at_exit()

        assert future.cancelled()
        assert state.pending == {}
        assert state.mailbox.closed

        def method(_mailbox: wrtc.Mailbox, _token: int) -> None:
            pytest.fail('never called')

        with pytest.raises(webrtc.InvalidStateError, match='exiting'):
            loop.run_until_complete(call_native(method))
    finally:
        loop.close()
