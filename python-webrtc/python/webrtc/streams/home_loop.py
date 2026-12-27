#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Keeps a stream on one event loop: the first one using it, until that loop closes."""

from __future__ import annotations

import asyncio
import functools
import weakref
from typing import Callable, Protocol

from typing_extensions import Concatenate, ParamSpec, TypeVar

from webrtc.runtime import lifetime
from webrtc.runtime.loop_ownership import refuse_another_loop

_R = TypeVar('_R')
_S = TypeVar('_S', bound='BelongsToStream')
_P = ParamSpec('_P')


class HasHomeLoop(Protocol):
    """A stream."""

    _home_loop: weakref.ref[asyncio.AbstractEventLoop] | None


class BelongsToStream(Protocol):
    """A stream, or its reader, writer or controller."""

    def _stream_with_home_loop(self) -> HasHomeLoop | None: ...


# cpython: reentrant, as a garbage collection under the lock may run a finalizer that uses a stream
_home_lock = lifetime.fork_safe_lock()


def check_home_loop(stream: HasHomeLoop) -> None:
    """Raises if the stream belongs to another event loop. A stream without a loop gets the running one.

    Raises:
        InvalidStateError: If the stream belongs to another event loop, which is still open.
    """
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    with _home_lock:
        home_loop = stream._home_loop() if stream._home_loop is not None else None
        if home_loop is running_loop:
            return
        if home_loop is None or home_loop.is_closed():
            stream._home_loop = weakref.ref(running_loop)
            return

    refuse_another_loop('A stream')


def on_home_loop(method: Callable[Concatenate[_S, _P], _R]) -> Callable[Concatenate[_S, _P], _R]:
    """Makes the method raise when it's called from another loop than its stream's."""

    @functools.wraps(method)
    def checked(self: _S, /, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        stream = self._stream_with_home_loop()
        if stream is not None:
            check_home_loop(stream)
        return method(self, *args, **kwargs)

    return checked
