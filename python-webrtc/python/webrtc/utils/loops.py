#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Per-loop mailbox, pending native calls and roots; native threads post records, the loop drains them in order."""

from __future__ import annotations

import asyncio
import atexit
import collections
import contextlib
import functools
import gc
import itertools
import logging
import os
import sys
import threading
import weakref
from typing import TYPE_CHECKING, Callable, ClassVar, NamedTuple, TypeVar, cast

import wrtc
from webrtc.exceptions import InvalidStateError
from webrtc.utils import lifetime

if TYPE_CHECKING:
    from collections.abc import Generator

    from typing_extensions import Concatenate, Never, ParamSpec, TypeAlias

    from webrtc.base import WebRTCObject
    from webrtc.utils.events import EventTarget

    _P = ParamSpec('_P')

    #: (event name, token, failed, args with the native object first)
    _EventRecord: TypeAlias = tuple[str, int, bool, tuple[object, ...]]
    #: an event record, or a marker or completion record: (None, token, failed, args or None)
    _Record: TypeAlias = _EventRecord | tuple[None, int, bool, tuple[object, ...] | None]

_T = TypeVar('_T')


class _Item(NamedTuple):
    """A mailbox record or posted callback, ready to run."""

    run: Callable[[], object]
    #: the code it resumes runs before the next item
    resumes: bool
    #: waits for the loop's ready callbacks
    after_ready: bool


class _Call(NamedTuple):
    """A native call in flight."""

    future: asyncio.Future[object]
    #: weak: a pending call is no root
    target: weakref.ref[EventTarget[Never]] | None


class _Detached(NamedTuple):
    """What a released state held."""

    pending: dict[int, _Call]
    #: drop handlers of the posted callbacks that didn't run
    dropped: list[Callable[[], object]]
    targets: list[EventTarget[Never]]


#: by mailbox id, for Dispatcher wakes
_states: weakref.WeakValueDictionary[int, LoopState] = weakref.WeakValueDictionary()
# re-entrant: gc sweeps at any allocation, even under this lock
_states_lock = threading.RLock()
# a leaf lock: held over int arithmetic only, which never runs gc
_counts_lock = threading.Lock()


@contextlib.contextmanager
def _acquired(lock: threading.RLock) -> Generator[bool, None, None]:
    """Yields whether the lock was taken; never blocks at finalization, where a parked daemon may hold it."""
    if not lock.acquire(blocking=not sys.is_finalizing()):
        yield False
        return
    try:
        yield True
    finally:
        lock.release()


#: the process the states belong to
_owner = os.getpid()

#: the thread running the exit handlers
_exiting_thread: int | None = None

#: states of loops without a ``__dict__``, e.g. uvloop
_held_states: dict[int, LoopState] = {}
_ATTRIBUTE = '_webrtc'


@functools.cache
def checking_roots() -> bool:
    """Whether ``WRTC_CHECK_ROOTS=1`` makes every event check the roots."""
    return os.environ.get('WRTC_CHECK_ROOTS') == '1'


#: failed checks for tests: raised in a drain, they only reach the loop's handler
mismatches: list[str] = []


def record_mismatch(msg: str) -> None:
    """Records a failed check."""
    mismatches.append(msg)


def _unbound(target: EventTarget[Never]) -> str | None:
    """The mismatch of an active object bound to no loop, unless a released loop let go of it."""
    if target._state() is not None:
        return None
    reason = target._activity()
    if reason is None or target._native_obj._orphaned:
        return None
    return f'{type(target).__name__} is active but unbound, with activity {reason!r}'


def check_bound(target: EventTarget[Never]) -> None:
    """Asserts an active object is bound, as only its loop roots it."""
    if not target._rootable:
        return
    loop = _current_loop()
    roots = LoopState.of(loop) if loop is not None and not loop.is_closed() else None
    generation = roots.settled_generation() if roots is not None else 0
    if generation is None:
        # another thread is mid-change, like rebinding it
        return
    msg = _unbound(target)
    if msg is None or (roots is not None and not roots.settled(generation)):
        return
    record_mismatch(msg)
    raise AssertionError(msg)


