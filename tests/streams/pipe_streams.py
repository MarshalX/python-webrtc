#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The ends of the pipes under test, and how the tests wait for a pipe."""

from __future__ import annotations

import asyncio

import webrtc
from tests.helpers.timing import seconds
from tests.streams.sources import Controlled


def finish_at_once() -> object:
    return None


class Source(Controlled):
    """A source without chunks that records its cancellation. Then it does what the test gave it."""

    def __init__(self) -> None:
        self.canceled_with: list[object] = []
        self.finish_cancel = finish_at_once

    def cancel(self, reason: object) -> object:
        self.canceled_with.append(reason)
        return self.finish_cancel()


class Sink:
    """A sink that records its calls. It can hold its writes, and ends as the test gave it."""

    controller: webrtc.WritableStreamDefaultController

    def __init__(self, *, holding: bool = False) -> None:
        self.calls: list[object] = []
        self.finish_close = finish_at_once
        self.finish_abort = finish_at_once
        self.written = asyncio.Event()
        if not holding:
            self.written.set()

    def start(self, controller: webrtc.WritableStreamDefaultController) -> None:
        self.controller = controller

    async def write(self, chunk: object, _controller: webrtc.WritableStreamDefaultController) -> None:
        await self.written.wait()
        self.calls.append(chunk)

    def close(self) -> object:
        self.calls.append('close')
        return self.finish_close()

    def abort(self, reason: object) -> object:
        self.calls.append(reason)
        return self.finish_abort()


def options(prevented: str | None) -> webrtc.StreamPipeOptions:
    return webrtc.StreamPipeOptions(**({} if prevented is None else {prevented: True}))


async def error_of(pipe: asyncio.Future[None]) -> BaseException | None:
    [result] = await asyncio.wait_for(asyncio.gather(pipe, return_exceptions=True), seconds(5))
    return result


async def let_the_pipe_wait(pipe: asyncio.Future[None]) -> None:
    for _ in range(10):
        await asyncio.sleep(0)
    assert not pipe.done()
