#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Connections that still sent media when their event loop was closed, stopped on the next loop."""

from __future__ import annotations

import asyncio
import gc
import weakref
from typing import TYPE_CHECKING, Callable

import pytest
from typing_extensions import override

from tests.aiortc.test_media import TIMEOUT, close, negotiate, new_pair
from tests.aiortc.test_second_loop import Loops, loops
from tests.aiortc.test_track_readers import SlowToCancel
from tests.helpers.waiting import called, wait_until
from webrtc.aiortc import AudioStreamTrack, MediaStreamTrack, RTCPeerConnection, RTCRtpSender
from webrtc.aiortc.contrib.media import MediaRelay
from webrtc.aiortc.stats import RTCOutboundRtpStreamStats

if TYPE_CHECKING:
    from av.frame import Frame

__all__ = ['loops']


class QueuedAudio(MediaStreamTrack):
    """A track that waits for a queue, which fails with an error of its own once the loop is closed."""

    kind = 'audio'

    @override
    async def recv(self) -> Frame:
        frames: asyncio.Queue[Frame] = asyncio.Queue()
        return await frames.get()


class AwaitsAtTheEnd(MediaStreamTrack):
    """A track that awaits while its reading is being closed, which Python refuses."""

    kind = 'audio'

    @override
    async def recv(self) -> Frame:
        never: asyncio.Future[Frame] = asyncio.get_running_loop().create_future()
        try:
            return await never
        finally:
            await asyncio.sleep(0)


class SentAudio:
    """A caller that sends a track until its loop is closed, without canceling anything."""

    caller: RTCPeerConnection
    callee: RTCPeerConnection
    sender: RTCRtpSender

    def __init__(self, loops: Loops, caplog: pytest.LogCaptureFixture, track: MediaStreamTrack) -> None:
        self.owner = loops.owner
        self.next = loops.second
        self.caplog = caplog
        self.track = track
        self.states: list[str] = []
        self.owner.run_until_complete(self._start())

    async def _start(self) -> None:
        self.caller, self.callee = new_pair()
        self.sender = self.caller.addTrack(self.track)
        self.caller.on('connectionstatechange', lambda: self.states.append(self.caller.connectionState))
        await negotiate(self.caller, self.callee)
        await wait_until(lambda: self.caller.connectionState == 'connected' and self.sender._ever_sent, 'the sending')
        await asyncio.sleep(0.05)

    def on_next_loop(self, call: Callable[[SentAudio], object]) -> None:
        stopping = called(lambda: call(self))
        self.next.run_until_complete(asyncio.wait_for(stopping, TIMEOUT))

    def close_quietly(self) -> None:
        """Closes both connections, and checks that nothing was logged about the sending."""
        self.next.run_until_complete(close(self.caller, self.callee))
        gc.collect()
        messages = [record.getMessage() for record in self.caplog.records]
        self.caplog.clear()
        assert [message for message in messages if '_run()' in message or 'stopped' in message] == []


Send = Callable[[Callable[[], MediaStreamTrack]], SentAudio]


@pytest.fixture
def send(loops: Loops, caplog: pytest.LogCaptureFixture) -> Send:
    """Sends a new track, and closes the loop."""

    def send_until_closed(new_track: Callable[[], MediaStreamTrack]) -> SentAudio:
        track = loops.owner.run_until_complete(called(new_track))
        assert isinstance(track, MediaStreamTrack)
        audio = SentAudio(loops, caplog, track)
        loops.owner.close()
        return audio

    return send_until_closed


def relayed() -> MediaStreamTrack:
    return MediaRelay().subscribe(AudioStreamTrack())


TRACKS: dict[str, Callable[[], MediaStreamTrack]] = {
    'own': AudioStreamTrack,
    'queued': QueuedAudio,
    'awaits-at-the-end': AwaitsAtTheEnd,
    'relayed': relayed,
}
STOPS: dict[str, Callable[[SentAudio], object]] = {
    'close': lambda audio: audio.caller.close(),
    'transceiver.stop': lambda audio: audio.caller.getTransceivers()[0].stop(),
    'sender.stop': lambda audio: audio.sender.stop(),
}


@pytest.mark.parametrize('track', TRACKS)
@pytest.mark.parametrize('stop', STOPS)
def test_a_sender_stops(send: Send, stop: str, track: str) -> None:
    audio = send(TRACKS[track])

    audio.on_next_loop(STOPS[stop])

    assert audio.track.readyState == 'ended'
    assert audio.sender.track is None
    if stop == 'close':
        assert audio.states[-1] == 'closed'
        assert audio.caller.listeners('connectionstatechange') == []
    audio.close_quietly()


@pytest.mark.parametrize('track', TRACKS)
def test_a_replacing_track_is_sent(send: Send, track: str) -> None:
    """The end of the replaced track's sending doesn't stop the new track."""
    audio = send(TRACKS[track])
    replacing: list[MediaStreamTrack] = []

    def replace(audio: SentAudio) -> None:
        replacing.append(AudioStreamTrack())
        audio.sender.replaceTrack(replacing[0])

    audio.on_next_loop(replace)
    gc.collect()

    audio.next.run_until_complete(asyncio.sleep(0.05))
    assert audio.sender.track is replacing[0]
    assert replacing[0].readyState == 'live'
    assert audio.sender._own_pump is not None
    assert not audio.sender._own_pump.done()
    audio.close_quietly()


