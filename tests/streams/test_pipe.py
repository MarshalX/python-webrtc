#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Pipes between streams, and what their options leave untouched."""

from __future__ import annotations

from typing import NoReturn

import pytest

import webrtc
from tests.streams.sources import Chunks


@pytest.mark.asyncio
async def test_pipe_through_transform() -> None:
    """A readable stream piped through a transform stream into a writable one."""
    written: list[int] = []

    class Double:
        @staticmethod
        def transform(chunk: int, controller: webrtc.TransformStreamDefaultController) -> None:
            controller.enqueue(chunk * 2)

    class Sink:
        @staticmethod
        def write(chunk: int, _controller: webrtc.WritableStreamDefaultController) -> None:
            written.append(chunk)

    readable = webrtc.ReadableStream(Chunks([1, 2, 3])).pipe_through(webrtc.TransformStream(Double()))

    await readable.pipe_to(webrtc.WritableStream(Sink()))

    assert written == [2, 4, 6]


@pytest.mark.asyncio
async def test_pipe_to_aborts_on_error() -> None:
    """An error of the source aborts the destination."""
    aborted: list[Exception] = []

    class Source:
        @staticmethod
        def pull(controller: webrtc.ReadableStreamDefaultController) -> None:
            controller.error(ValueError('source failed'))

    class Sink:
        @staticmethod
        def abort(reason: Exception) -> None:
            aborted.append(reason)

    with pytest.raises(ValueError, match='source failed'):
        await webrtc.ReadableStream(Source()).pipe_to(webrtc.WritableStream(Sink()))

    assert isinstance(aborted[0], ValueError)


@pytest.mark.asyncio
async def test_pipe_options_and_locked_pipe_through() -> None:
    """Pipe options leave the destination open, and piping through a locked transform raises."""
    stream = webrtc.WritableStream()
    await webrtc.ReadableStream(Chunks([1])).pipe_to(stream, webrtc.StreamPipeOptions(prevent_close=True))
    writer = stream.get_writer()
    await writer.write(2)

    transform = webrtc.TransformStream()
    _ = transform.writable.get_writer()

    with pytest.raises(TypeError):
        webrtc.ReadableStream(Chunks([1])).pipe_through(transform)


@pytest.mark.asyncio
async def test_pipe_to_locked_streams_rejects() -> None:
    """Piping a locked stream or into a locked one rejects with TypeError."""
    readable = webrtc.ReadableStream(Chunks([1]))
    writable = webrtc.WritableStream()
    writer = writable.get_writer()

    with pytest.raises(TypeError):
        await readable.pipe_to(writable)

    writer.release_lock()
    reader = readable.get_reader()

    with pytest.raises(TypeError):
        await readable.pipe_to(writable)
    assert (await reader.read()).value == 1


@pytest.mark.asyncio
async def test_pipe_prevent_cancel_keeps_the_source() -> None:
    """A destination error leaves the source readable."""
    source = Chunks([1, 2])

    def write(_chunk: int, _controller: webrtc.WritableStreamDefaultController) -> NoReturn:
        msg = 'sink failed'
        raise ValueError(msg)

    readable = webrtc.ReadableStream(source)
    writable = webrtc.WritableStream({'write': write})

    pipe = readable.pipe_to(writable, webrtc.StreamPipeOptions(prevent_cancel=True))

    with pytest.raises(ValueError, match='sink failed'):
        await pipe
    assert source.canceled is None
    assert not readable.locked
    assert not (await readable.get_reader().read()).done


@pytest.mark.asyncio
async def test_pipe_prevent_abort_keeps_the_destination() -> None:
    """A source error leaves the destination writable."""
    aborted: list[object] = []

    def pull(controller: webrtc.ReadableStreamDefaultController) -> None:
        controller.error(ValueError('source failed'))

    readable = webrtc.ReadableStream({'pull': pull})
    writable = webrtc.WritableStream({'abort': aborted.append})

    pipe = readable.pipe_to(writable, webrtc.StreamPipeOptions(prevent_abort=True))

    with pytest.raises(ValueError, match='source failed'):
        await pipe
    assert aborted == []
    await writable.get_writer().write(1)
