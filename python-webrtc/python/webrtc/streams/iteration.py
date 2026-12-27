#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Streams as asynchronous iterators, and iterators as streams."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator, Generator, Iterator
from typing import TYPE_CHECKING, Generic

from typing_extensions import TypeVar

from webrtc.streams.dictionaries import chunk_of

if TYPE_CHECKING:
    from webrtc.streams.readable import ReadableStreamDefaultController, ReadableStreamDefaultReader

_T = TypeVar('_T', default=object)


async def iterate(reader: ReadableStreamDefaultReader[_T], *, prevent_cancel: bool) -> AsyncIterator[_T]:
    """Yields the chunks. Stopping before the end cancels the stream, unless that is prevented."""
    reached_end = False
    try:
        while True:
            result = await reader.read()
            if result.done:
                reached_end = True
                return
            yield chunk_of(result)
    finally:
        if reached_end or prevent_cancel:
            reader.release_lock()
        else:
            await _cancel_and_release(reader)


async def _cancel_and_release(reader: ReadableStreamDefaultReader[_T]) -> None:
    cancellation = reader.cancel()
    # spec: the lock is released before the cancellation settles
    reader.release_lock()
    await cancellation


class IteratorSource(Generic[_T]):
    """The underlying source of :meth:`ReadableStream.from_`."""

    def __init__(self, iterator: AsyncIterator[_T] | Iterator[_T]) -> None:
        self._iterator = iterator

    async def pull(self, controller: ReadableStreamDefaultController[_T]) -> None:
        """Enqueues the next item."""
        iterator = self._iterator
        try:
            if isinstance(iterator, AsyncIterator):
                chunk = await iterator.__anext__()
            else:
                chunk = next(iterator)
        except (StopAsyncIteration, StopIteration):
            controller.close()
            return
        controller.enqueue(chunk)

    async def cancel(self, _reason: object) -> None:
        """Closes the iterator if it's a generator. Other iterators have nothing to close."""
        iterator = self._iterator
        if isinstance(iterator, AsyncGenerator):
            await iterator.aclose()
        elif isinstance(iterator, Generator):
            iterator.close()
