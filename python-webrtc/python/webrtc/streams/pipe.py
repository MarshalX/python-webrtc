#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Moves the chunks of a readable stream to a writable one."""

from __future__ import annotations

import asyncio
import enum
from typing import TYPE_CHECKING, Generic

from typing_extensions import TypeVar

from webrtc.streams.dictionaries import ReadableStreamReadResult, chunk_of
from webrtc.streams.promises import exception_from, keep_until_done, mark_as_handled, resolve
from webrtc.streams.states import ReadableState, WritableState

if TYPE_CHECKING:
    from webrtc.streams.dictionaries import StreamPipeOptions
    from webrtc.streams.readable import ReadableStream
    from webrtc.streams.writable import WritableStream

_T = TypeVar('_T', default=object)
_R = TypeVar('_R')


def start_pipe(
    source: ReadableStream[_T], destination: WritableStream[_T], options: StreamPipeOptions
) -> asyncio.Future[None]:
    """Writes every chunk of the source to the destination, then releases both. Canceling the result stops it."""
    running = _Pipe(source, destination, options).run()
    # cpython: a task canceled before its first step never runs its coroutine, so the task gets a started one
    running.send(None)

    piping = asyncio.ensure_future(running)
    keep_until_done(piping)
    return piping


class _End(enum.Enum):
    source_errored = enum.auto()
    destination_errored = enum.auto()
    source_closed = enum.auto()
    destination_closed = enum.auto()


class _Pipe(Generic[_T]):
    def __init__(self, source: ReadableStream[_T], destination: WritableStream[_T], options: StreamPipeOptions) -> None:
        self._source = source
        self._destination = destination
        self._reader = source.get_reader()
        self._writer = destination.get_writer()
        self._options = options
        self._pending_read: asyncio.Future[ReadableStreamReadResult[_T]] | None = None
        self._last_write: asyncio.Future[None] | None = None

    async def run(self) -> None:
        try:
            await asyncio.sleep(0)
            error = await self._pipe_until_a_stream_ends()
        except asyncio.CancelledError as cancellation:
            self._write_the_chunk_read()
            await self._end_both_streams(cancellation)
            raise
        finally:
            self._reader.release_lock()
            self._writer.release_lock()

        if error is not None:
            raise error

    async def _pipe_until_a_stream_ends(self) -> BaseException | None:
        self._reader.closed.add_done_callback(self._stop_waiting_for_room)
        self._writer.closed.add_done_callback(self._stop_waiting_for_a_chunk)

        end = await self._write_chunks_until_the_end()
        await self._wait_for_writes()
        return await self._end_the_other_stream(end)

    def _stop_waiting_for_room(self, _closed: asyncio.Future[None]) -> None:
        resolve(self._writer.ready, None)

    def _stop_waiting_for_a_chunk(self, _closed: asyncio.Future[None]) -> None:
        if self._pending_read is not None:
            resolve(self._pending_read, ReadableStreamReadResult(None, done=True))

    async def _write_chunks_until_the_end(self) -> _End:
        while (end := self._reason_to_end()) is None:
            if self._destination._state == WritableState.erroring:
                await _wait_ignoring_its_error(self._writer.closed)
                continue

            ready = self._writer.ready
            if not ready.done():
                await _wait_ignoring_its_error(ready)
                continue

            read = self._pending_read = self._reader.read()
            if not read.done():
                await _wait_ignoring_its_error(read)
            self._write_the_chunk_read()
        return end

    def _write_the_chunk_read(self) -> None:
        read, self._pending_read = self._pending_read, None
        if read is None or not _is_fulfilled(read):
            return

        result = read.result()
        if not result.done:
            # spec: a pipe waits for room in the destination, not for its writes
            self._last_write = mark_as_handled(self._writer.write(chunk_of(result)))

    def _reason_to_end(self) -> _End | None:
        source = self._source._state
        destination = self._destination._state
        end = None
        # spec: in this order
        if source == ReadableState.errored:
            end = _End.source_errored
        elif destination == WritableState.errored:
            end = _End.destination_errored
        elif source == ReadableState.closed:
            end = _End.source_closed
        elif self._destination._is_closed_or_closing():
            end = _End.destination_closed
        return end

    async def _wait_for_writes(self) -> None:
        if self._last_write is not None and self._destination._state == WritableState.writable:
            await _wait_ignoring_its_error(self._last_write)

    async def _end_the_other_stream(self, end: _End) -> BaseException | None:
        if end == _End.source_closed:
            return None if self._options.prevent_close else await self._close_destination()

        if end == _End.source_errored:
            error = exception_from(self._source._stored_error)
            if not self._options.prevent_abort:
                await mark_as_handled(self._writer.abort(error))
            return error

        if end == _End.destination_errored:
            error = exception_from(self._destination._stored_error)
        else:
            error = TypeError('The destination is closed or closing')
        if not self._options.prevent_cancel:
            await mark_as_handled(self._reader.cancel(error))
        return error

    async def _end_both_streams(self, cancellation: asyncio.CancelledError) -> None:
        aborting: asyncio.Future[None] | None = None
        if not self._options.prevent_abort and self._destination._state == WritableState.writable:
            aborting = mark_as_handled(self._writer.abort(cancellation))

        if not self._options.prevent_cancel:
            _ = mark_as_handled(self._reader.cancel(cancellation))

        if aborting is not None:
            await _wait_ignoring_its_error(aborting)

    async def _close_destination(self) -> BaseException | None:
        if self._destination._state == WritableState.errored:
            return exception_from(self._destination._stored_error)
        if not self._destination._is_closed_or_closing():
            await self._writer.close()
        return None


def _is_fulfilled(promise: asyncio.Future[_R]) -> bool:
    return promise.done() and not promise.cancelled() and promise.exception() is None


async def _wait_ignoring_its_error(promise: asyncio.Future[_R]) -> None:
    try:
        _ = await promise
    except BaseException as error:
        wait_was_canceled = not promise.done() or promise.cancelled() or error is not promise.exception()
        if wait_was_canceled:
            raise