def test_a_track_is_removed(send: Send) -> None:
    audio = send(AudioStreamTrack)

    audio.on_next_loop(lambda audio: audio.caller.removeTrack(audio.sender))

    assert audio.sender.track is None
    audio.close_quietly()


def test_a_relayed_track_stops(send: Send) -> None:
    audio = send(relayed)

    audio.on_next_loop(lambda audio: audio.track.stop())
    audio.next.run_until_complete(asyncio.sleep(0.05))

    assert audio.sender.track is None
    audio.close_quietly()


@pytest.mark.unclosed
@pytest.mark.parametrize('sent', ['source', 'relayed'])
def test_a_connection_that_nobody_closed_is_let_go(loops: Loops, sent: str) -> None:
    """Its loop let go of it when it closed, and so does the relay, even if the relay and the source live on."""
    relay = MediaRelay()
    source = loops.owner.run_until_complete(called(AudioStreamTrack))
    assert isinstance(source, AudioStreamTrack)

    connections = loops.owner.run_until_complete(
        send_and_forget(relay.subscribe(source) if sent == 'relayed' else source)
    )
    gc.collect()
    assert [connection() is not None for connection in connections] == [True, True]

    loops.owner.close()
    loops.second.run_until_complete(asyncio.sleep(0))
    gc.collect()
    assert [connection() for connection in connections] == [None, None]


async def send_and_forget(track: MediaStreamTrack) -> list[weakref.ref[RTCPeerConnection]]:
    caller, callee = new_pair()
    sender = caller.addTrack(track)
    await negotiate(caller, callee)
    await wait_until(lambda: caller.connectionState == 'connected' and sender._ever_sent, 'the sending')
    await asyncio.sleep(0.05)
    return [weakref.ref(caller), weakref.ref(callee)]


@pytest.mark.parametrize('tasks', ['canceled', 'left'])
def test_a_source_is_relayed_again_on_the_next_loop(loops: Loops, tasks: str) -> None:
    """The first connection is still open and referenced, and so is the task that relayed the source to it."""
    source = loops.owner.run_until_complete(called(AudioStreamTrack))
    assert isinstance(source, AudioStreamTrack)

    first = loops.owner.run_until_complete(relay_to_new_connection(source))
    if tasks == 'canceled':
        loops.owner.run_until_complete(cancel_other_tasks())
    loops.owner.close()

    second = loops.second.run_until_complete(relay_to_new_connection(source))
    loops.second.run_until_complete(wait_until_sent(second[0]))

    loops.second.run_until_complete(close(*first, *second))


async def relay_to_new_connection(source: MediaStreamTrack) -> tuple[RTCPeerConnection, RTCPeerConnection]:
    caller, callee = new_pair()
    sender = caller.addTrack(MediaRelay().subscribe(source))
    await negotiate(caller, callee)
    await wait_until(lambda: caller.connectionState == 'connected' and sender._ever_sent, 'the sending')
    await asyncio.sleep(0.05)
    return caller, callee


async def wait_until_sent(pc: RTCPeerConnection) -> None:
    deadline = asyncio.get_running_loop().time() + TIMEOUT
    while asyncio.get_running_loop().time() < deadline:
        stats = await pc.getStats()
        if any(isinstance(s, RTCOutboundRtpStreamStats) and s.packetsSent > 0 for s in stats.values()):
            return
        await asyncio.sleep(0.05)
    pytest.fail('nothing was sent')


async def cancel_other_tasks() -> None:
    """What ``asyncio.run()`` does at the end."""
    others = asyncio.all_tasks() - {asyncio.current_task()}
    for task in others:
        task.cancel()
    await asyncio.gather(*others, return_exceptions=True)


@pytest.mark.filterwarnings("ignore:coroutine 'RTCPeerConnection.close' was never awaited:RuntimeWarning")
def test_an_interrupted_close_is_finished(loops: Loops, caplog: pytest.LogCaptureFixture) -> None:
    """The loop was closed in the middle of ``close()``, so the next call starts it again.

    The callee, whose peer closes, may be about to close too. Its warning would keep it alive.
    """
    track = loops.owner.run_until_complete(called(SlowToCancel))
    assert isinstance(track, SlowToCancel)
    audio = SentAudio(loops, caplog, track)
    interrupted = loops.owner.create_task(audio.caller.close())
    loops.owner.run_until_complete(asyncio.wait_for(track.canceled.wait(), TIMEOUT))
    assert not interrupted.done()
    loops.owner.close()

    audio.on_next_loop(STOPS['close'])

    assert track.readyState == 'ended'
    assert audio.states[-1] == 'closed'
    loops.second.run_until_complete(audio.callee.close())


def test_a_wait_for_candidates_does_not_fail_a_close(loops: Loops) -> None:
    """The loop was closed while ``setLocalDescription()`` waited for a STUN server."""
    pc = loops.owner.run_until_complete(called(RTCPeerConnection))
    assert isinstance(pc, RTCPeerConnection)
    waiting: asyncio.Future[None] = loops.owner.create_future()
    waiting.add_done_callback(lambda _waiting: None)
    pc._gathering_waits.append(waiting)
    loops.owner.close()

    loops.second.run_until_complete(asyncio.wait_for(pc.close(), TIMEOUT))

    assert pc.connectionState == 'closed'
