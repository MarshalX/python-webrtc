#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The two branches of a readable stream."""

from __future__ import annotations

from typing import TYPE_CHECKING, Generic

from typing_extensions import TypeVar

from webrtc.streams.dictionaries import chunk_of
from webrtc.streams.promises import error_of, new_promise, reject_handled, resolve

if TYPE_CHECKING:
    import asyncio

    from webrtc.streams.dictionaries import ReadableStreamReadResult
    from webrtc.streams.readable import (
        ReadableStream,
        ReadableStreamDefaultController,
        ReadableStreamDefaultReader,
    )

_T = TypeVar('_T', default=object)


class Branch(Generic[_T]):
    """The underlying source of one of the two streams, which knows if that stream was canceled."""

    controller: ReadableStreamDefaultController[_T]
    """The controller of the branch's stream, set as the stream starts."""

    def __init__(self, tee: Tee[_T]) -> None:
        self._tee = tee
        self.canceled = False
        self.cancel_reason: object = None

    def start(self, controller: ReadableStreamDefaultController[_T]) -> None:
        """Keeps the controller of the new stream, for the tee to pass chunks to."""
        self.controller = controller

    def pull(self, _controller: ReadableStreamDefaultController[_T]) -> None:
        """Asks for a chunk, which the other branch gets too."""
        self._tee.pull()

    def cancel(self, reason: object) -> asyncio.Future[None]:
        """Takes the branch out. The promise settles once the other one is canceled too, or the stream ends."""
        self.canceled = True
        self.cancel_reason = reason
        return self._tee.cancel_once_unread()


class Tee(Generic[_T]):
    """Reads a stream once and gives every chunk to both of its branches."""

    def __init__(self, stream: ReadableStream[_T], reader: ReadableStreamDefaultReader[_T]) -> None:
        self._stream = stream
        self._reader = reader
        self._reading = False
        self._read_again = False
        self._cancel_promise: asyncio.Future[None] = new_promise()
        self.branches: list[Branch[_T]] = [Branch(self), Branch(self)]
        reader.closed.add_done_callback(self._error_branches_if_errored)

    def pull(self) -> None:
        """Reads a chunk, or remembers to read another one after the read in progress."""
        if self._reading:
            self._read_again = True
            return
        self._reading = True
        self._reader.read().add_done_callback(self._on_read)

    def _open_branches(self) -> list[ReadableStreamDefaultController[_T]]:
        return [
            branch.controller
            for branch in self.branches
            if not branch.canceled and branch.controller._can_close_or_enqueue()
        ]

    def _on_read(self, read: asyncio.Future[ReadableStreamReadResult[_T]]) -> None:
        stream_errored = error_of(read) is not None
        if stream_errored:
            self._reading = False
            return

        result = read.result()
        if result.done:
            self._reading = False
            self._close_branches()
            return

        self._read_again = False
        chunk = chunk_of(result)
        for controller in self._open_branches():
            controller._enqueue(chunk)
        self._reading = False
        if self._read_again:
            self.pull()

    def _close_branches(self) -> None:
        for controller in self._open_branches():
            controller._close()
        self._resolve_cancel_promise_unless_canceling()

    def cancel_once_unread(self) -> asyncio.Future[None]:
        """Cancels the stream once both branches are canceled. The promise is the same for both branches."""
        if self._both_branches_are_canceled():
            composite_reason = [branch.cancel_reason for branch in self.branches]
            self._stream._cancel(composite_reason).add_done_callback(self._on_stream_canceled)
        return self._cancel_promise

    def _both_branches_are_canceled(self) -> bool:
        return all(branch.canceled for branch in self.branches)

    def _on_stream_canceled(self, cancellation: asyncio.Future[None]) -> None:
        error = error_of(cancellation)
        if error is not None:
            reject_handled(self._cancel_promise, error)
        else:
            resolve(self._cancel_promise, None)

    def _error_branches_if_errored(self, closed: asyncio.Future[None]) -> None:
        error = None if closed.cancelled() else closed.exception()
        if error is None:
            return

        for branch in self.branches:
            branch.controller.error(error)
        self._resolve_cancel_promise_unless_canceling()

    def _resolve_cancel_promise_unless_canceling(self) -> None:
        if not self._both_branches_are_canceled():
            resolve(self._cancel_promise, None)
