#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Remote tracks read on another event loop than their connection's, which they don't keep from closing."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from typing import TYPE_CHECKING, Callable

import pytest
from typing_extensions import Self, override

from tests.aiortc.test_media import TIMEOUT, close, negotiate, new_pair
from tests.aiortc.test_second_loop import Loops, Media, loops, media
from tests.helpers.waiting import called, wait_until
from webrtc.aiortc import AudioStreamTrack, MediaStreamTrack, RTCDataChannel, RTCPeerConnection
from webrtc.aiortc.mediastreams import MediaStreamError
from webrtc.aiortc.rtcrtpreceiver import RemoteStreamTrack

if TYPE_CHECKING:
    from collections.abc import Awaitable, Generator

    from av.frame import Frame

__all__ = ['loops', 'media']


class SilentVideo:
    """A callee whose video track gets no frames, so that reading it waits, and what the callee emits."""

    caller: RTCPeerConnection
    callee: RTCPeerConnection
    track: RemoteStreamTrack

    def __init__(self) -> None:
        self.emitted: list[str] = []

    async def start(self) -> Self:
        self.caller, self.callee = new_pair()
        self.caller.addTransceiver('video')
        channel = self.callee.createDataChannel('chat')
        channel.on('close', lambda: self.emitted.append('channel'))
        tracks: list[MediaStreamTrack] = []
        self.callee.on('track', tracks.append)

        await negotiate(self.caller, self.callee)
        await wait_until(lambda: self.callee.connectionState == 'connected' and tracks, 'the connection')
        assert isinstance(tracks[0], RemoteStreamTrack)
        self.track = tracks[0]
        self.track.on('ended', lambda: self.emitted.append('track'))
        self.callee.on('connectionstatechange', lambda: self.emitted.append(self.callee.connectionState))
        return self

    async def waits(self) -> None:
        """Waits until the track is being read."""
        await wait_until(lambda: self.track._waiting_reads == 1, 'the read')

    async def stop(self) -> None:
        await close(self.caller, self.callee)


@pytest.fixture
def video(loops: Loops) -> Generator[SilentVideo, None, None]:
    silent = loops.owner.run_until_complete(SilentVideo().start())
    yield silent
    loops.owner.run_until_complete(silent.stop())


@contextlib.contextmanager
def running(loop: asyncio.AbstractEventLoop) -> Generator[None, None, None]:
    """Runs a loop in a thread."""
    thread = threading.Thread(target=loop.run_forever)
    thread.start()
    try:
        yield
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join()


STOPS: dict[str, Callable[[SilentVideo], object]] = {
    'close': lambda video: video.callee.close(),
    'transceiver.stop': lambda video: video.callee.getTransceivers()[0].stop(),
    'receiver.stop': lambda video: video.callee.getReceivers()[0].stop(),
    'track.stop': lambda video: video.track.stop(),
}


def assert_stopped(video: SilentVideo, name: str) -> None:
    assert video.track.readyState == 'ended'
    assert video.track._native.ready_state == 'ended'
    if name == 'close':
        assert video.emitted == ['track', 'channel', 'closed']
        assert video.callee.connectionState == 'closed'
    if name in {'close', 'transceiver.stop'}:
        assert video.callee.getTransceivers() == [] or video.callee.getTransceivers()[0].stopped


@pytest.mark.parametrize('name', STOPS)
def test_a_reader_on_a_running_loop_ends(loops: Loops, video: SilentVideo, name: str) -> None:
    async def stop() -> None:
        reading = asyncio.run_coroutine_threadsafe(video.track.recv(), loops.second)
        await video.waits()

        await asyncio.wait_for(called(lambda: STOPS[name](video)), TIMEOUT)
        with pytest.raises(MediaStreamError):
            await asyncio.wait_for(asyncio.wrap_future(reading), TIMEOUT)

    with running(loops.second):
        loops.owner.run_until_complete(stop())
    assert_stopped(video, name)


async def start_reading(video: SilentVideo) -> asyncio.Task[object]:
    reading: asyncio.Task[object] = asyncio.ensure_future(video.track.recv())
    await video.waits()
    return reading


@pytest.mark.parametrize('name', STOPS)
def test_a_reader_on_a_stopped_loop_ends_once_it_runs(loops: Loops, video: SilentVideo, name: str) -> None:
    reading = loops.second.run_until_complete(start_reading(video))

    loops.owner.run_until_complete(called(lambda: STOPS[name](video)))
    assert_stopped(video, name)
    assert not reading.done()

    with pytest.raises(MediaStreamError):
        loops.second.run_until_complete(asyncio.wait_for(reading, TIMEOUT))


