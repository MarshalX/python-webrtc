#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Writable streams, their controllers and writers."""

from __future__ import annotations

import asyncio
from typing import NoReturn

import pytest

import webrtc
from tests.helpers.waiting import wait_until


@pytest.mark.asyncio
async def test_writes_reach_the_sink_in_order_one_at_a_time() -> None:
    """Writes reach the sink in order, one at a time, and ready follows the queue."""
    steps: list[tuple[str, int]] = []

    class Sink:
        @staticmethod
        async def write(chunk: int, _controller: webrtc.WritableStreamDefaultController) -> None:
            steps.append(('started', chunk))
            await asyncio.sleep(0.01)
            steps.append(('done', chunk))

    writer = webrtc.WritableStream(Sink()).get_writer()
    await writer.ready

    writes = [writer.write(i) for i in range(5)]
    assert not writer.ready.done()

    await asyncio.gather(*writes)
    assert steps == [(step, chunk) for chunk in range(5) for step in ('started', 'done')]
    assert writer.ready.done()

    await writer.close()
    assert await writer.closed is None


@pytest.mark.asyncio
async def test_failed_write_errors_the_stream() -> None:
    """A sink that fails a write errors the stream."""

    class Sink:
        @staticmethod
        def write(_chunk: int, _controller: webrtc.WritableStreamDefaultController) -> NoReturn:
            msg = 'not this'
            raise TypeError(msg)

    writer = webrtc.WritableStream(Sink()).get_writer()

    with pytest.raises(TypeError):
        await writer.write(1)
    with pytest.raises(TypeError):
        await writer.write(2)
    with pytest.raises(TypeError):
        await writer.closed


@pytest.mark.asyncio
async def test_abort_drops_queued_writes() -> None:
    """Aborting fails the writes not done yet and tells the sink."""
    reasons: list[str] = []

    class Sink:
        @staticmethod
        async def write(_chunk: int, _controller: webrtc.WritableStreamDefaultController) -> None:
            await asyncio.sleep(0.05)

        @staticmethod
        def abort(reason: str) -> None:
            reasons.append(reason)

    writer = webrtc.WritableStream(Sink()).get_writer()
    first = writer.write(1)
    second = writer.write(2)

    await writer.abort('enough')

    await first
    with pytest.raises(asyncio.CancelledError):
        await second
    assert reasons == ['enough']


@pytest.mark.asyncio
async def test_the_queue_is_counted_with_the_size_of_the_strategy() -> None:
    """A writable stream counts its queue with the size of its strategy."""
    sizes = {'small': 1.0, 'big': 5.0, 'bad': -1.0}

    class Sink:
        @staticmethod
        async def write(_chunk: str, _controller: webrtc.WritableStreamDefaultController) -> None:
            await asyncio.sleep(0.01)

    stream = webrtc.WritableStream(Sink(), webrtc.QueuingStrategy(high_water_mark=4, size=sizes.__getitem__))
    writer = stream.get_writer()
    await writer.ready

    first = writer.write('small')
    second = writer.write('big')
    assert writer.desired_size == -2

    await asyncio.gather(first, second)
    assert writer.desired_size == 4

    with pytest.raises(webrtc.InvalidRangeError):
        await writer.write('bad')


@pytest.mark.asyncio
async def test_abort_rejects_when_sink_abort_raises() -> None:
    """A raising sink abort rejects the future."""

    def abort(_reason: object) -> None:
        msg = 'abort failed'
        raise ValueError(msg)

    future = webrtc.WritableStream({'abort': abort}).abort('x')

    with pytest.raises(ValueError, match='abort failed'):
        await future


@pytest.mark.asyncio
async def test_failed_write_does_not_call_sink_abort() -> None:
    """A failed write doesn't abort the sink."""
    aborted: list[object] = []

    def write(_chunk: object, _controller: object) -> NoReturn:
        msg = 'write failed'
        raise ValueError(msg)

    writer = webrtc.WritableStream({'write': write, 'abort': aborted.append}).get_writer()

    with pytest.raises(ValueError, match='write failed'):
        await writer.write(1)

    assert aborted == []


