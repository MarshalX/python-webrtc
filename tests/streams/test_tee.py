#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Two branches of one readable stream."""

from __future__ import annotations

import asyncio

import pytest

import webrtc
from tests.streams.sources import Chunks, Controlled


@pytest.mark.asyncio
async def test_both_branches_of_a_tee_read_every_chunk() -> None:
    """Both branches read every chunk, and canceling one is done once both are canceled, which cancels the stream."""
    source = Chunks([1, 2, 3])
    stream = webrtc.ReadableStream(source)

    first, second = stream.tee()

    assert stream.locked
    assert [chunk async for chunk in first] == [1, 2, 3]
    assert [chunk async for chunk in second] == [1, 2, 3]

    source = Chunks(range(100))
    first_branch, second_branch = webrtc.ReadableStream(source).tee()

    first_canceled = first_branch.cancel('first')
    await asyncio.sleep(0.01)
    assert not first_canceled.done()
    assert source.canceled is None

    await asyncio.gather(first_canceled, second_branch.cancel('second'))
    assert source.canceled == ['first', 'second']


@pytest.mark.asyncio
async def test_tee_errors_both_branches() -> None:
    """An error of the stream errors both branches."""
    source = Controlled()
    branches = webrtc.ReadableStream(source).tee()
    readers = [branch.get_reader() for branch in branches]

    source.controller.error(ValueError('broken'))

    for reader in readers:
        with pytest.raises(ValueError, match='broken'):
            await reader.read()


@pytest.mark.asyncio
async def test_tee_canceled_branches_with_a_pending_read() -> None:
    """The stream is canceled once."""
    source = Controlled()
    stream = webrtc.ReadableStream(source)
    first, second = stream.tee()

    await asyncio.gather(first.cancel('a'), second.cancel('b'))

    assert (await first.get_reader().read()).done
    assert (await second.get_reader().read()).done
    with pytest.raises(TypeError):
        source.controller.enqueue(1)


@pytest.mark.asyncio
async def test_tee_canceled_as_the_stream_errors() -> None:
    """Both branches get the stream's error from the cancel."""
    source = Controlled()
    first, second = webrtc.ReadableStream(source).tee()

    source.controller.error(ValueError('broken'))
    canceled = asyncio.gather(first.cancel(), second.cancel())

    with pytest.raises(ValueError, match='broken'):
        await canceled
    assert (await first.get_reader().read()).done
