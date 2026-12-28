#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""RTCRtpScriptTransform: its worker and event, and setting it on a sender or a receiver."""

from __future__ import annotations

import asyncio
import time

import pytest

import webrtc
from tests.encoded_transform.marks import MARK, mark, unmark
from tests.encoded_transform.recorder import TIMEOUT, Recorder
from tests.encoded_transform.transformed_call import Pair, local_track, transformed_call
from tests.helpers.negotiation import connect
from tests.helpers.timing import seconds
from tests.helpers.typed import mistyped
from tests.helpers.waiting import report_first_exception, wait_progressing, wait_until

TRANSFORMER_QUEUE_FRAMES = 60


@pytest.mark.asyncio
async def test_removing_a_transform_ends_its_streams_and_frames_flow_on(pair: Pair) -> None:
    """The streams of a removed transform end, and frames flow without it."""
    caller, callee = pair
    sending, receiving = Recorder(mark), Recorder(unmark)
    sender, receiver = await transformed_call(caller, callee, 'video', sender_worker=sending, receiver_worker=receiving)
    await receiving.wait_frames(5)
    transform = sender.transform
    assert isinstance(transform, webrtc.RTCRtpScriptTransform)

    sender.transform = None
    assert sender.transform is None
    await asyncio.wait_for(sending.done, TIMEOUT)
    count = len(receiving.frames)
    await receiving.wait_frames(count + 10)
    assert receiving.frames[-1].data[-1:] != bytes([MARK])

    replacement = Recorder()
    sender.transform = webrtc.RTCRtpScriptTransform(replacement)
    await replacement.wait_frames(5)
    assert receiver.transform is not None


@pytest.mark.asyncio
async def test_removing_a_transform_that_pipes(pair: Pair) -> None:
    """The pipe between its streams fails with the reason."""
    pipes: list[asyncio.Future[None]] = []

    def worker(event: webrtc.RTCTransformEvent) -> None:
        pipes.append(event.transformer.readable.pipe_to(event.transformer.writable))

    sender, _ = await transformed_call(*pair, 'audio')
    sender.transform = webrtc.RTCRtpScriptTransform(worker)
    await wait_until(lambda: len(pipes) == 1, 'the worker')

    sender.transform = None

    with pytest.raises(webrtc.InvalidStateError, match='was removed'):
        await asyncio.wait_for(pipes[0], TIMEOUT)


@pytest.mark.asyncio
async def test_a_transform_has_one_sender_or_receiver(pair: Pair) -> None:
    """Its own can set it again, but not after removing it."""
    caller, _ = pair
    first = caller.add_transceiver(webrtc.MediaType.video).sender
    second = caller.add_transceiver(webrtc.MediaType.video).sender
    recorder = Recorder()
    transform = webrtc.RTCRtpScriptTransform(recorder)

    first.transform = transform
    assert first.transform is transform
    await asyncio.wait_for(recorder.started, TIMEOUT)

    first.transform = transform
    with pytest.raises(webrtc.InvalidStateError):
        second.transform = transform
    with pytest.raises(webrtc.InvalidStateError):
        caller.get_transceivers()[1].receiver.transform = transform

    first.transform = None
    with pytest.raises(webrtc.InvalidStateError):
        first.transform = transform
    assert second.transform is None
    with pytest.raises(TypeError):
        second.transform = mistyped(object())