class LoopState:
    """Per-loop mailbox, pending calls, handler tasks and roots; released when the loop closes or is collected."""

    #: max waits of a drain for other ready callbacks
    MAX_DEFERRALS = 100
    #: max records per loop iteration
    MAX_BATCH = 100
    #: set at exit: completions stop, so new calls fail
    exiting: ClassVar[bool] = False
    #: False wakes every loop through the Dispatcher, as on Windows; for tests
    watches_pipe: ClassVar[bool] = True

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        # weak: the loop holds the state
        self._loop_ref = weakref.ref(loop)
        self.mailbox = wrtc.Mailbox()
        self.pending: dict[int, _Call] = {}
        self.batches: dict[object, asyncio.Future[object]] = {}
        #: kept until done, or they'd be collected
        self.tasks: set[asyncio.Future[object]] = set()
        #: objects kept alive while they can fire a handled event, with the reason
        self.active: dict[EventTarget[Never], str] = {}
        #: objects with handlers here, or bound here with handlers elsewhere
        self.targets: weakref.WeakSet[EventTarget[Never]] = weakref.WeakSet()
        #: activity changes in progress on other threads
        self.changes = 0
        #: bumped on root changes, so a root check can detect a race
        self.generation = 0
        # last pass that stored each root, in a cell (see _store)
        self._read_at: weakref.WeakKeyDictionary[EventTarget[Never], list[int]] = weakref.WeakKeyDictionary()
        self._passes = 0
        self._markers: dict[int, _Item] = {}
        # drop handlers of posted callbacks not run yet, by key
        self._soon: dict[int, Callable[[], object]] = {}
        self._next_key = 0
        # re-entrant, like _states_lock
        self._lock = threading.RLock()
        self._scheduled = False
        self._released = False
        # the last item resumed code that runs before the next one
        self._resumed = False
        # an event record is held as is
        self._held: _Item | _EventRecord | None = None
        # the last batch stopped for ready callbacks that run before the next item
        self._unsettled = False
        # uvloop's ready queue; weak: its callbacks hold the loop
        self._hidden_ready: weakref.ref[collections.deque[object]] | None = None
        # the last event's native object and wrapper, while a batch runs
        self._recent: tuple[object, WebRTCObject[object]] | None = None
        # the mailbox's wake fd while the loop watches it
        self._wake_fd: int | None = None
        # _watch ran: the fd is tried once
        self._watched = False
        # closing the mailbox stops queued records pinning their sources
        self._closing = weakref.finalize(self, self.mailbox.close)
        # last: a fork disowns every state here
        with _states_lock:
            _states[self.mailbox.id] = self

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        """:obj:`asyncio.AbstractEventLoop`: The loop."""
        return self._live_loop

    @property
    def drain_scheduled(self) -> bool:
        """:obj:`bool`: Whether a drain of the mailbox is scheduled on the loop."""
        with self._lock:
            return self._scheduled

    @property
    def _live_loop(self) -> asyncio.AbstractEventLoop:
        """The loop, alive when called from its callbacks."""
        loop = self._loop_ref()
        if loop is None:
            msg = 'the loop of the state is gone'
            raise RuntimeError(msg)
        return loop

    @classmethod
    def of(cls, loop: asyncio.AbstractEventLoop) -> LoopState:
        """Returns the loop's state, creating it on first use."""
        try:
            attributes = vars(loop)
        except TypeError:
            attributes = None
        if attributes is not None:
            state: LoopState | None = attributes.get(_ATTRIBUTE)
            if state is not None:
                return state
            _sweep()
            # atomic: racing threads keep the same state
            shared: LoopState = attributes.setdefault(_ATTRIBUTE, cls(loop))
            return shared

        key = id(loop)
        with _states_lock:
            state = _held_states.get(key)
        if state is None:
            _sweep()
            state = cls(loop)
            with _states_lock:
                state = _held_states.setdefault(key, state)
            _ = weakref.finalize(loop, _forget, key)
        return state

    @classmethod
    def find(cls, mailbox_id: int | None) -> LoopState | None:
        """Returns the state of a mailbox id if its loop is open, else None, releasing a closed loop's state."""
        if mailbox_id is None:
            return None

        with _states_lock:
            state = _states.get(mailbox_id)
        if state is None:
            return None

        loop = state._loop_ref()
        if not state._released and loop is not None and not loop.is_closed():
            return state

        state.release()
        return None

    def start(self, target: EventTarget[Never] | None) -> tuple[int, asyncio.Future[object]]:
        """Returns a token and the future its completion settles; fails at exit."""
        if LoopState.exiting:
            msg = 'The interpreter is exiting'
            raise InvalidStateError(msg)
        future: asyncio.Future[object] = self._live_loop.create_future()
        with self._lock:
            token = self._key()
            self.pending[token] = _Call(future, weakref.ref(target) if target is not None else None)
        return token, future

    def post(
        self,
        callback: Callable[[], object],
        *,
        resumes: bool = False,
        after_ready: bool = False,
        dropped: Callable[[], object] | None = None,
    ) -> None:
        """Schedules a callback in order with the native records (flags as in ``_Item``).

        If the loop is released first, ``dropped`` runs instead, if given: exactly one of them runs.
        """
        with self._lock:
            key = self._key()
            # after allocating: gc may have released the state under the lock
            released = self._released
            if not released:
                self._markers[key] = _Item(self._unless_dropped(key, callback), resumes, after_ready)
                if dropped is not None:
                    self._soon[key] = dropped

        if released:
            if dropped is not None:
                _ = dropped()
            return
        self.mailbox.postMarker(key)
        self._schedule()

    def _unless_dropped(self, key: int, callback: Callable[[], object]) -> Callable[[], object]:
        """The callback of a posted item, which a release that ran its drop handler (held or queued) skips."""

        def run() -> None:
            with self._lock:
                if self._released:
                    return
                _ = self._soon.pop(key, None)
            _ = callback()

        return run

    def _key(self) -> int:
        """Next marker or completion key; call under the lock."""
        self._next_key += 1
        return self._next_key

    def _claim(self) -> bool:
        """Marks a drain scheduled; False if one already is or the state is released."""
        with self._lock:
            if self._scheduled or self._released:
                return False
            self._scheduled = True
            return True

    def _schedule(self) -> None:
        """Schedules one drain from any thread; releases the state if the loop is closed."""
        if not self._claim():
            return

        loop = self._loop_ref()
        if loop is None:
            self.release()
            return
        try:
            _ = loop.call_soon_threadsafe(_Drain(self))
        except RuntimeError:
            self.release()

    def _watch(self) -> None:
        """Has posts wake the loop through the mailbox's fd instead of the Dispatcher, if the loop can watch it."""
        loop = self._live_loop
        with self._lock:
            if self._watched or self._released:
                return
            self._watched = True

            fd = self.mailbox.enableWake() if LoopState.watches_pipe else None
            if fd is None:
                return
            try:
                loop.add_reader(fd, _Wake(self))
            except BaseException as error:
                # this drain's finish takes what a post wrote to the fd meanwhile
                self.mailbox.disableWake()
                if not isinstance(error, Exception):
                    raise
                failure = error
            else:
                self._wake_fd = fd
                return

        # a loop without readers, or one that can't take another (like at the limit of epoll's watches)
        if not isinstance(failure, NotImplementedError):
            logging.getLogger(__name__).warning('Waking an event loop without its reader: %r', failure)

    def _unwatch(self) -> None:
        """Stops watching the wake fd, before the mailbox closes it."""
        with self._lock:
            fd, self._wake_fd = self._wake_fd, None

        loop = self._loop_ref()
        if fd is None or loop is None or loop.is_closed():
            return
        if loop.is_running() and loop is not _current_loop():
            # selectors aren't thread-safe; only exit releases a loop running elsewhere
            with contextlib.suppress(RuntimeError):
                _ = loop.call_soon_threadsafe(loop.remove_reader, fd)
            return
        _ = loop.remove_reader(fd)

    def _on_wake(self) -> None:
        """Empties the wake fd, then drains as a scheduled drain would."""
        if not self.mailbox.ackWake():
            # closed, or a forked child's: the Dispatcher wakes it from now on
            self._unwatch()

        if self._claim():
            self.drain()

    def drain(self, deferred: int = 0) -> None:
        """Runs the mailbox records in order on the loop."""
        more = True
        next_deferred = 0
        # a KeyboardInterrupt leaves the next drain scheduled too
        try:
            if not self._watched:
                self._hidden_ready = _find_hidden_ready(self._live_loop)
                self._watch()

            if self._waits() and self._defers(deferred, resumed=self._resumed):
                next_deferred = deferred + 1
            else:
                more = self._run_batch()
        finally:
            self._finish(more=more, deferred=next_deferred)

    def _finish(self, *, more: bool, deferred: int) -> None:
        """Schedules another drain if anything is left."""
        with self._lock:
            if not more:
                # a post since the last take saw a drain scheduled and skipped its wake
                more = self._held is not None or len(self.mailbox) > 0
            self._scheduled = more
        if more:
            _ = self._live_loop.call_soon(_Drain(self, deferred))

    def _run_batch(self) -> bool:
        """Runs items until one must wait; returns whether any are left."""
        if self._take() is None:
            return False
        # looked up once per batch
        ready = self._ready_queue()
        # what was ready before the batch may be a timer on uvloop: not waited for
        skipped = len(ready) if ready is not None and self._hidden_ready is not None else 0
        self._unsettled = False
        try:
            for _ in range(self.MAX_BATCH):
                resumes = self._run()
                held = self._take()
                if held is None:
                    return False
                after_ready = isinstance(held, _Item) and held.after_ready
                self._unsettled = resumes or after_ready or self._busy(ready, skipped)
                if self._unsettled:
                    return True
            return True
        finally:
            self._recent = None

    def _take(self) -> _Item | _EventRecord | None:
        """Holds and returns the next live item, or event record."""
        while self._held is None:
            record: _Record | None = self.mailbox.take()
            if record is None:
                return None
            if record[0] is None:
                self._held = self._item(record)
            else:
                self._held = record
        return self._held

    def _item(self, record: _Record) -> _Item | None:
        """The item of a marker or a completion record."""
        _, token, failed, args = record
        with self._lock:
            marker = self._markers.pop(token, None)
            if marker is not None:
                return marker
            call = self.pending.pop(token, None)
        if call is None:
            return None
        run = functools.partial(self._settle_call, call, args, failed=failed)
        return _Item(run, resumes=True, after_ready=True)

    def _dispatch_event(self, record: _EventRecord) -> None:
        """Delivers an event record, its native object first, to that object's wrapper, recreating a dead one."""
        name, _, _, args = record
        native = args[0]
        args = args[1:]

        recent = self._recent
        if recent is not None and recent[0] is native:
            wrapper: WebRTCObject[object] | None = recent[1]
        else:
            wrapper = lifetime.find(cast('lifetime.Native', native))
        created = wrapper is None
        if wrapper is None:
            wrapper = lifetime.wrapper_of(cast('lifetime.Native', native))
        else:
            # kept for the batch, as a channel's messages come in a row; a fresh wrapper isn't
            self._recent = (native, wrapper)

        target = wrapper._target()
        if target is None:
            return
        target._deliver(self, name, args)

        # after handlers, so a terminal event's handlers run before unrooting; fresh wrappers aren't rooted
        if created or not target._rootable or not target._changes_activity(name):
            return
        self.update(target)
        if checking_roots():
            self._check_roots()

    @staticmethod
    def _settle_call(call: _Call, args: tuple[object, ...] | None, *, failed: bool) -> None:
        """Settles a call's future and re-evaluates its object."""
        # the caller may have been canceled meanwhile
        if not call.future.done():
            result = args[0] if args is not None and len(args) > 0 else None
            if failed and isinstance(result, BaseException):
                call.future.set_exception(result)
            else:
                call.future.set_result(result)
        target = call.target() if call.target is not None else None
        if target is not None:
            target._update()

    def _run(self) -> bool:
        """Runs the held item; returns whether it resumes code."""
        held, self._held = self._held, None
        if held is None:
            return False
        self.batches.clear()
        if not isinstance(held, _Item):
            self._dispatch_event(held)
            return False
        if held.resumes:
            self._resumed = True
            _ = self._live_loop.call_soon(self._settle)
        _ = held.run()
        return held.resumes

    def _settle(self, deferred: int = 0) -> None:
        # resumed code may span several iterations: wait until nothing else is ready
        if self._defers(deferred, resumed=False):
            _ = self._live_loop.call_soon(self._settle, deferred + 1)
        else:
            self._resumed = False

    def _defers(self, deferred: int, *, resumed: bool) -> bool:
        """Whether an item waits for resumed code or ready callbacks."""
        # bounded, so a busy loop can't starve the mailbox
        return (resumed or self._others_ready()) and deferred < self.MAX_DEFERRALS

    def _waits(self) -> bool:
        """Whether the next item waits for callbacks that were ready before this drain."""
        if self._hidden_ready is None or self._resumed or self._unsettled:
            return True
        # uvloop queues call_later(0) as a plain callback, and items posted before such a timer run first
        held = self._take()
        return isinstance(held, _Item) and held.after_ready

    def _ready_queue(self) -> collections.deque[object] | None:
        """The loop's private queue of ready callbacks, or None on a loop other than asyncio's and uvloop's."""
        if self._hidden_ready is not None:
            return self._hidden_ready()
        ready: object = getattr(self._loop_ref(), '_ready', None)
        return cast('collections.deque[object]', ready) if isinstance(ready, collections.deque) else None

    def _others_ready(self, skipped: int = 0) -> bool:
        """Whether the loop has ready callbacks past ``skipped``, other than timers, its own or this state's."""
        ready = self._ready_queue()
        if ready is None or len(ready) <= skipped:
            return False
        loop = self._loop_ref()
        # copy() holds the deque's lock; iterating races call_soon_threadsafe on free-threaded builds
        for handle in itertools.islice(ready.copy(), skipped, None):
            if not isinstance(handle, asyncio.TimerHandle) and not self._owns(handle, loop):
                return True
        return False

    def _owns(self, handle: object, loop: asyncio.AbstractEventLoop | None) -> bool:
        """Whether a ready handle calls the loop or this state, or is uvloop's and cancelled."""
        if self._hidden_ready is None:
            return self._is_own(getattr(handle, '_callback', None), loop)
        if cast('asyncio.Handle', handle).cancelled():
            return True
        # uvloop's handles don't expose their callback
        return any(self._is_own(each, loop) for each in gc.get_referents(handle))

    def _is_own(self, callback: object, loop: asyncio.AbstractEventLoop | None) -> bool:
        owner: object = callback.state if isinstance(callback, _Callback) else getattr(callback, '__self__', None)
        return owner is self or owner is loop

    def _busy(self, ready: collections.deque[object] | None, skipped: int) -> bool:
        """Whether the next item waits for ready callbacks past ``skipped``, given the ready queue."""
        # on an unknown loop, run one item per iteration
        if ready is None:
            return True
        return len(ready) > skipped and self._others_ready(skipped)

    def update(self, target: EventTarget[Never]) -> None:
        """Roots or unroots an object and its rooted children from their ``_activity()``."""
        if self._released:
            return
        with self._lock:
            # an earlier pass never overwrites a later pass's store
            self._passes += 1
            started = self._passes
            # a connection's close ends its children's activity
            targets = [target, *(c for c in self.active if c._connection is target)]

        # outside the lock: _activity() may block on libwebrtc; only the bound loop roots
        reasons = [(each, each._activity() if each._state() is self else None) for each in targets]

        with self._lock:
            if self._released:
                return
            for each, reason in reasons:
                if not self._store(each, reason, started):
                    return
            with _counts_lock:
                self.generation += 1

        self._recheck(reasons)

    def _recheck(self, reasons: list[tuple[EventTarget[Never], str | None]]) -> None:
        """Updates again the objects just rooted here but unbound, or whose connection closed, meanwhile."""
        # both sweep the roots after it; a root stored after that sweep is caught here
        for target, reason in reasons:
            if reason is not None and (target._state() is not self or self._ended(target)):
                self.update(target)

    @staticmethod
    def _ended(target: EventTarget[Never]) -> bool:
        """Whether an object of a connection, whose close ends its activity, isn't active anymore."""
        return target._connection is not None and target._activity() is None

    def _store(self, target: EventTarget[Never], reason: str | None, started: int) -> bool:
        """Stores a root for a pass unless a later pass did; returns False once released."""
        read_at = self._read_at.get(target)
        if read_at is None:
            read_at = self._read_at.setdefault(target, [0])
        # no allocation between compare and set, so gc can't interleave
        if read_at[0] > started:
            return True
        read_at[0] = started
        if self._released:
            return False
        if reason is None:
            _ = self.active.pop(target, None)
        else:
            self.active[target] = reason
        return True

    def _update_children(self, parent: EventTarget[Never]) -> None:
        """Re-evaluates a connection's rooted children."""
        with self._lock:
            children = [c for c in self.active if c._connection is parent]
        for child in children:
            self.update(child)

    def remember(self, target: EventTarget[Never]) -> None:
        """Adds an object to ``targets``."""
        with self._lock:
            self.targets.add(target)

    def _check_roots(self) -> None:
        """Asserts every object of the loop is rooted iff it's bound here and active, and is bound if it's active."""
        with self._lock:
            generation = self.settled_generation()
            if generation is None:
                # another thread is mid-change
                return
            rooted = set(self.active)
            targets = rooted | set(self.targets)

        # a racing change voids this check; the next one sees it
        msgs: list[str] = []
        for target in targets:
            msg = self._root_mismatch(target, is_rooted=target in rooted)
            if msg is not None:
                msgs.append(msg)
        if not self.settled(generation):
            return

        if len(msgs) > 0:
            record_mismatch(msgs[0])
            raise AssertionError(msgs[0])

    def _root_mismatch(self, target: EventTarget[Never], *, is_rooted: bool) -> str | None:
        """What's wrong with an object's root here, or None."""
        binding = target._state()
        if binding is not self and not is_rooted:
            # its own loop checks it
            return _unbound(target) if binding is None else None

        reason = target._activity() if binding is self else None
        if is_rooted == (reason is not None):
            return None

        rooting = 'rooted' if is_rooted else 'not rooted'
        if binding is self:
            where = ''
        elif binding is not None:
            where = ' and bound elsewhere'
        else:
            where = ' and unbound'
        return f'{type(target).__name__} is {rooting} with activity {reason!r}{where}'

    def changing(self, delta: int) -> None:
        """Counts an activity change another thread starts (1) or ends (-1)."""
        with _counts_lock:
            self.changes += delta
            self.generation += 1

    def settled_generation(self) -> int | None:
        """The root generation, or None while another thread is mid-change."""
        with _counts_lock:
            return self.generation if self.changes == 0 else None

    def settled(self, generation: int) -> bool:
        """Whether no root or activity changed since ``generation``."""
        with _counts_lock:
            return self.changes == 0 and self.generation == generation

    def release(self) -> None:
        """Drops records, pending calls, roots and handlers once the loop is closed or gone; closes the mailbox."""
        # unlocked check: a gc sweep mustn't wait for a release in progress
        if self._released:
            self.mailbox.close()
            return

        others: list[LoopState] = [] if sys.is_finalizing() else _states_elsewhere(self._loop_ref())
        # their roots checks wait while its objects are rebound
        for other in others:
            other.changing(1)
        try:
            self._release()
        finally:
            for other in others:
                other.changing(-1)

    def _release(self) -> None:
        detached = self._detach()
        if detached is None:
            self.mailbox.close()
            return

        if not sys.is_finalizing():
            self._unwatch()

        self.mailbox.close()
        if not sys.is_finalizing():
            for drop in detached.dropped:
                _ = drop()

        loop = self._loop_ref()
        if loop is not None and not sys.is_finalizing():
            _let_go(loop, list(detached.pending.values()), detached.targets)

    def _disown(self) -> None:
        """Leaves what it holds to the parent process, in the child of a fork."""
        # a thread of the parent may have held the lock
        self._lock = threading.RLock()
        loop = self._loop_ref()
        if loop is not None:
            with contextlib.suppress(TypeError):
                _ = vars(loop).pop(_ATTRIBUTE, None)

        # not unwatched: the parent's selector may be shared
        self._wake_fd = None
        _ = self._closing.detach()
        lifetime.inherited.extend((self.mailbox, self._held, self._recent))
        lifetime.inherited.extend((list(self.tasks), dict(self.active), dict(self._markers), dict(self.batches)))
        self.mailbox = wrtc.Mailbox()
        lifetime.inherited.append(self._detach())

    def _detach(self) -> _Detached | None:
        """Marks the state released and takes what it holds, under the lock; None if it already was."""
        with _acquired(self._lock) as acquired:
            if not acquired or self._released:
                return None

            self._released = True
            self._scheduled = False
            pending = self.pending
            self.pending = {}
            dropped = list(self._soon.values())
            self._soon.clear()
            self._markers.clear()
            self._held = None
            self._recent = None
            self.tasks.clear()
            self.active.clear()
            targets = list(self.targets)
            self.targets.clear()

            return _Detached(pending, dropped, targets)


