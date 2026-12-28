#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""How a pipe ends, and what it does to the other stream, for each condition of the specification."""

from __future__ import annotations

import pytest

import webrtc
from tests.streams.pipe_streams import Sink, Source, error_of, let_the_pipe_wait, options
from tests.streams.sources import Chunks

SOURCE_ERROR = ValueError('source failed')
DESTINATION_ERROR = ValueError('destination failed')


def errored_readable() -> webrtc.ReadableStream[object]:
    source = Source()
    readable: webrtc.ReadableStream[object] = webrtc.ReadableStream(source)
    source.controller.error(SOURCE_ERROR)
    return readable


def errored_writable() -> webrtc.WritableStream[object]:
    sink = Sink()
    writable: webrtc.WritableStream[object] = webrtc.WritableStream(sink)
    sink.controller.error(DESTINATION_ERROR)
    return writable


@pytest.mark.asyncio
@pytest.mark.parametrize('prevented', [None, 'prevent_abort'])
async def test_an_error_of_the_source_aborts_the_destination(prevented: str | None) -> None:
    """The pipe fails with its error, and the destination is aborted with it."""
    sink = Sink()

    error = await error_of(errored_readable().pipe_to(webrtc.WritableStream(sink), options(prevented)))

    assert error is SOURCE_ERROR
    assert sink.calls == ([SOURCE_ERROR] if prevented is None else [])


@pytest.mark.asyncio
@pytest.mark.parametrize('prevented', [None, 'prevent_cancel'])
async def test_an_error_of_the_destination_cancels_the_source(prevented: str | None) -> None:
    """The pipe fails with its error, and the source is canceled with it."""
    source = Source()

    error = await error_of(webrtc.ReadableStream(source).pipe_to(errored_writable(), options(prevented)))

    assert error is DESTINATION_ERROR
    assert source.canceled_with == ([DESTINATION_ERROR] if prevented is None else [])


@pytest.mark.asyncio
async def test_source_error_comes_before_the_destination_error() -> None:
    """With both streams errored, the pipe fails with the error of the source."""
    assert await error_of(errored_readable().pipe_to(errored_writable())) is SOURCE_ERROR


@pytest.mark.asyncio
@pytest.mark.parametrize('prevented', [None, 'prevent_close'])
async def test_a_closed_source_closes_the_destination_after_every_chunk(prevented: str | None) -> None:
    """The pipe succeeds once every chunk is written, and closes the destination."""
    sink = Sink(holding=True)
    strategy = webrtc.QueuingStrategy(high_water_mark=5)
    pipe = webrtc.ReadableStream(Chunks(['a', 'b'])).pipe_to(webrtc.WritableStream(sink, strategy), options(prevented))
    await let_the_pipe_wait(pipe)

    sink.written.set()

    assert await error_of(pipe) is None
    assert sink.calls == (['a', 'b', 'close'] if prevented is None else ['a', 'b'])


@pytest.mark.asyncio
@pytest.mark.parametrize('source_ending', ['errored', 'closed'])
async def test_source_ended_and_destination_closed(source_ending: str) -> None:
    """The end of the source decides."""
    source, sink = Source(), Sink()
    readable: webrtc.ReadableStream[object] = webrtc.ReadableStream(source)
    writable: webrtc.WritableStream[object] = webrtc.WritableStream(sink)
    await writable.close()
    if source_ending == 'errored':
        source.controller.error(SOURCE_ERROR)
    else:
        source.controller.close()

    assert await error_of(readable.pipe_to(writable)) is (SOURCE_ERROR if source_ending == 'errored' else None)
    assert sink.calls == ['close']


@pytest.mark.asyncio
async def test_source_closed_and_destination_errored() -> None:
    """The pipe fails with the error of the destination."""
    pipe = webrtc.ReadableStream(Chunks([])).pipe_to(errored_writable())

    assert await error_of(pipe) is DESTINATION_ERROR


