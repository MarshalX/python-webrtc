#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The interpreter exits while objects are alive and busy: no hang, no crash."""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import functools
import itertools
import os
import sys
import threading
import time
import types
from typing import TYPE_CHECKING, Callable

import pytest

import webrtc
import webrtc.exceptions
import wrtc
from tests.helpers.isolation import isolated
from tests.helpers.negotiation import connect
from tests.helpers.timing import seconds
from tests.helpers.typed import mistyped

if TYPE_CHECKING:
    from collections.abc import Iterator

_kept_until_finalization: list[object] = []


def _start(target: Callable[[], None]) -> None:
    threading.Thread(target=target, daemon=True).start()


async def _keep_busy_objects() -> None:
    stream = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(audio=True, video=True))
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    for track in stream.get_tracks():
        caller.add_track(track, stream)
    channel = caller.create_data_channel('exit')
    await connect(caller, callee)

    def spin() -> None:
        while True:
            _ = caller.connection_state, caller.get_transceivers(), callee.get_receivers()
            with contextlib.suppress(Exception):
                channel.send('busy')

    _start(spin)
    await asyncio.sleep(0.3)
    _kept_until_finalization.extend((caller, callee, channel))


@pytest.mark.parametrize('_attempt', range(5))
@isolated(timeout=seconds(30))
def test_the_exit_does_not_hang_while_objects_are_busy(_attempt: int) -> None:
    """Wrappers released by the last collection must not block on threads hung in the GIL."""
    asyncio.run(_keep_busy_objects())


@pytest.mark.parametrize('_attempt', range(5))
@isolated(timeout=seconds(30))
def test_the_exit_does_not_hang_while_operations_are_pending(_attempt: int) -> None:
    """Completions at exit never run on libwebrtc threads."""
    pc = webrtc.RTCPeerConnection()
    pc.add_transceiver('audio')
    mailbox = wrtc.Mailbox()

    def spin(tokens: Iterator[int]) -> None:
        while True:
            pc._native_obj.getStats(mailbox, next(tokens))
            time.sleep(0)

    for thread in range(4):
        _start(functools.partial(spin, itertools.count(thread, 4)))
    time.sleep(0.3)
    _kept_until_finalization.append(pc)


@isolated(timeout=seconds(30))
def test_the_exit_does_not_wait_for_a_pybind11_lock_of_a_hung_thread() -> None:
    """A free-threaded Python may give a lock to a waiting thread that it never lets run again."""
    pc = webrtc.RTCPeerConnection()
    _kept_until_finalization.append((pc, pc.create_data_channel('exit')))

    atexit._run_exitfuncs()
    _ = atexit.register(wrtc._testing.hold_pybind11_locks)


class _WakesAThreadWhenFinalized:
    def __init__(self, writable: int) -> None:
        self._writable = writable

    def __del__(
        self, write: Callable[[int, bytes], int] = os.write, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        write(self._writable, b'x')
        sleep(0.5)


class _Index:
    def __init__(self, wait: Callable[[], None]) -> None:
        self._wait = wait

    def __index__(self) -> int:
        self._wait()
        return 1


class _Wake:
    def __init__(self, wait: Callable[[], None]) -> None:
        self._wait = wait

    def __call__(self, _mailbox: int) -> None:
        pass

    def __del__(self) -> None:
        self._wait()


def _wait_in_an_argument(wait: Callable[[], None]) -> None:
    wrtc._testing.post(wrtc.Mailbox(), 'event', mistyped(_Index(wait)))


def _wait_in_an_error(wait: Callable[[], None]) -> None:
    def from_native(*_args: object, **_kwargs: object) -> None:
        wait()

    webrtc.exceptions._from_native = mistyped(from_native)
    mailbox = wrtc.Mailbox()
    wrtc._testing.fail(mailbox, 1)
    mailbox.take()


def _wait_in_a_destructor(wait: Callable[[], None]) -> None:
    wrtc._set_wake(_Wake(wait))
    wrtc._set_wake(print)


@pytest.mark.skipif(
    sys.platform != 'linux' or sys.version_info >= (3, 14), reason='Python ends no thread by unwinding it at exit'
)
@pytest.mark.parametrize('call', [_wait_in_an_argument, _wait_in_an_error, _wait_in_a_destructor])
@isolated(timeout=seconds(30))
def test_the_exit_does_not_crash_while_native_code_waits_for_python(call: Callable[[Callable[[], None]], None]) -> None:
    """Python unwinds the thread that comes back to it, which must not run the native frames."""
    readable, writable = os.pipe()
    waiting = threading.Event()

    def wait() -> None:
        waiting.set()
        os.read(readable, 1)

    _start(functools.partial(call, wait))
    assert waiting.wait(seconds(10))

    # cpython: the frames of the waiting thread keep this module alive, so another one is finalized with the object
    finalized = types.ModuleType('finalized')
    vars(finalized)['last'] = _WakesAThreadWhenFinalized(writable)
    sys.modules['finalized'] = finalized
