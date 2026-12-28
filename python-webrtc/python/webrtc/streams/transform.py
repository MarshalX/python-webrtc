#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Transform streams: a writable side whose chunks come out of a readable side."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Generic, cast

from typing_extensions import TypeVar

from webrtc.streams.home_loop import on_home_loop
from webrtc.streams.promises import exception_from, new_promise, resolve
from webrtc.streams.queuing import QueuingStrategy, complete_strategy
from webrtc.streams.readable import ReadableStream
from webrtc.streams.states import ReadableState, WritableState
from webrtc.streams.underlying import await_if_needed, call_method, find_method, react
from webrtc.streams.writable import WritableStream

if TYPE_CHECKING:
    import asyncio

    from webrtc.streams.readable import ReadableStreamDefaultController
    from webrtc.streams.writable import WritableStreamDefaultController

_T = TypeVar('_T', default=object)
_O = TypeVar('_O', default=object)


class TransformStreamDefaultController(Generic[_T, _O]):
    """Given to a transformer to enqueue output chunks, error the stream or terminate it.

    See :mdn:`TransformStreamDefaultController`.
    """

    def __init__(self, stream: TransformStream[_T, _O]) -> None:
        self._stream = stream

    @property
    def desired_size(self) -> float | None:
        """:obj:`float`, optional: The room left in the queue of the readable side.

        It matches :attr:`ReadableStreamDefaultController.desired_size` of that side.

        See :mdn:`TransformStreamDefaultController/desiredSize`.
        """
        return self._stream._readable._controller.desired_size

    def _stream_with_home_loop(self) -> ReadableStream[_O]:
        return self._stream._readable

    @on_home_loop
    def enqueue(self, chunk: _O | None = None) -> None:
        """Adds an output chunk to the readable side.

        See :mdn:`TransformStreamDefaultController/enqueue`.

        Args:
            chunk: The chunk.

        Raises:
            TypeError: If the readable side is closed or closing.
            webrtc.InvalidRangeError: If the size of the chunk isn't a finite non-negative number.
        """
        self._stream._readable._controller.enqueue(chunk)

    @on_home_loop
    def error(self, reason: object = None) -> None:
        """Errors both sides of the stream.

        See :mdn:`TransformStreamDefaultController/error`.

        Args:
            reason (optional): The error. A value that isn't an exception is raised as a :obj:`TypeError`.
        """
        error = exception_from(reason)
        self._stream._readable._controller.error(error)
        self._stream._error_writable_and_unblock_write(error)

    @on_home_loop
    def terminate(self) -> None:
        """Ends the stream. Readers get the end of the stream and writers get a :obj:`TypeError`.

        See :mdn:`TransformStreamDefaultController/terminate`.
        """
        controller = self._stream._readable._controller
        if controller._can_close_or_enqueue():
            controller.close()
        self._stream._error_writable_and_unblock_write(TypeError('The stream is terminated'))

    #: Alias for :attr:`desired_size`
    desiredSize = desired_size


