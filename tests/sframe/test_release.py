#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The native frames of queued errors and the native transforms are released."""

from __future__ import annotations

import asyncio
import gc
import time
from typing import Callable

import pytest

import webrtc
import wrtc
from tests.helpers.dispatcher import undelivered
from tests.helpers.native_objects import settled_alive
from tests.helpers.waiting import block_until_queued, wait_progressing, wait_until
from tests.sframe.encrypted_call import TIMEOUT, Pair, encrypted_call, sframe_pair
from tests.sframe.error_events import Errors
from tests.sframe.keys import KEY, OTHER_KEY
from webrtc.runtime.loops import LoopState

QUEUED_ERRORS = 3
MAX_QUEUED_ERRORS = 60


def alive_encoded_frames() -> int:
    """The native encoded frames alive, once releases on helper threads are done."""
    alive, _ = settled_alive()
    return alive['RTCEncodedFrame']


async def failing_call(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    kind: str = 'video',
    *,
    on_error: Callable[[], object] = lambda: None,
) -> wrtc.Mailbox:
    """Connects with the wrong decryption key, and returns the mailbox of the loop once an error arrives."""
    encryptor, decryptor = sframe_pair()
    await encryptor.set_encryption_key(KEY, 1)
    await decryptor.add_decryption_key(OTHER_KEY, 1)
    failed = asyncio.get_running_loop().create_future()

    def settle_without_keeping_the_event(_event: webrtc.SFrameTransformErrorEvent) -> None:
        _ = on_error()
        if not failed.done():
            failed.set_result(None)

    decryptor.on('error', settle_without_keeping_the_event)
    await encrypted_call(caller, callee, kind, encryptor=encryptor, receiver_transform=decryptor)
    await asyncio.wait_for(failed, TIMEOUT)
    return LoopState.of(asyncio.get_running_loop()).mailbox


@pytest.mark.asyncio
async def test_errors_waiting_for_a_blocked_loop_are_limited(pair: Pair) -> None:
    handled: list[None] = []
    mailbox = await failing_call(*pair, 'audio', on_error=lambda: handled.append(None))

    def block_until_full() -> int:
        """Holds the loop until the errors reach the limit and half a second longer, 25 packets."""
        block_until_queued(MAX_QUEUED_ERRORS, mailbox, TIMEOUT)
        time.sleep(0.5)
        _ = gc.collect()
        return wrtc._testing.alive_counts()['RTCEncodedFrame']

    one_taken_by_the_loop = 1
    expected = {MAX_QUEUED_ERRORS, MAX_QUEUED_ERRORS + one_taken_by_the_loop}
    assert block_until_full() in expected
    handled_before = len(handled)
    await wait_until(lambda: len(handled) >= handled_before + MAX_QUEUED_ERRORS, 'the errors to be handled')
    assert block_until_full() in expected


def test_error_frames_of_a_closed_loop_are_released_with_its_mailbox() -> None:
    """Errors queued for a closed loop drop their frames on the thread releasing it, while the Dispatcher is held."""
    baseline = alive_encoded_frames()
    caller = webrtc.RTCPeerConnection()
    callee = webrtc.RTCPeerConnection()
    loop = asyncio.new_event_loop()

    try:
        try:
            mailbox = loop.run_until_complete(failing_call(caller, callee))
            block_until_queued(QUEUED_ERRORS, mailbox, TIMEOUT)
        finally:
            caller.close()
            callee.close()
        assert alive_encoded_frames() > baseline

        with undelivered():
            loop.close()
            gc.collect()
            assert mailbox.closed
            assert wrtc._testing.alive_counts()['RTCEncodedFrame'] == baseline
    finally:
        loop.close()


def released_to(baseline: int) -> bool:
    """Whether the native SFrame transforms are back to the baseline, polled without blocking the loop."""
    gc.collect()
    return wrtc._alive()['SFrameTransform'] <= baseline


def alive_transforms() -> int:
    """The native SFrame transforms alive, once releases on helper threads are done."""
    alive, _ = settled_alive()
    return alive['SFrameTransform']


async def stop_the_errors(decryptor: webrtc.RTCRtpSFrameDecryptor) -> None:
    await decryptor.add_decryption_key(KEY, 1)


@pytest.mark.asyncio
async def test_closing_releases_transforms() -> None:
    baseline = alive_transforms()

    async def session() -> None:
        caller = webrtc.RTCPeerConnection()
        callee = webrtc.RTCPeerConnection()
        encryptor, decryptor = sframe_pair()
        await encryptor.set_encryption_key(KEY, 1)
        await decryptor.add_decryption_key(OTHER_KEY, 1)
        errors = Errors(decryptor)

        await encrypted_call(caller, callee, 'video', encryptor=encryptor, receiver_transform=decryptor)
        await errors.wait()
        await stop_the_errors(decryptor)
        stream = webrtc.SFrameDecryptorStream(webrtc.SFrameTransformOptions('AES_128_GCM_SHA256_128'))
        Errors(stream)
        caller.close()
        callee.close()

    await session()
    await wait_progressing(
        lambda: -wrtc._alive()['SFrameTransform'],
        lambda: released_to(baseline),
        'the transforms released',
        stall=TIMEOUT,
    )
