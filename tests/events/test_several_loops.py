#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Events of objects used from more than one event loop."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from typing import TYPE_CHECKING, Callable, Literal, cast

import pytest

import webrtc
from tests.helpers.negotiation import connect
from tests.helpers.timing import seconds
from tests.helpers.waiting import called, wait_for_event, wait_until

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator


class _ObjectsOfTheFirstLoop:
    caller: webrtc.RTCPeerConnection
    callee: webrtc.RTCPeerConnection
    channel: webrtc.RTCDataChannel


def test_objects_used_from_another_loop_see_their_events() -> None:
    """Once its first loop is closed, an object is updated on the loop of its handlers."""
    objects = _ObjectsOfTheFirstLoop()

    async def first() -> None:
        caller = webrtc.RTCPeerConnection()
        callee = webrtc.RTCPeerConnection()
        channel = caller.create_data_channel('loops')
        opened = wait_for_event(channel, 'open')
        await connect(caller, callee)
        await opened
        objects.caller = caller
        objects.callee = callee
        objects.channel = channel

    async def second() -> None:
        channel = objects.channel
        closed = wait_for_event(channel, 'close')
        objects.callee.close()
        await closed

        assert channel.ready_state == webrtc.RTCDataChannelState.closed
        objects.caller.close()

    asyncio.run(first())
    asyncio.run(second())


@contextlib.contextmanager
def _loop_in_a_thread() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        yield loop
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(seconds(5))
        loop.close()


def _called_on(loop: asyncio.AbstractEventLoop, call: Callable[[], object]) -> object:
    return asyncio.run_coroutine_threadsafe(called(call), loop).result(seconds(5))


@pytest.mark.parametrize('register', ['on', 'once'])
def test_a_handler_from_a_second_loop_raises(register: Literal['on', 'once']) -> None:
    """The handlers of the first loop keep getting their events."""
    seen: list[asyncio.AbstractEventLoop] = []

    def record(_event: webrtc.Event) -> None:
        seen.append(asyncio.get_running_loop())

    async def main() -> asyncio.AbstractEventLoop:
        caller = webrtc.RTCPeerConnection()
        callee = webrtc.RTCPeerConnection()
        channel = caller.create_data_channel('loops')
        opened = wait_for_event(channel, 'open')
        channel.on('close', record)
        with pytest.raises(webrtc.InvalidStateError, match='RTCDataChannel belongs to the event loop'):
            _ = _called_on(other, lambda: getattr(channel, register)('open', record))
        assert record not in channel.listeners('open')

        await connect(caller, callee)
        await opened
        callee.close()
        await wait_until(lambda: len(seen) > 0, 'the close event')
        caller.close()
        return asyncio.get_running_loop()

    with _loop_in_a_thread() as other:
        main_loop = asyncio.run(main())

    assert seen == [main_loop]


def test_send_off_and_close_work_from_a_second_loop() -> None:
    """They're callable from any thread, unlike the calls whose results or events need a loop."""

    async def main() -> None:
        caller = webrtc.RTCPeerConnection()
        callee = webrtc.RTCPeerConnection()
        channel = caller.create_data_channel('loops')
        opened = wait_for_event(channel, 'open')
        received: asyncio.Future[object] = asyncio.get_running_loop().create_future()

        def on_datachannel(event: webrtc.RTCDataChannelEvent) -> None:
            _ = event.channel.on('message', lambda message: received.set_result(message.data))

        _ = callee.on('datachannel', on_datachannel)
        await connect(caller, callee)
        await opened

        _ = _called_on(other, lambda: channel.send('from another loop'))
        assert await asyncio.wait_for(received, seconds(5)) == 'from another loop'

        _ = channel.on('close', print)
        _ = _called_on(other, lambda: channel.off('close', print))
        assert channel.listeners('close') == []

        _ = _called_on(other, caller.close)
        assert caller.signaling_state == webrtc.RTCSignalingState.closed
        callee.close()

    with _loop_in_a_thread() as other:
        asyncio.run(main())


def test_an_object_read_on_a_second_loop_joins_the_loop_of_its_connection() -> None:
    """A track made before any loop used the connection isn't taken by the loop that reads it first."""
    pc = webrtc.RTCPeerConnection()
    receiver = pc.add_transceiver(webrtc.MediaType.audio).receiver

    def read_on_the_second_loop() -> None:
        _ = pc.on('track', print)

        track = cast('webrtc.MediaStreamTrack', _called_on(other, lambda: receiver.track))

        assert track._loop() is asyncio.get_running_loop()
        _ = track.on('ended', print)
        assert track.listeners('ended') == [print]
        pc.close()

    with _loop_in_a_thread() as other:
        asyncio.run(called(read_on_the_second_loop))


def _offer_and_count_the_signaling_changes(pc: webrtc.RTCPeerConnection, *, rollback: bool) -> int:
    async def negotiate() -> int:
        fired: list[webrtc.Event] = []
        pc.on('signalingstatechange', fired.append)
        await pc.set_local_description(webrtc.RTCSessionDescriptionInit('rollback') if rollback else None)
        await wait_until(lambda: len(fired) > 0, 'the signaling change')
        return len(fired)

    return asyncio.run(negotiate())


def test_an_object_of_a_module_works_in_one_asyncio_run_after_another() -> None:
    """Made outside a loop, as at the top level of a module; the handlers go with the loop of their run."""
    pc = webrtc.RTCPeerConnection()

    assert _offer_and_count_the_signaling_changes(pc, rollback=False) == 1
    assert _offer_and_count_the_signaling_changes(pc, rollback=True) == 1

    pc.close()


@pytest.fixture(scope='module')
def connection_of_several_tests() -> Iterator[webrtc.RTCPeerConnection]:
    pc = webrtc.RTCPeerConnection()
    yield pc
    pc.close()


@pytest.mark.parametrize('_loop', ['first', 'second'])
@pytest.mark.asyncio
async def test_an_object_shared_by_tests_works_on_the_loop_of_each(
    connection_of_several_tests: webrtc.RTCPeerConnection, _loop: str
) -> None:
    """Each leaves the connection as it was, so that they pass alone and in different processes of xdist too."""
    pc = connection_of_several_tests

    for description in (None, webrtc.RTCSessionDescriptionInit('rollback')):
        changed = wait_for_event(pc, 'signalingstatechange')
        await pc.set_local_description(description)
        _ = await changed

    assert pc._loop() is asyncio.get_running_loop()
