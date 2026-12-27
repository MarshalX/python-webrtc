#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""What this library keeps per event loop: the mailbox native threads post records to, and all that waits for them.

A native thread posts a record and wakes the loop, which schedules a :obj:`Drain` to run the records in order. When the
loop closes, its state is released: pending calls are cancelled, and handlers and kept objects dropped.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import functools
import gc
import logging
import os
import sys
import threading
import weakref
from typing import TYPE_CHECKING, Callable, ClassVar, NamedTuple

import wrtc
from webrtc.runtime import lifetime
from webrtc.runtime.drain import Drain, Item, Progress
from webrtc.runtime.kept import Kept
from webrtc.runtime.loop_ownership import refuse_at_exit
from webrtc.runtime.state_callback import StateCallback

if TYPE_CHECKING:
    from collections.abc import Generator

    from typing_extensions import Never

    from webrtc.runtime.drain import TokenRecord
    from webrtc.runtime.event_target import EventTarget

_STATE_ATTRIBUTE = '_webrtc'

_states_by_mailbox_id: weakref.WeakValueDictionary[int, LoopState] = weakref.WeakValueDictionary()
_states_of_loops_without_attributes: dict[int, LoopState] = {}
_states_lock = lifetime.fork_safe_lock()

_process_of_the_states = os.getpid()
_thread_running_exit_handlers: int | None = None


