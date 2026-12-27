#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Transform streams, their controllers and transformers."""

from __future__ import annotations

import asyncio
from typing import NoReturn

import pytest

import webrtc
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_until
from tests.streams.sources import Chunks


@pytest.mark.asyncio
async def test_sources_sinks_and_transformers_as_dictionaries() -> None:
    """Sources, sinks and transformers may be dictionaries of their methods, which once were ignored."""
    written: list[int] = []

    def pull(controller: webrtc.ReadableStreamDefaultController) -> None:
        controller.enqueue(2)

    def transform(chunk: int, controller: webrtc.TransformStreamDefaultController) -> None:
        controller.enqueue(chunk * 10)

    def write(chunk: int, _controller: webrtc.WritableStreamDefaultController) -> None:
        written.append(chunk)

    source = webrtc.ReadableStream({'pull': pull})
    transform_stream = webrtc.TransformStream({'transform': transform})
    sink = webrtc.WritableStream({'write': write})

    pipe = source.pipe_through(transform_stream).pipe_to(sink)
    await wait_until(lambda: len(written) >= 3, 'chunks written')
    pipe.cancel()

    assert written[:3] == [20, 20, 20]


@pytest.mark.asyncio
async def test_transform_write_settles_on_readable_cancel() -> None:
    """A blocked write rejects on cancel."""
    transform = webrtc.TransformStream()
    writer = transform.writable.get_writer()
    write = writer.write(1)
    await asyncio.sleep(0)

    await transform.readable.cancel(ValueError('stop'))

    with pytest.raises(ValueError, match='stop'):
        await asyncio.wait_for(write, seconds(1))


@pytest.mark.asyncio
async def test_transform_async_start_runs() -> None:
    """An async transformer start runs."""

    class Transformer:
        @staticmethod
        async def start(controller: webrtc.TransformStreamDefaultController) -> None:
            controller.enqueue('hi')

    transform = webrtc.TransformStream(Transformer())

    result = await asyncio.wait_for(transform.readable.get_reader().read(), seconds(1))

    assert result.value == 'hi'


@pytest.mark.asyncio
async def test_transform_desired_size_follows_the_readable_queue() -> None:
    controllers: list[webrtc.TransformStreamDefaultController] = []
    transform = webrtc.TransformStream(
        {'start': controllers.append}, readable_strategy=webrtc.QueuingStrategy(high_water_mark=2)
    )
    controller = controllers[0]
    assert controller.desired_size == 2

    controller.enqueue('a')
    assert controller.desired_size == 1

    assert (await transform.readable.get_reader().read()).value == 'a'
    assert controller.desired_size == 2

    controller.terminate()
    assert controller.desired_size == 0


@pytest.mark.asyncio
async def test_terminate_closes_readable_and_errors_writable() -> None:
    """The readable side ends after its queue; writes fail with TypeError."""
    controllers: list[webrtc.TransformStreamDefaultController] = []
    transform = webrtc.TransformStream(
        {'start': controllers.append}, readable_strategy=webrtc.QueuingStrategy(high_water_mark=1)
    )
    controller = controllers[0]

    controller.enqueue('last')
    for _repeated in range(2):
        controller.terminate()

    reader = transform.readable.get_reader()
    assert (await reader.read()).value == 'last'
    assert (await reader.read()).done

    writer = transform.writable.get_writer()
    with pytest.raises(TypeError):
        await writer.write(1)
    with pytest.raises(TypeError):
        await writer.closed


@pytest.mark.asyncio
async def test_terminate_unblocks_a_waiting_write() -> None:

    class Transformer:
        controller: webrtc.TransformStreamDefaultController

        def start(self, controller: webrtc.TransformStreamDefaultController) -> None:
            self.controller = controller

    transformer = Transformer()
    transform = webrtc.TransformStream(transformer)
    writer = transform.writable.get_writer()
    write = writer.write(1)
    await asyncio.sleep(0)

    transformer.controller.terminate()

    with pytest.raises(TypeError):
        await write
    assert (await transform.readable.get_reader().read()).done


@pytest.mark.asyncio
async def test_transform_async_start_rejection_errors_both_sides() -> None:

    async def start(_controller: webrtc.TransformStreamDefaultController) -> None:  # ruff: ignore[unused-async]
        msg = 'start failed'
        raise ValueError(msg)

    transform = webrtc.TransformStream({'start': start})

    with pytest.raises(ValueError, match='start failed'):
        await transform.readable.get_reader().read()
    with pytest.raises(ValueError, match='start failed'):
        await transform.writable.get_writer().closed


@pytest.mark.asyncio
async def test_async_transform_and_flush() -> None:
    """They run in order before the readable side closes."""

    async def transform(chunk: int, controller: webrtc.TransformStreamDefaultController) -> None:
        await asyncio.sleep(0)
        controller.enqueue(chunk + 1)

    async def flush(controller: webrtc.TransformStreamDefaultController) -> None:
        await asyncio.sleep(0)
        controller.enqueue('end')

    transform_stream = webrtc.TransformStream({'transform': transform, 'flush': flush})

    stream = webrtc.ReadableStream(Chunks([1, 2])).pipe_through(transform_stream)

    assert [chunk async for chunk in stream] == [2, 3, 'end']


@pytest.mark.asyncio
async def test_flush_failure_errors_the_readable_side() -> None:
    """The close fails too."""

    def flush(_controller: webrtc.TransformStreamDefaultController) -> NoReturn:
        msg = 'flush failed'
        raise ValueError(msg)

    transform = webrtc.TransformStream({'flush': flush})
    reader = transform.readable.get_reader()

    with pytest.raises(ValueError, match='flush failed'):
        await transform.writable.get_writer().close()
    with pytest.raises(ValueError, match='flush failed'):
        await reader.read()


@pytest.mark.asyncio
async def test_flush_that_terminates_closes_once() -> None:

    def flush(controller: webrtc.TransformStreamDefaultController) -> None:
        controller.terminate()

    transform = webrtc.TransformStream({'flush': flush})
    reader = transform.readable.get_reader()

    await transform.writable.get_writer().close()

    assert (await reader.read()).done
