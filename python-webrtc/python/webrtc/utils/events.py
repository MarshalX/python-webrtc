#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Event handling of WebRTC objects.

Events are delivered in order on the loop an object is bound to; handlers run on the loop they were registered from.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import threading
import typing
from typing import TYPE_CHECKING, Callable, Generic, NamedTuple, Protocol, TypeVar, cast, overload

from typing_extensions import Literal, Never, get_args, get_origin

if TYPE_CHECKING:
    from collections.abc import Generator

    import wrtc

import webrtc
from webrtc.utils import lifetime
from webrtc.utils.loops import LoopState, check_bound, checking_roots, record_mismatch, states_elsewhere

#: A handler, which is a function or a coroutine function called with the :obj:`webrtc.Event` of an event
Handler = Callable[['webrtc.Event'], object]
#: Any handler, which takes the event class of its event, like :obj:`webrtc.RTCTrackEvent`
AnyHandler = Callable[[Never], object]

#: Event names as a ``Literal``. ``EventTarget[Never]`` is any target
_N_contra = TypeVar('_N_contra', bound=str, contravariant=True)
_E = TypeVar('_E', bound='webrtc.Event')
_E_contra = TypeVar('_E_contra', bound='webrtc.Event', contravariant=True)
_R = TypeVar('_R')


class HandlerDecorator(Protocol[_E_contra]):
    """The decorator returned by ``on()`` and ``once()`` without a handler, which registers the decorated one."""

    def __call__(self, handler: Callable[[_E_contra], _R], /) -> Callable[[_E_contra], _R]:
        """Registers the handler and returns it unchanged."""
        ...


def _report(loop: asyncio.AbstractEventLoop, exception: BaseException, *, message: str, event: object) -> None:
    loop.call_exception_handler({'message': message, 'exception': exception, 'event': event})


@contextlib.contextmanager
def activity_changes() -> Generator[None, None, None]:
    """Wraps changes of activity and the updates of their roots: root checks on other threads wait until it's over."""
    states = states_elsewhere()
    for state in states:
        state.changing(1)
    try:
        yield
    finally:
        for state in states:
            state.changing(-1)


def call_handler(loop: asyncio.AbstractEventLoop, handler: Callable[[_E], object], event: _E, *, message: str) -> None:
    """Calls a handler; exceptions, async ones too, go to the loop's exception handler."""
    try:
        result = handler(event)
    except Exception as e:
        _report(loop, e, message=message, event=event)
        return
    if result is not None and inspect.isawaitable(result):

        def done(task: asyncio.Future[object]) -> None:
            tasks.discard(task)
            if task.cancelled():
                return
            exception = task.exception()
            if exception is not None:
                _report(loop, exception, message=message, event=event)

        task = asyncio.ensure_future(result, loop=loop)
        # strong ref until done, or the task could be collected
        tasks = LoopState.of(loop).tasks
        tasks.add(task)
        task.add_done_callback(done)


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


# guards lazy creation of an object's handler table
# reentrant: a collection under it may run a finalizer that uses handlers
_handlers_lock = threading.RLock()


def _renew_handlers_lock() -> None:
    # a thread of the parent may have held it
    global _handlers_lock  # ruff: ignore[global-statement]
    _handlers_lock = threading.RLock()


lifetime.in_forked_child(_renew_handlers_lock)


class _Registration(NamedTuple):
    handler: Handler
    loop: asyncio.AbstractEventLoop
    once: bool


class _Plan(NamedTuple):
    """How an event is delivered on a loop, as of the last change of the handlers."""

    loop: asyncio.AbstractEventLoop
    registrations: tuple[_Registration, ...]
    elsewhere: bool


