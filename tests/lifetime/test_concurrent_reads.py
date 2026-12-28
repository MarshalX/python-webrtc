#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Objects read on other threads while they change, close or are dropped."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

import webrtc
from tests.helpers.native_objects import collect
from tests.helpers.negotiation import exchange_offer_answer
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_for_event
from tests.lifetime.media import received_track_event

pytestmark = pytest.mark.usefixtures('collected')


def read_until_stopped(pc: webrtc.RTCPeerConnection, stop: threading.Event) -> None:
    while not stop.is_set():
        for transceiver in pc.get_transceivers():
            _ = transceiver.direction, transceiver.receiver.track.ready_state, transceiver.sender.track
        for sender in pc.get_senders():
            _ = sender.track, sender.transport
        for receiver in pc.get_receivers():
            _ = receiver.track.enabled, receiver.transport
        _ = pc.connection_state, pc.signaling_state


def test_getters_of_a_connection_closed_and_dropped_meanwhile_do_not_hang(audio_stream: webrtc.MediaStream) -> None:
    """Reading from other threads while the connection is closed and dropped neither crashes nor deadlocks."""
    track = audio_stream.get_tracks()[0]

    for _ in range(20):
        pc = webrtc.RTCPeerConnection()
        pc.add_track(track)
        pc.add_transceiver(webrtc.MediaType.video)
        stop = threading.Event()
        executor = ThreadPoolExecutor(max_workers=4)
        readers = [executor.submit(read_until_stopped, pc, stop) for _ in range(4)]

        pc.close()
        del pc
        collect()
        stop.set()

        for reader in readers:
            reader.result(timeout=seconds(10))
        executor.shutdown()
        collect()


@pytest.mark.asyncio
async def test_tracks_of_a_stream_read_while_they_change_do_not_hang(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """Reading a remote stream's tracks while a description changes them doesn't deadlock with its observer.

    The changes have no time limit of their own: the one of the suite dumps the stacks of a deadlock.
    """
    audio = audio_stream.get_audio_tracks()[0]
    sender = caller.add_track(audio, audio_stream)
    track_event = wait_for_event(callee, 'track')
    await exchange_offer_answer(caller, callee)
    remote = (await received_track_event(track_event)).streams[0]
    stop = threading.Event()

    def read() -> None:
        while not stop.is_set():
            remote.get_tracks()

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        for _ in range(10):
            caller.remove_track(sender)
            await exchange_offer_answer(caller, callee)
            sender = caller.add_track(audio, audio_stream)
            await exchange_offer_answer(caller, callee)
    finally:
        stop.set()
        reader.join(seconds(5))

    assert not reader.is_alive()
