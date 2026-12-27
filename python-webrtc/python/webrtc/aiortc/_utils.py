#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from typing import TYPE_CHECKING, NamedTuple, TypeVar

import av
from pyee.asyncio import AsyncIOEventEmitter
from typing_extensions import TypeAlias

if TYPE_CHECKING:
    from collections.abc import Callable

    import webrtc

    NativeMedia: TypeAlias = webrtc.VideoFrame | webrtc.AudioData

logger = logging.getLogger('webrtc.aiortc')
logger.addHandler(logging.NullHandler())

ORTC_UNSUPPORTED = 'ORTC below ICE is not supported, the transports and channels come from RTCPeerConnection'
KINDS = ('audio', 'video')
DEFAULT_SAMPLE_RATE = 48000
_ICE_SUCCEEDED = ('connected', 'completed', 'disconnected')
_E = TypeVar('_E', bound=AsyncIOEventEmitter)


class _AudioShape(NamedTuple):
    format: str
    layout: str
    rate: int


class Resampler:
    def __init__(self) -> None:
        self._input_shape: _AudioShape | None = None
        self._resampler: av.AudioResampler | None = None

    def resample(self, frame: av.AudioFrame, layout: str, rate: int, frame_size: int | None) -> list[av.AudioFrame]:
        input_shape = _AudioShape(frame.format.name, frame.layout.name, frame.sample_rate)
        if self._resampler is None or input_shape != self._input_shape:
            self._input_shape = input_shape
            self._resampler = av.AudioResampler(format='s16', layout=layout, rate=rate, frame_size=frame_size)
        return self._resampler.resample(frame)


def log_failure(call: str, task: asyncio.Future[None]) -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.warning('%s failed: %s', call, task.exception())


def is_running_here(loop: asyncio.AbstractEventLoop) -> bool:
    try:
        return asyncio.get_running_loop() is loop
    except RuntimeError:
        return False


def handed_over(loop: asyncio.AbstractEventLoop, callback: Callable[[], None]) -> bool:
    try:
        _ = loop.call_soon_threadsafe(callback)
    except RuntimeError:
        if not loop.is_closed():
            raise
        return False
    return True


def datetime_of(milliseconds: float) -> dt.datetime:
    return dt.datetime.fromtimestamp(milliseconds / 1000, dt.timezone.utc)


def new_past_ortc_constructor(cls: type[_E]) -> _E:
    emitter = cls.__new__(cls)
    AsyncIOEventEmitter.__init__(emitter)  # ruff: ignore[unnecessary-dunder-call]
    return emitter


def ice_state(state: webrtc.RTCIceTransportState | webrtc.RTCIceConnectionState) -> str:
    return 'completed' if state in _ICE_SUCCEEDED else state.value
