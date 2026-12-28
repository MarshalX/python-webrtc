#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The callbacks an event loop runs next, read from the private fields of asyncio and uvloop."""

from __future__ import annotations

import asyncio
import collections
import gc
import itertools
import weakref
from typing import cast

from webrtc.runtime.state_callback import StateCallback


class ReadyQueue:
    """The callbacks a loop runs next, known for the loops of asyncio and uvloop.

    Args:
        loop (:obj:`asyncio.AbstractEventLoop`): The loop, called from its thread.
    """

    __slots__ = ('_hidden_by_uvloop', '_loop')

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = weakref.ref(loop)
        self._hidden_by_uvloop = _find_queue_hidden_by_uvloop(loop)

    @property
    def shows_timers(self) -> bool:
        """:obj:`bool`: Whether timers can be told from callbacks. uvloop queues ``call_later(0)`` as a callback."""
        return self._hidden_by_uvloop is None

    def callbacks(self) -> collections.deque[object] | None:
        """Returns the handles of the callbacks, or :obj:`None` on another kind of loop."""
        if self._hidden_by_uvloop is not None:
            return self._hidden_by_uvloop()
        ready: object = getattr(self._loop(), '_ready', None)
        return cast('collections.deque[object]', ready) if isinstance(ready, collections.deque) else None

    def has_other_code(self, skipped: int = 0) -> bool:
        """Returns whether code other than timers, the loop's and this library's is ready past ``skipped`` callbacks."""
        ready = self.callbacks()
        if ready is None or len(ready) <= skipped:
            return False

        loop = self._loop()
        # cpython: copy() holds the lock of the deque; iterating it races with call_soon_threadsafe() if free-threaded
        handles = itertools.islice(ready.copy(), skipped, None)
        return any(self._runs_other_code(handle, loop) for handle in handles)

    def _runs_other_code(self, handle: object, loop: asyncio.AbstractEventLoop | None) -> bool:
        if isinstance(handle, asyncio.TimerHandle):
            return False
        if self._hidden_by_uvloop is None:
            return not _is_own(getattr(handle, '_callback', None), loop)

        cancelled = cast('asyncio.Handle', handle).cancelled()
        return not cancelled and not any(_is_own(each, loop) for each in gc.get_referents(handle))


def _is_own(callback: object, loop: asyncio.AbstractEventLoop | None) -> bool:
    return isinstance(callback, StateCallback) or getattr(callback, '__self__', None) is loop


def _find_queue_hidden_by_uvloop(loop: asyncio.AbstractEventLoop) -> weakref.ref[collections.deque[object]] | None:
    if all(cls.__module__ != 'uvloop.loop' for cls in type(loop).__mro__):
        return None

    def probe() -> None:
        pass

    handle = loop.call_soon(probe)
    shows_callbacks = any(each is probe for each in gc.get_referents(handle))
    queues = [each for each in gc.get_referents(loop) if isinstance(each, collections.deque) and handle in each.copy()]
    handle.cancel()
    return weakref.ref(queues[0]) if shows_callbacks and len(queues) == 1 else None
