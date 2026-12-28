#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The same objects used from many Python threads at once: no crash, no deadlock, no corruption."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import gc
import sys
import threading
import time

import pytest

import webrtc
import wrtc
from tests.helpers.dispatcher import undelivered
from tests.helpers.isolation import isolated
from tests.helpers.native_objects import settled_alive
from tests.helpers.negotiation import connect, exchange_offer_answer
from tests.helpers.parking import parked
from tests.helpers.process import start_threads
from tests.helpers.timing import seconds, spin
from tests.helpers.waiting import delivered, wait_for_event, wait_until
from webrtc.runtime.loops import LoopState


def _join(threads: list[threading.Thread]) -> None:
    for thread in threads:
        thread.join(seconds(20))
        assert not thread.is_alive(), 'stuck'


async def _open_channel(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> webrtc.RTCDataChannel:
    channel = caller.create_data_channel('busy')
    opened = wait_for_event(channel, 'open')
    callee.on('datachannel', lambda event: event.channel.on('message', lambda _message: None))
    await connect(caller, callee)
    await opened
    return channel


@isolated(timeout=seconds(90))
def test_constructors_run_on_many_threads() -> None:
    """Constructors register their Python object with the GIL: pybind11's registry was corrupted."""
    track = asyncio.run(webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(video=True))).get_tracks()[0]
    stop = threading.Event()

    def construct() -> None:
        while not stop.is_set():
            webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track))
            webrtc.RTCPeerConnection().close()
            webrtc.RTCIceTransport().stop()
            gc.collect()

    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        constructing = [pool.submit(construct) for _ in range(6)]
        time.sleep(3)
        stop.set()
        for future in constructing:
            future.result(30)
    track.stop()


async def _release_while_the_signaling_thread_waits(kind: str) -> None:
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    channel = await _open_channel(caller, callee)
    released: object
    if kind == 'video generator':
        released = webrtc.VideoTrackGenerator()._sink.native
    elif kind == 'audio generator':
        released = webrtc.MediaStreamTrackGenerator('audio')
    else:
        released = webrtc.MediaStreamTrackProcessor(
            webrtc.MediaStreamTrackProcessorInit(webrtc.VideoTrackGenerator().track)
        )
    gc.collect()

    sys.setswitchinterval(1000)
    for _ in range(200):
        channel.send(b'busy')
    # race: delivering the messages, the signaling thread waits for the GIL
    spin(0.3)
    del released
    gc.collect()
    sys.setswitchinterval(0.005)

    caller.close()
    callee.close()


@pytest.mark.parametrize('kind', ['video generator', 'audio generator', 'processor'])
@isolated(timeout=seconds(30))
def test_a_release_does_not_wait_for_a_thread_waiting_for_the_gil(kind: str) -> None:
    """A track's proxy released with the GIL deadlocked with the signaling thread."""
    asyncio.run(_release_while_the_signaling_thread_waits(kind))


async def _create_and_release_tracks_while_messages_arrive() -> None:
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    channel = await _open_channel(caller, callee)
    stop = threading.Event()

    def create() -> None:
        while not stop.is_set():
            constraints = webrtc.MediaStreamConstraints(audio=True, video=True)
            for track in asyncio.run(webrtc.media_devices.get_user_media(constraints)).get_tracks():
                track.stop()

    def release() -> None:
        while not stop.is_set():
            constraints = webrtc.MediaStreamConstraints(audio=True)
            tracks = [asyncio.run(webrtc.media_devices.get_user_media(constraints)).get_tracks()[0] for _ in range(5)]
            del tracks

    threads = start_threads(create, create, release, release)
    end = time.monotonic() + 4
    while time.monotonic() < end:
        for _ in range(100):
            channel.send(b'busy')
        await asyncio.sleep(0.001)
    stop.set()
    _join(threads)

    caller.close()
    callee.close()


@isolated
def test_wrappers_created_and_released_on_many_threads_do_not_hang() -> None:
    """Releasing a wrapper with the GIL waited for a holder lock held across a BlockingCall."""
    asyncio.run(_create_and_release_tracks_while_messages_arrive())