@pytest.mark.asyncio
async def test_the_worker_is_called_once_with_a_transformer_of_the_options() -> None:
    events: list[webrtc.RTCTransformEvent] = []
    options = {'name': 'sender'}

    transform = webrtc.RTCRtpScriptTransform(events.append, options, [options])
    assert events == []
    await asyncio.sleep(0)

    assert len(events) == 1
    event = events[0]
    assert isinstance(event, webrtc.RTCTransformEvent)
    assert event.type == 'rtctransform'
    assert event.transformer.options is options
    assert isinstance(event.transformer.readable, webrtc.ReadableStream)
    assert isinstance(event.transformer.writable, webrtc.WritableStream)
    assert transform is not None

    parameters = webrtc.WorkerAndParameters(events.append, 'sframe')
    assert parameters.type == webrtc.RTCRtpScriptTransformType.sframe
    with pytest.raises(webrtc.NotSupportedError):
        webrtc.RTCRtpScriptTransform(parameters)
    webrtc.RTCRtpScriptTransform(webrtc.WorkerAndParameters(events.append))
    with pytest.raises(ValueError, match='other'):
        webrtc.WorkerAndParameters(events.append, mistyped('other'))
    with pytest.raises(TypeError, match='worker must be callable'):
        webrtc.WorkerAndParameters(mistyped(None))
    with pytest.raises(TypeError):
        webrtc.RTCRtpScriptTransform(mistyped(None))
    with pytest.raises(TypeError):
        webrtc.RTCRtpScriptTransform(events.append, None, mistyped('transfer'))
    with pytest.raises(webrtc.DataCloneError):
        webrtc.RTCRtpScriptTransform(events.append, options, [options, options])


def test_transformer_reads_in_a_second_loop() -> None:
    """Reads keep working in a later loop."""
    caller = webrtc.RTCPeerConnection()
    callee = webrtc.RTCPeerConnection()
    started: list[webrtc.RTCTransformEvent] = []

    async def setup() -> None:
        sender = caller.add_track(await local_track('video'))
        sender.transform = webrtc.RTCRtpScriptTransform(started.append)
        await connect(caller, callee)
        await wait_until(lambda: len(started) == 1, 'the transform event')
        await read_frames(3)

    async def read_frames(count: int) -> None:
        reader = started[0].transformer.readable.get_reader()
        for _ in range(count):
            result = await asyncio.wait_for(reader.read(), TIMEOUT)
            assert not result.done
        reader.release_lock()

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(setup())
        time.sleep(0.3)
    finally:
        loop.close()
    try:
        asyncio.run(read_frames(200))
    finally:
        caller.close()
        callee.close()


def test_a_transform_needs_a_loop() -> None:
    with pytest.raises(RuntimeError):
        webrtc.RTCRtpScriptTransform(lambda _event: None)


@pytest.mark.asyncio
async def test_a_transformer_nobody_reads_drops_frames_without_blocking(pair: Pair) -> None:
    """Frames of a transformer that isn't read are dropped, nothing blocks."""
    caller, callee = pair
    started: list[webrtc.RTCTransformEvent] = []
    sender = caller.add_track(await local_track('video'))
    sender.transform = webrtc.RTCRtpScriptTransform(started.append)
    await connect(caller, callee)

    encoded = 0

    async def frames_encoded() -> int:
        nonlocal encoded
        stats = (await sender.get_stats()).values()
        outbound = [s.frames_encoded for s in stats if isinstance(s, webrtc.RTCOutboundRtpStreamStats)]
        encoded = max((frames for frames in outbound if frames is not None), default=0)
        return encoded

    await wait_progressing(
        frames_encoded, lambda: encoded > TRANSFORMER_QUEUE_FRAMES + 10, 'more frames than the queue keeps'
    )

    assert len(started) == 1
    caller.close()
    callee.close()


@pytest.mark.asyncio
async def test_async_worker_exception_goes_to_the_loop() -> None:
    """An async worker's exception reaches the loop's exception handler."""
    loop = asyncio.get_running_loop()
    reported: asyncio.Future[dict[str, object]] = loop.create_future()

    async def worker(_event: webrtc.RTCTransformEvent) -> None:
        await asyncio.sleep(0)
        msg = 'worker'
        raise ValueError(msg)

    report_first_exception(reported)
    try:
        transform = webrtc.RTCRtpScriptTransform(worker)
        context = await asyncio.wait_for(reported, seconds(5))

        assert context['message'] == 'Exception in the worker of an RTCRtpScriptTransform'
        assert isinstance(context['exception'], ValueError)
        assert transform is not None
    finally:
        loop.set_exception_handler(None)