class _Handlers:
    """An object's handlers by event name, each with its registering loop."""

    __slots__ = ('_lock', '_plans', '_registrations', 'removals')

    def __init__(self) -> None:
        self._registrations: dict[str, list[_Registration]] = {}
        # by event name, for the last delivering loop; cleared on every change
        self._plans: dict[str, _Plan] = {}
        # counts removals, so a delivery knows its handlers are all still registered
        self.removals = 0
        # re-entrant: gc may release a loop under it, which removes handlers
        self._lock = threading.RLock()

    def add(self, name: str, handler: Handler, loop: asyncio.AbstractEventLoop, *, once: bool) -> None:
        with self._lock:
            registrations = self._registrations.setdefault(name, [])
            if any(r.handler == handler for r in registrations):
                return  # registered once, per addEventListener
            registrations.append(_Registration(handler, loop, once))
            # re-stored: a loop released under the lock may have dropped the emptied list
            self._registrations[name] = registrations
            self._plans.clear()

    def remove(self, name: str | None, handler: AnyHandler | None) -> None:
        """Removes a handler of an event, every handler of it, or every handler of every event."""
        with self._lock:
            names = list(self._registrations) if name is None else [name]
            for each in names:
                self._keep(each, lambda r: handler is not None and r.handler != handler)

    def remove_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Removes the handlers registered from a loop."""
        with self._lock:
            for name in list(self._registrations):
                self._keep(name, lambda r: r.loop is not loop)

    def _keep(self, name: str, keep: Callable[[_Registration], bool]) -> None:
        """Drops unkept registrations in place, so a nested removal sees it."""
        registrations = self._registrations.get(name)
        if registrations is None:
            return
        for registration in list(registrations):
            if not keep(registration):
                self.removals += 1
                _discard(registrations, registration)
                self._plans.clear()
        if len(registrations) == 0:
            _ = self._registrations.pop(name, None)

    def has(self, name: str, registration: _Registration) -> bool:
        with self._lock:
            return any(r is registration for r in self._registrations.get(name, ()))

    def plan(self, name: str, loop: asyncio.AbstractEventLoop) -> _Plan:
        """How an event is delivered on a loop; cached until the handlers change."""
        plan = self._plans.get(name)
        if plan is not None and plan.loop is loop:
            return plan
        with self._lock:
            removals = self.removals
            registrations = self._registrations.get(name, ())
            mine = tuple(r for r in registrations if r.loop is loop)
            plan = _Plan(loop, mine, len(mine) < len(registrations))
            # a later change clears it; not kept if gc removed some meanwhile, or with no handler here to pin the loop
            if len(mine) > 0 and self.removals == removals:
                self._plans[name] = plan
        return plan

    def all_loops(self) -> list[asyncio.AbstractEventLoop]:
        """The loops with a handler of any event, in the order of registration."""
        with self._lock:
            loops = (r.loop for registrations in self._registrations.values() for r in registrations)
            return list(dict.fromkeys(loops))

    def loops(self, name: str) -> list[asyncio.AbstractEventLoop]:
        """The loops with a handler of an event."""
        with self._lock:
            return list(dict.fromkeys(r.loop for r in self._registrations.get(name, ())))

    def of(self, name: str) -> list[AnyHandler]:
        with self._lock:
            return [r.handler for r in self._registrations.get(name, ())]

    def names(self) -> set[str]:
        with self._lock:
            return {name for name, registrations in self._registrations.items() if len(registrations) > 0}


def _discard(registrations: list[_Registration], registration: _Registration) -> None:
    """Removes a registration by identity without allocating, so gc can't interleave."""
    for i in range(len(registrations)):
        if registrations[i] is registration:
            del registrations[i]
            return


@functools.cache
def _handler_error(name: str) -> str:
    """The message of an exception in a handler of an event; event names are few."""
    return f'Exception in {name!r} event handler'


def _handler_names(registrations: tuple[_Registration, ...]) -> str:
    return ', '.join(getattr(r.handler, '__qualname__', repr(r.handler)) for r in registrations)


def _roots_of(loop: asyncio.AbstractEventLoop | None) -> LoopState | None:
    """The loop's state if the loop is open."""
    return LoopState.of(loop) if loop is not None and not loop.is_closed() else None


def _check_handled(
    target: EventTarget[Never],
    name: str,
    registrations: tuple[_Registration, ...],
    *,
    roots: LoopState,
    generation: int,
) -> None:
    """Asserts an object about to run handlers is rooted or active."""
    if not target._rootable:
        # its events come from the code holding it, e.g. SFrame stream writes
        return
    with roots._lock:
        rooted = target in roots.active
    if rooted or target._activity() is not None:
        return
    if not roots.settled(generation):
        # raced a change on another thread; the next check sees it settled
        return
    msg = (
        f'{type(target).__name__} is neither rooted nor active while {name!r} is handled by '
        f'{_handler_names(registrations)}'
    )
    record_mismatch(msg)
    raise AssertionError(msg)


class _Bound(Protocol):
    """A native object with events, bound to a loop's mailbox."""

    def _bind(self, mailbox: wrtc.Mailbox) -> bool: ...

    @property
    def _bound(self) -> bool: ...

    @property
    def _orphaned(self) -> bool: ...

    @property
    def _mailbox(self) -> int | None: ...


