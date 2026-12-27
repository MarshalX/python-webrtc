#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Writable streams: the stream, its controller and its writer."""

from __future__ import annotations

import asyncio  # ruff: ignore[typing-only-standard-library-import] typing.get_type_hints() looks it up
from typing import TYPE_CHECKING, Generic, Union, cast

from typing_extensions import TypeVar

from webrtc.streams.home_loop import check_home_loop, on_home_loop
from webrtc.streams.promises import (
    cancellation_from,
    exception_from,
    mark_as_handled,
    new_promise,
    promise_rejected_with,
    promise_resolved_with,
    reject,
    reject_handled,
    reject_or_replace,
    resolve,
)
from webrtc.streams.queuing import QueueWithSizes, QueuingStrategy, _Strategy, resolve_strategy
from webrtc.streams.states import WritableState
from webrtc.streams.underlying import call_method, call_method_and_react, promise_of, react

if TYPE_CHECKING:
    import weakref


_W_contra = TypeVar('_W_contra', contravariant=True, default=object)


class _WriteRequest:  # ruff: ignore[class-as-data-structure] a named tuple makes writes 2% slower
    __slots__ = ('chunk', 'promise', 'size')

    def __init__(self, chunk: object, promise: asyncio.Future[None], size: float) -> None:
        self.chunk = chunk
        self.promise = promise
        self.size = size


class _CloseRequest:
    __slots__ = ('promise', 'size')

    def __init__(self, promise: asyncio.Future[None]) -> None:
        self.promise = promise
        self.size = 0.0


_Request = Union[_WriteRequest, _CloseRequest]


class WritableStreamDefaultController(Generic[_W_contra]):
    """Given to an underlying sink to error its stream.

    See :mdn:`WritableStreamDefaultController`.
    """

    def __init__(self, stream: WritableStream[_W_contra], sink: object, strategy: _Strategy[_W_contra]) -> None:
        self._stream = stream
        self._sink = sink
        self._strategy = strategy
        self._queue: QueueWithSizes[_Request] = QueueWithSizes()
        self._started = False
        self._in_flight = False

    def _stream_with_home_loop(self) -> WritableStream[_W_contra]:
        return self._stream

    @on_home_loop
    def error(self, e: object = None) -> None:
        """Errors the stream, so queued and later writes fail with the error.

        It does nothing unless the stream is writable.

        See :mdn:`WritableStreamDefaultController/error`.

        Args:
            e (optional): The error. A value that isn't an exception is raised as a :obj:`TypeError`.
        """
        if self._stream._state == WritableState.writable:
            self._stream._start_erroring(exception_from(e))

    def _desired_size(self) -> float:
        return self._strategy.high_water_mark - self._queue.total_size

    def _start(self) -> None:
        react(call_method(self._sink, 'start', self), self._become_started, self._fail_to_start)

    def _hold(self) -> None:
        self._started = False

    def _become_started(self) -> None:
        self._started = True
        self._advance_queue_if_needed()

    def _fail_to_start(self, error: BaseException) -> None:
        self._started = True
        self._stream._deal_with_rejection(error)

    def _write(self, chunk: _W_contra, promise: asyncio.Future[None]) -> None:
        try:
            size = self._strategy.size_of(chunk)
        except Exception as e:
            request_to_reject = _WriteRequest(chunk, promise, size=0)
            self._queue.enqueue(request_to_reject)
            self.error(e)
            return

        self._queue.enqueue(_WriteRequest(chunk, promise, size))
        self._advance_queue_if_needed()
        self._stream._update_backpressure()

    def _close(self, promise: asyncio.Future[None]) -> None:
        self._queue.enqueue(_CloseRequest(promise))
        self._advance_queue_if_needed()

    def _advance_queue_if_needed(self) -> None:
        stream = self._stream
        if not self._started or self._in_flight:
            return
        if stream._state == WritableState.erroring:
            stream._finish_erroring()
            return
        if stream._state != WritableState.writable or len(self._queue.entries) == 0:
            return

        self._in_flight = True
        request = self._queue.entries[0]
        if isinstance(request, _CloseRequest):
            self._process_close(request)
        else:
            self._process_write(request)

    def _process_write(self, request: _WriteRequest) -> None:
        def written() -> None:
            self._finish_in_flight_request()
            resolve(request.promise, None)
            self._stream._update_backpressure()
            self._advance_queue_if_needed()

        call_method_and_react(
            self._sink,
            'write',
            request.chunk,
            self,
            on_fulfilled=written,
            on_rejected=lambda error: self._fail_in_flight_request(request, error),
        )

    def _process_close(self, request: _CloseRequest) -> None:
        def closed() -> None:
            self._finish_in_flight_request()
            resolve(request.promise, None)
            self._stream._finish_close()

        call_method_and_react(
            self._sink,
            'close',
            on_fulfilled=closed,
            on_rejected=lambda error: self._fail_in_flight_request(request, error),
        )

    def _finish_in_flight_request(self) -> None:
        self._in_flight = False
        _ = self._queue.dequeue()

    def _fail_in_flight_request(self, request: _Request, error: BaseException) -> None:
        self._finish_in_flight_request()
        reject(request.promise, error)
        self._stream._deal_with_rejection(error)

    def _reject_waiting_requests(self, error: BaseException) -> None:
        in_flight_request = self._queue.dequeue() if self._in_flight else None
        for request in self._queue.entries:
            reject(request.promise, error)

        self._queue.reset()
        if in_flight_request is not None:
            self._queue.enqueue(in_flight_request)


