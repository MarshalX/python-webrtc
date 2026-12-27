#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""A stream needs an event loop and stays on it while that loop is open."""

from __future__ import annotations

import asyncio
import inspect
from typing import TYPE_CHECKING, cast

import pytest

import webrtc
from tests.streams.sources import Chunks
from webrtc.streams import home_loop

if TYPE_CHECKING:
    from types import FunctionType


def test_streams_need_a_loop() -> None:
    """Readers and writers use futures of the running loop."""
    with pytest.raises(RuntimeError):
        webrtc.ReadableStream(Chunks([])).get_reader()


@pytest.mark.asyncio
async def test_stream_belongs_to_the_open_loop_using_it() -> None:
    """Another loop can't write, close or read a stream while the loop using it is open."""
    writable: webrtc.WritableStream[int] = webrtc.WritableStream()
    readable: webrtc.ReadableStream[int] = webrtc.ReadableStream()
    writer = writable.get_writer()

    async def from_another_loop() -> None:  # ruff: ignore[unused-async]
        with pytest.raises(webrtc.InvalidStateError):
            _ = writer.write(1)
        with pytest.raises(webrtc.InvalidStateError):
            _ = writer.close()
        with pytest.raises(webrtc.InvalidStateError):
            _ = writable.abort()
        with pytest.raises(webrtc.InvalidStateError):
            _ = readable.get_reader()

    await asyncio.get_running_loop().run_in_executor(None, asyncio.run, from_another_loop())

    await writer.write(1)
    await writer.close()


def _checks_home_loop(method: FunctionType) -> bool:
    any_checked_method = cast('FunctionType', home_loop.on_home_loop(webrtc.ReadableStream.cancel))
    return method.__code__ is any_checked_method.__code__


def test_every_stream_method_checks_its_loop() -> None:
    """The public methods of streams, readers, writers and controllers raise from another loop."""
    classes = (
        webrtc.ReadableStream,
        webrtc.ReadableStreamDefaultController,
        webrtc.ReadableStreamDefaultReader,
        webrtc.WritableStream,
        webrtc.WritableStreamDefaultController,
        webrtc.WritableStreamDefaultWriter,
        webrtc.TransformStreamDefaultController,
    )

    unchecked = [
        f'{cls.__name__}.{name}'
        for cls in classes
        for name, member in vars(cls).items()
        if not name.startswith('_') and inspect.isfunction(member) and not _checks_home_loop(member)
    ]

    assert unchecked == []
