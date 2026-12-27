#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Readable streams: the stream, its controller and its reader."""

from __future__ import annotations

import asyncio  # ruff: ignore[typing-only-standard-library-import] typing.get_type_hints() looks it up
import collections
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Iterator
from typing import TYPE_CHECKING, Generic, Protocol, cast

from typing_extensions import TypeVar

from webrtc.enums import ReadableStreamReaderMode
from webrtc.streams.dictionaries import (
    ReadableStreamGetReaderOptions,
    ReadableStreamIteratorOptions,
    ReadableStreamReadResult,
    ReadableWritablePair,
    StreamPipeOptions,
)
from webrtc.streams.home_loop import check_home_loop, on_home_loop
from webrtc.streams.iteration import IteratorSource, iterate
from webrtc.streams.pipe import start_pipe
from webrtc.streams.promises import (
    exception_from,
    mark_as_handled,
    new_promise,
    promise_rejected_with,
    promise_resolved_with,
    reject,
    reject_handled,
    resolve,
)
from webrtc.streams.queuing import QueueWithSizes, QueuingStrategy, _Strategy, resolve_strategy
from webrtc.streams.states import ReadableState
from webrtc.streams.tee import Tee
from webrtc.streams.underlying import call_method, call_method_and_react, promise_of, react

if TYPE_CHECKING:
    import weakref

    import webrtc

_T = TypeVar('_T', default=object)
_O = TypeVar('_O', default=object)
_W_contra = TypeVar('_W_contra', contravariant=True, default=object)
_R = TypeVar('_R')


class _GenericTransformStream(Protocol[_W_contra, _O]):
    @property
    def readable(self) -> ReadableStream[_O]: ...

    @property
    def writable(self) -> webrtc.WritableStream[_W_contra]: ...


class _QueuedChunk(Generic[_T]):
    __slots__ = ('chunk', 'size')

    def __init__(self, chunk: _T, size: float) -> None:
        self.chunk = chunk
        self.size = size