class TransformStream(Generic[_T, _O]):
    """A writable side and a readable side. Chunks written to one are transformed and read from the other.

    See :mdn:`TransformStream`.

    It belongs to the first event loop using it until that loop closes: from another loop, its methods and those of
    its readers, writers and controllers raise :obj:`webrtc.InvalidStateError`.

    Args:
        transformer (optional): An object or a :obj:`dict` with optional ``start(controller)``,
            ``transform(chunk, controller)`` and ``flush(controller)`` callables. Each can be a plain or a coroutine
            function, and they get a :obj:`TransformStreamDefaultController`. Without ``transform``, chunks pass
            through unchanged.
        writable_strategy (:obj:`QueuingStrategy`, optional): How the queue of the writable side is measured. The
            default high water mark is 1.
        readable_strategy (:obj:`QueuingStrategy`, optional): How the queue of the readable side is measured. The
            default high water mark is 0.

    Raises:
        webrtc.InvalidRangeError: If the high water mark of a strategy is negative or NaN.
    """

    def __init__(
        self,
        transformer: object = None,
        writable_strategy: QueuingStrategy[_T] | None = None,
        readable_strategy: QueuingStrategy[_O] | None = None,
    ) -> None:
        writable_strategy = complete_strategy(writable_strategy, default_high_water_mark=1)
        readable_strategy = complete_strategy(readable_strategy, default_high_water_mark=0)

        self._transformer = transformer
        self._controller: TransformStreamDefaultController[_T, _O] = TransformStreamDefaultController(self)
        self._backpressure_change_promise: asyncio.Future[None] | None = None
        self._readable: ReadableStream[_O] = ReadableStream(_TransformSource(self), readable_strategy)
        self._writable: WritableStream[_T] = WritableStream(_TransformSink(self), writable_strategy)

        self._start(call_method(transformer, 'start', self._controller))

    @property
    def readable(self) -> ReadableStream[_O]:
        """:obj:`ReadableStream`: The side to read the output chunks from.

        See :mdn:`TransformStream/readable`.
        """
        return self._readable

    @property
    def writable(self) -> WritableStream[_T]:
        """:obj:`WritableStream`: The side to write the input chunks to.

        See :mdn:`TransformStream/writable`.
        """
        return self._writable

    def _start(self, result: object) -> None:
        if inspect.isawaitable(result):
            self._hold_both_sides_until(result)

    def _hold_both_sides_until(self, start: object) -> None:
        readable = self._readable._controller
        writable = self._writable._controller
        readable._hold()
        writable._hold()

        def started() -> None:
            readable._become_started()
            writable._become_started()

        def failed(error: BaseException) -> None:
            readable.error(error)
            writable._fail_to_start(error)

        react(start, started, failed)

    def _error_writable_and_unblock_write(self, error: BaseException) -> None:
        self._writable._controller.error(error)
        self._signal_backpressure_change()

    async def _wait_for_backpressure_change(self) -> None:
        promise: asyncio.Future[None] = new_promise()
        self._backpressure_change_promise = promise
        await promise

    def _signal_backpressure_change(self) -> None:
        if self._backpressure_change_promise is not None:
            resolve(self._backpressure_change_promise, None)


class _TransformSink(Generic[_T, _O]):
    def __init__(self, stream: TransformStream[_T, _O]) -> None:
        self._stream = stream

    def _readable_has_backpressure(self) -> bool:
        readable = self._stream._readable
        if readable._state != ReadableState.readable:
            return False
        desired_size = readable._controller.desired_size
        return desired_size is not None and desired_size <= 0 and not readable._has_pending_reads()

    async def write(self, chunk: _T, _controller: WritableStreamDefaultController[_T]) -> None:
        stream = self._stream
        while self._readable_has_backpressure():
            await stream._wait_for_backpressure_change()

        writable = stream._writable
        if writable._state == WritableState.erroring:
            raise exception_from(writable._stored_error)

        transform = find_method(stream._transformer, 'transform')
        try:
            if transform is None:
                stream._controller.enqueue(cast('_O', chunk))
            else:
                _ = await await_if_needed(transform(chunk, stream._controller))
        except Exception as e:
            stream._controller.error(e)
            raise

    async def close(self) -> None:
        stream = self._stream
        try:
            _ = await await_if_needed(call_method(stream._transformer, 'flush', stream._controller))
        except Exception as e:
            stream._readable._controller.error(e)
            raise

        if stream._readable._controller._can_close_or_enqueue():
            stream._readable._controller.close()

    def abort(self, reason: object) -> None:
        self._stream._readable._controller.error(exception_from(reason))


class _TransformSource(Generic[_T, _O]):
    def __init__(self, stream: TransformStream[_T, _O]) -> None:
        self._stream = stream

    def pull(self, _controller: ReadableStreamDefaultController[_O]) -> None:
        self._stream._signal_backpressure_change()

    def cancel(self, reason: object) -> None:
        self._stream._error_writable_and_unblock_write(exception_from(reason))
