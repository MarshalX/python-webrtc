#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Event handling of WebRTC objects.

Events are delivered in order on the loop an object is bound to, the only one its handlers can be registered from.
"""

from __future__ import annotations

import asyncio
import functools
import typing
from typing import TYPE_CHECKING, Callable, Generic, Protocol, TypeVar, cast, overload

from typing_extensions import Literal, get_args, get_origin

if TYPE_CHECKING:
    import webrtc
    import wrtc
    from webrtc.runtime.kept import Kept

from webrtc.runtime import lifetime
from webrtc.runtime.event import Event
from webrtc.runtime.handlers import AnyHandler, Handler, Handlers, call_handler
from webrtc.runtime.loop_ownership import refuse_another_loop, refuse_at_exit
from webrtc.runtime.loops import LoopState, running_loop

_N_contra = TypeVar('_N_contra', bound=str, contravariant=True)
_E = TypeVar('_E', bound='webrtc.Event')
_E_contra = TypeVar('_E_contra', bound='webrtc.Event', contravariant=True)
_R = TypeVar('_R')


class HandlerDecorator(Protocol[_E_contra]):
    """The decorator returned by ``on()`` and ``once()`` without a handler, which registers the decorated one."""

    def __call__(self, handler: Callable[[_E_contra], _R], /) -> Callable[[_E_contra], _R]:
        """Registers the handler and returns it unchanged."""
        ...


_handler_tables_lock = lifetime.fork_safe_lock()


@functools.cache
def _message_of_handler_error(name: str) -> str:
    return f'Exception in {name!r} event handler'


class _NativeEmitter(Protocol):
    def _bind(self, mailbox: wrtc.Mailbox) -> bool: ...

    @property
    def _bound(self) -> bool: ...

    @property
    def _mailbox(self) -> int | None: ...


class EventTarget(Generic[_N_contra]):
    """The base class of objects that emit events.

    Handlers are registered with ``on()`` or ``once()`` by event name, from a running asyncio event loop, and are
    called on that loop with one event object. They can be functions or coroutine functions, and a coroutine is run as a
    task. An exception in a handler goes to the exception handler of the loop, and doesn't stop the other handlers. A
    handler registered twice for an event is called once.

    An object with handlers stays alive while it can still fire them; handlers go when their loop closes. Until then,
    handlers from another loop raise :obj:`webrtc.InvalidStateError`.

    See :mdn:`EventTarget`.

    Example::

        @pc.on('icecandidate')
        async def on_candidate(event):
            await signaling.send(event.candidate)


        pc.on('track', lambda event: print(event.track))
    """

    __slots__ = ()

    _events: tuple[str, ...] = ()
    _final_events: frozenset[str] = frozenset()
    _handlers: Handlers | None

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        for base in cast('tuple[object, ...]', cls.__dict__.get('__orig_bases__', ())):
            if not _is_parametrized_event_target(base):
                continue
            names = _strings_of_nested_literal(get_args(base)[0])
            if len(names) > 0:
                cls._events = names

    if TYPE_CHECKING:

        @property
        def _native_obj(self) -> _NativeEmitter: ...

    @property
    def _connection(self) -> webrtc.RTCPeerConnection | None:
        return None

    def _state(self) -> LoopState | None:
        native = self._native_obj
        state = LoopState.find(native._mailbox)
        bound_again_by_a_release = state is None and native._bound
        return LoopState.find(native._mailbox) if bound_again_by_a_release else state

    def _loop(self) -> asyncio.AbstractEventLoop | None:
        state = self._state()
        return state.loop if state is not None else None

    def _attach(self) -> bool:
        loop = running_loop()
        already_bound = self._state() is not None
        if loop is None or already_bound:
            return False
        _ = self._state_or_join(LoopState.of(loop))
        return True

    def _state_or_join(self, running: LoopState) -> LoopState:
        state = self._state()
        while state is None and not LoopState.exiting:
            connection = self._connection
            joined = running if connection is None else connection._state_or_join(running)
            if self._native_obj._bind(joined.mailbox):
                self._keep()
            state = self._state()
        return state if state is not None else running

    def _claim_for_running_loop(self) -> None:
        running = LoopState.of(asyncio.get_running_loop())
        if self._state_or_join(running) is not running:
            refuse_another_loop(type(self).__name__)
        if LoopState.exiting:
            refuse_at_exit()

    def _check_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        own = self._loop()
        if own is not None and own is not loop:
            refuse_another_loop(type(self).__name__)

    def _open(self) -> bool:
        connection = self._connection
        return connection is None or not connection._is_closed()

    def _over(self) -> bool:
        return not self._open()

    def _keeper(self) -> Kept | None:
        connection = self._connection
        return connection._kept if connection is not None else None

    def _keep(self) -> None:
        keeper = self._keeper()
        handlers = self._handlers
        if keeper is None or handlers is None:
            return
        handlers.keep_while_registered(self, keeper)
        if self._over():
            keeper.discard(self)

    def _let_go(self, last_state: LoopState | None) -> None:
        connection = self._connection
        if connection is not None:
            connection._kept.discard(self)
        if last_state is not None:
            last_state.kept.discard(self)

    def _released(self, loop: asyncio.AbstractEventLoop) -> None:
        handlers = self._handlers
        if handlers is not None:
            handlers.remove_loop(loop)
            self._keep()

    def _check_event(self, name: str) -> None:
        if name not in self._events:
            msg = f'{type(self).__name__} has no event {name!r}, its events are: {", ".join(self._events)}'
            raise ValueError(msg)

    def _add(self, name: str, handler: AnyHandler | None, *, once: bool) -> object:
        self._check_event(name)
        if handler is None:

            def decorator(func: AnyHandler) -> AnyHandler:
                return self._add_handler(name, func, once=once)

            return decorator
        return self._add_handler(name, handler, once=once)

    def _add_handler(self, name: str, handler: AnyHandler, *, once: bool) -> AnyHandler:
        loop = running_loop()
        if loop is None:
            msg = 'event handlers must be registered from a running asyncio event loop'
            raise RuntimeError(msg)
        self._claim_for_running_loop()
        self._handler_table().add(name, cast('Handler', handler), loop, once=once)
        self._keep()
        LoopState.of(loop).remember(self)
        return handler

    def _handler_table(self) -> Handlers:
        handlers = self._handlers
        if handlers is None:
            # race: allocated before the check, as a finalizer that it runs may create the table too
            created = Handlers()
            with _handler_tables_lock:
                if self._handlers is None:
                    self._handlers = created
                handlers = self._handlers
        return handlers

    def _dispatch(self, name: str, *args: object) -> None:
        self._deliver(LoopState.of(asyncio.get_running_loop()), name, args)

    def _deliver(self, state: LoopState, name: str, args: tuple[object, ...]) -> None:
        self._apply_event(name, *args)
        try:
            self._call_handlers(state, name, args)
        finally:
            if name in self._final_events and self._over():
                self._let_go(state)

    def _call_handlers(self, state: LoopState, name: str, args: tuple[object, ...]) -> None:
        handlers = self._handlers
        if handlers is None:
            return
        registrations = handlers.to_call(name, state.loop)
        if len(registrations) == 0 or not self._open():
            return
        event = self._create_event(name, *args)
        if event is None:
            return

        event.target = self
        for registration in registrations:
            if registration.removed:
                continue
            if registration.once:
                handlers.remove(name, registration.handler)
                self._keep()
            call_handler(state.loop, registration.handler, event, message=_message_of_handler_error(name))

    def _apply_event(self, name: str, *args: object) -> None:
        pass

    @staticmethod
    def _create_event(name: str, *_args: object) -> webrtc.Event | None:
        return Event(name)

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
            handlers.remove(name, handler)
            self._keep()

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


# cpython: distinct objects before 3.10
_LITERALS = (typing.Literal, Literal)


def _strings_of_nested_literal(literal: object) -> tuple[str, ...]:
    if get_origin(literal) not in _LITERALS:
        return ()
    names: list[str] = []
    for arg in cast('tuple[object, ...]', get_args(literal)):
        if get_origin(arg) in _LITERALS:
            names.extend(_strings_of_nested_literal(arg))
        elif isinstance(arg, str):
            names.append(arg)
    return tuple(dict.fromkeys(names))


def _is_parametrized_event_target(base: object) -> bool:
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
            webrtc.InvalidStateError: If the object is used from another event loop, which is still open.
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
            webrtc.InvalidStateError: If the object is used from another event loop, which is still open.
        """
        return self._add(name, handler, once=True)