class WritableStream(Generic[_W_contra]):
    """A destination to write chunks to, one at a time, in order.

    See :mdn:`WritableStream`.

    It belongs to the first event loop using it until that loop closes: from another loop, its methods and those of
    its readers, writers and controllers raise :obj:`webrtc.InvalidStateError`.

    Args:
        underlying_sink (optional): An object or a :obj:`dict` with optional ``start(controller)``,
            ``write(chunk, controller)``, ``close()`` and ``abort(reason)`` callables. Each can be a plain or a
            coroutine function, and they get a :obj:`WritableStreamDefaultController`.
        strategy (:obj:`QueuingStrategy`, optional): How the queue is measured. The default high water mark is 1.

    Raises:
        webrtc.InvalidRangeError: If the high water mark of the strategy is negative or NaN.
    """

    def __init__(self, underlying_sink: object = None, strategy: QueuingStrategy[_W_contra] | None = None) -> None:
        resolved_strategy = resolve_strategy(strategy, default_high_water_mark=1)
        self._home_loop: weakref.ref[asyncio.AbstractEventLoop] | None = None
        check_home_loop(self)

        self._state: WritableState = WritableState.writable
        self._stored_error: BaseException | None = None
        self._writer: WritableStreamDefaultWriter[_W_contra] | None = None
        self._close_requested = False
        self._controller = WritableStreamDefaultController(self, underlying_sink, resolved_strategy)
        self._controller._start()

    @property
    def locked(self) -> bool:
        """:obj:`bool`: Whether a writer holds the lock of the stream.

        See :mdn:`WritableStream/locked`.
        """
        return self._writer is not None

    def _stream_with_home_loop(self) -> WritableStream[_W_contra]:
        return self

    @on_home_loop
    def get_writer(self) -> WritableStreamDefaultWriter[_W_contra]:
        """Creates a writer, which locks the stream until :meth:`WritableStreamDefaultWriter.release_lock`.

        See :mdn:`WritableStream/getWriter`.

        Returns:
            :obj:`WritableStreamDefaultWriter`: The writer.

        Raises:
            TypeError: If the stream is locked.
        """
        return WritableStreamDefaultWriter(self)

    @on_home_loop
    def close(self) -> asyncio.Future[None]:
        """Closes the stream after the chunks already written, then calls the ``close`` of the sink.

        See :mdn:`WritableStream/close`.

        Returns:
            :obj:`asyncio.Future`: Done once the sink is closed. It fails with :obj:`TypeError` if the stream is
            locked, closed or closing, or with the error that stops the stream.
        """
        if self.locked:
            return promise_rejected_with(TypeError('The stream is locked'))
        return self._close()

    @on_home_loop
    def abort(self, reason: object = None) -> asyncio.Future[None]:
        """Aborts the stream. Queued writes fail, the stream errors and the ``abort`` of the sink is called.

        It doesn't wait for a write in progress. Pending writes fail with ``reason`` if it's an exception, and
        otherwise with an :obj:`asyncio.CancelledError` that holds it.

        See :mdn:`WritableStream/abort`.

        Args:
            reason (optional): Passed to the ``abort`` of the sink.

        Returns:
            :obj:`asyncio.Future`: Done once the sink is aborted, or right away for a closed or errored stream. It
            fails with :obj:`TypeError` if the stream is locked, or with the sink's ``abort`` error.
        """
        if self.locked:
            return promise_rejected_with(TypeError('The stream is locked'))
        return self._abort(reason)

    def _is_closed_or_closing(self) -> bool:
        return self._state == WritableState.closed or self._close_requested

    def _close(self) -> asyncio.Future[None]:
        if self._state in {WritableState.closed, WritableState.errored} or self._close_requested:
            return promise_rejected_with(TypeError('The stream is closed or closing'))

        self._close_requested = True
        promise: asyncio.Future[None] = new_promise()
        self._controller._close(promise)
        return promise

    def _abort(self, reason: object) -> asyncio.Future[None]:
        if self._state in {WritableState.closed, WritableState.errored}:
            return promise_resolved_with(None)

        error = cancellation_from(reason)
        self._controller._reject_waiting_requests(error)
        self._state = WritableState.errored
        self._stored_error = error
        self._reject_writer_promises(error)

        try:
            result = call_method(self._controller._sink, 'abort', reason)
        except Exception as e:
            return promise_rejected_with(e)
        return promise_of(result)

    def _finish_close(self) -> None:
        self._state = WritableState.closed
        if self._writer is not None:
            resolve(self._writer._closed_promise, None)

    def _start_erroring(self, error: BaseException) -> None:
        self._state = WritableState.erroring
        self._stored_error = error
        if self._writer is not None:
            reject_handled(self._writer._ready_promise, error)
            rejected: asyncio.Future[None] = promise_rejected_with(error)
            self._writer._ready_promise = mark_as_handled(rejected)
        if not self._controller._in_flight and self._controller._started:
            self._finish_erroring()

    def _finish_erroring(self) -> None:
        self._state = WritableState.errored
        error = exception_from(self._stored_error)
        self._controller._reject_waiting_requests(error)
        self._reject_writer_promises(error)

    def _deal_with_rejection(self, error: BaseException) -> None:
        if self._state == WritableState.writable:
            self._start_erroring(error)
        if self._state == WritableState.erroring:
            self._finish_erroring()

    def _reject_writer_promises(self, error: BaseException) -> None:
        writer = self._writer
        if writer is None:
            return
        reject_handled(writer._closed_promise, error)
        writer._ready_promise = reject_or_replace(writer._ready_promise, error)

    def _update_backpressure(self) -> None:
        writer = self._writer
        if writer is None or self._state != WritableState.writable:
            return
        backpressure = self._controller._desired_size() <= 0
        if not backpressure:
            resolve(writer._ready_promise, None)
        elif writer._ready_promise.done():
            writer._ready_promise = new_promise()

    #: Alias for :meth:`get_writer`
    getWriter = get_writer


