#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""A worker of a script transform that records the frames it reads."""

from __future__ import annotations

import asyncio
from typing import Callable, Union

import webrtc
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_progressing

TIMEOUT = seconds(15)
Frame = Union[webrtc.RTCEncodedVideoFrame, webrtc.RTCEncodedAudioFrame]


class Recorder:
    """A worker that records the frames it reads, writing back all but the first ``keep``, after ``change``."""

    def __init__(self, change: Callable[[Frame], None] | None = None, *, write: bool = True, keep: int = 0) -> None:
        self.change = change
        self.write = write
        self.keep = keep
        self.frames: list[Frame] = []
        self.transformer: webrtc.RTCRtpScriptTransformer | None = None
        self.started = asyncio.get_running_loop().create_future()
        self.done = asyncio.get_running_loop().create_future()

    async def __call__(self, event: webrtc.RTCTransformEvent) -> None:
        self.transformer = event.transformer
        self.started.set_result(event)
        reader = event.transformer.readable.get_reader()
        writer = event.transformer.writable.get_writer() if self.write else None
        while True:
            result = await reader.read()
            if result.done:
                break
            frame = result.value
            assert frame is not None
            self.frames.append(frame)
            if self.change is not None:
                self.change(frame)
            if writer is not None and len(self.frames) > self.keep:
                _ = writer.write(frame)
        self.done.set_result(None)

    async def wait_frames(self, count: int) -> None:
        try:
            await wait_progressing(
                lambda: min(len(self.frames), count),
                lambda: len(self.frames) >= count,
                f'{count} frames',
                stall=TIMEOUT,
            )
        except TimeoutError as e:
            msg = f'{e}: {self.describe()}'
            raise TimeoutError(msg) from None

    def describe(self) -> str:
        """What the worker saw, for failure messages."""
        transformer = self.transformer
        if transformer is None:
            return 'not started'
        return f'{len(self.frames)} frames, ended {transformer._ended}, associated {transformer._native_obj.associated}'