class EventTarget(Generic[_N_contra]):
    """The base class of objects that emit events.

    Handlers are registered with ``on()`` or ``once()`` by event name, from a running asyncio event loop, and are
    called on that loop with one event object. They can be functions or coroutine functions, and a coroutine is run as a
    task. An exception in a handler goes to the exception handler of the loop, and doesn't stop the other handlers. A
    handler registered twice for an event is called once.

    An object with handlers stays alive while it can still fire them; handlers go when their loop closes.

    See :mdn:`EventTarget`.

    Example::

        @pc.on('icecandidate')
        async def on_candidate(event):
            await signaling.send(event.candidate)


        pc.on('track', lambda event: print(event.track))
    """

    __slots__ = ()

    #: Event names, from the ``Literal`` parameter
    _events: tuple[str, ...] = ()
    #: whether the class overrides :meth:`_activity`
    _rootable: bool = False
    #: a slot of the classes mixing this in
    _handlers: _Handlers | None

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        cls._rootable = cls._activity is not EventTarget._activity
        for base in cast('tuple[object, ...]', cls.__dict__.get('__orig_bases__', ())):
            if not _is_target_base(base):
                continue
            names = _literal_names(get_args(base)[0])
            if len(names) > 0:
                cls._events = names

    if TYPE_CHECKING:

        @property
        def _native_obj(self) -> _Bound: ...

    @property
    def _connection(self) -> webrtc.RTCPeerConnection | None:
        """The parent connection, if any."""
        return None

    def _state(self) -> LoopState | None:
        """The bound loop's state while it's open."""
        native = self._native_obj
        state = LoopState.find(native._mailbox)
        if state is None and native._bound:
            # the lookup released a closed loop, which may have bound it anew
            state = LoopState.find(native._mailbox)
        return state

    def _loop(self) -> asyncio.AbstractEventLoop | None:
        """The bound loop, if any."""
        state = self._state()
        return state.loop if state is not None else None

    def _attach(self) -> bool:
        """Binds the object and its connection to the running loop; the first binding wins until released."""
        loop = _running_loop()
        if loop is None:
            return False
        connection = self._connection
        if connection is not None:
            _ = connection._attach()

        mailbox = LoopState.of(loop).mailbox
        bound = self._native_obj._bind(mailbox)
        if not bound and self._state() is None:
            # the lookup released the closed loop it was bound to
            bound = self._native_obj._bind(mailbox)
        if bound:
            self._update(loop)
        return bound

    @staticmethod
    def _activity() -> str | None:
        """Why the object is kept alive while unreferenced, or None."""
        return None

    @staticmethod
    def _changes_activity(name: str) -> bool:
        """Whether delivering an event may have changed :meth:`_activity`, so its root is updated after it."""
        del name
        return True

    def _open(self) -> bool:
        """Whether the parent connection, if any, isn't closed."""
        connection = self._connection
        return connection is None or not connection._is_closed()

    def _update(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Re-evaluates the root on the bound loop, and on ``loop``, the one it was bound to before a change."""
        previous = _roots_of(loop)
        state = self._state()
        if previous is not None and previous is not state:
            previous.update(self)
        if state is not None:
            state.update(self)
        if checking_roots():
            check_bound(self)

    @contextlib.contextmanager
    def _changing(self) -> Generator[None, None, None]:
        """Wraps a call that changes the object's activity, then updates its root."""
        # read before the call: the native object may drop its binding
        loop = self._loop()
        with activity_changes():
            try:
                yield
            finally:
                self._update(loop)

    def _unbound(self, mailbox_id: int | None) -> None:
        """Updates the root on the loop a native call unbound the object from, by its mailbox's id."""
        # not the loop read before the call: another thread may have bound it meanwhile
        state = LoopState.find(mailbox_id)
        if state is not None:
            state.update(self)

    def _released(self, loop: asyncio.AbstractEventLoop) -> None:
        """Drops a released loop's handlers and binds the object to a loop with handlers left."""
        handlers = self._handlers
        if handlers is None:
            return
        with self._changing():
            handlers.remove_loop(loop)
            if self._state() is None:
                self._rebind(handlers)

    def _rebind(self, handlers: _Handlers) -> None:
        """Binds the object to the first open loop with handlers of it."""
        for loop in handlers.all_loops():
            if not loop.is_closed() and self._native_obj._bind(LoopState.of(loop).mailbox):
                return

    def _check_event(self, name: str) -> None:
        if name not in self._events:
            msg = f'{type(self).__name__} has no event {name!r}, its events are: {", ".join(self._events)}'
            raise ValueError(msg)

    def _add(self, name: str, handler: AnyHandler | None, *, once: bool) -> object:
        """Registers a handler, or returns a decorator."""
        self._check_event(name)
        if handler is None:

            def decorator(func: AnyHandler) -> AnyHandler:
                return self._add_handler(name, func, once=once)

            return decorator
        return self._add_handler(name, handler, once=once)

    def _add_handler(self, name: str, handler: AnyHandler, *, once: bool) -> AnyHandler:
        loop = _running_loop()
        if loop is None:
            msg = 'event handlers must be registered from a running asyncio event loop'
            raise RuntimeError(msg)
        with self._changing():
            _ = self._attach()
            self._handler_table().add(name, cast('Handler', handler), loop, once=once)
        # the handler's loop removes it on release; the bound loop checks roots
        for state in (LoopState.of(loop), self._state()):
            if state is not None:
                state.remember(self)
        return handler

    def _handler_table(self) -> _Handlers:
        """The handler table, created on first use."""
        handlers = self._handlers
        if handlers is None:
            # ahead: a finalizer run by its allocation may create the table too
            created = _Handlers()
            with _handlers_lock:
                if self._handlers is None:
                    self._handlers = created
                handlers = self._handlers
        return handlers

    def _dispatch(self, name: str, *args: object) -> None:
        """Delivers an event to the handlers on the running loop right away, from an event being delivered."""
        state = LoopState.of(asyncio.get_running_loop())
        binding = self._state()
        primary = binding is None or binding is state
        self._deliver(state, name, args, primary=primary)
        if primary:
            state.update(self)

    def _deliver(self, state: LoopState, name: str, args: tuple[object, ...], *, primary: bool = True) -> None:
        """Delivers an event on a loop; the bound (primary) loop also updates state and forwards to other loops."""
        if primary:
            self._on_event(name, *args)
        handlers = self._handlers
        if handlers is None:
            return
        plan = handlers.plan(name, state.loop)
        # read before _open(), so the check can detect a racing change
        generation = state.generation
        event = None
        if len(plan.registrations) > 0 and self._open():
            event = self._create_event(name, *args)

        if event is not None:
            if primary and checking_roots():
                _check_handled(self, name, plan.registrations, roots=state, generation=generation)
            self._call(plan.loop, name, event, registrations=plan.registrations)
            # the handlers may have changed the others
            plan = handlers.plan(name, plan.loop)
        if primary and plan.elsewhere:
            self._forward(handlers, name, args, delivering=plan.loop)

    def _forward(
        self, handlers: _Handlers, name: str, args: tuple[object, ...], *, delivering: asyncio.AbstractEventLoop
    ) -> None:
        """Posts an event to the other loops with handlers for it."""
        for other in handlers.loops(name):
            if other is not delivering and not other.is_closed():
                elsewhere = LoopState.of(other)
                elsewhere.post(functools.partial(self._deliver, elsewhere, name, args, primary=False))

    def _call(
        self,
        loop: asyncio.AbstractEventLoop,
        name: str,
        event: webrtc.Event,
        *,
        registrations: tuple[_Registration, ...],
    ) -> None:
        event.target = self
        handlers = self._handlers
        if handlers is None:
            return

        removals = handlers.removals
        for registration in registrations:
            # one removed by an earlier handler isn't called
            if handlers.removals != removals and not handlers.has(name, registration):
                continue
            if registration.once:
                with self._changing():
                    handlers.remove(name, registration.handler)
            call_handler(loop, registration.handler, event, message=_handler_error(name))

    def _on_event(self, name: str, *args: object) -> None:
        """Called for every event on the bound loop, before its handlers.

        Names starting with ``_`` (like ``'_sent'``) are internal events of the native object. They only reach this
        method and never reach handlers.
        """

    @staticmethod
    def _create_event(name: str, *_args: object) -> webrtc.Event | None:
        """Creates the event object from the native arguments of an event, or returns :obj:`None` to drop it."""
        return webrtc.Event(name)

    def off(self, name: _N_contra | None = None, handler: AnyHandler | None = None) -> None:
        """Removes one handler or all of them, for one event or for all events.

        See :mdn:`EventTarget/removeEventListener`.

        Args:
            name (:obj:`str`, optional): The name of the event. If omitted, every event.
            handler (:obj:`callable`, optional): The handler to remove. If omitted, every handler.

        Raises:
            ValueError: If the object has no such event.
        """
        if name is not None:
            self._check_event(name)
        handlers = self._handlers
        if handlers is not None:
            with self._changing():
                handlers.remove(name, handler)

    def remove_listener(self, name: _N_contra, handler: AnyHandler) -> None:
        """Removes a handler of an event. Removing one that isn't registered does nothing.

        See :mdn:`EventTarget/removeEventListener`.

        Args:
            name (:obj:`str`): The name of the event.
            handler (:obj:`callable`): The handler to remove.

        Raises:
            ValueError: If the object has no such event.
        """
        self.off(name, handler)

    def remove_all_listeners(self, name: _N_contra | None = None) -> None:
        """Removes every handler of an event, or of all events.

        Args:
            name (:obj:`str`, optional): The name of the event. If omitted, every event.

        Raises:
            ValueError: If the object has no such event.
        """
        self.off(name)

    def listeners(self, name: _N_contra) -> list[AnyHandler]:
        """Returns the handlers of an event, in the order they were registered.

        Args:
            name (:obj:`str`): The name of the event.

        Returns:
            :obj:`list` of :obj:`callable`: The handlers.

        Raises:
            ValueError: If the object has no such event.
        """
        self._check_event(name)
        handlers = self._handlers
        return handlers.of(name) if handlers is not None else []

    def event_names(self) -> set[str]:
        """Returns the names of the events that have handlers.

        Returns:
            :obj:`set` of :obj:`str`: The names.
        """
        handlers = self._handlers
        return handlers.names() if handlers is not None else set()


# distinct objects before Python 3.10
_LITERALS = (typing.Literal, Literal)


def _literal_names(literal: object) -> tuple[str, ...]:
    """The strings of a possibly nested ``Literal``."""
    if get_origin(literal) not in _LITERALS:
        return ()
    names: list[str] = []
    for arg in cast('tuple[object, ...]', get_args(literal)):
        if get_origin(arg) in _LITERALS:
            names.extend(_literal_names(arg))
        elif isinstance(arg, str):
            names.append(arg)
    return tuple(dict.fromkeys(names))


def _is_target_base(base: object) -> bool:
    """Whether a base is a parametrized :obj:`EventTarget`."""
    origin = get_origin(base)
    return isinstance(origin, type) and issubclass(origin, EventTarget)


class UniformEventTarget(EventTarget[_N_contra], Generic[_N_contra, _E]):
    """An :obj:`EventTarget` whose events all have the same event class, which typed handlers take."""

    __slots__ = ()

    @overload
    def on(self, name: _N_contra, handler: None = None) -> HandlerDecorator[_E]: ...

    @overload
    def on(self, name: _N_contra, handler: Callable[[_E], _R]) -> Callable[[_E], _R]: ...

    def on(self, name: _N_contra, handler: Callable[[_E], _R] | None = None) -> object:
        """Registers a handler of an event. Can be used as a decorator.

        See :mdn:`EventTarget/addEventListener`.

        Args:
            name (:obj:`str`): The name of the event, like ``'icecandidate'``.
            handler (:obj:`callable`, optional): A function or a coroutine function called with the event object.
                If omitted, a decorator is returned.

        Returns:
            :obj:`callable`: The handler, or a decorator registering it.

        Raises:
            ValueError: If the object has no such event.
            RuntimeError: If called outside of a running event loop.
        """
        return self._add(name, handler, once=False)

    @overload
    def once(self, name: _N_contra, handler: None = None) -> HandlerDecorator[_E]: ...

    @overload
    def once(self, name: _N_contra, handler: Callable[[_E], _R]) -> Callable[[_E], _R]: ...

    def once(self, name: _N_contra, handler: Callable[[_E], _R] | None = None) -> object:
        """Registers a handler that is removed before its first call. Can be used as a decorator.

        See :mdn:`EventTarget/addEventListener`.

        Args:
            name (:obj:`str`): The name of the event.
            handler (:obj:`callable`, optional): A function or a coroutine function called with the event object.
                If omitted, a decorator is returned.

        Returns:
            :obj:`callable`: The handler, or a decorator registering it.

        Raises:
            ValueError: If the object has no such event.
            RuntimeError: If called outside of a running event loop.
        """
        return self._add(name, handler, once=True)
