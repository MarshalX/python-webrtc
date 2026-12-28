#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Ends the asyncio tasks and futures of an object that may have outlived its event loop."""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    import asyncio

_T = TypeVar('_T')


def outlived_its_loop(future: asyncio.Future[_T]) -> bool:
    """Whether a pending future or task never ends, because its loop is closed."""
    return not future.done() and future.get_loop().is_closed()


def settle(future: asyncio.Future[_T], result: _T) -> None:
    """Gives a future its result, unless it's done already or nothing can wait for it anymore."""
    if not future.done() and not outlived_its_loop(future):
        future.set_result(result)


def cancel_or_drop(task: asyncio.Task[None]) -> bool:
    """Cancels a task, or closes its coroutine at once if its loop is closed and can't run the cancellation.

    Args:
        task: The task.

    Returns:
        Whether the task was canceled, so that it can be awaited.
    """
    if outlived_its_loop(task):
        _drop_without_warning(task)
        return False

    _ = task.cancel()
    return True


def _drop_without_warning(task: asyncio.Task[None]) -> None:
    task._log_destroy_pending = False  # pyrefly: ignore[missing-attribute]
    coroutine = task.get_coro()
    if coroutine is not None:
        coroutine.close()
