#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Two connections that exchange descriptions and candidates, up to connecting."""

from __future__ import annotations

import asyncio
from typing import Callable

import webrtc
from tests.helpers.waiting import WAIT, wait_until


async def exchange_offer(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    offer = await caller.create_offer()
    await caller.set_local_description(offer)
    await callee.set_remote_description(offer)


async def exchange_answer(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    answer = await callee.create_answer()
    await callee.set_local_description(answer)
    await caller.set_remote_description(answer)


async def exchange_offer_answer(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    await exchange_offer(caller, callee)
    await exchange_answer(caller, callee)


async def generate_answer(offer: webrtc.RTCSessionDescriptionInit) -> webrtc.RTCSessionDescriptionInit:
    pc = webrtc.RTCPeerConnection()

    await pc.set_remote_description(offer)
    answer = await pc.create_answer()

    pc.close()

    return answer


async def wait_for_ice_gathering_complete(pc: webrtc.RTCPeerConnection, timeout: float = WAIT) -> None:
    await wait_until(lambda: pc.ice_gathering_state == webrtc.RTCIceGatheringState.complete, 'ICE gathering', timeout)


# cpython: a loop keeps only weak references to its tasks
_adding_candidates: set[asyncio.Task[None]] = set()


def release_stranded_candidates() -> bool:
    """Drops the tasks adding candidates whose loop closed before they ended, which never run again.

    A candidate that comes as a test's loop closes starts one, and it keeps its connections.

    Returns:
        Whether there were any.
    """
    stranded = {task for task in _adding_candidates if task.get_loop().is_closed()}
    _adding_candidates.difference_update(stranded)
    for task in stranded:
        # cpython: a coroutine that never started warns, and pytest keeps the coroutine of a warning
        task.get_coro().close()
    return bool(stranded)


async def add_ice_candidate(pc: webrtc.RTCPeerConnection, candidate: webrtc.RTCIceCandidate) -> None:
    try:
        await pc.add_ice_candidate(candidate)
    except webrtc.InvalidStateError:
        closed_by_the_test = pc.signaling_state == webrtc.RTCSignalingState.closed
        if not closed_by_the_test:
            raise


def start_adding(pc: webrtc.RTCPeerConnection, candidate: webrtc.RTCIceCandidate) -> None:
    """Adds a candidate in a task."""
    task = asyncio.ensure_future(add_ice_candidate(pc, candidate))
    _adding_candidates.add(task)
    task.add_done_callback(_adding_candidates.discard)


def _trickle_once_described(
    pc: webrtc.RTCPeerConnection,
    other: webrtc.RTCPeerConnection,
    admits: Callable[[webrtc.RTCIceCandidate], bool] | None = None,
) -> None:
    held: list[webrtc.RTCIceCandidate] = []

    def on_candidate(event: webrtc.RTCPeerConnectionIceEvent) -> None:
        if event.candidate is None:
            return
        if admits is not None and not admits(event.candidate):
            return
        if other.remote_description is None:
            held.append(event.candidate)
        else:
            start_adding(other, event.candidate)

    def on_signaling_state(_event: webrtc.Event) -> None:
        if other.remote_description is not None:
            for candidate in held:
                start_adding(other, candidate)
            held.clear()

    pc.on('icecandidate', on_candidate)
    other.on('signalingstatechange', on_signaling_state)


def exchange_ice_candidates(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    admits: Callable[[webrtc.RTCIceCandidate], bool] | None = None,
) -> None:
    """Trickles the candidates of each connection to the other, filtered by ``admits``."""
    _trickle_once_described(caller, callee, admits)
    _trickle_once_described(callee, caller, admits)


async def connect(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, timeout: float = WAIT) -> None:
    """Negotiates and waits until both connections are connected."""
    exchange_ice_candidates(caller, callee)
    await exchange_offer_answer(caller, callee)

    def connected() -> bool:
        return all(pc.connection_state == webrtc.RTCPeerConnectionState.connected for pc in (caller, callee))

    await wait_until(connected, 'both connections to connect', timeout)


async def remote_offer() -> webrtc.RTCSessionDescriptionInit:
    other = webrtc.RTCPeerConnection()
    other.add_transceiver(webrtc.MediaType.audio)
    offer = await other.create_offer()
    other.close()
    return offer
