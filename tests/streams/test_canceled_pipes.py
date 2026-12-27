#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""A canceled pipe aborts its destination, cancels its source and unlocks both, whatever it was waiting for."""

from __future__ import annotations

import asyncio

import pytest

import webrtc
from tests.helpers.isolation import isolated
from tests.helpers.timing import seconds
from tests.streams.pipe_streams import Sink, Source, error_of, let_the_pipe_wait, options

DESTINATION_ERROR = ValueError('destination failed')


class Piped:
    """A pipe with its two streams, and what they're made of."""

    def __init__(self, source: Source, sink: Sink, *, room: float = 1, prevented: str | None = None) -> None:
        self.source = source
        self.sink = sink
        self.readable: webrtc.ReadableStream[object] = webrtc.ReadableStream(source)
        strategy = webrtc.QueuingStrategy[object](high_water_mark=room)
        self.writable: webrtc.WritableStream[object] = webrtc.WritableStream(sink, strategy)
        self.pipe = self.readable.pipe_to(self.writable, options(prevented))

    async def assert_canceled(self) -> None:
        assert isinstance(await error_of(self.pipe), asyncio.CancelledError)
        assert self.pipe.cancelled()
        assert not self.readable.locked
        assert not self.writable.locked


def fail() -> object:
    msg = 'the stream failed to end'
    raise ValueError(msg)


def is_a_cancellation(reasons: list[object]) -> bool:
    return [type(reason) for reason in reasons] == [asyncio.CancelledError]


def is_told(reasons: list[object], *, prevented: bool) -> bool:
    return reasons == [] if prevented else is_a_cancellation(reasons)


@pytest.mark.asyncio
@pytest.mark.parametrize('prevented', [None, 'prevent_abort', 'prevent_cancel'])
@pytest.mark.parametrize('waits_for', ['its first step', 'a chunk', 'room'])
async def test_ends_both_streams(waits_for: str, prevented: str | None) -> None:
    """With the cancellation as the reason, except for the stream that the options protect."""
    piped = Piped(Source(), Sink(), room=0 if waits_for == 'room' else 1, prevented=prevented)
    if waits_for != 'its first step':
        await let_the_pipe_wait(piped.pipe)

    piped.pipe.cancel()

    await piped.assert_canceled()
    assert is_told(piped.sink.calls, prevented=prevented == 'prevent_abort')
    assert is_told(piped.source.canceled_with, prevented=prevented == 'prevent_cancel')


@pytest.mark.asyncio
@pytest.mark.parametrize('waits_for', ['its first step', 'a chunk', 'room'])
async def test_streams_left_alone_are_usable(waits_for: str) -> None:
    """Another reader and writer go on with the streams, and no chunk is lost."""
    source, sink = Source(), Sink()
    readable: webrtc.ReadableStream[object] = webrtc.ReadableStream(source)
    room = webrtc.QueuingStrategy[object](high_water_mark=0 if waits_for == 'room' else 1)
    writable: webrtc.WritableStream[object] = webrtc.WritableStream(sink, room)
    pipe = readable.pipe_to(writable, webrtc.StreamPipeOptions(prevent_abort=True, prevent_cancel=True))
    if waits_for != 'its first step':
        await let_the_pipe_wait(pipe)

    pipe.cancel()
    assert isinstance(await error_of(pipe), asyncio.CancelledError)

    source.controller.enqueue('later')
    result = await readable.get_reader().read()
    await writable.get_writer().write(result.value)
    assert sink.calls == ['later']


@pytest.mark.asyncio
@pytest.mark.parametrize('cancels_first', [False, True])
async def test_chunk_arriving_with_the_cancellation(*, cancels_first: bool) -> None:
    """It's written if the pipe got it, and stays in the source otherwise."""
    source, sink = Source(), Sink()
    readable: webrtc.ReadableStream[object] = webrtc.ReadableStream(source)
    writable: webrtc.WritableStream[object] = webrtc.WritableStream(sink)
    pipe = readable.pipe_to(writable, webrtc.StreamPipeOptions(prevent_abort=True, prevent_cancel=True))
    await let_the_pipe_wait(pipe)

    if cancels_first:
        pipe.cancel()
        source.controller.enqueue('chunk')
    else:
        source.controller.enqueue('chunk')
        pipe.cancel()
    assert isinstance(await error_of(pipe), asyncio.CancelledError)

    source.controller.close()
    left_in_the_source = [chunk async for chunk in readable]
    await writable.close()
    assert left_in_the_source == (['chunk'] if cancels_first else [])
    assert sink.calls == (['close'] if cancels_first else ['chunk', 'close'])


@pytest.mark.asyncio
@pytest.mark.parametrize('prevented', [None, 'prevent_abort'])
async def test_while_the_last_chunks_are_written(prevented: str | None) -> None:
    """The queued chunks are dropped by the abort, and written without one."""
    piped = Piped(Source(), Sink(holding=True), room=5, prevented=prevented)
    piped.source.controller.enqueue('in progress')
    piped.source.controller.enqueue('queued')
    piped.source.controller.close()
    await let_the_pipe_wait(piped.pipe)

    piped.pipe.cancel()

    await piped.assert_canceled()
    piped.sink.written.set()
    if prevented is None:
        assert is_a_cancellation(piped.sink.calls)
    else:
        await piped.writable.close()
        assert piped.sink.calls == ['in progress', 'queued', 'close']


@pytest.mark.asyncio
async def test_while_the_destination_closes() -> None:
    """The close is given up, and the destination aborted."""
    sink = Sink()
    sink.finish_close = asyncio.Event().wait
    piped = Piped(Source(), sink)
    piped.source.controller.close()
    await let_the_pipe_wait(piped.pipe)
    assert sink.calls == ['close']

    piped.pipe.cancel()

    await piped.assert_canceled()
    assert is_a_cancellation(sink.calls[1:])