class _Callback:
    """Releases the state if its loop closes or goes while holding it."""

    __slots__ = ('state',)

    def __init__(self, state: LoopState) -> None:
        self.state = state

    def __del__(self) -> None:
        # an open loop drops it once run or unwatched
        loop = self.state._loop_ref()
        if loop is None or loop.is_closed():
            self.state.release()


class _Drain(_Callback):
    """A scheduled drain."""

    __slots__ = ('_deferred',)

    def __init__(self, state: LoopState, deferred: int = 0) -> None:
        super().__init__(state)
        self._deferred = deferred

    def __call__(self) -> None:
        self.state.drain(self._deferred)


class _Wake(_Callback):
    """The reader of a watched wake fd."""

    __slots__ = ()

    def __call__(self) -> None:
        self.state._on_wake()


def _find_hidden_ready(loop: asyncio.AbstractEventLoop) -> weakref.ref[collections.deque[object]] | None:
    """Finds uvloop's queue of ready callbacks, which it doesn't expose; None on other loops."""
    if all(cls.__module__ != 'uvloop.loop' for cls in type(loop).__mro__):
        return None

    def probe() -> None:
        """Does nothing."""

    handle = loop.call_soon(probe)
    readable = any(each is probe for each in gc.get_referents(handle))
    queues = [each for each in gc.get_referents(loop) if isinstance(each, collections.deque) and handle in each.copy()]
    handle.cancel()
    return weakref.ref(queues[0]) if readable and len(queues) == 1 else None


