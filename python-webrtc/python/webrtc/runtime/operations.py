#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The operations chain of :obj:`webrtc.RTCPeerConnection`.

An operation (like setting a description) is used as::

    async with connection._operation():
        connection._check_state('do something')
        await later()
        ...  # the native call
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from typing import TYPE_CHECKING, Callable

from webrtc.runtime.loops import LoopState

if TYPE_CHECKING:
    from types import TracebackType


class OperationsChain:
    """Runs the operations of a connection one after another, as the specification requires.

    With none running, an operation starts right away, so its checks fail in the task that called it. After close, a
    pending operation is cancelled, and a new one doesn't wait for it.

    Args:
        on_empty (:obj:`callable`): Called when the last operation ends.
        closed (:obj:`callable`): Whether the connection is closed.
    """

    def __init__(self, on_empty: Callable[[], None], closed: Callable[[], bool]) -> None:
        self._on_empty = on_empty
        self._closed = closed
        self._last: concurrent.futures.Future[None] | None = None
        self._lock_of_last = threading.Lock()

    @property
    def busy(self) -> bool:
        """:obj:`bool`: Whether an operation is running."""
        return self._last is not None and not self._last.done()

    def operation(self) -> Operation:
        """Chains an operation after the ones that are running."""
        return Operation(self)

    def _cancel_if_closed(self) -> None:
        # spec: the steps of an operation are aborted, it neither resolves nor rejects
        if self._closed():
            raise asyncio.CancelledError

    def _after(
        self, previous: concurrent.futures.Future[None], done: concurrent.futures.Future[None]
    ) -> asyncio.Future[None]:
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        state = LoopState.of(waiter.get_loop())

        def resume() -> None:
            cancelled_meanwhile = waiter.done()
            if not cancelled_meanwhile:
                waiter.set_result(None)

        def end_as_its_loop_closed() -> None:
            self._end(done)

        def on_previous_done(_: concurrent.futures.Future[None]) -> None:
            state.post(resume, after_ready=True, dropped=end_as_its_loop_closed)

        previous.add_done_callback(on_previous_done)
        return waiter

    def _end(self, done: concurrent.futures.Future[None]) -> None:
        already_ended_as_its_loop_closed = concurrent.futures.InvalidStateError
        try:
            done.set_result(None)
        except already_ended_as_its_loop_closed:
            return

        if self._last is done:
            self._on_empty()


class Operation:
    """An operation of the chain, used with ``async with``.

    Not an async generator: a loop's ``shutdown_asyncgens()`` would close one under a suspended operation, whose end
    then fails as an unraisable error that keeps its frames and their connections.
    """

    __slots__ = ('_chain', '_done', '_previous')

    def __init__(self, chain: OperationsChain) -> None:
        self._chain = chain
        self._done: concurrent.futures.Future[None] | None = None
        self._previous: concurrent.futures.Future[None] | None = None

    async def __aenter__(self) -> None:
        chain = self._chain
        if chain._closed():
            return

        done: concurrent.futures.Future[None] = concurrent.futures.Future()
        with chain._lock_of_last:
            previous = chain._last
            chain._last = done
        self._done = done
        self._previous = previous

        if previous is not None and not previous.done():
            try:
                await chain._after(previous, done)
            except BaseException:
                self._end()
                raise

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        if self._done is None:
            return
        cancelled_or_exiting = exc_type is not None and not issubclass(exc_type, Exception)
        try:
            if not cancelled_or_exiting:
                self._chain._cancel_if_closed()
        finally:
            self._end()

    def _end(self) -> None:
        chain = self._chain
        done = self._done
        previous = self._previous
        if done is None:
            return

        cancelled_while_waiting = previous is not None and not previous.done()
        if previous is not None and cancelled_while_waiting:
            previous.add_done_callback(lambda _: chain._end(done))
        else:
            chain._end(done)


async def later() -> None:
    """Waits for a later task, where the operations of a connection take effect.

    A track added right after set_remote_description() is added before the description is applied.
    """
    await asyncio.sleep(0)
