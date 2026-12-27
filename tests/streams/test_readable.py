#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Readable streams, their controllers, readers and iterators."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, cast

import pytest
from typing_extensions import override

import webrtc
from tests.helpers.waiting import wait_until
from tests.streams.sources import Chunks, Controlled

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator, Iterable, Iterator


@pytest.mark.asyncio
async def test_read_until_done() -> None:
    """A reader reads each chunk, then done."""
    stream = webrtc.ReadableStream(Chunks([1, 2]))

    reader = stream.get_reader()

    assert stream.locked
    assert await reader.read() == webrtc.ReadableStreamReadResult(value=1, done=False)
    assert await reader.read() == webrtc.ReadableStreamReadResult(value=2, done=False)
    assert (await reader.read()).done
    assert await reader.closed is None


@pytest.mark.asyncio
async def test_reads_are_requested_when_called() -> None:
    """Reads are pending from the call on, like promises, and settled in order."""
    source = Controlled()
    reader = webrtc.ReadableStream(source, webrtc.QueuingStrategy(high_water_mark=0)).get_reader()

    reads = [reader.read() for _ in range(3)]
    for i in range(3):
        source.controller.enqueue(i)

    results = await asyncio.gather(*reads)
    assert [result.value for result in results] == [0, 1, 2]


@pytest.mark.asyncio
async def test_canceled_read_leaves_the_chunk_to_the_next_read() -> None:
    source = Controlled()
    reader = webrtc.ReadableStream(source, webrtc.QueuingStrategy(high_water_mark=0)).get_reader()

    canceled = reader.read()
    canceled.cancel()
    assert not source.controller._has_pending_reads()
    source.controller.enqueue(1)
    source.controller.enqueue(2)

    assert await reader.read() == webrtc.ReadableStreamReadResult(value=1, done=False)
    assert await reader.read() == webrtc.ReadableStreamReadResult(value=2, done=False)


@pytest.mark.asyncio
async def test_async_iteration_and_cancel() -> None:
    """Async for reads every chunk, and breaking out of it cancels the stream."""
    source = Chunks(range(10))
    stream = webrtc.ReadableStream(source)
    seen: list[object] = []

    async for chunk in stream:
        seen.append(chunk)
        if chunk == 2:
            break

    assert seen == [0, 1, 2]
    await wait_until(lambda: not stream.locked, 'the loop to finalize the iterator, which releases the stream')
    assert (await stream.get_reader().read()).done


@pytest.mark.asyncio
async def test_cancel_reaches_source() -> None:
    """Canceling a stream calls the source and settles pending reads as done."""

    class Idle(Chunks):
        @override
        def pull(self, controller: webrtc.ReadableStreamDefaultController) -> None:
            pass

    source = Idle([])
    stream = webrtc.ReadableStream(source, webrtc.QueuingStrategy(high_water_mark=0))
    reader = stream.get_reader()
    read = reader.read()

    await reader.cancel('stop')

    assert (await read).done
    assert source.canceled == 'stop'


@pytest.mark.asyncio
async def test_errored_stream_rejects_reads() -> None:
    """An error of the source fails pending and later reads."""
    source = Controlled()
    reader = webrtc.ReadableStream(source).get_reader()
    read = reader.read()

    source.controller.error(ValueError('broken'))

    with pytest.raises(ValueError, match='broken'):
        await read
    with pytest.raises(ValueError, match='broken'):
        await reader.read()


@pytest.mark.asyncio
async def test_a_locked_stream_has_no_second_reader() -> None:
    """A locked stream has no second reader until the first one is released."""
    stream = webrtc.ReadableStream(Chunks([1]))
    reader = stream.get_reader()

    with pytest.raises(TypeError):
        stream.get_reader()
    with pytest.raises(TypeError):
        await stream.cancel()

    reader.release_lock()

    with pytest.raises(TypeError):
        await reader.closed
    assert (await stream.get_reader().read()).value == 1


@pytest.mark.asyncio
async def test_strategy_size_counts_the_queue() -> None:
    """The size of the strategy counts the queue for the desired size, and an invalid one errors the stream."""
    source = Controlled()
    strategy: webrtc.QueuingStrategy[str] = webrtc.QueuingStrategy(high_water_mark=10, size=len)
    stream = webrtc.ReadableStream(source, strategy)
    await asyncio.sleep(0)

    source.controller.enqueue('abc')
    assert source.controller.desired_size == 7

    reader = stream.get_reader()
    assert (await reader.read()).value == 'abc'
    assert source.controller.desired_size == 10

    chunk_without_length = None
    with pytest.raises(TypeError):
        source.controller.enqueue(chunk_without_length)
    with pytest.raises(TypeError):
        await reader.read()

    with pytest.raises(webrtc.InvalidRangeError):
        webrtc.ReadableStream(strategy=webrtc.QueuingStrategy(high_water_mark=-1))


