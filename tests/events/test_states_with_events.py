#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""States that change along with their events: signaling, transceivers and descriptions."""

from __future__ import annotations

import asyncio
import weakref
from typing import TYPE_CHECKING, cast

import pytest

import webrtc
from tests.helpers.dispatcher import asleep, undelivered
from tests.helpers.native_objects import collect
from tests.helpers.negotiation import (
    connect,
    exchange_answer,
    exchange_offer,
    exchange_offer_answer,
    wait_for_ice_gathering_complete,
)
from tests.helpers.parking import parked
from tests.helpers.waiting import block_until_queued, delivered, wait_for_event, wait_until
from webrtc.runtime.loops import LoopState

if TYPE_CHECKING:
    from tests.helpers.typed import CreatePC


@pytest.mark.asyncio
async def test_signaling_state_changes_with_its_event(pc: webrtc.RTCPeerConnection) -> None:
    """Every signalingstatechange event sees its state, and comes before the operation that changed it resolves."""
    states: list[webrtc.RTCSignalingState] = []

    def on_change(_event: webrtc.Event) -> None:
        states.append(pc.signaling_state)

    pc.on('signalingstatechange', on_change)
    pc.add_transceiver(webrtc.MediaType.audio)

    await pc.set_local_description()
    assert states == [webrtc.RTCSignalingState.have_local_offer]
    await pc.set_local_description(webrtc.RTCSessionDescriptionInit('rollback'))
    assert states == [webrtc.RTCSignalingState.have_local_offer, webrtc.RTCSignalingState.stable]


async def _set_local_description_undelivered(pc: webrtc.RTCPeerConnection) -> asyncio.Future[None]:
    await asleep()
    with parked('description.completed') as point:
        setting = asyncio.ensure_future(pc.set_local_description())
        await point.thread_arrives()
    return setting


def test_transceivers_change_with_the_descriptions(monkeypatch: pytest.MonkeyPatch) -> None:
    """A transceiver's mid and current direction change once Python sees the description that set them."""
    monkeypatch.setattr(LoopState, 'watches_pipe', False)

    async def scenario() -> None:
        caller = webrtc.RTCPeerConnection()
        callee = webrtc.RTCPeerConnection()
        offered = caller.add_transceiver(webrtc.MediaType.audio)
        await delivered()
        with undelivered():
            setting = await _set_local_description_undelivered(caller)
            assert (offered.mid, offered.current_direction, caller.local_description) == (None, None, None)
        await setting
        assert offered.mid == '0'
        assert caller.local_description is not None

        await callee.set_remote_description(caller.local_description)
        [answered] = callee.get_transceivers()
        await delivered()
        with undelivered():
            setting = await _set_local_description_undelivered(callee)
            assert (answered.current_direction, callee.local_description) == (None, None)
        await setting
        assert answered.current_direction == webrtc.RTCRtpTransceiverDirection.recvonly
        caller.close()
        callee.close()

    asyncio.run(scenario())


