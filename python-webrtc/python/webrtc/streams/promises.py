#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The promises of the specification, as asyncio futures."""

from __future__ import annotations

import asyncio

from typing_extensions import TypeVar

_R = TypeVar('_R')

# cpython: asyncio keeps only weak references to its tasks
_running_tasks: set[object] = set()


def keep_until_done(task: asyncio.Future[_R]) -> None:
    """Keeps a task that nobody else references from being collected while it runs."""
    _running_tasks.add(task)
    task.add_done_callback(_running_tasks.discard)


def new_promise() -> asyncio.Future[_R]:
    """A pending promise of the running event loop, without which it raises :obj:`RuntimeError`."""
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        msg = 'streams are used from a running asyncio event loop'
        raise RuntimeError(msg) from None
    return running_loop.create_future()


def promise_resolved_with(value: _R) -> asyncio.Future[_R]:
    """A promise that is already fulfilled."""
    promise: asyncio.Future[_R] = new_promise()
    promise.set_result(value)
    return promise


def promise_rejected_with(error: BaseException) -> asyncio.Future[_R]:
    """A promise that is already rejected."""
    promise: asyncio.Future[_R] = new_promise()
    promise.set_exception(error)
    return promise


def resolve(promise: asyncio.Future[_R], value: _R) -> None:
    """Fulfills a promise, unless it's settled or canceled."""
    if not promise.done():
        promise.set_result(value)


def reject(promise: asyncio.Future[_R], error: BaseException) -> None:
    """Rejects a promise, unless it's settled or canceled."""
    if not promise.done():
        promise.set_exception(error)


def reject_handled(promise: asyncio.Future[_R], error: BaseException) -> None:
    """Rejects a promise that nobody may await, and asyncio never logs it, even if the loop stops right after."""
    reject(promise, error)
    _retrieve_exception(promise)


def reject_or_replace(promise: asyncio.Future[_R], error: BaseException) -> asyncio.Future[_R]:
    """Rejects a pending promise, or returns a rejected one to take the place of a settled one."""
    if promise.done():
        promise = promise_rejected_with(error)
        return mark_as_handled(promise)
    reject_handled(promise, error)
    return promise


def error_of(promise: asyncio.Future[_R]) -> BaseException | None:
    """Why a settled promise failed, or :obj:`None` if it's fulfilled."""
    return asyncio.CancelledError() if promise.cancelled() else promise.exception()


def _retrieve_exception(promise: asyncio.Future[_R]) -> None:
    if not promise.cancelled():
        _ = promise.exception()


def mark_as_handled(promise: asyncio.Future[_R]) -> asyncio.Future[_R]:
    """Keeps asyncio from logging the error of a promise that nobody may await, and returns the promise."""
    if promise.done():
        _retrieve_exception(promise)
    else:
        promise.add_done_callback(_retrieve_exception)
    return promise


def exception_from(reason: object) -> BaseException:
    """The exception to raise for the error of a stream, which may be any value in the specification."""
    if isinstance(reason, BaseException):
        return reason
    return TypeError('The stream errored' if reason is None else str(reason))


def cancellation_from(reason: object) -> BaseException:
    """The exception to raise for what an abort stops: the reason itself, or a cancellation that holds it."""
    return reason if isinstance(reason, BaseException) else asyncio.CancelledError(reason)