class ReadableStreamDefaultController(Generic[_T]):
    """Given to an underlying source to enqueue chunks into its stream, close it or error it.

    See :mdn:`ReadableStreamDefaultController`.
    """

    def __init__(self, stream: ReadableStream[_T], source: object, strategy: _Strategy[_T]) -> None:
        self._stream = stream
        self._source = source
        self._strategy = strategy
        self._queue: QueueWithSizes[_QueuedChunk[_T]] = QueueWithSizes()
        self._close_requested = False
        self._started = False
        self._pulling = False
        self._pull_again = False

    @property
    def desired_size(self) -> float | None:
        """:obj:`float`, optional: The room left in the queue before backpressure.

        It's negative when the queue is over-full, 0 once the stream is closed and :obj:`None` once it errored.

        See :mdn:`ReadableStreamDefaultController/desiredSize`.
        """
        state = self._stream._state
        if state == ReadableState.errored:
            return None
        if state == ReadableState.closed:
            return 0
        return self._strategy.high_water_mark - self._queue.total_size

    def _stream_with_home_loop(self) -> ReadableStream[_T]:
        return self._stream

    @on_home_loop
    def enqueue(self, chunk: _T | None = None) -> None:
        """Adds a chunk to the stream. If a read is pending, the chunk goes straight to it.

        See :mdn:`ReadableStreamDefaultController/enqueue`.

        Args:
            chunk: The chunk.

        Raises:
            TypeError: If the stream is closed or a close was requested.
            webrtc.InvalidRangeError: If the size of the chunk isn't a finite non-negative number. This error and
                any exception from the ``size`` function also error the stream.
        """
        if not self._can_close_or_enqueue():
            msg = 'The stream is closed or closing'
            raise TypeError(msg)
        self._enqueue(cast('_T', chunk))

    @on_home_loop
    def close(self) -> None:
        """Closes the stream once the chunks already queued are read.

        See :mdn:`ReadableStreamDefaultController/close`.

        Raises:
            TypeError: If the stream is closed or a close was requested.
        """
        if not self._can_close_or_enqueue():
            msg = 'The stream is closed or closing'
            raise TypeError(msg)
        self._close()

    @on_home_loop
    def error(self, e: object = None) -> None:
        """Errors the stream and drops its queue. Pending and later reads fail with the error.

        Does nothing if the stream isn't readable.

        See :mdn:`ReadableStreamDefaultController/error`.

        Args:
            e (optional): The error. A value that isn't an exception is raised as a :obj:`TypeError`.
        """
        if self._stream._state != ReadableState.readable:
            return
        self._queue.reset()
        self._stream._become_errored(exception_from(e))

    def _can_close_or_enqueue(self) -> bool:
        return not self._close_requested and self._stream._state == ReadableState.readable

    def _has_pending_reads(self) -> bool:
        return self._stream._has_pending_reads()

    def _enqueue(self, chunk: _T) -> None:
        reader = self._stream._reader
        pending_read = None if reader is None else reader._take_pending_read()
        if pending_read is not None:
            resolve(pending_read, ReadableStreamReadResult(chunk, done=False))
        else:
            try:
                size = self._strategy.size_of(chunk)
            except Exception as e:
                self.error(e)
                raise
            self._queue.enqueue(_QueuedChunk(chunk, size))
        self._call_pull_if_needed()

    def _close(self) -> None:
        self._close_requested = True
        if len(self._queue.entries) == 0:
            self._stream._close()

    def _start(self) -> None:
        react(call_method(self._source, 'start', self), self._become_started, self.error)

    def _hold(self) -> None:
        self._started = False

    def _become_started(self) -> None:
        self._started = True
        self._call_pull_if_needed()

    def _should_call_pull(self) -> bool:
        stream = self._stream
        if not self._started or self._close_requested or stream._state != ReadableState.readable:
            return False
        if stream._has_pending_reads():
            return True
        desired_size = self.desired_size
        return desired_size is not None and desired_size > 0

    def _call_pull_if_needed(self) -> None:
        if not self._should_call_pull():
            return
        if self._pulling:
            self._pull_again = True
            return
        self._pulling = True

        def pulled() -> None:
            self._pulling = False
            if self._pull_again:
                self._pull_again = False
                self._call_pull_if_needed()

        call_method_and_react(self._source, 'pull', self, on_fulfilled=pulled, on_rejected=self.error)

    def _read(
        self, reader: ReadableStreamDefaultReader[_T], request: asyncio.Future[ReadableStreamReadResult[_T]]
    ) -> None:
        if len(self._queue.entries) == 0:
            if len(reader._read_requests) > 0:
                reader._drop_canceled_reads()
            reader._read_requests.append(request)
            self._call_pull_if_needed()
            return

        queued = self._queue.dequeue()
        if self._close_requested and len(self._queue.entries) == 0:
            self._stream._close()
        else:
            self._call_pull_if_needed()
        resolve(request, ReadableStreamReadResult(queued.chunk, done=False))

    def _cancel(self, reason: object) -> object:
        self._queue.reset()
        return call_method(self._source, 'cancel', reason)

    #: Alias for :attr:`desired_size`
    desiredSize = desired_size


