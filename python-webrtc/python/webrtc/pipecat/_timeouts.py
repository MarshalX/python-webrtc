#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The timeouts of a connection."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Literal

from typing_extensions import TypeAlias

from webrtc.utils.tasks import cancel_or_drop

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

_Timeout: TypeAlias = Literal['connecting', 'data channel', 'renegotiation', 'pings stopped']


class Timeouts:
    def __init__(self, spawn: Callable[[Coroutine[object, object, None]], asyncio.Task[None]]) -> None:
        self._spawn = spawn
        self._tasks: dict[_Timeout, asyncio.Task[None]] = {}

    def start(self, timeout: _Timeout, coroutine: Coroutine[object, object, None]) -> None:
        self.cancel(timeout)
        self._tasks[timeout] = self._spawn(coroutine)

    def ever_started(self, timeout: _Timeout) -> bool:
        return timeout in self._tasks

    def cancel(self, timeout: _Timeout) -> None:
        task = self._tasks.get(timeout)
        would_cancel_itself_while_closing = task is asyncio.current_task()
        if task is not None and not would_cancel_itself_while_closing:
            _ = cancel_or_drop(task)

    def cancel_all(self) -> None:
        for timeout in self._tasks:
            self.cancel(timeout)