def _let_go(loop: asyncio.AbstractEventLoop, calls: list[_Call], targets: list[EventTarget[Never]]) -> None:
    """Cancels a released loop's calls and removes its handlers, on the loop's thread."""

    def let_go() -> None:
        # a closed loop can't run their callbacks
        if not loop.is_closed():
            for call in calls:
                _ = call.future.cancel()
        for target in targets:
            target._released(loop)

    # futures are only touched on their loop's thread
    if loop.is_running() and loop is not _current_loop():
        with contextlib.suppress(RuntimeError):
            _ = loop.call_soon_threadsafe(let_go)
        return
    let_go()


def _current_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _states_elsewhere(loop: asyncio.AbstractEventLoop | None) -> list[LoopState]:
    """Unreleased states of loops other than ``loop``."""
    with _states_lock:
        states = list(_states.values())
    return [state for state in states if state._loop_ref() is not loop and not state._released]


def update_children(parent: EventTarget[Never]) -> None:
    """Re-evaluates a connection's rooted children on every loop: one it isn't bound to may hold them."""
    for state in _states_elsewhere(None):
        state._update_children(parent)


def states_elsewhere() -> list[LoopState]:
    """Returns the states of loops other than the running one."""
    return _states_elsewhere(_current_loop())


def _forget(key: int) -> None:
    """Releases the state of a collected loop without a ``__dict__``."""
    state: LoopState | None = None
    with _acquired(_states_lock) as acquired:
        if acquired:
            state = _held_states.pop(key, None)
    if state is not None:
        state.release()