async def _negotiate_while_transceivers_are_wrapped() -> None:
    stream = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(audio=True, video=True))
    stop = threading.Event()

    def wrap_new_transceivers() -> None:
        while not stop.is_set():
            pc = webrtc.RTCPeerConnection()
            for track in stream.get_tracks():
                pc.add_transceiver(track)
            pc.get_transceivers()
            pc.close()

    threads = start_threads(*[wrap_new_transceivers] * 3)
    end = time.monotonic() + 4
    while time.monotonic() < end:
        # race: the signaling thread wraps the new transceivers of the callee, for its track events
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        for track in stream.get_tracks():
            caller.add_transceiver(track)
        await asyncio.wait_for(exchange_offer_answer(caller, callee), seconds(10))
        caller.close()
        callee.close()
    stop.set()
    _join(threads)


@isolated
def test_wrappers_created_while_a_description_wraps_them_do_not_hang() -> None:
    """A thread creating a wrapper held the holder's lock waiting for the signaling thread, which waited for it."""
    asyncio.run(_negotiate_while_transceivers_are_wrapped())


async def _read_connections_while_they_connect() -> None:
    stream = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(audio=True, video=True))
    connections: list[webrtc.RTCPeerConnection] = []
    stop = threading.Event()

    def read() -> None:
        while not stop.is_set():
            for pc in connections.copy():
                _ = pc.sctp, pc.get_transceivers(), pc.get_senders()
                for receiver in pc.get_receivers():
                    _ = receiver.transport, receiver.track.ready_state
            stream.get_tracks()

    threads = start_threads(read, read, read)
    end = time.monotonic() + 4
    while time.monotonic() < end:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        connections[:] = [caller, callee]
        for track in stream.get_tracks():
            caller.add_track(track, stream)
        caller.create_data_channel('read')
        await connect(caller, callee)
        caller.close()
        callee.close()
    stop.set()
    _join(threads)


@isolated
def test_objects_read_while_their_connections_connect_do_not_hang() -> None:
    """Wrapping under a lock of the connection (its SCTP transport, its tracks) waited for the signaling thread."""
    asyncio.run(_read_connections_while_they_connect())


def _make_garbage_of_a_closed_connection() -> None:
    pc = webrtc.RTCPeerConnection()
    pc.on('negotiationneeded', lambda _event, _pc=pc: None)
    pc.close()


def _watched() -> tuple[webrtc.RTCPeerConnection, webrtc.RTCIceTransport]:
    pc = webrtc.RTCPeerConnection()
    pc.on('negotiationneeded', lambda _event: None)
    gatherer = webrtc.RTCIceTransport()
    gatherer.on('icecandidate', lambda _event: None)
    return pc, gatherer


def _watched_on_a_loop_with_garbage() -> tuple[
    asyncio.AbstractEventLoop, webrtc.RTCPeerConnection, webrtc.RTCIceTransport
]:
    loop = asyncio.new_event_loop()
    start_threads(loop.run_forever)
    watched: concurrent.futures.Future[tuple[webrtc.RTCPeerConnection, webrtc.RTCIceTransport]] = (
        concurrent.futures.Future()
    )
    loop.call_soon_threadsafe(lambda: watched.set_result(_watched()))
    loop.call_soon_threadsafe(_make_garbage_of_a_closed_connection)
    pc, gatherer = watched.result(10)
    return loop, pc, gatherer