class ReadableStream(Generic[_T]):
    """A source of chunks to read, iterable with ``async for``.

    See :mdn:`ReadableStream`.

    It belongs to the first event loop using it until that loop closes: from another loop, its methods and those of
    its readers, writers and controllers raise :obj:`webrtc.InvalidStateError`.

    Args:
        underlying_source (optional): An object or a :obj:`dict` with optional ``start(controller)``,
            ``pull(controller)`` and ``cancel(reason)`` callables. Each can be a plain or a coroutine function, and
            they get a :obj:`ReadableStreamDefaultController`.
        strategy (:obj:`QueuingStrategy`, optional): How the queue is measured. The default high water mark is 1.

    Raises:
        webrtc.InvalidRangeError: If the high water mark of the strategy is negative or NaN.
    """

    def __init__(self, underlying_source: object = None, strategy: QueuingStrategy[_T] | None = None) -> None:
        resolved_strategy = resolve_strategy(strategy, default_high_water_mark=1)
        self._home_loop: weakref.ref[asyncio.AbstractEventLoop] | None = None
        check_home_loop(self)

        self._state: ReadableState = ReadableState.readable
        self._stored_error: BaseException | None = None
        self._reader: ReadableStreamDefaultReader[_T] | None = None
        self._controller = ReadableStreamDefaultController(self, underlying_source, resolved_strategy)
        self._controller._start()

    @staticmethod
    def from_(async_iterable: AsyncIterable[_R] | Iterable[_R]) -> ReadableStream[_R]:
        """Creates a stream that reads the items of an iterable, asynchronous or not.

        Named ``from`` in the specification. Items are fetched one at a time, as they're read. Canceling the stream
        closes the iterator if it's a generator.

        See :mdn:`ReadableStream/from_static`.

        Args:
            async_iterable: The iterable or asynchronous iterable.

        Returns:
            :obj:`ReadableStream`: The stream of its items.

        Raises:
            TypeError: If the object isn't iterable.
        """
        iterator: AsyncIterator[_R] | Iterator[_R]
        if isinstance(async_iterable, AsyncIterable):
            iterator = async_iterable.__aiter__()
        elif isinstance(async_iterable, Iterable):
            iterator = iter(async_iterable)
        else:
            msg = f'{type(async_iterable).__name__} is not iterable'
            raise TypeError(msg)
        return ReadableStream(IteratorSource(iterator), QueuingStrategy(high_water_mark=0))

    @property
    def locked(self) -> bool:
        """:obj:`bool`: Whether a reader holds the lock of the stream.

        See :mdn:`ReadableStream/locked`.
        """
        return self._reader is not None

    def _stream_with_home_loop(self) -> ReadableStream[_T]:
        return self

    @on_home_loop
    def get_reader(self, options: ReadableStreamGetReaderOptions | None = None) -> ReadableStreamDefaultReader[_T]:
        """Creates a reader, which locks the stream until :meth:`ReadableStreamDefaultReader.release_lock`.

        See :mdn:`ReadableStream/getReader`.

        Args:
            options (:obj:`ReadableStreamGetReaderOptions`, optional): The kind of reader. Only default readers
                exist.

        Returns:
            :obj:`ReadableStreamDefaultReader`: The reader.

        Raises:
            TypeError: If the stream is locked or the mode is ``'byob'``.
        """
        if options is not None and options.mode == ReadableStreamReaderMode.byob:
            msg = 'Only byte streams have BYOB readers'
            raise TypeError(msg)
        return ReadableStreamDefaultReader(self)

    @on_home_loop
    def cancel(self, reason: object = None) -> asyncio.Future[None]:
        """Cancels the stream. Queued chunks are dropped and the ``cancel`` of the source is called.

        See :mdn:`ReadableStream/cancel`.

        Args:
            reason (optional): Passed to the ``cancel`` of the source.

        Returns:
            :obj:`asyncio.Future`: Done once the source is canceled. Fails with :obj:`TypeError` if the stream is
            locked, or with the error of an errored stream or of the source's ``cancel``.
        """
        if self.locked:
            return promise_rejected_with(TypeError('The stream is locked'))
        return self._cancel(reason)

    @on_home_loop
    def pipe_to(
        self, destination: webrtc.WritableStream[_T], options: StreamPipeOptions | None = None
    ) -> asyncio.Future[None]:
        """Reads every chunk and writes it to a writable stream, respecting its backpressure.

        Both streams are locked while the pipe runs. There's no abort signal, so cancel the returned future to stop
        the pipe. The destination is then aborted unless ``StreamPipeOptions.prevent_abort`` is set, and the source is
        canceled unless ``StreamPipeOptions.prevent_cancel`` is set. The future is done once the destination is aborted,
        without waiting for the source to be canceled.

        See :mdn:`ReadableStream/pipeTo`.

        Args:
            destination (:obj:`WritableStream`): The stream to write to.
            options (:obj:`StreamPipeOptions`, optional): What the pipe leaves untouched when it stops.

        Returns:
            :obj:`asyncio.Future`: Done once every chunk is written and the destination is closed, unless closing
            is prevented. It fails with the error that stopped the pipe, or with :obj:`TypeError` if either stream
            is locked.
        """
        if self.locked or destination.locked:
            return promise_rejected_with(TypeError('A stream is locked'))

        return start_pipe(self, destination, options if options is not None else StreamPipeOptions())

    @on_home_loop
    def pipe_through(
        self,
        transform: ReadableWritablePair[_T, _O] | _GenericTransformStream[_T, _O],
        options: StreamPipeOptions | None = None,
    ) -> ReadableStream[_O]:
        """Sends the chunks of the stream through a transform and returns the readable side of the transform.

        See :mdn:`ReadableStream/pipeThrough`.

        Args:
            transform (:obj:`ReadableWritablePair`): The pair, or any object with ``writable`` and ``readable``
                streams, like :obj:`TransformStream`.
            options (:obj:`StreamPipeOptions`, optional): The options of the pipe, as for :meth:`pipe_to`.

        Returns:
            :obj:`ReadableStream`: The readable side of the transform.

        Raises:
            TypeError: If this stream or the writable side is locked.
        """
        if self.locked or transform.writable.locked:
            msg = 'A stream is locked'
            raise TypeError(msg)
        _ = mark_as_handled(self.pipe_to(transform.writable, options))
        return transform.readable

    @on_home_loop
    def tee(self) -> list[ReadableStream[_T]]:
        """Splits the stream into two branches that each read every chunk, and locks the stream.

        Chunks aren't copied, so both branches get the same objects. The stream is canceled once both branches are,
        and both branches error if it errors.

        See :mdn:`ReadableStream/tee`.

        Returns:
            :obj:`list` of :obj:`ReadableStream`: The two branches.

        Raises:
            TypeError: If the stream is locked.
        """
        return _two_branches_of(self)

    @on_home_loop
    def values(self, options: ReadableStreamIteratorOptions | None = None) -> AsyncIterator[_T]:
        """Returns an asynchronous iterator over the chunks, which locks the stream. ``async for`` uses it too.

        Stopping early cancels the stream when the iterator is finalized. Wrap it in :func:`contextlib.aclosing`
        to cancel right away.

        Args:
            options (:obj:`ReadableStreamIteratorOptions`, optional): Whether stopping early leaves the stream open.

        Returns:
            :obj:`collections.abc.AsyncIterator`: The chunks.

        Raises:
            TypeError: If the stream is locked.
        """
        prevent_cancel = options is not None and options.prevent_cancel
        return iterate(self.get_reader(), prevent_cancel=prevent_cancel)

    def __aiter__(self) -> AsyncIterator[_T]:
        return self.values()

    def _close(self) -> None:
        if self._state != ReadableState.readable:
            return
        self._state = ReadableState.closed
        if self._reader is not None:
            self._reader._end_read_requests()
            resolve(self._reader._closed_promise, None)

    def _become_errored(self, error: BaseException) -> None:
        if self._state != ReadableState.readable:
            return
        self._state = ReadableState.errored
        self._stored_error = error
        if self._reader is not None:
            self._reader._reject_read_requests(error)
            reject_handled(self._reader._closed_promise, error)

    def _has_pending_reads(self) -> bool:
        return self._reader is not None and self._reader._has_pending_reads()

    def _cancel(self, reason: object) -> asyncio.Future[None]:
        if self._state == ReadableState.closed:
            return promise_resolved_with(None)
        if self._state == ReadableState.errored:
            return promise_rejected_with(exception_from(self._stored_error))

        self._close()
        try:
            result = self._controller._cancel(reason)
        except Exception as e:
            return promise_rejected_with(e)
        return promise_of(result)

    #: Alias for :meth:`get_reader`
    getReader = get_reader
    #: Alias for :meth:`pipe_to`
    pipeTo = pipe_to
    #: Alias for :meth:`pipe_through`
    pipeThrough = pipe_through