def _sweep() -> None:
    """Releases states of closed or collected loops so they don't pin objects."""
    states: list[LoopState] = []
    with _acquired(_states_lock) as acquired:
        if acquired:
            states = list(_states.values())
    for state in states:
        loop = state._loop_ref()
        if loop is None or loop.is_closed():
            state.release()


def _on_collection(phase: str, _info: dict[str, int]) -> None:
    # at exit, a daemon thread parks in the native calls of a release, with the locks it held as it allocated
    if phase != 'start' or LoopState.exiting or sys.is_finalizing():
        return
    # not in a forked child until its states are disowned: a thread of the parent may have held their locks
    if os.getpid() == _owner:
        _sweep()


def _wake(mailbox_id: int) -> None:
    """Schedules a drain for a mailbox; Dispatcher only, never runs user code."""
    with _states_lock:
        state = _states.get(mailbox_id)
    if state is not None:
        state._schedule()


def _exit() -> None:
    """Releases every state at exit; later calls fail fast."""
    global _exiting_thread  # ruff: ignore[global-statement]
    _exiting_thread = threading.get_ident()
    LoopState.exiting = True
    with _states_lock:
        states = list(_states.values())
    for state in states:
        state.release()


def _start_native(
    state: LoopState, method: Callable[Concatenate[wrtc.Mailbox, int, _P], None], *args: _P.args, **kwargs: _P.kwargs
) -> asyncio.Future[object]:
    """Calls ``method(mailbox, token, ...)``; returns the future its completion settles."""
    native: lifetime.Native | None = getattr(method, '__self__', None)
    wrapper = lifetime.find(native) if native is not None else None
    token, future = state.start(wrapper._target() if wrapper is not None else None)
    method(state.mailbox, token, *args, **kwargs)
    return future


