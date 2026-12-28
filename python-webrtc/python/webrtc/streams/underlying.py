#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Runs the methods of underlying sources, sinks and transformers: objects or dicts, with plain or async methods."""

from __future__ import annotations

import asyncio
import inspect
from typing import Callable, cast

from webrtc.streams.promises import error_of, keep_until_done, new_promise, reject, resolve


def find_method(underlying: object, name: str) -> Callable[..., object] | None:
    """The method of an underlying object, or :obj:`None` if it doesn't have it."""
    if underlying is None:
        return None
    if isinstance(underlying, dict):
        return cast('dict[str, Callable[..., object]]', underlying).get(name)
    method: Callable[..., object] | None = getattr(underlying, name, None)
    return method


def call_method(underlying: object, name: str, *args: object) -> object:
    """Calls a method of an underlying object, if it has it. The result may be an awaitable."""
    method = find_method(underlying, name)
    if method is None:
        return None
    return method(*args)


async def await_if_needed(result: object) -> object:
    """The result of a method, once it's done."""
    if inspect.isawaitable(result):
        awaited: object = await result
        return awaited
    return result


def react(result: object, on_fulfilled: Callable[[], None], on_rejected: Callable[[BaseException], None]) -> None:
    """Runs a callback once the result of a method settles: right away, unless it's an awaitable."""
    if not inspect.isawaitable(result):
        on_fulfilled()
        return

    def on_settled(promise: asyncio.Future[object]) -> None:
        error = error_of(promise)
        if error is not None:
            on_rejected(error)
        else:
            on_fulfilled()

    task: asyncio.Future[object] = asyncio.ensure_future(result)
    keep_until_done(task)
    task.add_done_callback(on_settled)


def promise_of(result: object) -> asyncio.Future[None]:
    """A promise that settles like the result of a method."""
    promise: asyncio.Future[None] = new_promise()
    react(result, lambda: resolve(promise, None), lambda error: reject(promise, error))
    return promise


def call_method_and_react(
    underlying: object,
    name: str,
    *args: object,
    on_fulfilled: Callable[[], None],
    on_rejected: Callable[[BaseException], None],
) -> None:
    """Calls a method of an underlying object, and a callback once its result settles or once it raises."""
    try:
        result = call_method(underlying, name, *args)
    except Exception as e:
        on_rejected(e)
        return
    react(result, on_fulfilled, on_rejected)