@pytest.mark.asyncio
async def test_close_stops_the_transceivers_at_once(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """close() stops every transceiver synchronously, though no description shows it."""
    caller.add_transceiver(webrtc.MediaType.audio)
    await exchange_offer_answer(caller, callee)

    callee.close()

    [wrapped_after_the_close] = callee.get_transceivers()
    assert (wrapped_after_the_close.mid, wrapped_after_the_close.stopped) == ('0', True)
    assert wrapped_after_the_close.current_direction == webrtc.RTCRtpTransceiverDirection.stopped


@pytest.mark.asyncio
async def test_answer_shows_its_transceivers_to_its_events(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """The signalingstatechange and track events of an answer see the transceivers as the answer left them."""
    audio = caller.add_transceiver(webrtc.MediaType.audio)
    video = caller.add_transceiver(webrtc.MediaType.video)
    await exchange_offer(caller, callee)
    callee.get_transceivers()[0].direction = webrtc.RTCRtpTransceiverDirection.sendrecv
    answer = await callee.create_answer()
    await callee.set_local_description(answer)
    seen: list[tuple[str, object, object, bool]] = []

    def on_event(event: webrtc.Event) -> None:
        seen.append((event.type, audio.current_direction, video.current_direction, video.stopped))

    caller.on('signalingstatechange', on_event)
    caller.on('track', on_event)
    rejecting_video = answer.sdp.replace('m=video 9 ', 'm=video 0 ')

    await caller.set_remote_description(webrtc.RTCSessionDescriptionInit('answer', rejecting_video))

    sendrecv = webrtc.RTCRtpTransceiverDirection.sendrecv
    stopped = webrtc.RTCRtpTransceiverDirection.stopped
    assert seen == [('signalingstatechange', sendrecv, stopped, True), ('track', sendrecv, stopped, True)]


@pytest.mark.asyncio
async def test_rollback_shows_the_transceivers_it_restores(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A rollback takes back the mids it gave, and the transceivers it removes read stopped."""
    added = caller.add_transceiver(webrtc.MediaType.audio)
    await caller.set_local_description()
    assert added.mid == '0'
    await caller.set_local_description(webrtc.RTCSessionDescriptionInit('rollback'))
    assert (added.mid, added.stopped) == (None, False)

    await caller.set_local_description()
    await callee.set_remote_description(cast('webrtc.RTCSessionDescription', caller.local_description))
    [created] = callee.get_transceivers()
    assert created.mid == added.mid
    await callee.set_remote_description(webrtc.RTCSessionDescriptionInit('rollback'))
    assert created.stopped
    assert callee.get_transceivers() == []


@pytest.mark.asyncio
async def test_a_stopping_transceiver_stops_with_the_answer(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """stop() makes a transceiver stopping at once, the answer stops it, and it leaves the connection."""
    transceiver = caller.add_transceiver(webrtc.MediaType.audio)
    await exchange_offer_answer(caller, callee)

    transceiver.stop()
    assert (transceiver._native_obj.stopping, transceiver.stopped) == (True, False)

    await exchange_offer(caller, callee)
    assert not transceiver.stopped

    await exchange_answer(caller, callee)
    assert (transceiver.stopped, transceiver.current_direction) == (True, webrtc.RTCRtpTransceiverDirection.stopped)
    assert caller.get_transceivers() == []


@pytest.mark.asyncio
async def test_close_cancels_a_description_waiting_to_be_set(pc: webrtc.RTCPeerConnection) -> None:
    """close() before an operation's signaling task runs aborts the operation; the transceivers read stopped."""
    transceiver = pc.add_transceiver(webrtc.MediaType.audio)
    pending = LoopState.of(asyncio.get_running_loop()).pending
    with parked('description.completed') as point:
        await pc.set_local_description()
        await point.thread_arrives()
        setting = asyncio.ensure_future(pc.set_local_description())
        await wait_until(lambda: len(pending) > 0, 'the operation behind the parked signaling task')
        closing_off_the_loop = asyncio.ensure_future(asyncio.to_thread(pc.close))
        await wait_until(lambda: pc.signaling_state == webrtc.RTCSignalingState.closed, 'close()')
    await closing_off_the_loop

    with pytest.raises(asyncio.CancelledError):
        await setting
    assert (transceiver.stopped, transceiver.current_direction) == (True, webrtc.RTCRtpTransceiverDirection.stopped)


@pytest.mark.asyncio
async def test_reading_one_description_refreshes_only_its_own(create_pc: CreatePC) -> None:
    """Reading the remote description leaves the local one to show the candidates gathered since."""
    pc = create_pc()
    pc.on('icegatheringstatechange', lambda _event: None)
    pc.on('connectionstatechange', lambda _event: None)
    pc.add_transceiver(webrtc.MediaType.audio)
    await pc.set_local_description()
    assert pc.remote_description is None
    assert pc.local_description is not None

    await wait_for_ice_gathering_complete(pc)
    assert pc.remote_description is None

    assert pc.local_description is not None
    assert 'a=candidate:' in pc.local_description.sdp


@pytest.mark.asyncio
async def test_candidates_join_the_description_with_their_events(pc: webrtc.RTCPeerConnection) -> None:
    """A gathered candidate isn't in the local description until its icecandidate event is delivered."""
    candidates_shown: list[int] = []

    def on_candidate(_event: webrtc.Event) -> None:
        assert pc.local_description is not None
        candidates_shown.append(pc.local_description.sdp.count('a=candidate:'))

    pc.on('icecandidate', on_candidate)
    pc.add_transceiver(webrtc.MediaType.audio)
    await pc.set_local_description()

    block_until_queued(3)
    assert candidates_shown == []
    assert pc.local_description is not None
    assert 'a=candidate:' not in pc.local_description.sdp

    await delivered()
    assert len(candidates_shown) > 0
    assert 'a=candidate:' in pc.local_description.sdp


@pytest.mark.asyncio
async def test_descriptions_change_with_signaling_events(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """An offer received in have-local-offer rolls back first: each signalingstatechange sees its descriptions."""
    await caller.set_local_description(await caller.create_offer())
    seen: list[dict[str, object]] = []

    def on_change(_event: webrtc.Event) -> None:
        seen.append({
            'state': caller.signaling_state,
            'local': caller.pending_local_description,
            'remote': caller.pending_remote_description,
        })

    caller.on('signalingstatechange', on_change)

    await caller.set_remote_description(await callee.create_offer())

    rolled_back, received = seen
    assert rolled_back == {'state': webrtc.RTCSignalingState.stable, 'local': None, 'remote': None}
    assert received['state'] == webrtc.RTCSignalingState.have_remote_offer
    assert received['local'] is None
    remote = received['remote']
    assert isinstance(remote, webrtc.RTCSessionDescription)
    assert remote.type == webrtc.RTCSdpType.offer


@pytest.mark.asyncio
async def test_event_after_its_wrapper_died_still_changes_the_state(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Events update a recreated wrapper."""
    channel = caller.create_data_channel('views')
    opened = wait_for_event(channel, 'open')
    await connect(caller, callee)
    await opened
    native = channel._native_obj
    ref = weakref.ref(channel)
    del channel
    collect()
    assert ref() is None

    def closed() -> bool:
        return webrtc.RTCDataChannel._wrap(native).ready_state == webrtc.RTCDataChannelState.closed

    callee.close()

    await wait_until(closed, 'the close event to reach the channel')
