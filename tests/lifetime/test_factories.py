#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The factory everything shares: who keeps it, and what disposes it."""

from __future__ import annotations

import asyncio

import pytest

import webrtc
import wrtc
from tests.helpers.isolation import isolated
from tests.helpers.native_objects import collect
from tests.helpers.negotiation import connect
from tests.lifetime.alive_objects import alive_factories
from tests.lifetime.media import user_audio_stream


def peer_connection_cycle() -> None:
    pc = webrtc.RTCPeerConnection()
    pc.add_transceiver(webrtc.MediaType.audio)
    pc.add_transceiver(webrtc.MediaType.video)
    pc.get_transceivers()
    pc.close()
    del pc
    collect()


pytestmark = pytest.mark.usefixtures('collected')


def test_peer_connection_cycles_do_not_leak_factories() -> None:
    """Closed and collected connections release their factory."""
    baseline = alive_factories()

    for _ in range(30):
        peer_connection_cycle()

    assert alive_factories() == baseline


def test_factories_return_to_baseline_when_everything_is_gone() -> None:
    """Everything shares one factory, which is gone with the last object using it."""
    baseline = alive_factories()

    pc = webrtc.RTCPeerConnection()
    stream = user_audio_stream()
    generator = webrtc.MediaStreamTrackGenerator('audio')
    pc.add_track(stream.get_tracks()[0])
    pc.add_track(generator)

    one_shared_factory = baseline if baseline != 0 else 1
    assert alive_factories() == one_shared_factory

    pc.close()
    del pc, stream, generator
    collect()

    assert alive_factories() == baseline


def test_everything_alive_shares_one_factory() -> None:
    """New connections use the factory of the media alive."""
    stream = user_audio_stream()
    source_track = webrtc.MediaStreamTrackGenerator('audio')
    before = alive_factories()

    connections = [webrtc.RTCPeerConnection() for _ in range(5)]
    assert alive_factories() == before

    for pc in connections:
        pc.add_track(stream.get_tracks()[0])
        pc.add_track(source_track)
        pc.close()


def test_closed_connection_keeps_its_factory_shared() -> None:
    """A closed connection and its tracks keep their factory, which new connections reuse."""
    pc = webrtc.RTCPeerConnection()
    receiver_track = pc.add_transceiver(webrtc.MediaType.audio).receiver.track
    pc.close()
    before = alive_factories()

    pc2 = webrtc.RTCPeerConnection()
    assert alive_factories() == before

    pc2.close()

    assert receiver_track.ready_state == webrtc.MediaStreamTrackState.ended


def test_dispose_refuses_while_factories_are_alive() -> None:
    """dispose() refuses while factories are alive; later factories still work."""
    pc = webrtc.RTCPeerConnection()

    with pytest.raises(webrtc.InvalidStateError):
        wrtc.PeerConnectionFactory.dispose()
    pc.close()

    assert _connects_after_dispose()


async def _connect() -> bool:
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    caller.create_data_channel('dispose')
    await connect(caller, callee)

    connected = caller.connection_state == webrtc.RTCPeerConnectionState.connected
    caller.close()
    callee.close()
    return connected


@isolated
def _connects_after_dispose() -> bool:
    wrtc.PeerConnectionFactory.dispose()
    return asyncio.run(_connect())
