#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""How a loop is woken: through the pipe of its mailbox, or by the Dispatcher."""

from __future__ import annotations

import asyncio
import errno
import gc
import sys

import pytest

import webrtc
import wrtc
from tests.helpers.timing import seconds
from tests.loops.threads import in_thread
from webrtc.runtime.loops import LoopState

TIMEOUT = seconds(5)


def _ignore_dispatcher_wakes(state: LoopState, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(state, '_schedule_drain', lambda: None)


@pytest.mark.skipif(sys.platform == 'win32', reason='no wake pipe on Windows')
@pytest.mark.skipif(not LoopState.watches_pipe, reason='every loop is woken through the Dispatcher')
def test_a_watching_loop_is_woken_through_its_mailbox_pipe_until_released(monkeypatch: pytest.MonkeyPatch) -> None:
    """After its first drain, a loop is woken without the Dispatcher; a release stops watching the pipe."""

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        state = LoopState.of(loop)
        token, first = state.start()
        in_thread(lambda: wrtc._testing.complete(state.mailbox, token, 1))
        assert await asyncio.wait_for(first, TIMEOUT) == 1
        fd = state._watched_fd
        assert fd is not None

        _ignore_dispatcher_wakes(state, monkeypatch)
        token, second = state.start()
        in_thread(lambda: wrtc._testing.complete(state.mailbox, token, 2))
        assert await asyncio.wait_for(second, TIMEOUT) == 2
        monkeypatch.undo()

        state.release()
        assert state._watched_fd is None
        assert not loop.remove_reader(fd)

    asyncio.run(scenario())


async def _watching() -> LoopState:
    state = LoopState.of(asyncio.get_running_loop())
    token, first = state.start()
    in_thread(lambda: wrtc._testing.complete(state.mailbox, token, 1))
    assert await asyncio.wait_for(first, TIMEOUT) == 1
    assert state._watched_fd is not None
    return state


@pytest.mark.skipif(sys.platform == 'win32', reason='no wake pipe on Windows')
@pytest.mark.skipif(not LoopState.watches_pipe, reason='every loop is woken through the Dispatcher')
def test_a_watching_loop_is_released_by_its_close() -> None:
    """Posts after its close only write to the pipe: the close releases it, not a later collection."""
    enabled = gc.isenabled()
    gc.disable()
    try:
        state = asyncio.run(_watching())
        assert state.mailbox.closed
    finally:
        if enabled:
            gc.enable()


@pytest.mark.skipif(sys.platform == 'win32', reason='no wake pipe on Windows')
@pytest.mark.skipif(not LoopState.watches_pipe, reason='every loop is woken through the Dispatcher')
def test_a_loop_that_stops_watching_stays_bound() -> None:
    """Dropping the pipe's reader from an open loop releases nothing."""

    async def scenario() -> None:
        state = await _watching()
        state._stop_watching()
        assert not state.mailbox.closed

    asyncio.run(scenario())


@pytest.mark.skipif(sys.platform == 'win32', reason='no wake pipe on Windows')
@pytest.mark.skipif(not LoopState.watches_pipe, reason='every loop is woken through the Dispatcher')
def test_a_record_posted_as_a_drain_finishes_wakes_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pipe is emptied before a drain takes records, so a post after its last take isn't swallowed."""

    async def scenario() -> None:
        state = LoopState.of(asyncio.get_running_loop())
        token, first = state.start()
        in_thread(lambda: wrtc._testing.complete(state.mailbox, token, 1))
        assert await asyncio.wait_for(first, TIMEOUT) == 1
        finish = state.finish_drain
        last, posted = state.start()

        def post_once_the_drain_looks_no_more(*, records_left: bool, deferred: int) -> None:
            finish(records_left=records_left, deferred=deferred)
            if not records_left and not posted.done():
                in_thread(lambda: wrtc._testing.complete(state.mailbox, last, 3))

        _ignore_dispatcher_wakes(state, monkeypatch)
        monkeypatch.setattr(state, 'finish_drain', post_once_the_drain_looks_no_more)
        token, second = state.start()
        in_thread(lambda: wrtc._testing.complete(state.mailbox, token, 2))
        assert await asyncio.wait_for(second, TIMEOUT) == 2
        assert await asyncio.wait_for(posted, TIMEOUT) == 3
        monkeypatch.undo()

    asyncio.run(scenario())


def test_a_loop_that_cant_watch_another_fd_still_delivers() -> None:
    """The Dispatcher wakes a loop whose selector is full."""
    loop = asyncio.new_event_loop()

    def full(_fd: int, _callback: object) -> None:
        raise OSError(errno.ENOSPC, 'No space left on device')

    async def stats() -> webrtc.RTCStatsReport:
        pc = webrtc.RTCPeerConnection()
        try:
            _ = await asyncio.wait_for(pc.get_stats(), seconds(5))
            return await asyncio.wait_for(pc.get_stats(), seconds(5))
        finally:
            pc.close()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(loop, 'add_reader', full)
        assert len(loop.run_until_complete(stats())) > 0
    loop.close()