class LoopState:
    """The mailbox of an event loop, and what the loop holds for this library until it closes or is collected.

    Args:
        loop (:obj:`asyncio.AbstractEventLoop`): The loop. It holds the state, which only refers to it weakly.

    Attributes:
        exiting (:obj:`bool`): Whether the interpreter exits. No call completes any more, so new ones fail.
        watches_pipe (:obj:`bool`): Whether loops watch a file descriptor to be woken. If not, like on Windows, the
            Dispatcher wakes them.
        mailbox (:obj:`wrtc.Mailbox`): The records of native threads and posted callbacks, in order.
        progress (:obj:`Progress`): How far the loop is with the records.
        pending (:obj:`dict`): The futures of the native calls that didn't complete yet, by token.
        batches (:obj:`dict`): The calls shared by the callers of one iteration, by the object they're made on.
        tasks (:obj:`set`): The running coroutines of handlers. asyncio itself only refers to tasks weakly.
        kept (:obj:`Kept`): The open connections, and the objects without a connection that have handlers.
        targets (:obj:`weakref.WeakSet`): The objects with handlers registered on the loop.
    """

    exiting: ClassVar[bool] = False
    watches_pipe: ClassVar[bool] = True

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop_ref = weakref.ref(loop)
        self.mailbox = wrtc.Mailbox()
        self.progress = Progress()
        self.pending: dict[int, asyncio.Future[object]] = {}
        self.batches: dict[object, asyncio.Future[object]] = {}
        self.tasks: set[asyncio.Future[object]] = set()
        self.kept = Kept()
        self.targets: weakref.WeakSet[EventTarget[Never]] = weakref.WeakSet()

        # cpython: re-entrant, as a collection that releases the state may run under it
        self._lock = threading.RLock()
        self._last_token = 0
        self._posted: dict[int, Item] = {}
        self._drop_handlers: dict[int, Callable[[], object]] = {}
        self._drain_scheduled = False
        self._released = False
        self._tried_to_watch = False
        self._watched_fd: int | None = None
        self._closes_mailbox_when_collected = weakref.finalize(self, self.mailbox.close)

        # race: last, as a fork disowns every registered state
        with _states_lock:
            _states_by_mailbox_id[self.mailbox.id] = self

    @classmethod
    def of(cls, loop: asyncio.AbstractEventLoop) -> LoopState:
        """Returns the loop's state, creating it on first use."""
        try:
            attributes = vars(loop)
        except TypeError:
            return cls._of_loop_without_attributes(loop)

        state: LoopState | None = attributes.get(_STATE_ATTRIBUTE)
        if state is not None:
            return state

        _release_states_of_ended_loops()
        state_of_first_thread: LoopState = attributes.setdefault(_STATE_ATTRIBUTE, cls(loop))
        return state_of_first_thread

    @classmethod
    def _of_loop_without_attributes(cls, loop: asyncio.AbstractEventLoop) -> LoopState:
        loop_id = id(loop)
        with _states_lock:
            state = _states_of_loops_without_attributes.get(loop_id)
        if state is not None:
            return state

        _release_states_of_ended_loops()
        created = cls(loop)
        with _states_lock:
            state_of_first_thread = _states_of_loops_without_attributes.setdefault(loop_id, created)
        _ = weakref.finalize(loop, _release_state_of_collected_loop, loop_id)
        return state_of_first_thread

    @classmethod
    def find(cls, mailbox_id: int | None) -> LoopState | None:
        """Returns the state with a mailbox if its loop is open. That of a closed loop is released."""
        if mailbox_id is None:
            return None

        with _states_lock:
            state = _states_by_mailbox_id.get(mailbox_id)
        if state is None:
            return None

        if state._released or state.loop_ended():
            state.release()
            return None
        return state

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        """:obj:`asyncio.AbstractEventLoop`: The loop. Its own callbacks can rely on it, others may find it gone."""
        loop = self._loop_ref()
        if loop is None:
            msg = 'the loop of the state is gone'
            raise RuntimeError(msg)
        return loop

    def loop_ended(self) -> bool:
        """Returns whether the loop is closed or gone."""
        loop = self._loop_ref()
        return loop is None or loop.is_closed()

    @property
    def drain_scheduled(self) -> bool:
        """:obj:`bool`: Whether a drain of the mailbox is scheduled on the loop."""
        with self._lock:
            return self._drain_scheduled

    def start(self) -> tuple[int, asyncio.Future[object]]:
        """Starts a native call.

        Returns:
            :obj:`tuple`: The token of the call, and the future that its completion settles.

        Raises:
            webrtc.InvalidStateError: If the interpreter is exiting.
        """
        if LoopState.exiting:
            refuse_at_exit()

        future: asyncio.Future[object] = self.loop.create_future()
        with self._lock:
            token = self._new_token()
            self.pending[token] = future
        return token, future

    def post(
        self,
        callback: Callable[[], object],
        *,
        resumes: bool = False,
        after_ready: bool = False,
        dropped: Callable[[], object] | None = None,
    ) -> None:
        """Schedules a callback from any thread, in order with the records of native threads.

        Args:
            callback (:obj:`callable`): The callback.
            resumes (:obj:`bool`): As in :obj:`Item`.
            after_ready (:obj:`bool`): As in :obj:`Item`.
            dropped (:obj:`callable`, optional): Runs instead of the callback if the loop closes first.
        """
        with self._lock:
            token = self._new_token()
            item = Item(self._unless_dropped(token, callback), resumes, after_ready)

            # race: after the allocations, as a collection that they start may release the state under the lock
            accepted = not self._released
            if accepted:
                self._posted[token] = item
                if dropped is not None:
                    self._drop_handlers[token] = dropped

        if accepted:
            self.mailbox.postMarker(token)
            self._schedule_drain()
        elif dropped is not None:
            _ = dropped()

    def _unless_dropped(self, token: int, callback: Callable[[], object]) -> Callable[[], object]:
        def run() -> None:
            with self._lock:
                if self._released:
                    return
                _ = self._drop_handlers.pop(token, None)
            _ = callback()

        return run

    def _new_token(self) -> int:
        self._last_token += 1
        return self._last_token

    def take_item(self, record: TokenRecord) -> Item | None:
        """Takes the callback or the call a record is for, if it's still wanted."""
        _, token, failed, args = record
        with self._lock:
            posted = self._posted.pop(token, None)
            if posted is not None:
                return posted
            future = self.pending.pop(token, None)

        if future is None:
            return None
        settle = functools.partial(_settle, future, args, failed=failed)
        return Item(settle, resumes=True, after_ready=True)

    def _schedule_drain(self) -> None:
        if not self._claim_drain():
            return

        loop = self._loop_ref()
        if loop is None:
            self.release()
            return
        try:
            _ = loop.call_soon_threadsafe(Drain(self))
        except RuntimeError:
            self.release()

    def _claim_drain(self) -> bool:
        with self._lock:
            if self._drain_scheduled or self._released:
                return False
            self._drain_scheduled = True
            return True

    def finish_drain(self, *, records_left: bool, deferred: int) -> None:
        """Ends a drain, and schedules the next one if there are records left.

        Args:
            records_left (:obj:`bool`): Whether the drain knows of any.
            deferred (:obj:`int`): How many drains in a row waited for other code.
        """
        with self._lock:
            # race: a record posted since the drain looked didn't wake the loop, as a drain was scheduled
            records_left = records_left or self.progress.held is not None or len(self.mailbox) > 0
            self._drain_scheduled = records_left
        if records_left:
            _ = self.loop.call_soon(Drain(self, deferred))

    def watch(self) -> None:
        """Has native threads wake the loop through a file descriptor, which is faster than through the Dispatcher."""
        with self._lock:
            if self._tried_to_watch or self._released:
                return
            self._tried_to_watch = True
            fd = self.mailbox.enableWake() if LoopState.watches_pipe else None
            failure = self._add_reader(fd) if fd is not None else None

        loop_has_no_readers = isinstance(failure, NotImplementedError)
        if failure is not None and not loop_has_no_readers:
            logging.getLogger(__name__).warning('Waking an event loop without its reader: %r', failure)

    def _add_reader(self, fd: int) -> Exception | None:
        try:
            self.loop.add_reader(fd, _Wake(self))
        except BaseException as error:
            self.mailbox.disableWake()
            if isinstance(error, Exception):
                return error
            raise
        self._watched_fd = fd
        return None

    def _stop_watching(self) -> None:
        with self._lock:
            fd, self._watched_fd = self._watched_fd, None

        loop = self._loop_ref()
        if fd is not None and loop is not None and not loop.is_closed():
            _call_on_thread_of(loop, functools.partial(loop.remove_reader, fd))

    def _on_wake(self) -> None:
        fd_still_wakes = self.mailbox.ackWake()
        if not fd_still_wakes:
            self._stop_watching()

        if self._claim_drain():
            Drain(self)()

    def remember(self, target: EventTarget[Never]) -> None:
        """Remembers an object with handlers on the loop, which are removed when the loop closes."""
        with self._lock:
            self.targets.add(target)

    def release(self) -> None:
        """Drops all the state holds and closes its mailbox, once the loop is closed or gone, or at exit."""
        # race: looks without the lock, as a collection mustn't wait for a release on another thread
        detached = None if self._released else self._detach()
        if detached is None or sys.is_finalizing():
            self.mailbox.close()
            return

        self._stop_watching()
        self.mailbox.close()
        for drop in detached.drop_handlers:
            _ = drop()

        loop = self._loop_ref()
        if loop is not None:
            _call_on_thread_of(loop, functools.partial(detached.let_go, loop))

    def _detach(self) -> _Detached | None:
        with _acquired_unless_finalizing(self._lock) as acquired:
            if not acquired or self._released:
                return None

            self._released = True
            self._drain_scheduled = False
            detached = _Detached(list(self.pending.values()), list(self._drop_handlers.values()), list(self.targets))
            self.pending.clear()
            self._drop_handlers.clear()
            self.targets.clear()
            self._posted.clear()
            self.progress.forget_records()
            self.tasks.clear()
            self.kept.end()
            return detached

    def _leave_to_parent(self) -> None:
        # race: another thread of the parent may have held it
        self._lock = threading.RLock()
        loop = self._loop_ref()
        if loop is not None:
            with contextlib.suppress(TypeError):
                _ = vars(loop).pop(_STATE_ATTRIBUTE, None)

        # os: the child shares the epoll of its parent, so removing the reader would stop the parent's too
        self._watched_fd = None
        _ = self._closes_mailbox_when_collected.detach()
        lifetime.left_to_parent.extend((self.mailbox, self.progress.held, self.progress.recent))
        lifetime.left_to_parent.extend((list(self.tasks), self.kept.objects(), dict(self._posted), dict(self.batches)))
        self.mailbox = wrtc.Mailbox()
        lifetime.left_to_parent.append(self._detach())