@pytest.mark.asyncio
async def test_a_stream_reads_the_items_of_an_iterable() -> None:
    """A stream of the items of an iterable, asynchronous or not, which canceling closes."""
    assert [chunk async for chunk in webrtc.ReadableStream.from_([1, 2])] == [1, 2]

    closed: list[bool] = []

    async def numbers() -> AsyncIterator[int]:
        try:
            for i in range(100):
                await asyncio.sleep(0)
                yield i
        finally:
            closed.append(True)

    reader = webrtc.ReadableStream.from_(numbers()).get_reader()
    assert (await reader.read()).value == 0
    await reader.cancel()
    assert closed == [True]

    with pytest.raises(TypeError):
        webrtc.ReadableStream.from_(cast('Iterable[int]', 1))


@pytest.mark.asyncio
async def test_only_default_readers_exist() -> None:
    """Only default readers exist: a BYOB one is for byte streams."""
    stream = webrtc.ReadableStream(Chunks([1]))

    with pytest.raises(TypeError):
        stream.get_reader(webrtc.ReadableStreamGetReaderOptions(mode='byob'))
    with pytest.raises(ValueError, match='nope'):
        webrtc.ReadableStreamGetReaderOptions.from_json({'mode': 'nope'})

    reader = stream.get_reader(webrtc.ReadableStreamGetReaderOptions())
    assert (await reader.read()).value == 1


@pytest.mark.asyncio
async def test_iterator_return_releases_on_cancel_error() -> None:
    """Closing the iterator unlocks despite a failing cancel."""

    class Source:
        @staticmethod
        def pull(controller: webrtc.ReadableStreamDefaultController) -> None:
            controller.enqueue(1)

        @staticmethod
        async def cancel(_reason: object) -> None:
            msg = 'cancel failed'
            raise ValueError(msg)

    stream = webrtc.ReadableStream(Source())
    iterator = stream.values()
    assert await iterator.__anext__() == 1

    with pytest.raises(ValueError, match='cancel failed'):
        await cast('AsyncGenerator[int, None]', iterator).aclose()

    assert not stream.locked


@pytest.mark.asyncio
async def test_cancel_rejects_when_source_cancel_raises() -> None:
    """A raising source cancel rejects the future."""

    def cancel(_reason: object) -> None:
        msg = 'cancel failed'
        raise ValueError(msg)

    future = webrtc.ReadableStream({'cancel': cancel}).cancel('x')

    with pytest.raises(ValueError, match='cancel failed'):
        await future


@pytest.mark.asyncio
async def test_readable_controller_after_close_and_error() -> None:
    """The desired size is 0 once closed and None once errored."""
    source = Controlled()
    stream = webrtc.ReadableStream(source)

    source.controller.close()

    assert source.controller.desired_size == 0
    with pytest.raises(TypeError):
        source.controller.enqueue(1)
    with pytest.raises(TypeError):
        source.controller.close()

    source.controller.error(ValueError('ignored, as the stream is closed'))
    assert (await stream.get_reader().read()).done

    source = Controlled()
    stream = webrtc.ReadableStream(source)

    source.controller.error('broken')

    assert source.controller.desired_size is None
    with pytest.raises(TypeError, match='broken'):
        await stream.cancel()


@pytest.mark.asyncio
async def test_error_without_a_reason_is_a_type_error() -> None:
    """An error that isn't an exception is raised as a TypeError."""
    source = Controlled()
    reader = webrtc.ReadableStream(source).get_reader()

    source.controller.error()

    with pytest.raises(TypeError, match='The stream errored'):
        await reader.read()


@pytest.mark.asyncio
async def test_a_released_reader_rejects() -> None:
    """A released reader rejects reads and cancels with TypeError."""
    source = Chunks([1])
    stream = webrtc.ReadableStream(source)
    reader = stream.get_reader()

    reader.release_lock()
    reader.release_lock()

    with pytest.raises(TypeError):
        await reader.read()
    with pytest.raises(TypeError):
        await reader.cancel('x')
    assert source.canceled is None
    assert not stream.locked


@pytest.mark.asyncio
async def test_from_iterators_closed_on_cancel() -> None:
    """A generator is closed; a plain iterator just stops."""
    closed: list[bool] = []

    def numbers() -> Iterator[int]:
        try:
            yield from range(100)
        finally:
            closed.append(True)

    reader = webrtc.ReadableStream.from_(numbers()).get_reader()
    assert (await reader.read()).value == 0
    await reader.cancel()
    assert closed == [True]

    items = iter([1, 2, 3])
    reader = webrtc.ReadableStream.from_(items).get_reader()
    assert (await reader.read()).value == 1
    await reader.cancel()
    assert (await reader.read()).done
    assert next(items) == 2


@pytest.mark.asyncio
async def test_canceled_reads_do_not_pile_up() -> None:
    """Reads that time out on a silent source are forgotten, and the next chunk goes to the read that waits."""
    controllers: list[webrtc.ReadableStreamDefaultController[str]] = []
    reader = webrtc.ReadableStream({'start': controllers.append}).get_reader()
    for _ in range(3):
        assert reader.read().cancel()

    waiting = reader.read()
    assert list(reader._read_requests) == [waiting]

    controllers[0].enqueue('chunk')
    assert (await waiting).value == 'chunk'
