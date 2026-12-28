#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Runs the records of a loop's mailbox in order, so that the code one of them resumed runs before the next one."""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable, NamedTuple, cast

from webrtc.runtime import lifetime
from webrtc.runtime.ready_queue import ReadyQueue
from webrtc.runtime.state_callback import StateCallback

if TYPE_CHECKING:
    import collections

    from typing_extensions import TypeAlias

    from webrtc.runtime.loops import LoopState
    from webrtc.runtime.native_object import WebRTCObject

    EventName: TypeAlias = str
    Token: TypeAlias = int
    Failed: TypeAlias = bool
    NativeObjectAndArgs: TypeAlias = tuple[object, ...]
    CallbackOrCallArgs: TypeAlias = 'tuple[object, ...] | None'

    EventRecord: TypeAlias = tuple[EventName, Token, Failed, NativeObjectAndArgs]
    TokenRecord: TypeAlias = tuple[None, Token, Failed, CallbackOrCallArgs]


class Item(NamedTuple):
    """A posted callback or a completion, ready to run.

    Attributes:
        run (:obj:`callable`): Runs it.
        resumes (:obj:`bool`): Whether it resumes code, which runs before the next record.
        after_ready (:obj:`bool`): Whether it waits for the callbacks that are ready on the loop.
    """

    run: Callable[[], object]
    resumes: bool
    after_ready: bool


class Progress:
    """How far a loop is with its records, between its drains. Only the thread of the loop changes it.

    Attributes:
        held (:obj:`Item` | :obj:`EventRecord`, optional): The next one to run, taken from the mailbox.
        code_resumed (:obj:`bool`): Whether code that a completion resumed may still run.
        batch_waits (:obj:`bool`): Whether the last batch stopped for code that runs before the next record.
        ready (:obj:`ReadyQueue`, optional): The ready queue of the loop, found by the first drain.
        recent (:obj:`tuple`, optional): The native object and the wrapper of the last event of a batch.
    """

    __slots__ = ('batch_waits', 'code_resumed', 'held', 'ready', 'recent')

    def __init__(self) -> None:
        self.held: Item | EventRecord | None = None
        self.code_resumed = False
        self.batch_waits = False
        self.ready: ReadyQueue | None = None
        self.recent: tuple[object, WebRTCObject[object]] | None = None

    def forget_records(self) -> None:
        """Drops the records of a released loop."""
        self.held = None
        self.recent = None


class Drain(StateCallback):
    """Runs the records of a mailbox on its loop, scheduled as a callback of the loop.

    Args:
        state (:obj:`LoopState`): The state of the loop.
        deferred (:obj:`int`): How many drains in a row waited for other code.

    Attributes:
        MAX_DEFERRALS (:obj:`int`): A busy loop delays a record by this many iterations at most.
        MAX_BATCH (:obj:`int`): How many records run in one iteration of the loop.
    """

    __slots__ = ('_deferred', '_progress')

    MAX_DEFERRALS = 100
    MAX_BATCH = 100

    def __init__(self, state: LoopState, deferred: int = 0) -> None:
        super().__init__(state)
        self._progress = state.progress
        self._deferred = deferred

    def __call__(self) -> None:
        """Runs a batch of the records, or lets other code run first, and schedules the next drain if any are left."""
        records_left = True
        deferred = 0
        try:
            ready = self._ready_queue()
            if self._deferred < self.MAX_DEFERRALS and self._waits_for_other_code(ready):
                deferred = self._deferred + 1
            else:
                records_left = self._run_batch(ready)
        finally:
            self.state.finish_drain(records_left=records_left, deferred=deferred)

    def _ready_queue(self) -> ReadyQueue:
        progress = self._progress
        if progress.ready is None:
            progress.ready = ReadyQueue(self.state.loop)
            self.state.watch()
        return progress.ready

    def _waits_for_other_code(self, ready: ReadyQueue) -> bool:
        progress = self._progress
        if progress.code_resumed:
            return True
        if ready.shows_timers or progress.batch_waits:
            return ready.has_other_code()

        held = self._take()
        return isinstance(held, Item) and held.after_ready and ready.has_other_code()

    def _run_batch(self, ready: ReadyQueue) -> bool:
        progress = self._progress
        if self._take() is None:
            return False

        callbacks = ready.callbacks()
        possible_timers = len(callbacks) if callbacks is not None and not ready.shows_timers else 0
        progress.batch_waits = False
        try:
            for _ in range(self.MAX_BATCH):
                resumes = self._run_held()
                held = self._take()
                if held is None:
                    return False

                after_ready = isinstance(held, Item) and held.after_ready
                if resumes or after_ready or _other_code_is_ready(ready, callbacks, possible_timers):
                    progress.batch_waits = True
                    return True
            return True
        finally:
            progress.recent = None

    def _take(self) -> Item | EventRecord | None:
        progress = self._progress
        while progress.held is None:
            record: EventRecord | TokenRecord | None = self.state.mailbox.take()
            if record is None:
                return None
            progress.held = record if record[0] is not None else self.state.take_item(record)
        return progress.held

    def _run_held(self) -> bool:
        progress = self._progress
        held, progress.held = progress.held, None
        if held is None:
            return False

        self.state.batches.clear()
        if not isinstance(held, Item):
            self._deliver(held)
            return False
        if held.resumes:
            progress.code_resumed = True
            _ = self.state.loop.call_soon(_ResumedCode(self.state))
        _ = held.run()
        return held.resumes

    def _deliver(self, record: EventRecord) -> None:
        name, _, _, args = record
        target = self._wrapper_of(cast('lifetime.Native', args[0]))._event_target()
        if target is not None:
            target._deliver(self.state, name, args[1:])

    def _wrapper_of(self, native: lifetime.Native) -> WebRTCObject[object]:
        recent = self._progress.recent
        if recent is not None and recent[0] is native:
            return recent[1]

        wrapper = lifetime.find(native)
        if wrapper is None:
            return lifetime.wrapper_of(native)
        self._progress.recent = (native, wrapper)
        return wrapper


class _ResumedCode(StateCallback):
    __slots__ = ('_waited',)

    def __init__(self, state: LoopState, waited: int = 0) -> None:
        super().__init__(state)
        self._waited = waited

    def __call__(self) -> None:
        progress = self.state.progress
        ready = progress.ready
        if ready is not None and ready.has_other_code() and self._waited < Drain.MAX_DEFERRALS:
            _ = self.state.loop.call_soon(_ResumedCode(self.state, self._waited + 1))
        else:
            progress.code_resumed = False


def _other_code_is_ready(ready: ReadyQueue, callbacks: collections.deque[object] | None, possible_timers: int) -> bool:
    on_an_unknown_loop = callbacks is None
    if on_an_unknown_loop:
        return True
    return len(callbacks) > possible_timers and ready.has_other_code(possible_timers)
