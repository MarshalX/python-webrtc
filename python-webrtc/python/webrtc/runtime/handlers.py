#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The handlers of an object's events, and how they're called."""

from __future__ import annotations

import asyncio
import inspect
import threading
from typing import TYPE_CHECKING, Callable, TypeVar

from typing_extensions import Never

from webrtc.runtime.event import Event
from webrtc.runtime.loops import LoopState

if TYPE_CHECKING:
    from webrtc.runtime.event_target import EventTarget
    from webrtc.runtime.kept import Kept

#: The type of a handler of any event: a function or a coroutine function that takes a :obj:`webrtc.Event`
Handler = Callable[[Event], object]
#: The type of every handler, whichever event class it takes, like :obj:`webrtc.RTCTrackEvent`. For code that stores
#: handlers or passes them on, not for calling them
AnyHandler = Callable[[Never], object]

_E = TypeVar('_E', bound=Event)


class Registration:
    """A handler of an event, as an event listener of the DOM specification."""

    __slots__ = ('handler', 'once', 'removed')

    def __init__(self, handler: Handler, *, once: bool) -> None:
        self.handler = handler
        self.once = once
        self.removed = False


class Handlers:
    """An object's handlers by event name. All belong to one loop: the last one a handler was registered from."""

    __slots__ = ('_lock', '_loop', '_registrations')

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._registrations: dict[str, list[Registration]] = {}
        # cpython: re-entrant, as a collection that releases the loop, which removes its handlers, may run under it
        self._lock = threading.RLock()

    def add(self, name: str, handler: Handler, loop: asyncio.AbstractEventLoop, *, once: bool) -> None:
        """Adds a handler, once per event as ``addEventListener()`` does, and drops those of another loop."""
        with self._lock:
            if self._loop is not loop:
                self._remove_all()
                self._loop = loop

            registrations = self._registrations.setdefault(name, [])
            if all(each.handler != handler for each in registrations):
                registrations.append(Registration(handler, once=once))

    def remove(self, name: str | None, handler: AnyHandler | None) -> None:
        """Removes a handler of an event, every handler of it, or every handler of every event."""
        with self._lock:
            names = list(self._registrations) if name is None else [name]
            for each in names:
                self._remove_from(self._registrations.get(each, []), handler)

    def remove_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Removes the handlers if they belong to a loop."""
        with self._lock:
            if self._loop is loop:
                self._remove_all()
                self._loop = None

    def _remove_all(self) -> None:
        for registrations in list(self._registrations.values()):
            self._remove_from(registrations, None)

    @staticmethod
    def _remove_from(registrations: list[Registration], handler: AnyHandler | None) -> None:
        for registration in list(registrations):
            if handler is None or registration.handler == handler:
                registration.removed = True
                if registration in registrations:
                    registrations.remove(registration)

    def keep_while_registered(self, target: EventTarget[Never], keeper: Kept) -> None:
        """Has an object kept if it has handlers, else let go, with no change of the handlers in between."""
        with self._lock:
            has_handlers = any(self._registrations.values())
            if has_handlers:
                keeper.add(target)
            else:
                keeper.discard(target)

    def to_call(self, name: str, loop: asyncio.AbstractEventLoop) -> list[Registration]:
        """The handlers of an event delivered on a loop: none if they belong to a closed one."""
        registrations = list(self._registrations.get(name, ()))
        return registrations if self._loop is loop else []

    def of(self, name: str) -> list[AnyHandler]:
        """The handlers of an event."""
        return [each.handler for each in list(self._registrations.get(name, ()))]

    def names(self) -> set[str]:
        """The events that have handlers."""
        with self._lock:
            return {name for name, registrations in self._registrations.items() if len(registrations) > 0}


def _report(loop: asyncio.AbstractEventLoop, exception: BaseException, *, message: str, event: object) -> None:
    loop.call_exception_handler({'message': message, 'exception': exception, 'event': event})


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
        tasks = LoopState.of(loop).tasks
        tasks.add(task)
        task.add_done_callback(done)