class _Detached(NamedTuple):
    pending: list[asyncio.Future[object]]
    drop_handlers: list[Callable[[], object]]
    targets: list[EventTarget[Never]]

    def let_go(self, loop: asyncio.AbstractEventLoop) -> None:
        if not loop.is_closed():
            for future in self.pending:
                _ = future.cancel()
        for target in self.targets:
            target._released(loop)


class _Wake(StateCallback):
    __slots__ = ()

    def __call__(self) -> None:
        self.state._on_wake()


def running_loop() -> asyncio.AbstractEventLoop | None:
    """Returns the event loop running in this thread, if any."""
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _call_on_thread_of(loop: asyncio.AbstractEventLoop, callback: Callable[[], object]) -> None:
    runs_on_another_thread = loop.is_running() and loop is not running_loop()
    if not runs_on_another_thread:
        _ = callback()
        return

    closed_meanwhile = RuntimeError
    with contextlib.suppress(closed_meanwhile):
        _ = loop.call_soon_threadsafe(callback)


def _settle(future: asyncio.Future[object], args: tuple[object, ...] | None, *, failed: bool) -> None:
    cancelled_meanwhile = future.done()
    if cancelled_meanwhile:
        return

    result = args[0] if args is not None and len(args) > 0 else None
    if failed and isinstance(result, BaseException):
        future.set_exception(result)
    else:
        future.set_result(result)


