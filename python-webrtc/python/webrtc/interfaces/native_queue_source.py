#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The underlying source of a stream whose items wait in a native queue, which wakes Python once it has some."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Callable, Generic, Protocol, TypeVar

if TYPE_CHECKING:
    import wrtc
    from webrtc.streams import ReadableStreamDefaultController

_T = TypeVar('_T')


class _WokenObject(Protocol):
    @property
    def _native_obj(self) -> wrtc.MediaStreamTrackProcessor | wrtc.RTCRtpScriptTransform: ...

    def _attach(self) -> bool: ...


class NativeQueueSource(ABC, Generic[_T]):
    """Takes items from the native queue only for pending reads, so that queue drops the oldest when full.

    Args:
        woken: The object that gets the wakeups of the queue, and passes them to :meth:`wake`.
        take: Takes the oldest item of the queue, or returns :obj:`None` if it's empty.
    """

    _controller: ReadableStreamDefaultController[_T]

    def __init__(self, woken: _WokenObject, take: Callable[[], _T | None]) -> None:
        self._woken = woken
        self._take = take

    def start(self, controller: ReadableStreamDefaultController[_T]) -> None:
        """Called by the stream as it's constructed."""
        self._controller = controller

    def pull(self, _controller: ReadableStreamDefaultController[_T]) -> None:
        """Called by the stream for a pending read."""
        self.attach()
        self.deliver()

    def attach(self) -> None:
        """Binds the woken object to the running loop, if it has none, so that wakeups reach it."""
        bound = self._woken._attach()
        if bound:
            self._rearm_wakeup_dropped_while_unbound()

    def _rearm_wakeup_dropped_while_unbound(self) -> None:
        self._woken._native_obj._ackWakeup()

    def wake(self) -> None:
        """Answers a wakeup of the queue."""
        self._woken._native_obj._ackWakeup()
        self.deliver()

    def deliver(self) -> None:
        """Gives the queued items to the pending reads, and ends the stream if the queue ended."""
        controller = self._controller
        while controller._has_pending_reads():
            item = self._take()
            if item is None:
                break
            controller.enqueue(item)
            self._delivered(item)

        self._end_with_the_queue()

    def _delivered(self, item: _T) -> None: ...

    @abstractmethod
    def _end_with_the_queue(self) -> None: ...
