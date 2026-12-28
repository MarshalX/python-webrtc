#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""A random sequence of the steps, each with a time limit."""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from typing import TYPE_CHECKING, ClassVar, NoReturn

import webrtc
from tests.chaos.connection_steps import ConnectionSteps
from tests.chaos.loop_steps import LoopSteps
from tests.chaos.media_steps import MediaSteps
from tests.chaos.transform_steps import TransformSteps

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

log = logging.getLogger('chaos')
STEP_DEADLOCK_TIMEOUT = 20
# cpython: before 3.11, asyncio.TimeoutError is not the builtin one
TIMEOUTS = (asyncio.TimeoutError, TimeoutError)
ERRORS_OF_MISUSE = (webrtc.PythonWebRTCExceptionBase, ValueError, TypeError, RuntimeError)


STEPS_THAT_GET_MEDIA_FLOWING = (
    'new_connection',
    'close_connection',
    'drop_connection',
    'connect_two',
    'add_track',
    'get_user_media',
)


def ignore_errors_of_handlers() -> None:
    asyncio.get_running_loop().set_exception_handler(lambda _loop, _context: None)


def steps(cls: type) -> list[str]:
    return [name for name in vars(cls) if not name.startswith('_')]


def wait_to_be_inspected() -> NoReturn:
    while True:
        time.sleep(60)


class Chaos(ConnectionSteps, MediaSteps, TransformSteps, LoopSteps):
    """Every step, run in a random sequence."""

    STEPS: ClassVar[list[str]] = sorted([
        *steps(ConnectionSteps),
        *steps(MediaSteps),
        *steps(TransformSteps),
        *steps(LoopSteps),
    ])
    TRANSFORM_STEPS: ClassVar[list[str]] = sorted([
        *steps(TransformSteps),
        *STEPS_THAT_GET_MEDIA_FLOWING,
        *steps(LoopSteps),
    ])

    def __init__(self, seed: int, *, transforms: bool = False, wait_when_stuck: bool = False, workers: int = 1) -> None:
        super().__init__(seed)
        self.steps = self.TRANSFORM_STEPS if transforms else self.STEPS
        self.wait_when_stuck = wait_when_stuck
        self.workers = workers
        self._finished = 0

    async def run(self, count: int, worker: int = 0) -> None:
        """Runs count steps; the last worker to finish cleans up."""
        ignore_errors_of_handlers()
        for index in range(count):
            await self.step(index, self.random.choice(self.steps), worker)
        with self.workers_lock:
            self._finished += 1
            last = self._finished == self.workers
        if last:
            self._finish()

    def _finish(self) -> None:
        for pc in self.connections:
            pc.close()
        for track in self.tracks:
            track.stop()
        for task in self.tasks:
            if isinstance(task, threading.Thread):
                task.join(STEP_DEADLOCK_TIMEOUT)
                if task.is_alive():
                    self._stuck('a reader thread')

    async def step(self, index: int, name: str, worker: int = 0) -> None:
        prefix = f'worker {worker} ' if self.workers > 1 else ''
        log.info('%s%d %s', prefix, index, name)
        started = time.monotonic()
        try:
            run: Callable[[], Coroutine[object, object, None]] = getattr(self, name)
            await asyncio.wait_for(run(), STEP_DEADLOCK_TIMEOUT)
        except TIMEOUTS:
            if time.monotonic() - started >= STEP_DEADLOCK_TIMEOUT:
                self._stuck(f'step {index} {name}')
        except ERRORS_OF_MISUSE as e:
            log.info('  %s: %s', type(e).__name__, str(e)[:80])
        except asyncio.CancelledError:
            log.info('  CancelledError: aborted, its connection was closed meanwhile')

    def _stuck(self, what: str) -> NoReturn:
        log.info('%s is stuck', what)
        if not self.wait_when_stuck:
            sys.exit(3)
        wait_to_be_inspected()
