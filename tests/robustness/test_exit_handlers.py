#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""An exit handler registered before the library is imported, so it runs after the library's own ones."""

from __future__ import annotations

import asyncio
import atexit
import gc
import importlib
import os
import signal
import sys
import threading
from typing import TYPE_CHECKING, Callable

import pytest

from tests.helpers.forking import allow_fork_with_threads, forks
from tests.helpers.isolation import isolated
from tests.helpers.timing import seconds

if TYPE_CHECKING:
    from collections.abc import Awaitable

_kept_until_finalization: list[object] = []


def _exit_with_failure(reason: str) -> None:
    sys.stderr.write(f'{reason}\n')
    sys.stderr.flush()
    # cpython: an error of an exit handler doesn't change the exit code
    os._exit(1)


async def _settles(operation: Callable[[], Awaitable[object]]) -> bool:
    import webrtc

    try:
        await asyncio.wait_for(operation(), seconds(20))
    except asyncio.TimeoutError:
        return False
    except webrtc.InvalidStateError:
        pass
    return True


async def _operations_settle() -> bool:
    import webrtc

    pc = webrtc.RTCPeerConnection()
    pc.add_transceiver('audio')
    return await _settles(pc.get_stats) and await _settles(pc.create_offer)


def _await_operations() -> None:
    settled = False
    try:
        settled = asyncio.run(_operations_settle())
    finally:
        if not settled:
            _exit_with_failure('an operation at exit failed or hung')


@isolated
def test_operations_awaited_at_exit_settle() -> None:
    """Operations awaited by an exit handler settle rather than hang."""
    assert 'webrtc' not in sys.modules
    atexit.register(_await_operations)
    importlib.import_module('webrtc')


def _change_activity_while_a_thread_is_parked_in_a_release() -> None:
    import webrtc
    import wrtc
    from webrtc.runtime import loops

    def visit_the_state_of_every_loop() -> None:
        pc = webrtc.RTCPeerConnection()
        pc.close()

    loop = asyncio.new_event_loop()
    state_unknown_to_the_exit_of_the_library = loops.LoopState.of(loop)
    loop.close()

    wrtc._testing.park('gil.exit')
    threading.Thread(target=state_unknown_to_the_exit_of_the_library.release, daemon=True).start()
    parked = wrtc._testing.parked('gil.exit', seconds(10))
    visit_the_state_of_every_loop()

    if not parked:
        _exit_with_failure('the releasing thread never parked')


@pytest.mark.skipif(sys.version_info >= (3, 14), reason='from 3.14 on, a thread entering Python at exit ends there')
@isolated(timeout=seconds(30))
def test_a_thread_stuck_in_a_release_at_exit_does_not_hang_later_handlers() -> None:
    """A thread stuck in a release at exit doesn't hang a later handler, which visits the states of all loops."""
    assert 'webrtc' not in sys.modules
    atexit.register(_change_activity_while_a_thread_is_parked_in_a_release)
    importlib.import_module('webrtc')


@isolated(timeout=seconds(30))
def test_a_collection_at_exit_doesnt_park_its_thread() -> None:
    """A daemon thread that collects under a lock at exit lets go of it, as logging.shutdown() needs."""
    exiting, collected = threading.Event(), threading.Event()

    def collect_at_exit() -> None:
        exiting.wait()
        gc.collect()
        collected.set()

    def finish_after_the_library() -> None:
        exiting.set()
        if not collected.wait(seconds(10)):
            _exit_with_failure('the collection at exit never ended')

    assert 'webrtc' not in sys.modules
    atexit.register(finish_after_the_library)
    loops = importlib.import_module('webrtc.runtime.loops')
    loop = asyncio.new_event_loop()
    state_a_collection_releases: object = loops.LoopState.of(loop)
    _kept_until_finalization.append(state_a_collection_releases)
    loop.close()

    threading.Thread(target=collect_at_exit, daemon=True).start()


def _end_if_it_hangs() -> None:
    _ = signal.alarm(20)


def _collect_before_the_hooks_of_the_library() -> None:
    _end_if_it_hangs()
    gc.collect()


@forks
@isolated(timeout=seconds(60))
def test_a_collection_right_after_a_fork_does_not_hang() -> None:
    """A collection right after the fork doesn't wait for a lock a thread of the parent held."""
    allow_fork_with_threads()
    assert 'webrtc' not in sys.modules
    os.register_at_fork(after_in_child=_collect_before_the_hooks_of_the_library)
    loops = importlib.import_module('webrtc.runtime.loops')
    locked, forked = threading.Event(), threading.Event()

    def hold_the_lock() -> None:
        with loops._states_lock:
            locked.set()
            forked.wait()

    # race: a collection of the parent would wait for the lock the thread holds
    gc.disable()
    thread = threading.Thread(target=hold_the_lock)
    thread.start()
    locked.wait()
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    forked.set()
    thread.join()

    assert os.waitpid(pid, 0)[1] == 0


async def _completes_a_native_call() -> bool:
    import wrtc
    from webrtc.runtime import native_calls

    call = native_calls.call_native(lambda mailbox, token: wrtc._testing.complete(mailbox, token, 1))
    return await asyncio.wait_for(call, seconds(5)) == 1


def _fork_on_another_thread() -> None:
    from tests.helpers.process import exit_code_within

    pids: list[int] = []

    def fork() -> None:
        pid = os.fork()
        if pid == 0:
            status = 1
            try:
                status = 0 if asyncio.run(_completes_a_native_call()) else 2
            finally:
                os._exit(status)
        pids.append(pid)

    thread = threading.Thread(target=fork, daemon=True)
    thread.start()
    thread.join()
    if exit_code_within(pids[0], seconds(10)) != 0:
        _exit_with_failure('the child forked at exit failed or hung')


@forks
@isolated(timeout=seconds(30))
def test_child_forked_by_another_thread_at_exit_calls_the_library() -> None:
    """The exit is of a thread the child doesn't have, so its native calls complete."""
    allow_fork_with_threads()
    assert 'webrtc' not in sys.modules
    atexit.register(_fork_on_another_thread)
    importlib.import_module('webrtc')
    if importlib.import_module('wrtc')._thread_sanitized:
        atexit.unregister(_fork_on_another_thread)
        pytest.skip('a thread started after a fork ends the child under ThreadSanitizer')