@pytest.mark.asyncio
async def test_sink_start_rejection_errors_the_stream() -> None:

    async def start(_controller: webrtc.WritableStreamDefaultController) -> None:  # ruff: ignore[unused-async]
        msg = 'start failed'
        raise ValueError(msg)

    writer = webrtc.WritableStream({'start': start}).get_writer()

    with pytest.raises(ValueError, match='start failed'):
        await writer.closed
    with pytest.raises(ValueError, match='start failed'):
        await writer.write(1)
    assert writer.desired_size is None


@pytest.mark.asyncio
async def test_error_during_a_write_errors_once_it_is_done() -> None:
    """The write finishes, then the queued ones fail."""
    controllers: list[webrtc.WritableStreamDefaultController] = []
    release: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    async def write(_chunk: int, controller: webrtc.WritableStreamDefaultController) -> None:
        controllers.append(controller)
        await release

    writer = webrtc.WritableStream({'write': write}).get_writer()
    first = writer.write(1)
    second = writer.write(2)
    await wait_until(lambda: len(controllers) == 1, 'the first write to start')
    controller = controllers[0]

    controller.error('stop')
    assert writer.desired_size is None
    controller.error('ignored, as the stream is erroring')
    release.set_result(None)

    await first
    with pytest.raises(TypeError, match='stop'):
        await second
    with pytest.raises(TypeError, match='stop'):
        await writer.closed


@pytest.mark.asyncio
async def test_writable_stream_close_and_abort() -> None:
    """Unlocked, it closes or aborts; locked, it rejects with TypeError."""
    closed: list[bool] = []
    stream: webrtc.WritableStream[int] = webrtc.WritableStream({'close': lambda: closed.append(True)})
    writer = stream.get_writer()

    with pytest.raises(TypeError):
        await stream.close()
    with pytest.raises(TypeError):
        await stream.abort()

    writer.release_lock()
    await stream.close()
    assert closed == [True]
    with pytest.raises(TypeError):
        await stream.close()

    await stream.abort('ignored, as the stream is closed')
    writer = stream.get_writer()
    await writer.ready
    await writer.closed
    assert writer.desired_size == 0


@pytest.mark.asyncio
async def test_writable_controller_error_without_a_writer() -> None:
    """Erroring an unlocked stream fails a later writer."""
    controllers: list[webrtc.WritableStreamDefaultController] = []
    stream: webrtc.WritableStream[int] = webrtc.WritableStream({'start': controllers.append})

    controllers[0].error(ValueError('broken'))
    writer = stream.get_writer()

    with pytest.raises(TypeError):
        stream.get_writer()
    with pytest.raises(ValueError, match='broken'):
        await writer.ready
    with pytest.raises(ValueError, match='broken'):
        await writer.closed
    await writer.abort('ignored, as the stream is errored')


@pytest.mark.asyncio
async def test_writer_stays_ready_when_the_sink_keeps_up() -> None:
    """A write that is done right away never makes the writer wait."""
    chunks: list[object] = []

    def write(chunk: object, _controller: object) -> None:
        chunks.append(chunk)

    writer = webrtc.WritableStream({'write': write}).get_writer()
    ready = writer.ready

    await writer.write(1)

    assert chunks == [1]
    assert writer.ready is ready


@pytest.mark.asyncio
async def test_writer_without_room_waits_to_be_ready() -> None:
    """With a high water mark of 0, it's ready once a close is requested."""
    stream: webrtc.WritableStream[int] = webrtc.WritableStream(strategy=webrtc.QueuingStrategy(high_water_mark=0))
    writer = stream.get_writer()
    assert writer.desired_size == 0
    assert not writer.ready.done()

    writer.release_lock()
    close = stream.close()

    writer = stream.get_writer()
    await writer.ready
    await close


@pytest.mark.asyncio
async def test_a_released_writer_rejects() -> None:
    """A released writer rejects with TypeError."""
    stream: webrtc.WritableStream[int] = webrtc.WritableStream()
    writer = stream.get_writer()

    writer.release_lock()
    writer.release_lock()

    with pytest.raises(TypeError):
        _ = writer.desired_size
    with pytest.raises(TypeError):
        await writer.write(1)
    with pytest.raises(TypeError):
        await writer.close()
    with pytest.raises(TypeError):
        await writer.abort()
    with pytest.raises(TypeError):
        await writer.ready

    await stream.get_writer().write(1)