class WritableStreamDefaultWriter(Generic[_W_contra]):
    """Writes chunks to a stream, locking it until :meth:`release_lock`.

    See :mdn:`WritableStreamDefaultWriter`.

    Args:
        stream (:obj:`WritableStream`): The stream to lock.

    Raises:
        TypeError: If the stream is locked.
    """

    def __init__(self, stream: WritableStream[_W_contra]) -> None:
        if stream.locked:
            msg = 'The stream is locked'
            raise TypeError(msg)
        self._stream: WritableStream[_W_contra] | None = stream
        stream._writer = self
        self._closed_promise: asyncio.Future[None] = new_promise()
        self._ready_promise: asyncio.Future[None] = new_promise()

        if stream._state == WritableState.writable:
            if stream._controller._desired_size() > 0 or stream._close_requested:
                resolve(self._ready_promise, None)
        elif stream._state == WritableState.closed:
            resolve(self._ready_promise, None)
            resolve(self._closed_promise, None)
        else:
            error = exception_from(stream._stored_error)
            reject_handled(self._ready_promise, error)
            reject_handled(self._closed_promise, error)

    @property
    def closed(self) -> asyncio.Future[None]:
        """:obj:`asyncio.Future`: Done once the stream closes. It fails if the stream errors or the lock is released.

        See :mdn:`WritableStreamDefaultWriter/closed`.
        """
        return self._closed_promise

    @property
    def ready(self) -> asyncio.Future[None]:
        """:obj:`asyncio.Future`: Done while the queue is below its high water mark.

        Under backpressure it's replaced by a pending future. It fails if the stream errors or the lock is released.

        See :mdn:`WritableStreamDefaultWriter/ready`.
        """
        return self._ready_promise

    @property
    def desired_size(self) -> float | None:
        """:obj:`float`, optional: The room left in the queue before backpressure.

        It's 0 once the stream is closed and :obj:`None` once it's errored or erroring.

        See :mdn:`WritableStreamDefaultWriter/desiredSize`.

        Raises:
            TypeError: If the writer is released.
        """
        stream = self._stream
        if stream is None:
            msg = 'The writer is released'
            raise TypeError(msg)
        if stream._state in {WritableState.errored, WritableState.erroring}:
            return None
        if stream._state == WritableState.closed:
            return 0
        return stream._controller._desired_size()

    def _stream_with_home_loop(self) -> WritableStream[_W_contra] | None:
        return self._stream

    @on_home_loop
    def write(self, chunk: _W_contra | None = None) -> asyncio.Future[None]:
        """Queues a chunk for the ``write`` of the sink.

        See :mdn:`WritableStreamDefaultWriter/write`.

        Args:
            chunk: The chunk.

        Returns:
            :obj:`asyncio.Future`: Done once the sink wrote the chunk. It fails with the error of the sink or the
            stream, or with :obj:`TypeError` if the stream is closing or the writer is released.
        """
        stream = self._stream
        if stream is None:
            return promise_rejected_with(TypeError('The writer is released'))
        if stream._state in {WritableState.errored, WritableState.erroring}:
            return promise_rejected_with(exception_from(stream._stored_error))
        if stream._close_requested or stream._state == WritableState.closed:
            return promise_rejected_with(TypeError('The stream is closed or closing'))

        promise: asyncio.Future[None] = new_promise()
        stream._controller._write(cast('_W_contra', chunk), promise)
        return promise

    @on_home_loop
    def close(self) -> asyncio.Future[None]:
        """Closes the stream, as :meth:`WritableStream.close` does, while keeping the lock.

        See :mdn:`WritableStreamDefaultWriter/close`.

        Returns:
            :obj:`asyncio.Future`: Done once the sink is closed. It fails with :obj:`TypeError` once the writer is
            released.
        """
        if self._stream is None:
            return promise_rejected_with(TypeError('The writer is released'))
        return self._stream._close()

    @on_home_loop
    def abort(self, reason: object = None) -> asyncio.Future[None]:
        """Aborts the stream, as :meth:`WritableStream.abort` does, while keeping the lock.

        See :mdn:`WritableStreamDefaultWriter/abort`.

        Args:
            reason (optional): Passed to the ``abort`` of the sink.

        Returns:
            :obj:`asyncio.Future`: Done once the sink is aborted. It fails with :obj:`TypeError` once the writer is
            released.
        """
        if self._stream is None:
            return promise_rejected_with(TypeError('The writer is released'))
        return self._stream._abort(reason)

    @on_home_loop
    def release_lock(self) -> None:
        """Unlocks the stream. :attr:`ready` and :attr:`closed` fail with :obj:`TypeError`.

        Writes already queued go on. It does nothing if the writer is already released.

        See :mdn:`WritableStreamDefaultWriter/releaseLock`.
        """
        stream = self._stream
        if stream is None:
            return

        error = TypeError('The writer is released')
        self._ready_promise = reject_or_replace(self._ready_promise, error)
        self._closed_promise = reject_or_replace(self._closed_promise, error)
        stream._writer = None
        self._stream = None

    #: Alias for :attr:`desired_size`
    desiredSize = desired_size
    #: Alias for :meth:`release_lock`
    releaseLock = release_lock