@isolated(timeout=seconds(60))
def test_a_collection_does_not_wait_for_a_posting_libwebrtc_thread() -> None:
    """A collection doesn't wait for the signaling thread, which is parked in a post."""
    gc.disable()
    loop, pc, gatherer = _watched_on_a_loop_with_garbage()
    constructor_returned = threading.Event()

    def create() -> None:
        transport = webrtc.RTCIceTransport()
        constructor_returned.set()
        del transport

    def create_channel() -> None:
        _ = pc.create_data_channel('x')

    with parked('mailbox.post') as point:
        start_threads(create_channel)
        point.wait_for_thread()
        start_threads(create)
        start_threads(gatherer.gather)
        time.sleep(0.3)
        assert not constructor_returned.is_set()
        gc.collect()
    assert constructor_returned.wait(seconds(10)), 'stuck'

    gatherer.stop()
    pc.close()
    loop.call_soon_threadsafe(loop.stop)
    wrtc._testing.dispatcher_idle()


@isolated(timeout=seconds(60))
def test_objects_are_released_though_the_dispatcher_was_busy_as_their_loop_closed() -> None:
    """Loop closes while the Dispatcher is parked."""
    baseline = settled_alive()

    async def scenario() -> None:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        caller.on('connectionstatechange', lambda _event: None)
        callee.on('connectionstatechange', lambda _event: None)
        channel = await _open_channel(caller, callee)
        until_the_loop_closed.enter_context(undelivered())
        channel.send(b'parked')
        callee.close()

    with contextlib.ExitStack() as until_the_loop_closed:
        asyncio.run(scenario())
        gc.collect()

    assert settled_alive() == baseline


async def _read_while_the_signaling_thread_is_parked() -> None:
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    [track] = (await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(audio=True))).get_tracks()
    sender = caller.add_track(track)
    await _open_channel(caller, callee)
    [transceiver] = caller.get_transceivers()
    sctp = caller.sctp
    assert sctp is not None
    await wait_until(lambda: sctp.transport.ice_transport.get_selected_candidate_pair() is not None, 'the pair')

    never_negotiated = webrtc.RTCPeerConnection()
    remote = callee.get_transceivers()[0].receiver.track

    def read() -> tuple[object, ...]:
        pair = sctp.transport.ice_transport.get_selected_candidate_pair()
        return (
            never_negotiated.ice_gathering_state,
            remote.ready_state,
            transceiver.mid,
            transceiver.current_direction,
            transceiver.stopped,
            sender.track,
            pair is not None,
            sctp.max_channels,
        )

    expected = read()

    with parked('connection.datachannel') as point:
        creating_off_the_loop = asyncio.ensure_future(asyncio.to_thread(caller.create_data_channel, 'parked'))
        await point.thread_arrives()
        assert await asyncio.wait_for(asyncio.to_thread(read), seconds(5)) == expected
    await creating_off_the_loop

    track.stop()
    never_negotiated.close()
    caller.close()
    callee.close()


@isolated(timeout=seconds(60))
def test_getters_do_not_wait_for_the_signaling_thread() -> None:
    """Transceiver, sender, track, ICE and SCTP getters return what Python was shown while signaling is busy."""
    asyncio.run(_read_while_the_signaling_thread_is_parked())


async def _start_while_the_previous_operation_releases() -> list[str]:
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    caller.add_transceiver(webrtc.MediaType.audio)
    order: list[str] = []
    callee.on('icegatheringstatechange', lambda _event: order.append(callee.ice_gathering_state.value))
    await caller.set_local_description()
    offer = caller.local_description
    assert offer is not None

    pending = LoopState.of(asyncio.get_running_loop()).pending
    # race: the completion of the offer goes through the same point, before it parks
    await delivered()
    with parked('description.completed') as point:
        await callee.set_remote_description(offer)
        await point.thread_arrives()
        answering = asyncio.ensure_future(callee.set_local_description())
        await wait_until(lambda: len(pending) > 0, 'the next operation to queue behind the parked one')
    await answering
    order.append('answered')
    await wait_until(lambda: 'gathering' in order, 'gathering')

    caller.close()
    callee.close()
    return order


@isolated(timeout=seconds(60))
def test_operation_holds_its_events_after_the_previous_one_releases() -> None:
    """The next operation starts as the one before releases its hold on events, and still holds its own."""
    order = asyncio.run(_start_while_the_previous_operation_releases())

    assert order.index('answered') < order.index('gathering'), order