@pytest.mark.asyncio
@pytest.mark.parametrize('closed', [False, True], ids=['closing', 'closed'])
@pytest.mark.parametrize('prevented', [None, 'prevent_cancel'])
async def test_a_closed_destination_cancels_the_source_unread(prevented: str | None, *, closed: bool) -> None:
    """The pipe fails without reading a chunk, and the source is canceled with the same error."""
    source = Chunks(['a'])
    readable: webrtc.ReadableStream[object] = webrtc.ReadableStream(source, webrtc.QueuingStrategy(high_water_mark=0))
    sink = Sink(holding=True)
    writable: webrtc.WritableStream[object] = webrtc.WritableStream(sink)
    writer = writable.get_writer()
    _ = writer.write('before')
    closing = writer.close()
    writer.release_lock()
    if closed:
        sink.written.set()
        await closing

    error = await error_of(readable.pipe_to(writable, options(prevented)))

    assert isinstance(error, TypeError)
    assert source.pulls == 0
    assert source.canceled is (error if prevented is None else None)
    sink.written.set()
    await closing
    assert sink.calls == ['before', 'close']


@pytest.mark.asyncio
async def test_destination_errors_while_the_source_is_idle() -> None:
    """The pipe ends at once, without waiting for another chunk."""
    source, sink = Source(), Sink()
    readable: webrtc.ReadableStream[object] = webrtc.ReadableStream(source)
    pipe = readable.pipe_to(webrtc.WritableStream(sink), webrtc.StreamPipeOptions(prevent_cancel=True))
    await let_the_pipe_wait(pipe)

    sink.controller.error(DESTINATION_ERROR)

    assert await error_of(pipe) is DESTINATION_ERROR
    source.controller.enqueue('kept')
    assert (await readable.get_reader().read()).value == 'kept'


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', ['errored', 'closed'])
async def test_source_ends_while_the_destination_has_no_room(ending: str) -> None:
    """The pipe ends without waiting for room."""
    source, sink = Source(), Sink()
    full = webrtc.QueuingStrategy(high_water_mark=0)
    pipe = webrtc.ReadableStream(source).pipe_to(webrtc.WritableStream(sink, full))
    await let_the_pipe_wait(pipe)

    if ending == 'errored':
        source.controller.error(SOURCE_ERROR)
    else:
        source.controller.close()

    assert await error_of(pipe) is (SOURCE_ERROR if ending == 'errored' else None)
    assert sink.calls == ([SOURCE_ERROR] if ending == 'errored' else ['close'])


@pytest.mark.asyncio
async def test_chunks_read_before_a_source_error_are_written() -> None:
    """The destination is aborted only after it wrote them."""
    source, sink = Source(), Sink(holding=True)
    strategy = webrtc.QueuingStrategy(high_water_mark=5)
    pipe = webrtc.ReadableStream(source).pipe_to(webrtc.WritableStream(sink, strategy))
    source.controller.enqueue('a')
    source.controller.enqueue('b')
    await let_the_pipe_wait(pipe)

    source.controller.error(SOURCE_ERROR)
    await let_the_pipe_wait(pipe)
    sink.written.set()

    assert await error_of(pipe) is SOURCE_ERROR
    assert sink.calls == ['a', 'b', SOURCE_ERROR]


@pytest.mark.asyncio
async def test_source_closed_and_destination_errored_together() -> None:
    """The pipe fails with the error of the destination, as when a transform is removed from its sender."""
    source, sink = Source(), Sink()
    pipe = webrtc.ReadableStream(source).pipe_to(webrtc.WritableStream(sink))
    await let_the_pipe_wait(pipe)

    source.controller.close()
    sink.controller.error(DESTINATION_ERROR)

    assert await error_of(pipe) is DESTINATION_ERROR


@pytest.mark.asyncio
async def test_failed_cancel_replaces_the_error() -> None:
    """An error of the source's cancel is the one the pipe fails with."""
    failure = ValueError('cancel failed')

    def cancel(_reason: object) -> None:
        raise failure

    assert await error_of(webrtc.ReadableStream({'cancel': cancel}).pipe_to(errored_writable())) is failure
