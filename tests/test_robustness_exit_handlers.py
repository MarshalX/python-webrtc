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
import warnings
from typing import TYPE_CHECKING, Callable

import pytest

from tests.isolation import isolated
from tests.timing import seconds

if TYPE_CHECKING:
    from collections.abc import Awaitable

# kept alive until the interpreter finalizes
_kept: list[object] = []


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
        # an error of an exit handler doesn't change the exit code
        if not settled:
            sys.stderr.write('an operation at exit failed or hung\n')
            sys.stderr.flush()
            os._exit(1)


@isolated
def test_operations_awaited_at_exit_settle() -> None:
    """Operations awaited by an exit handler settle rather than hang."""
    assert 'webrtc' not in sys.modules
    atexit.register(_await_operations)
    importlib.import_module('webrtc')


def _change_activity_while_a_thread_is_parked_in_a_release() -> None:
    import webrtc
    import wrtc
    from webrtc.utils import loops

    # a loop made after the library's exit handler ran, so not released by it
    loop = asyncio.new_event_loop()
    state = loops.LoopState.of(loop)
    loop.close()
    # before 3.14, a thread never returns from a native call once exit starts
    wrtc._testing.park('gil.exit')
    threading.Thread(target=state.release, daemon=True).start()
    parked = wrtc._testing.parked('gil.exit', seconds(10))
    # an activity change visits every other state: it hung on the parked thread's lock
    pc = webrtc.RTCPeerConnection()
    pc.close()
    if not parked:
        sys.stderr.write('the releasing thread never parked\n')
        sys.stderr.flush()
        os._exit(1)


@pytest.mark.skipif(sys.version_info >= (3, 14), reason='from 3.14 on, a thread entering Python at exit ends there')
@isolated(timeout=seconds(30))
def test_activity_changed_at_exit_after_a_state_released_there() -> None:
    """Daemon release at exit doesn't block later handlers."""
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

    def finish() -> None:
        exiting.set()
        if not collected.wait(seconds(10)):
            # an error of an exit handler doesn't change the exit code
            os._exit(1)

    assert 'webrtc' not in sys.modules
    # it runs after the library's own ones
    atexit.register(finish)
    loops = importlib.import_module('webrtc.utils.loops')
    # a closed loop's state, which a collection releases
    loop = asyncio.new_event_loop()
    state: object = loops.LoopState.of(loop)
    _kept.append(state)
    loop.close()

    threading.Thread(target=collect_at_exit, daemon=True).start()


def _collect_in_the_child() -> None:
    # ends a child that hangs
    _ = signal.alarm(20)
    gc.collect()


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='no fork')
@isolated(timeout=seconds(60))
def test_forked_child_collects_before_it_let_go_of_its_parent() -> None:
    """A collection right after the fork doesn't wait for a lock a thread of the parent held."""
    warnings.simplefilter('ignore', DeprecationWarning)  # fork with threads
    assert 'webrtc' not in sys.modules
    # it runs before the library's own hooks
    os.register_at_fork(after_in_child=_collect_in_the_child)
    loops = importlib.import_module('webrtc.utils.loops')
    locked, forked = threading.Event(), threading.Event()

    def hold_the_lock() -> None:
        with loops._states_lock:
            locked.set()
            forked.wait()

    # a collection of the parent would wait for the lock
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
    from webrtc.utils import loops

    call = loops.call_native(lambda mailbox, token: wrtc._testing.complete(mailbox, token, 1))
    return await asyncio.wait_for(call, seconds(5)) == 1


def _fork_on_another_thread() -> None:
    from tests.helpers import exit_code_within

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
        # an error of an exit handler doesn't change the exit code
        os._exit(1)


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='no fork')
@isolated(timeout=seconds(30))
def test_child_forked_by_another_thread_at_exit_calls_the_library() -> None:
    """The exit is of a thread the child doesn't have, so its native calls complete."""
    warnings.simplefilter('ignore', DeprecationWarning)  # fork with threads
    assert 'webrtc' not in sys.modules
    atexit.register(_fork_on_another_thread)
    importlib.import_module('webrtc')
    if importlib.import_module('wrtc')._thread_sanitized:
        atexit.unregister(_fork_on_another_thread)
        pytest.skip('a thread started after a fork ends the child under ThreadSanitizer')