@contextlib.contextmanager
def _acquired_unless_finalizing(lock: threading.RLock) -> Generator[bool, None, None]:
    # cpython: a daemon thread stopped by the finalization never releases its locks
    acquired = lock.acquire(blocking=not sys.is_finalizing())
    try:
        yield acquired
    finally:
        if acquired:
            lock.release()


def _wake_loop_of(mailbox_id: int) -> None:
    with _states_lock:
        state = _states_by_mailbox_id.get(mailbox_id)
    if state is not None:
        state._schedule_drain()


def _release_state_of_collected_loop(loop_id: int) -> None:
    state: LoopState | None = None
    with _acquired_unless_finalizing(_states_lock) as acquired:
        if acquired:
            state = _states_of_loops_without_attributes.pop(loop_id, None)
    if state is not None:
        state.release()


def _release_states_of_ended_loops() -> None:
    states: list[LoopState] = []
    with _acquired_unless_finalizing(_states_lock) as acquired:
        if acquired:
            states = list(_states_by_mailbox_id.values())

    for state in states:
        if state.loop_ended():
            state.release()


def _on_garbage_collection(phase: str, _info: dict[str, int]) -> None:
    # cpython: at exit, a daemon thread may stop inside a release for good, with the locks it holds
    exiting = LoopState.exiting or sys.is_finalizing()
    if phase != 'start' or exiting:
        return

    in_unprepared_child_of_a_fork = os.getpid() != _process_of_the_states
    if not in_unprepared_child_of_a_fork:
        _release_states_of_ended_loops()


def _release_every_state_at_exit() -> None:
    global _thread_running_exit_handlers  # ruff: ignore[global-statement]
    _thread_running_exit_handlers = threading.get_ident()
    LoopState.exiting = True

    with _states_lock:
        states = list(_states_by_mailbox_id.values())
    for state in states:
        state.release()


def leave_states_to_parent() -> None:
    """Forgets the states of the parent process, in the child of a fork, without touching what they hold."""
    global _process_of_the_states  # ruff: ignore[global-statement]
    states = list(_states_by_mailbox_id.values())
    _states_by_mailbox_id.clear()
    _states_of_loops_without_attributes.clear()
    for state in states:
        state._leave_to_parent()

    _process_of_the_states = os.getpid()
    forked_by_an_exit_handler = _thread_running_exit_handlers == threading.get_ident()
    if not forked_by_an_exit_handler:
        LoopState.exiting = False


gc.callbacks.append(_on_garbage_collection)
wrtc._set_wake(_wake_loop_of)
# cpython: the last registered handler runs first, so this one runs before the Dispatcher's, registered by wrtc
_ = atexit.register(_release_every_state_at_exit)
