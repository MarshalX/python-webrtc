#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Free-threaded use: a loop per thread over shared objects."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import gc
import sys
import threading
import time
from typing import TYPE_CHECKING, Callable, cast

import pytest

import webrtc
from tests.helpers.native_objects import settled_alive
from tests.helpers.negotiation import connect
from tests.helpers.timing import seconds
from tests.helpers.waiting import NamedEvents, wait_for_event

if TYPE_CHECKING:
    from collections.abc import Generator

GIL_ENABLED: bool = getattr(sys, '_is_gil_enabled', lambda: True)()
pytestmark = pytest.mark.skipif(GIL_ENABLED, reason='the GIL is enabled: needs a free-threaded build')

THREADS = 8
CONNECTIONS = 20
ROUNDS = 300
DEADLOCK_TIMEOUT = seconds(60)
SHORTEST_PAUSE_BETWEEN_COLLECTIONS = 0.01


@contextlib.contextmanager
def collecting() -> Generator[None, None, None]:
    """Collects garbage on a thread for the block."""
    stop = threading.Event()

    def collect() -> None:
        while not stop.is_set():
            started = time.monotonic()
            gc.collect()
            took = time.monotonic() - started

            pause_leaving_half_of_the_time_to_others = max(SHORTEST_PAUSE_BETWEEN_COLLECTIONS, took)
            time.sleep(pause_leaving_half_of_the_time_to_others)

    thread = threading.Thread(target=collect, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(DEADLOCK_TIMEOUT)
        assert not thread.is_alive(), 'the collecting thread is stuck'


def run_threads(*targets: Callable[[], object]) -> None:
    """Runs targets on threads with gc running; re-raises the first error."""
    with collecting(), concurrent.futures.ThreadPoolExecutor(len(targets)) as pool:
        runs = [pool.submit(target) for target in targets]
        for run in runs:
            _ = run.result(DEADLOCK_TIMEOUT)


async def connected_pair() -> None:
    """Connect, message, close."""
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    channel = caller.create_data_channel('free-threading')
    received: asyncio.Future[object] = asyncio.get_running_loop().create_future()

    def on_datachannel(event: webrtc.RTCDataChannelEvent) -> None:
        event.channel.on('message', lambda message: received.set_result(message.data))

    callee.on('datachannel', on_datachannel)
    opened = wait_for_event(channel, 'open')
    await connect(caller, callee, timeout=DEADLOCK_TIMEOUT)
    await opened

    channel.send('hello')
    assert await asyncio.wait_for(received, DEADLOCK_TIMEOUT) == 'hello'

    caller.close()
    callee.close()


def test_pairs_on_a_loop_per_thread_connect_and_leave_nothing_alive() -> None:
    """Eight concurrent pairs leave nothing alive."""
    baseline = settled_alive()

    run_threads(*(lambda: asyncio.run(connected_pair()) for _ in range(THREADS)))

    assert settled_alive() == baseline


def test_handlers_added_on_two_loops_do_not_outlive_a_close_by_a_third_thread() -> None:
    """Handlers churn on one loop during close; the other loop is refused until the connection is closed."""
    pc = webrtc.RTCPeerConnection()
    events = cast('NamedEvents', pc)
    started = threading.Barrier(3)

    async def register(name: str) -> None:
        def handler(_event: webrtc.Event) -> None:
            pass

        started.wait(DEADLOCK_TIMEOUT)
        for _ in range(ROUNDS):
            with contextlib.suppress(webrtc.InvalidStateError):
                events.on(name, handler)
                registered = name in pc.event_names()
                taken_over_after_the_close = pc.signaling_state == webrtc.RTCSignalingState.closed
                assert registered or taken_over_after_the_close
                events.off(name, handler)
            await asyncio.sleep(0)

    def close() -> None:
        started.wait(DEADLOCK_TIMEOUT)
        pc.close()

    run_threads(
        lambda: asyncio.run(register('connectionstatechange')),
        lambda: asyncio.run(register('negotiationneeded')),
        close,
    )

    assert pc.signaling_state == webrtc.RTCSignalingState.closed
    assert pc.event_names() == set()


def test_offers_end_while_another_thread_closes_their_connections() -> None:
    """Close races pending offers."""
    connections = [webrtc.RTCPeerConnection() for _ in range(CONNECTIONS)]
    started = threading.Barrier(2)

    async def offers() -> None:
        started.wait(DEADLOCK_TIMEOUT)
        for pc in connections:
            offer = asyncio.ensure_future(pc.create_offer())
            _ = await asyncio.wait({offer})
            if not offer.cancelled():
                exception = offer.exception()
                assert exception is None or isinstance(exception, webrtc.InvalidStateError), exception

    def close() -> None:
        started.wait(DEADLOCK_TIMEOUT)
        for pc in connections:
            pc.close()

    run_threads(lambda: asyncio.run(offers()), close)

    assert all(pc.signaling_state == webrtc.RTCSignalingState.closed for pc in connections)
