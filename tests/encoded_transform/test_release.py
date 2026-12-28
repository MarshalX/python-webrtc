#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The native transforms and frames are released, by closing or where they are dropped."""

from __future__ import annotations

import asyncio
import gc
import threading

import pytest

import webrtc
import wrtc
from tests.encoded_transform.marks import mark, unmark
from tests.encoded_transform.recorder import TIMEOUT, Frame, Recorder
from tests.encoded_transform.transformed_call import local_track, transformed_call
from tests.helpers.dispatcher import undelivered
from tests.helpers.native_objects import settled_alive
from tests.helpers.waiting import run_one_iteration, wait_progressing, wait_until

KEPT = 3


def released_to(baseline: dict[str, int]) -> bool:
    """Whether the native objects are back to the baseline, polled without blocking the loop."""
    gc.collect()
    return all(count <= baseline.get(name, 0) for name, count in wrtc._alive().items())


def left_over(baseline: dict[str, int]) -> int:
    """The native objects alive past the baseline."""
    return sum(max(0, count - baseline.get(name, 0)) for name, count in wrtc._alive().items())


def alive_objects() -> dict[str, int]:
    """The native objects of transforms alive, once releases on helper threads are done."""
    alive, _ = settled_alive()
    return {name: alive[name] for name in ('RTCRtpScriptTransform', 'RTCEncodedFrame', 'FrameTransformerBridge')}


@pytest.mark.asyncio
async def test_closing_releases_transforms() -> None:
    baseline = alive_objects()

    async def session() -> None:
        caller = webrtc.RTCPeerConnection()
        callee = webrtc.RTCPeerConnection()
        sending, receiving = Recorder(mark), Recorder(unmark)
        await transformed_call(caller, callee, 'video', sender_worker=sending, receiver_worker=receiving)
        await receiving.wait_frames(5)
        audio_sender = caller.add_track(await local_track('audio'))
        audio_sender.transform = webrtc.RTCRtpScriptTransform(lambda _event: None)

        caller.close()
        callee.close()
        try:
            await asyncio.wait_for(asyncio.gather(sending.done, receiving.done), TIMEOUT)
        except asyncio.TimeoutError:
            ends = f'sender: {sending.describe()}; receiver: {receiving.describe()}'
            msg = f'Timed out waiting for the workers to end ({ends})'
            raise TimeoutError(msg) from None

    await session()
    try:
        await wait_progressing(
            lambda: -left_over(baseline), lambda: released_to(baseline), 'the transforms released', stall=TIMEOUT
        )
    except TimeoutError:
        left = {name: count for name, count in wrtc._alive().items() if count > baseline.get(name, 0)}
        msg = f'Timed out waiting for the transforms released, still alive: {left}'
        raise TimeoutError(msg) from None


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['video', 'audio'])
async def test_frames_are_released_where_dropped(kind: str) -> None:
    """Frames kept past their connection are destroyed on the thread dropping them, while the Dispatcher is held."""
    caller = webrtc.RTCPeerConnection()
    callee = webrtc.RTCPeerConnection()
    sending, receiving = Recorder(keep=KEPT), Recorder(keep=KEPT)
    await transformed_call(caller, callee, kind, sender_worker=sending, receiver_worker=receiving)
    await receiving.wait_frames(KEPT)
    caller.close()
    callee.close()
    await asyncio.wait_for(asyncio.gather(sending.done, receiving.done), TIMEOUT)

    kept = [frame for frame in sending.frames + receiving.frames if frame._native is not None]
    assert len(kept) == 2 * KEPT
    sending.frames.clear()
    receiving.frames.clear()
    alive, _ = settled_alive()
    frames_alive = alive['RTCEncodedFrame']

    def drop() -> None:
        kept.clear()
        gc.collect()

    with undelivered():
        dropping = threading.Thread(target=drop)
        dropping.start()
        dropping.join()
        assert wrtc._testing.alive_counts()['RTCEncodedFrame'] == frames_alive - 2 * KEPT


def remove_the_transform_in_the_last_iteration(loop: asyncio.AbstractEventLoop) -> None:
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    writers: list[webrtc.WritableStreamDefaultWriter[Frame]] = []

    async def start_a_worker_with_a_writer() -> webrtc.RTCRtpSender:
        def worker(event: webrtc.RTCTransformEvent) -> None:
            writers.append(event.transformer.writable.get_writer())

        sender, _ = await transformed_call(caller, callee, 'audio')
        sender.transform = webrtc.RTCRtpScriptTransform(worker)
        await wait_until(lambda: len(writers) == 1, 'the worker')
        return sender

    sender = loop.run_until_complete(start_a_worker_with_a_writer())
    [writer] = writers
    sender.transform = None
    while not writer.closed.done():
        run_one_iteration(loop)

    caller.close()
    callee.close()
    loop.close()


def test_removal_as_the_loop_stops_logs_nothing() -> None:
    """The writer of a removed transform fails, which isn't an error nobody handled."""
    loop = asyncio.new_event_loop()
    logged: list[dict[str, object]] = []
    loop.set_exception_handler(lambda _loop, context: logged.append(context))

    remove_the_transform_in_the_last_iteration(loop)
    gc.collect()

    assert logged == []
