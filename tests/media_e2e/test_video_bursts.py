#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Generator frames written at once all reach the encoder."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from typing import TYPE_CHECKING

import pytest

import webrtc
from tests.helpers.media import connect_track
from tests.helpers.stats_reports import stats_of_type
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_until
from tests.media_e2e.pace import sleep_until
from tests.media_e2e.solid_frames import BT601_LIMITED_GRAY, HEIGHT, WIDTH, solid_i420

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


TIMEOUT = seconds(20)
FRAME_INTERVAL_US = 33_333
FRAMES_FOR_THE_CLOCK = 30
FRAMES_OWED = 4


async def source_frames(pc: webrtc.RTCPeerConnection) -> int:
    """The frames the encoders of the connection took from their sources."""
    report = await pc.get_stats()
    sources = stats_of_type(report, 'media-source')
    return sum(s.frames for s in sources if isinstance(s, webrtc.RTCVideoSourceStats) and s.frames is not None)


def frame_writer(generator: webrtc.VideoTrackGenerator) -> Callable[[], Awaitable[None]]:
    """Writes the next frame of a producer to the generator, its timestamp a frame interval after the previous one."""
    writer = generator.writable.get_writer()
    data = solid_i420(*BT601_LIMITED_GRAY)
    timestamps = itertools.count(0, FRAME_INTERVAL_US)

    async def write() -> None:
        init = webrtc.VideoFrameBufferInit(
            format='I420', coded_width=WIDTH, coded_height=HEIGHT, timestamp=next(timestamps)
        )
        await writer.write(webrtc.VideoFrame(data, init))

    return write


async def frames_taken(caller: webrtc.RTCPeerConnection, before: int, count: int) -> int:
    """The frames the encoder took since it had taken ``before``, once it took ``count`` or a while passed."""

    async def all_taken() -> bool:
        return await source_frames(caller) >= before + count

    with contextlib.suppress(TimeoutError):
        await wait_until(all_taken, 'the frames at the encoder', seconds(5))
    return await source_frames(caller) - before


@pytest.mark.asyncio
async def test_generator_frames_written_at_once_reach_the_encoder(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Two frames written back to back, a frame interval apart in their timestamps, are both encoded."""
    generator = webrtc.VideoTrackGenerator()
    write = frame_writer(generator)
    await connect_track(caller, callee, generator.track, timeout=TIMEOUT)

    await write()
    await write()

    taken = await frames_taken(caller, 0, 2)
    generator.track.stop()

    assert taken == 2


@pytest.mark.asyncio
async def test_late_generator_frames_written_at_once_reach_the_encoder(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A producer that stalls, then writes the frames it owes at once, has none of them dropped as duplicates."""
    generator = webrtc.VideoTrackGenerator()
    write = frame_writer(generator)
    loop = asyncio.get_running_loop()
    await connect_track(caller, callee, generator.track, timeout=TIMEOUT)

    start = loop.time()
    written = 0
    deadline = start + TIMEOUT
    while written < FRAMES_FOR_THE_CLOCK or await source_frames(caller) == 0:
        assert loop.time() < deadline, 'no frame reached the encoder'
        await write()
        written += 1
        await sleep_until(start + written * FRAME_INTERVAL_US / 1e6)

    await sleep_until(start + (written + FRAMES_OWED) * FRAME_INTERVAL_US / 1e6)
    before = await source_frames(caller)
    for _ in range(FRAMES_OWED):
        await write()
    taken = await frames_taken(caller, before, FRAMES_OWED)
    generator.track.stop()

    assert taken == FRAMES_OWED