@pytest.mark.parametrize('name', STOPS)
def test_a_reader_on_a_closed_loop_is_left(loops: Loops, video: SilentVideo, name: str) -> None:
    reading = loops.second.run_until_complete(start_reading(video))
    loops.second.close()

    loops.owner.run_until_complete(called(lambda: STOPS[name](video)))
    assert_stopped(video, name)
    assert not reading.done()


def test_a_disabled_receiver_reads_on(loops: Loops, media: Media) -> None:
    """Once disabled from another loop, a live track drops what it buffered, and its reader goes on."""
    track = media.received
    assert isinstance(track, RemoteStreamTrack)
    buffered = loops.owner.run_until_complete(track.recv())
    track._frames.append(buffered)

    loops.second.run_until_complete(called(track._disable))

    received = loops.owner.run_until_complete(after_queued_calls(track.recv))
    assert received is not buffered


async def after_queued_calls(recv: Callable[[], Awaitable[Frame]]) -> Frame:
    await asyncio.sleep(0)
    return await recv()


def test_a_sender_of_a_track_read_elsewhere_stops(loops: Loops, media: Media) -> None:
    """The callee sends back the track that it reads on another loop."""

    async def send_back() -> None:
        sender = media.callee.addTrack(media.received)
        await negotiate(media.callee, media.caller)
        await wait_until(lambda: sender._ever_sent, 'the sending')
        await sender.stop()

    assert isinstance(media.received, RemoteStreamTrack)
    loops.owner.run_until_complete(called(media.received._disable))
    loops.second.run_until_complete(asyncio.wait_for(media.received.recv(), TIMEOUT))
    loops.owner.run_until_complete(send_back())

    assert media.received.readyState == 'ended'
    with pytest.raises(MediaStreamError):
        loops.second.run_until_complete(media.received.recv())


FAILURE = 'a handler of the application'


def fail() -> None:
    raise ValueError(FAILURE)


FAILING_HANDLERS: dict[str, Callable[[SilentVideo, RTCDataChannel], object]] = {
    'signalingstatechange': lambda video, _channel: video.callee.on('signalingstatechange', fail),
    'ended': lambda video, _channel: video.track.on('ended', fail),
    'channel-close': lambda _video, channel: channel.on('close', fail),
    'connectionstatechange': lambda video, _channel: video.callee.on('connectionstatechange', fail),
}


def close_with_failing(loops: Loops, video: SilentVideo, names: list[str]) -> None:
    """Closes with handlers that fail, and checks that the caller gets a failure and nothing stays open."""
    channel = loops.owner.run_until_complete(called(lambda: video.callee.createDataChannel('other')))
    for name in names:
        FAILING_HANDLERS[name](video, channel)

    with pytest.raises(ValueError, match=FAILURE):
        loops.owner.run_until_complete(video.callee.close())

    assert_stopped(video, 'close')
    assert channel.readyState == 'closed'
    assert video.callee.listeners('connectionstatechange') == []


@pytest.mark.parametrize('name', FAILING_HANDLERS)
def test_a_failure_leaves_nothing_open(loops: Loops, video: SilentVideo, name: str) -> None:
    close_with_failing(loops, video, [name])


def test_the_other_failures_are_logged(loops: Loops, video: SilentVideo, caplog: pytest.LogCaptureFixture) -> None:
    close_with_failing(loops, video, list(FAILING_HANDLERS))

    logged = [record.message for record in caplog.records]
    caplog.clear()
    assert logged.count('Another step failed too') == len(FAILING_HANDLERS) - 1


class SlowToCancel(AudioStreamTrack):
    """A track whose reading goes on for a while once it's canceled."""

    def __init__(self) -> None:
        super().__init__()
        self.canceled = asyncio.Event()

    @override
    async def recv(self) -> Frame:
        try:
            return await super().recv()
        except asyncio.CancelledError:
            self.canceled.set()
            await asyncio.sleep(TIMEOUT)
            raise


@pytest.mark.asyncio
async def test_a_canceled_close_closes_the_rest() -> None:
    caller, callee = new_pair()
    track = SlowToCancel()
    sender = caller.addTrack(track)
    channel = caller.createDataChannel('chat')
    states: list[str] = []
    caller.on('connectionstatechange', lambda: states.append(caller.connectionState))
    await negotiate(caller, callee)
    await wait_until(lambda: sender._own_pump is not None, 'the sending')
    await asyncio.sleep(0.05)

    closing = asyncio.ensure_future(caller.close())
    await asyncio.wait_for(track.canceled.wait(), TIMEOUT)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing

    assert states[-1] == 'closed'
    assert track.readyState == 'ended'
    assert channel.readyState == 'closed'
    await close(caller, callee)
