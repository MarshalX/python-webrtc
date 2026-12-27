#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""What closing and dropping objects releases, without a leak, a crash or a deadlock."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import subprocess
import sys
import textwrap
import threading
import weakref

import pytest

import webrtc
import wrtc
from tests.helpers.dispatcher import wait_for_dispatcher_collections
from tests.helpers.isolation import isolated
from tests.helpers.native_objects import collect
from tests.helpers.negotiation import connect
from tests.helpers.process import ROOT
from tests.helpers.timing import seconds
from tests.helpers.waiting import QUIET_PERIOD, delivered, wait_for_event, wait_until
from tests.lifetime.alive_objects import alive_objects, released
from tests.lifetime.media import received_track_event
from webrtc.runtime import loops

pytestmark = pytest.mark.usefixtures('collected')


@pytest.mark.asyncio
async def test_async_with_closes_connection() -> None:
    """Leaving async with closes the connection, also on an error."""
    async with webrtc.RTCPeerConnection() as pc:
        assert pc.connection_state == webrtc.RTCPeerConnectionState.new

    assert pc.connection_state == webrtc.RTCPeerConnectionState.closed

    with pytest.raises(RuntimeError):
        async with webrtc.RTCPeerConnection() as pc:
            raise RuntimeError

    assert pc.connection_state == webrtc.RTCPeerConnectionState.closed


@pytest.mark.asyncio
async def test_channel_handlers_do_not_dangle_after_close_and_gc() -> None:
    """Handlers of a channel collected with echoed messages in flight are never called again, and nothing crashes."""
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    channel = caller.create_data_channel('lifetime')
    received: list[str] = []

    def on_close(_event: webrtc.Event) -> None:
        received.append('close')

    channel.on('message', lambda event: received.append(str(event.data)))
    channel.on('close', on_close)

    @callee.on('datachannel')
    def on_channel(event: webrtc.RTCDataChannelEvent) -> None:
        remote = event.channel

        @remote.on('message')
        def echo(message: webrtc.MessageEvent) -> None:
            remote.send(message.data)

    opened = wait_for_event(channel, 'open')
    await connect(caller, callee)
    await opened

    channel.send('ping')
    caller.close()
    callee.close()
    del channel, caller, callee
    collect()
    await delivered()
    collect()

    assert 'close' not in received


async def let_the_dropped_connections_queue_events() -> None:
    await asyncio.sleep(QUIET_PERIOD)


@pytest.mark.unclosed
@pytest.mark.asyncio
async def test_connections_dropped_while_emitting_events_do_not_crash() -> None:
    """Events of connections that are destroyed meanwhile are dropped safely: a crash test, for sanitizers."""
    for _ in range(20):
        pc = webrtc.RTCPeerConnection()
        pc.on('icecandidate', lambda _: None)
        pc.on('icegatheringstatechange', lambda _: None)
        pc.create_data_channel('gather')
        await pc.set_local_description()
        del pc
        collect()
    await let_the_dropped_connections_queue_events()
    collect()


def test_process_exits_after_connecting() -> None:
    """Wrappers destroyed at exit unregister while libwebrtc threads may be wrapping objects, without deadlock."""
    script = textwrap.dedent(
        """
        import asyncio
        import webrtc
        from tests.helpers.negotiation import connect
        from tests.helpers.waiting import wait_for_event

        async def main():
            for _ in range(3):
                caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
                channel = caller.create_data_channel('exit')
                # the channel opens after the connection connects
                opened = wait_for_event(channel, 'open')
                await connect(caller, callee)
                await opened
                caller.sctp.transport.ice_transport.on('selectedcandidatepairchange', lambda event: None)
                channel.send('bye')
            print('connected')

        asyncio.run(main())
        """
    )
    result = subprocess.run(
        [sys.executable, '-c', script], capture_output=True, text=True, timeout=seconds(60), cwd=ROOT, check=False
    )

    assert (result.returncode, result.stdout) == (0, 'connected\n'), result.stderr[-2000:]


def _closed_connection_in_a_cycle() -> weakref.ref[webrtc.RTCPeerConnection]:
    pc = webrtc.RTCPeerConnection()
    pc.add_transceiver(webrtc.MediaType.audio)
    pc.on('connectionstatechange', lambda _event, _pc=pc: None)
    pc.close()
    return weakref.ref(pc)


def _wake_every_loop_through_the_dispatcher() -> None:
    loops.LoopState.watches_pipe = False