@pytest.mark.asyncio
async def test_while_the_destination_is_erroring() -> None:
    """The pipe doesn't wait for the write in progress, and the destination keeps its own error."""
    piped = Piped(Source(), Sink(holding=True))
    piped.source.controller.enqueue('in progress')
    await let_the_pipe_wait(piped.pipe)
    piped.sink.controller.error(DESTINATION_ERROR)
    await let_the_pipe_wait(piped.pipe)

    piped.pipe.cancel()

    await piped.assert_canceled()
    assert is_a_cancellation(piped.source.canceled_with)
    piped.sink.written.set()
    with pytest.raises(ValueError, match='destination failed'):
        await piped.writable.get_writer().closed


@pytest.mark.asyncio
async def test_waits_for_the_abort() -> None:
    """The source is canceled while the destination is still aborted, and the pipe ends after the abort."""
    source, sink = Source(), Sink()
    aborted = asyncio.Event()
    sink.finish_abort = aborted.wait
    piped = Piped(source, sink)
    await let_the_pipe_wait(piped.pipe)

    piped.pipe.cancel()
    await let_the_pipe_wait(piped.pipe)
    assert is_a_cancellation(sink.calls)
    assert is_a_cancellation(source.canceled_with)

    aborted.set()
    await piped.assert_canceled()


@pytest.mark.asyncio
async def test_does_not_wait_for_the_source() -> None:
    """A source whose cancellation never ends can't hold the pipe or its streams."""
    source = Source()
    source.finish_cancel = asyncio.Event().wait
    piped = Piped(source, Sink())
    await let_the_pipe_wait(piped.pipe)

    piped.pipe.cancel()

    await piped.assert_canceled()
    assert is_a_cancellation(source.canceled_with)
    assert is_a_cancellation(piped.sink.calls)


@pytest.mark.asyncio
async def test_timeout_of_a_pipe_from_a_branch() -> None:
    """The other branch goes on, although canceling a branch lasts until both are canceled."""
    source = Source()
    readable: webrtc.ReadableStream[object] = webrtc.ReadableStream(source)
    preview, recording = readable.tee()
    pipe = preview.pipe_to(webrtc.WritableStream(Sink()))

    waiting = asyncio.ensure_future(asyncio.wait_for(pipe, 0.01))
    assert isinstance(await error_of(waiting), asyncio.TimeoutError)

    assert not preview.locked
    assert source.canceled_with == []
    source.controller.enqueue('chunk')
    source.controller.close()
    assert [chunk async for chunk in recording] == ['chunk']


async def _leave_a_pipe_from_a_branch_running() -> None:
    readable: webrtc.ReadableStream[object] = webrtc.ReadableStream(Source())
    preview, _recording = readable.tee()
    await let_the_pipe_wait(preview.pipe_to(webrtc.WritableStream(Sink())))


@isolated(timeout=seconds(20))
def test_program_ending_with_a_pipe_from_a_branch() -> None:
    """The event loop cancels the pipe as it ends and waits for it, so a pipe that goes on hangs the program."""
    asyncio.run(_leave_a_pipe_from_a_branch_running())


@pytest.mark.asyncio
@pytest.mark.parametrize('failing', ['source', 'destination'])
async def test_failure_of_a_stream_to_end(failing: str) -> None:
    """The other stream is still ended, and the pipe stays canceled."""
    source, sink = Source(), Sink()
    if failing == 'source':
        source.finish_cancel = fail
    else:
        sink.finish_abort = fail
    piped = Piped(source, sink)

    piped.pipe.cancel()

    await piped.assert_canceled()
    assert is_a_cancellation(source.canceled_with)
    assert is_a_cancellation(sink.calls)


@pytest.mark.asyncio
async def test_canceled_again_while_the_streams_end() -> None:
    """The pipe stops waiting for the abort, so a stuck destination can't hold it."""
    source, sink = Source(), Sink()
    source.finish_cancel = asyncio.Event().wait
    sink.finish_abort = asyncio.Event().wait
    piped = Piped(source, sink)
    piped.pipe.cancel()
    await let_the_pipe_wait(piped.pipe)

    piped.pipe.cancel()

    await piped.assert_canceled()
    assert is_a_cancellation(sink.calls)
    assert is_a_cancellation(source.canceled_with)


@pytest.mark.asyncio
async def test_cancels_the_source_through_a_transform() -> None:
    """The source at the start of the chain is canceled too, so a camera behind it stops."""
    source, sink = Source(), Sink()
    readable: webrtc.ReadableStream[object] = webrtc.ReadableStream(source)
    pipe = readable.pipe_through(webrtc.TransformStream()).pipe_to(webrtc.WritableStream(sink))
    await let_the_pipe_wait(pipe)

    pipe.cancel()

    assert isinstance(await error_of(pipe), asyncio.CancelledError)
    for _ in range(10):
        await asyncio.sleep(0)
    assert is_a_cancellation(source.canceled_with)
    assert is_a_cancellation(sink.calls)
    assert not readable.locked


@pytest.mark.asyncio
async def test_coroutine_closed_while_it_waits() -> None:
    """As Python does once the event loop is gone: the pipe ends without an error and unlocks both streams."""
    piped = Piped(Source(), Sink())
    await let_the_pipe_wait(piped.pipe)
    assert isinstance(piped.pipe, asyncio.Task)

    piped.pipe.get_coro().close()

    assert not piped.readable.locked
    assert not piped.writable.locked
    piped.pipe.cancel()
    _ = await error_of(piped.pipe)