def _two_branches_of(stream: ReadableStream[_T]) -> list[ReadableStream[_T]]:
    tee = Tee(stream, stream.get_reader())
    return [ReadableStream(branch) for branch in tee.branches]


class ReadableStreamDefaultReader(Generic[_T]):
    """Reads the chunks of a stream, locking it until :meth:`release_lock`.

    See :mdn:`ReadableStreamDefaultReader`.

    Args:
        stream (:obj:`ReadableStream`): The stream to lock.

    Raises:
        TypeError: If the stream is locked.
    """

    def __init__(self, stream: ReadableStream[_T]) -> None:
        if stream.locked:
            msg = 'The stream is locked'
            raise TypeError(msg)
        self._stream: ReadableStream[_T] | None = stream
        self._read_requests: collections.deque[asyncio.Future[ReadableStreamReadResult[_T]]] = collections.deque()
        self._closed_promise: asyncio.Future[None] = new_promise()
        stream._reader = self

        if stream._state == ReadableState.closed:
            resolve(self._closed_promise, None)
        elif stream._state == ReadableState.errored:
            reject_handled(self._closed_promise, exception_from(stream._stored_error))

    @property
    def closed(self) -> asyncio.Future[None]:
        """:obj:`asyncio.Future`: Done once the stream closes. It fails if the stream errors or the lock is released.

        See :mdn:`ReadableStreamDefaultReader/closed`.
        """
        return self._closed_promise

    def _stream_with_home_loop(self) -> ReadableStream[_T] | None:
        return self._stream

    @on_home_loop
    def read(self) -> asyncio.Future[ReadableStreamReadResult[_T]]:
        """Reads the next chunk.

        See :mdn:`ReadableStreamDefaultReader/read`.

        Returns:
            :obj:`asyncio.Future`: A :obj:`ReadableStreamReadResult`, set once a chunk is available or the stream
            closes. It fails with the error of the stream, or with :obj:`TypeError` once the reader is released.
        """
        stream = self._stream
        if stream is None:
            return promise_rejected_with(TypeError('The reader is released'))
        if stream._state == ReadableState.closed:
            return promise_resolved_with(ReadableStreamReadResult(None, done=True))
        if stream._state == ReadableState.errored:
            return promise_rejected_with(exception_from(stream._stored_error))

        request: asyncio.Future[ReadableStreamReadResult[_T]] = new_promise()
        stream._controller._read(self, request)
        return request

    @on_home_loop
    def cancel(self, reason: object = None) -> asyncio.Future[None]:
        """Cancels the stream, as :meth:`ReadableStream.cancel` does, while keeping the lock.

        See :mdn:`ReadableStreamDefaultReader/cancel`.

        Args:
            reason (optional): Passed to the ``cancel`` of the source.

        Returns:
            :obj:`asyncio.Future`: Done once the source is canceled. Fails with :obj:`TypeError` once the reader is
            released.
        """
        if self._stream is None:
            return promise_rejected_with(TypeError('The reader is released'))
        return self._stream._cancel(reason)

    @on_home_loop
    def release_lock(self) -> None:
        """Unlocks the stream. Pending reads and :attr:`closed` fail with :obj:`TypeError`.

        It does nothing if the reader is already released.

        See :mdn:`ReadableStreamDefaultReader/releaseLock`.
        """
        stream = self._stream
        if stream is None:
            return

        error = TypeError('The reader is released')
        self._reject_read_requests(error)
        if stream._state == ReadableState.readable:
            reject_handled(self._closed_promise, error)
        else:
            self._closed_promise = mark_as_handled(promise_rejected_with(error))
        stream._reader = None
        self._stream = None

    def _has_pending_reads(self) -> bool:
        for request in self._read_requests:  # ruff: ignore[reimplemented-builtin] any() makes reads 13% slower
            if not request.done():
                return True
        return False

    def _take_pending_read(self) -> asyncio.Future[ReadableStreamReadResult[_T]] | None:
        while len(self._read_requests) > 0:
            request = self._read_requests.popleft()
            if not request.done():
                return request
        return None

    def _drop_canceled_reads(self) -> None:
        while len(self._read_requests) > 0 and self._read_requests[0].done():
            _ = self._read_requests.popleft()

    def _end_read_requests(self) -> None:
        end: ReadableStreamReadResult[_T] = ReadableStreamReadResult(None, done=True)
        while len(self._read_requests) > 0:
            resolve(self._read_requests.popleft(), end)

    def _reject_read_requests(self, error: BaseException) -> None:
        while len(self._read_requests) > 0:
            reject(self._read_requests.popleft(), error)

    #: Alias for :meth:`release_lock`
    releaseLock = release_lock
