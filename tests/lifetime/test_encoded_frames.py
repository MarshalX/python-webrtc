#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Lifetime of encoded frames: used once their connection is gone, and written natively."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

import webrtc
from tests.helpers.media import copy_frame
from tests.helpers.native_objects import collect
from tests.helpers.waiting import delivered, wait_progressing
from tests.lifetime.alive_objects import alive_objects
from tests.lifetime.transform_calls import OTHER_KEY, TIMEOUT, Frame, Worker, all_ended, script_call, sframe_call
from tests.lifetime.transform_release import settled

if TYPE_CHECKING:
    from collections.abc import Iterable

pytestmark = pytest.mark.usefixtures('collected')


def use_frame(frame: Frame) -> None:
    assert len(frame.data) > 0
    assert frame.get_metadata().synchronization_source is not None
    assert copy_frame(frame).data == frame.data


def use_frames(frames: Iterable[Frame]) -> None:
    for frame in frames:
        use_frame(frame)


async def use_frames_after_close(worker: Worker) -> None:
    assert worker.transformer is not None
    native = worker.transformer._native_obj
    for frame in worker.held:
        use_frame(frame)
        assert frame._native is not None
        assert not native.write(frame._native, None)
        assert not native.write(frame._native, b'\x00')

    assert worker.writer is not None
    with pytest.raises(webrtc.InvalidStateError):
        await worker.writer.write(worker.held[-1])


@pytest.mark.asyncio
async def test_frames_still_read_and_copy_once_their_connection_is_gone() -> None:
    """Frames kept past close and collection still read, copy, and are dropped when written."""
    baseline = alive_objects()

    async def session() -> list[Worker]:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        workers = await script_call(caller, callee, hold=3)
        caller.close()
        callee.close()
        return workers

    workers = await session()
    await all_ended(workers)
    collect()

    await asyncio.gather(*(use_frames_after_close(worker) for worker in workers))

    del workers
    assert await settled(baseline) == baseline


@pytest.mark.asyncio
async def test_native_frames_are_written_to_their_sender_or_receiver_only() -> None:
    """A frame of another sender or receiver (another kind, direction) written natively is dropped, not sent."""
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    try:
        workers = await script_call(caller, callee, hold=2)

        for target in workers:
            assert target.transformer is not None
            native = target.transformer._native_obj
            others = [source.held[-1] for source in workers if source is not target]
            for frame in others:
                assert frame._native is not None
                assert not native.write(frame._native, None)
                assert frame._native.getData() == bytes(frame.data)

        own = workers[0].held[0]
        assert workers[0].transformer is not None
        assert own._native is not None
        assert workers[0].transformer._native_obj.write(own._native, None)
        assert own._native.getData() == b''

        await delivered()
        assert all(not w.ended.done() for w in workers)
    finally:
        caller.close()
        callee.close()


@pytest.mark.asyncio
async def test_the_frames_of_error_events_are_still_frames_after_close() -> None:
    """The frames of error events, kept past close and collection, are still frames."""
    baseline = alive_objects()

    async def session() -> list[webrtc.SFrameTransformErrorEvent]:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        decryptors = await sframe_call(caller, callee, decryption_key=OTHER_KEY)
        errors: list[webrtc.SFrameTransformErrorEvent] = []
        for decryptor in decryptors:
            decryptor.on('error', errors.append)
        await wait_progressing(lambda: len(errors), lambda: len(errors) > 20, 'errors', stall=TIMEOUT)

        caller.close()
        callee.close()
        return errors

    errors = await session()
    collect()
    frames = [event.frame for event in errors]
    del errors

    encoded = [
        frame for frame in frames if isinstance(frame, (webrtc.RTCEncodedVideoFrame, webrtc.RTCEncodedAudioFrame))
    ]
    assert len(encoded) == len(frames)
    use_frames(encoded)
    del frames, encoded
    assert await settled(baseline) == baseline
