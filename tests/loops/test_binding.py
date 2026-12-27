#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The loop an object is bound to, and the one that takes it over once that loop closed."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

import pytest

import webrtc
import wrtc
from tests.helpers.isolation import isolated
from tests.helpers.timing import seconds
from tests.helpers.waiting import called
from tests.loops.sweeps import closed_loops_unswept, make_state_ahead_of_binding
from webrtc.runtime import loops
from webrtc.runtime.loops import LoopState

if TYPE_CHECKING:
    from collections.abc import Generator

TIMEOUT = seconds(5)


def _connection_handled_on(loop: asyncio.AbstractEventLoop) -> tuple[LoopState, webrtc.RTCPeerConnection]:
    def bind() -> tuple[LoopState, webrtc.RTCPeerConnection]:
        pc = webrtc.RTCPeerConnection()
        pc.on('negotiationneeded', lambda _event: None)
        return LoopState.of(asyncio.get_running_loop()), pc

    return loop.run_until_complete(called(bind))


def test_a_handler_binds_an_object_anew_once_its_loop_is_closed() -> None:
    first = asyncio.new_event_loop()
    released, pc = _connection_handled_on(first)

    def handle_elsewhere() -> None:
        with pytest.raises(webrtc.InvalidStateError, match='belongs to the event loop that used it first'):
            pc.on('icecandidate', lambda _event: None)
        assert pc._state() is released
        first.close()
        released.release()
        assert pc._state() is None

        pc.on('icecandidate', lambda _event: None)
        state = LoopState.of(asyncio.get_running_loop())
        assert pc._state() is state
        assert state.kept.objects() == [pc]
        pc.close()
        assert state.kept.objects() == []

    asyncio.run(called(handle_elsewhere))


LOOPS_CLOSED_MEANWHILE = 10


@contextlib.contextmanager
def _other_loops_binding_first_and_closing(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    bind = wrtc.RTCPeerConnection._bind
    closed_loops: list[asyncio.AbstractEventLoop] = []

    def bind_after_another_loop(native: wrtc.RTCPeerConnection, mailbox: wrtc.Mailbox) -> bool:
        if len(closed_loops) == LOOPS_CLOSED_MEANWHILE:
            return bind(native, mailbox)
        other = asyncio.new_event_loop()
        assert bind(native, LoopState.of(other).mailbox)
        assert not bind(native, mailbox)
        other.close()
        closed_loops.append(other)
        return False

    with monkeypatch.context() as patched:
        patched.setattr(wrtc.RTCPeerConnection, '_bind', bind_after_another_loop)
        yield
    assert len(closed_loops) == LOOPS_CLOSED_MEANWHILE


@pytest.mark.parametrize('handled', ['connection', 'channel'])
def test_a_handler_is_accepted_only_on_an_object_bound_to_its_loop(
    monkeypatch: pytest.MonkeyPatch, handled: str
) -> None:
    """However many loops take the object and close meanwhile; a channel never joins a loop without its connection."""
    pc = webrtc.RTCPeerConnection()
    channel = pc.create_data_channel('loops')

    async def handle() -> None:
        running = asyncio.get_running_loop()
        fired = asyncio.Event()
        with _other_loops_binding_first_and_closing(monkeypatch):
            if handled == 'connection':
                pc.on('signalingstatechange', lambda _event: fired.set())
            else:
                channel.on('close', lambda _event: fired.set())
        assert pc._loop() is running

        if handled == 'connection':
            await pc.set_local_description()
        else:
            assert channel._loop() is running
            channel.close()
        await asyncio.wait_for(fired.wait(), TIMEOUT)
        pc.close()

    asyncio.run(handle())


@isolated
def test_a_handler_is_refused_at_exit() -> None:
    """Every state is released then, so there is no loop to bind the object to."""
    pc = webrtc.RTCPeerConnection()

    def handle_at_exit() -> None:
        loops._release_every_state_at_exit()
        with pytest.raises(webrtc.InvalidStateError, match='exiting'):
            pc.on('track', print)
        assert pc.listeners('track') == []

    asyncio.run(called(handle_at_exit))


def test_release_of_another_loop_keeps_the_binding() -> None:
    """One that failed to register a handler."""
    first = asyncio.new_event_loop()
    bound, pc = _connection_handled_on(first)

    def handle_elsewhere() -> LoopState:
        with pytest.raises(webrtc.InvalidStateError):
            pc.on('icecandidate', lambda _event: None)
        assert pc._state() is bound
        return LoopState.of(asyncio.get_running_loop())

    elsewhere = asyncio.run(called(handle_elsewhere))
    elsewhere.release()

    assert pc._state() is bound
    assert pc.event_names() == {'negotiationneeded'}
    assert bound.kept.objects() == [pc]

    first.run_until_complete(called(pc.close))

    assert bound.kept.objects() == []
    first.close()


def test_a_pending_operation_binds_a_connection_bound_to_no_loop() -> None:
    """A connection made outside a loop is bound by its first operation."""
    pc = webrtc.RTCPeerConnection()
    assert pc._state() is None

    async def operate() -> None:
        state = LoopState.of(asyncio.get_running_loop())
        first = asyncio.Event()
        release = asyncio.Event()

        async def hold() -> None:
            async with pc._operation():
                first.set()
                await release.wait()

        async def wait() -> None:
            async with pc._operation():
                pass

        held = asyncio.ensure_future(hold())
        await asyncio.wait_for(first.wait(), TIMEOUT)
        assert pc._state() is state
        assert state.kept.objects() == [pc]

        waiting_in_the_chain = asyncio.ensure_future(wait())
        await asyncio.sleep(0)
        assert state.kept.objects() == [pc]

        release.set()
        await asyncio.wait_for(asyncio.gather(held, waiting_in_the_chain), TIMEOUT)

    try:
        asyncio.run(operate())
    finally:
        pc.close()


def test_handlers_bind_an_object_bound_to_a_closed_loop_not_swept_yet() -> None:
    """A handler on another loop binds an object whose loop closed but isn't swept yet."""
    pc = webrtc.RTCPeerConnection()

    def register() -> None:
        pc.on('negotiationneeded', lambda _event: None)

    def register_elsewhere() -> None:
        pc.on('icecandidate', lambda _event: None)
        state = LoopState.of(asyncio.get_running_loop())
        assert pc._state() is state
        assert state.kept.objects() == [pc]

    elsewhere = asyncio.new_event_loop()
    make_state_ahead_of_binding(elsewhere)
    try:
        asyncio.run(called(register))
        with closed_loops_unswept():
            elsewhere.run_until_complete(called(register_elsewhere))
    finally:
        elsewhere.close()
        pc.close()


def test_an_operation_binds_a_connection_whose_loop_closed_unswept() -> None:
    first, second = asyncio.new_event_loop(), asyncio.new_event_loop()
    pc = webrtc.RTCPeerConnection()
    first.run_until_complete(called(lambda: pc.on('negotiationneeded', lambda _event: None)))
    make_state_ahead_of_binding(second)
    try:
        with closed_loops_unswept():
            first.close()
            second.run_until_complete(pc.create_offer())
            assert pc._state() is LoopState.of(second)
    finally:
        pc.close()
        second.close()


def test_lookup_of_a_closed_binding_releases_it() -> None:
    first = asyncio.new_event_loop()
    state, pc = _connection_handled_on(first)
    assert pc._state() is state
    with closed_loops_unswept():
        first.close()
        assert pc._state() is None

    assert pc.event_names() == set()
    assert state.kept.objects() == []
    pc.close()