async def call_native(
    method: Callable[Concatenate[wrtc.Mailbox, int, _P], None], *args: _P.args, **kwargs: _P.kwargs
) -> object:
    """Awaits ``method(mailbox, token, ...)``, resuming after the events emitted before its completion."""
    return await _start_native(LoopState.of(asyncio.get_running_loop()), method, *args, **kwargs)


async def _converted(future: asyncio.Future[object], convert: Callable[[object], _T]) -> _T:
    return convert(await future)


async def call_native_batched(
    owner: object, method: Callable[[wrtc.Mailbox, int], None], convert: Callable[[object], _T]
) -> _T:
    """Awaits ``convert(result)`` of ``method(mailbox, token)``, shared by the calls on ``owner`` in one iteration."""
    loop = asyncio.get_running_loop()
    state = LoopState.of(loop)
    batch = cast('asyncio.Future[_T] | None', state.batches.get(owner))
    if batch is None:
        started = _start_native(state, method)
        batch = asyncio.ensure_future(_converted(started, convert))
        state.batches[owner] = cast('asyncio.Future[object]', batch)
        _ = loop.call_soon(state.batches.pop, owner, None)

    return await asyncio.shield(batch)


def _renew_locks() -> None:
    # a thread of the parent may have held them
    global _states_lock, _counts_lock  # ruff: ignore[global-statement]
    _states_lock = threading.RLock()
    _counts_lock = threading.Lock()


def disown_states() -> None:
    """Leaves the states to the parent process, in the child of a fork."""
    global _owner  # ruff: ignore[global-statement]
    states = list(_states.values())
    _states.clear()
    _held_states.clear()
    for state in states:
        state._disown()
    _owner = os.getpid()
    if _exiting_thread != threading.get_ident():
        LoopState.exiting = False


lifetime.in_forked_child(_renew_locks)
gc.callbacks.append(_on_collection)
wrtc._set_wake(_wake)
# atexit is LIFO: runs before the Dispatcher's handler, registered at wrtc import
_ = atexit.register(_exit)