def _collect_on_dispatcher_wakes() -> None:
    gc.disable()
    _wake_every_loop_through_the_dispatcher()
    collections: list[threading.Thread] = []

    def wake(mailbox_id: int) -> None:
        if threading.current_thread() is not threading.main_thread():
            gc.collect()
            collections.append(threading.current_thread())
        loops._wake_loop_of(mailbox_id)

    async def main() -> weakref.ref[webrtc.RTCPeerConnection]:
        ref = _closed_connection_in_a_cycle()
        await delivered()
        wrtc._set_wake(wake)
        transport = webrtc.RTCIceTransport()
        done = asyncio.get_running_loop().create_future()

        def on_candidate(event: webrtc.RTCPeerConnectionIceEvent) -> None:
            if event.candidate is None and not done.done():
                done.set_result(None)

        transport.on('icecandidate', on_candidate)
        transport.gather()
        await asyncio.wait_for(done, seconds(10))
        transport.stop()
        return ref

    ref = asyncio.run(main())
    wait_for_dispatcher_collections()
    wrtc._set_wake(loops._wake_loop_of)

    assert ref() is None
    assert len(collections) > 0
    assert threading.main_thread() not in collections


@isolated(timeout=seconds(60))
def test_a_collection_on_the_dispatcher_releases_a_connection() -> None:
    """GC on the Dispatcher releases a connection."""
    _collect_on_dispatcher_wakes()


@pytest.mark.asyncio
async def test_a_session_releases_every_native_object() -> None:
    """Connections with media, channels, processors and generators, closed and dropped: nothing native is left."""
    baseline = alive_objects()

    async def session() -> None:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        stream = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(audio=True, video=True))
        for track in stream.get_tracks():
            caller.add_track(track, stream)
        generator = webrtc.VideoTrackGenerator()
        caller.add_track(generator.track)
        channel = caller.create_data_channel('session')
        received = wait_for_event(callee, 'track')
        await connect(caller, callee)

        remote = (await received_track_event(received)).track
        reader = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(remote)).readable.get_reader()
        writer = generator.writable.get_writer()
        await writer.write(
            webrtc.VideoFrame(
                bytes(64 * 48 * 4),
                webrtc.VideoFrameBufferInit(format='RGBA', coded_width=64, coded_height=48, timestamp=0),
            )
        )
        frame = (await asyncio.wait_for(reader.read(), seconds(5))).value
        assert frame is not None
        frame.close()

        await caller.get_stats()
        channel.send('bye')
        for track in stream.get_tracks():
            track.stop()
        caller.close()
        callee.close()

    await session()
    limit_of_a_failing_run = seconds(30)
    with contextlib.suppress(TimeoutError):
        await wait_until(lambda: alive_objects() == baseline, 'every native object released', limit_of_a_failing_run)

    assert alive_objects() == baseline


@pytest.mark.asyncio
async def test_operation_pending_at_close_does_not_keep_its_connection_alive() -> None:
    """A task kept until done, as asyncio recommends, doesn't keep a connection closed during its operation."""
    baseline = alive_objects()
    tasks: set[asyncio.Future[None]] = set()

    async def close_during_operation() -> weakref.ref[webrtc.RTCPeerConnection]:
        pc = webrtc.RTCPeerConnection()
        pc.add_transceiver(webrtc.MediaType.audio)
        task = asyncio.ensure_future(pc.set_local_description())
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        await asyncio.sleep(0)
        pc.close()
        await wait_until(lambda: len(tasks) == 0, 'the operation to end')
        return weakref.ref(pc)

    connection = await close_during_operation()

    assert tasks == set()
    assert alive_objects() == baseline
    assert connection() is None


@pytest.mark.asyncio
async def test_releases_share_one_thread(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    """Releases all happen on the Dispatcher."""
    candidates: list[webrtc.RTCIceCandidate] = []

    @caller.on('icecandidate')
    def on_candidate(event: webrtc.RTCPeerConnectionIceEvent) -> None:
        if event.candidate is not None:
            candidates.append(event.candidate)

    caller.create_data_channel('release')
    await connect(caller, callee)

    for _ in range(20):
        await callee.add_ice_candidate(candidates[0])

    assert wrtc._testing.dispatcher_threads() <= 1


@pytest.mark.asyncio
async def test_closed_channel_is_collected_while_connection_is_open() -> None:
    """A closed, dropped channel is collected."""
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    try:
        channel = caller.create_data_channel('collected')
        channel.on('message', lambda _event: None)
        opened = wait_for_event(channel, 'open')
        await connect(caller, callee)
        await opened

        closed = wait_for_event(channel, 'close')
        channel.close()
        await closed

        ref = weakref.ref(channel)
        del channel, opened, closed
        await wait_until(lambda: released(ref), 'the channel collected')
        assert ref() is None
    finally:
        caller.close()
        callee.close()
