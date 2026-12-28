#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Awaits native calls, which complete on another thread."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Callable, TypeVar, cast

from webrtc.runtime import lifetime
from webrtc.runtime.loops import LoopState

if TYPE_CHECKING:
    from typing_extensions import Concatenate, ParamSpec

    import wrtc

    _P = ParamSpec('_P')

_T = TypeVar('_T')


def _start_native(
    state: LoopState, method: Callable[Concatenate[wrtc.Mailbox, int, _P], None], *args: _P.args, **kwargs: _P.kwargs
) -> asyncio.Future[object]:
    native: lifetime.Native | None = getattr(method, '__self__', None)
    wrapper = lifetime.find(native) if native is not None else None
    target = wrapper._event_target() if wrapper is not None else None
    if target is not None:
        target._check_loop(state.loop)
    elif wrapper is not None and wrapper._connection is not None:
        wrapper._connection._check_loop(state.loop)

    token, future = state.start()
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
