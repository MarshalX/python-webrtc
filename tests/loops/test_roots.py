#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""What a loop and a connection keep alive, and the checks of it that the tests install."""

from __future__ import annotations

import asyncio
import contextlib
import gc
from typing import TYPE_CHECKING

import pytest

import webrtc
from tests.helpers import root_checks
from tests.helpers.dispatcher import undrained_event
from tests.helpers.timing import seconds
from tests.helpers.waiting import called
from webrtc.runtime.kept import Kept
from webrtc.runtime.loops import LoopState

if TYPE_CHECKING:
    from collections.abc import Callable

TIMEOUT = seconds(5)


def _track_with_a_handler() -> webrtc.MediaStreamTrack:
    track = webrtc.VideoTrackGenerator().track
    track.on('ended', print)
    return track


def _check_every_object_of_the_loop(_track: webrtc.MediaStreamTrack) -> None:
    root_checks.check_roots(LoopState.of(asyncio.get_running_loop()))


def test_release_of_a_closed_loop_drops_what_it_kept() -> None:
    """Though the loop itself is still referenced."""
    loop = asyncio.new_event_loop()

    def keep() -> tuple[LoopState, webrtc.RTCPeerConnection, webrtc.MediaStreamTrack]:
        state = LoopState.of(loop)
        state.tasks.add(loop.create_future())
        pc = webrtc.RTCPeerConnection()
        pc.on('negotiationneeded', lambda _event: None)
        return state, pc, _track_with_a_handler()

    state, pc, track = loop.run_until_complete(called(keep))

    with undrained_event(state.mailbox):
        loop.close()
        assert set(state.kept.objects()) == {pc, track}
        assert len(state.mailbox) == 1

        gc.collect()

    assert state.mailbox.closed
    assert state.kept.objects() == []
    assert state.tasks == set()
    assert len(state.mailbox) == 0
    assert pc.listeners('negotiationneeded') == []
    pc.close()


def test_an_owner_that_ended_keeps_nothing() -> None:
    kept = Kept()
    kept.end()

    kept.add(webrtc.VideoTrackGenerator().track)

    assert kept.objects() == []


@pytest.mark.asyncio
async def test_events_without_root_checks() -> None:
    """Without the checks of the tests, as in applications, events still reach their handlers."""
    pc = webrtc.RTCPeerConnection()
    with root_checks.removed(), contextlib.closing(pc):
        fired: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        pc.on('negotiationneeded', lambda event: fired.set_result(event.type))
        pc.add_transceiver(webrtc.MediaType.audio)
        assert await asyncio.wait_for(fired, TIMEOUT) == 'negotiationneeded'

        kept = LoopState.of(asyncio.get_running_loop()).kept
        assert pc in kept

        pc.close()
        assert pc not in kept


@pytest.mark.asyncio
async def test_a_transform_is_kept_by_its_connection_on_any_loop(pc: webrtc.RTCPeerConnection) -> None:
    """One used on a loop of its own is let go by the close of the connection."""
    second = asyncio.new_event_loop()

    def decryptor_of_the_second_loop() -> webrtc.RTCRtpSFrameDecryptor:
        decryptor = webrtc.RTCRtpSFrameDecryptor(webrtc.SFrameTransformOptions('AES_128_GCM_SHA256_128'))
        decryptor.on('error', print)
        return decryptor

    decryptor = await asyncio.to_thread(second.run_until_complete, called(decryptor_of_the_second_loop))
    pc.add_transceiver('video').receiver.transform = decryptor
    assert decryptor._loop() is second
    assert decryptor in pc._kept

    pc.close()

    assert decryptor not in pc._kept
    second.close()


@pytest.mark.parametrize('check', [root_checks.check_kept, _check_every_object_of_the_loop])
@pytest.mark.roots('a track wrongly kept or let go')
@pytest.mark.asyncio
async def test_a_track_wrongly_kept_or_let_go_is_a_mismatch(  # ruff: ignore[unused-async]
    check: Callable[[webrtc.MediaStreamTrack], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(root_checks, 'LONGEST_CHANGE_ON_ANOTHER_THREAD', 0)
    kept = LoopState.of(asyncio.get_running_loop()).kept
    track = _track_with_a_handler()
    check(track)

    kept.discard(track)
    with pytest.raises(AssertionError, match='MediaStreamTrack is not kept alive, but can fire events'):
        check(track)

    track.off()
    kept.add(track)
    with pytest.raises(AssertionError, match='MediaStreamTrack is kept alive needlessly'):
        check(track)

    kept.discard(track)
    check(track)
