#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Handlers of events: on, once and off, and calling them."""

from __future__ import annotations

import asyncio
import gc

import pytest

import webrtc
from tests.helpers.timing import seconds
from tests.helpers.waiting import called, delivered, report_first_exception, wait_for_event, wait_until
from tests.loops.sweeps import closed_loops_unswept, make_state_ahead_of_binding

TIMEOUT = seconds(5)


@pytest.mark.asyncio
async def test_decorated_and_once_handlers_are_called_but_no_removed_ones(pc: webrtc.RTCPeerConnection) -> None:
    """Handlers registered with the decorator and once are called, a handler removed with off isn't."""
    calls: list[tuple[object, ...]] = []

    @pc.on('negotiationneeded')
    def decorated(event: webrtc.Event) -> None:
        calls.append(('decorated', event.type, event.target is pc))

    def once(event: webrtc.Event) -> None:
        calls.append(('once', event.type))

    def removed(_event: webrtc.Event) -> None:
        calls.append(('removed',))

    pc.once('negotiationneeded', once)
    pc.on('negotiationneeded', removed)
    pc.off('negotiationneeded', removed)

    pc.add_transceiver(webrtc.MediaType.audio)
    await wait_for_event(pc, 'negotiationneeded')

    assert ('decorated', 'negotiationneeded', True) in calls
    assert ('once', 'negotiationneeded') in calls
    assert ('removed',) not in calls


@pytest.mark.asyncio
async def test_async_handlers_run_as_tasks(pc: webrtc.RTCPeerConnection) -> None:
    """A coroutine function handler is run as a task on the loop."""
    done = asyncio.get_running_loop().create_future()

    @pc.on('negotiationneeded')
    async def handler(event: webrtc.Event) -> None:
        await asyncio.sleep(0)
        if not done.done():
            done.set_result(event.type)

    pc.create_data_channel('events')

    assert await asyncio.wait_for(done, TIMEOUT) == 'negotiationneeded'


@pytest.mark.asyncio
async def test_handlers_are_listed_without_duplicates_until_removed(pc: webrtc.RTCPeerConnection) -> None:
    """Handlers are listed without duplicates, and removed."""

    def first(_event: webrtc.Event) -> None: ...

    def second(_event: webrtc.Event) -> None: ...

    def on_track(_event: webrtc.RTCTrackEvent) -> None: ...

    assert pc.event_names() == set()
    assert pc.listeners('negotiationneeded') == []

    _ = pc.on('negotiationneeded', first)
    _ = pc.once('negotiationneeded', second)
    _ = pc.on('negotiationneeded', first)
    _ = pc.on('track', on_track)
    assert pc.listeners('negotiationneeded') == [first, second]
    assert pc.event_names() == {'negotiationneeded', 'track'}

    pc.add_transceiver(webrtc.MediaType.audio)
    _ = await wait_for_event(pc, 'negotiationneeded')
    assert pc.listeners('negotiationneeded') == [first]

    _ = pc.on('negotiationneeded', second)
    pc.remove_listener('negotiationneeded', first)
    assert pc.listeners('negotiationneeded') == [second]
    pc.remove_all_listeners('negotiationneeded')
    assert pc.event_names() == {'track'}

    _ = pc.on('negotiationneeded', first)
    pc.off()
    assert pc.event_names() == set()
    assert pc.listeners('track') == []

    _ = pc.on('negotiationneeded', first)
    pc.remove_all_listeners()
    assert pc.event_names() == set()


@pytest.mark.asyncio
async def test_off_of_an_event_without_handlers_does_nothing(pc: webrtc.RTCPeerConnection) -> None:
    """It leaves the handlers of the other events."""
    fired: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    def first(event: webrtc.Event) -> None:
        if not fired.done():
            fired.set_result(event.type)

    _ = pc.on('negotiationneeded', first)

    pc.off('track', first)
    pc.remove_listener('track', first)

    assert pc.event_names() == {'negotiationneeded'}
    pc.add_transceiver(webrtc.MediaType.audio)
    assert await asyncio.wait_for(fired, TIMEOUT) == 'negotiationneeded'


def test_off_before_any_handler_does_nothing(pc: webrtc.RTCPeerConnection) -> None:
    pc.off()
    pc.off('track')

    assert pc.event_names() == set()


@pytest.mark.asyncio
async def test_off_everything_stops_delivery(pc: webrtc.RTCPeerConnection) -> None:
    """off() removes every handler."""
    calls: list[str] = []
    _ = pc.on('negotiationneeded', lambda event: calls.append(event.type))
    _ = pc.on('signalingstatechange', lambda event: calls.append(event.type))

    pc.off()
    pc.add_transceiver(webrtc.MediaType.audio)
    await pc.set_local_description(await pc.create_offer())
    await delivered()

    assert calls == []


def test_event_names_come_from_the_literal() -> None:
    """Event names come from the Literal parameter."""
    assert webrtc.MediaStream._events == ('addtrack', 'removetrack')
    assert set(webrtc.RTCPeerConnection._events) == {
        'negotiationneeded',
        'signalingstatechange',
        'iceconnectionstatechange',
        'icegatheringstatechange',
        'connectionstatechange',
        'icecandidate',
        'icecandidateerror',
        'track',
        'datachannel',
    }
    assert webrtc.MediaStreamTrackProcessor._events == ()


@pytest.mark.parametrize('method', ['listeners', 'remove_all_listeners', 'off'])
def test_removing_a_handler_of_an_unknown_event_is_an_error(pc: webrtc.RTCPeerConnection, method: str) -> None:
    """Unknown events are rejected."""
    with pytest.raises(ValueError, match="no event 'nosuchevent'"):
        getattr(pc, method)('nosuchevent')


def test_a_handler_of_an_unknown_event_is_an_error(pc: webrtc.RTCPeerConnection) -> None:
    """Registering a handler of an event the object doesn't have is a ValueError."""
    with pytest.raises(ValueError, match="no event 'nosuchevent'"):
        pc.on('nosuchevent', lambda _: None)  # pyrefly: ignore[no-matching-overload, implicit-any-lambda]


def test_handlers_need_a_running_loop(pc: webrtc.RTCPeerConnection) -> None:
    """Handlers are called on the loop they were registered from, so registering needs a running loop."""
    with pytest.raises(RuntimeError):
        pc.on('track', lambda _: None)


@pytest.mark.asyncio
async def test_off_from_a_handler_stops_the_delivery(pc: webrtc.RTCPeerConnection) -> None:
    """Removing all handlers mid-dispatch stops delivery."""
    calls: list[str] = []

    def first(_event: webrtc.Event) -> None:
        calls.append('first')
        pc.off()

    def second(_event: webrtc.Event) -> None:
        calls.append('second')

    pc.on('negotiationneeded', first)
    pc.on('negotiationneeded', second)
    pc.on('signalingstatechange', lambda event: calls.append(event.type))

    pc.add_transceiver(webrtc.MediaType.audio)
    await wait_until(lambda: len(calls) > 0, 'the first handler')
    await pc.set_local_description()
    await delivered()

    assert calls == ['first']
    assert pc.event_names() == set()


@pytest.mark.asyncio
async def test_async_handler_exception_goes_to_the_loop(pc: webrtc.RTCPeerConnection) -> None:
    """An async handler's exception reaches the loop's exception handler."""
    loop = asyncio.get_running_loop()
    reported: asyncio.Future[dict[str, object]] = loop.create_future()
    report_first_exception(reported)
    try:

        @pc.on('negotiationneeded')
        async def handler(_event: webrtc.Event) -> None:
            await asyncio.sleep(0)
            msg = 'handler'
            raise ValueError(msg)

        pc.create_data_channel('events')
        context = await asyncio.wait_for(reported, TIMEOUT)

        assert context['message'] == "Exception in 'negotiationneeded' event handler"
        assert isinstance(context['exception'], ValueError)
        assert isinstance(context['event'], webrtc.Event)
    finally:
        loop.set_exception_handler(None)


@pytest.mark.asyncio
async def test_handler_removed_during_dispatch_is_skipped(pc: webrtc.RTCPeerConnection) -> None:
    """A handler removed mid-dispatch is skipped."""
    calls: list[str] = []

    def first(_event: webrtc.Event) -> None:
        calls.append('first')
        pc.off('negotiationneeded', second)

    def second(_event: webrtc.Event) -> None:
        calls.append('second')

    pc.on('negotiationneeded', first)
    pc.on('negotiationneeded', second)
    negotiation = wait_for_event(pc, 'negotiationneeded')

    _ = pc.add_transceiver(webrtc.MediaType.audio)
    _ = await negotiation
    await delivered()

    assert calls == ['first']


class _HandlerCollectingWhenCompared:
    def __call__(self, _event: webrtc.Event) -> None:
        pass

    def __eq__(self, other: object) -> bool:
        gc.collect()
        return self is other

    __hash__ = object.__hash__


def _from_a_closed_loop(_event: webrtc.Event) -> None:
    pass


def test_no_handler_is_lost_while_the_collector_releases_a_loop() -> None:
    """GC release under on()/off() loses no update."""
    pc = webrtc.RTCPeerConnection()
    loop = asyncio.new_event_loop()
    make_state_ahead_of_binding(loop)

    def register() -> None:
        pc.on('connectionstatechange', _from_a_closed_loop)

    def update_while_comparing_releases_the_closed_loop() -> None:
        handler = _HandlerCollectingWhenCompared()
        pc.on('connectionstatechange', handler)
        assert pc.listeners('connectionstatechange') == [handler]
        pc.off('connectionstatechange', handler)
        assert pc.listeners('connectionstatechange') == []

    try:
        asyncio.run(called(register))
        with closed_loops_unswept():
            loop.run_until_complete(called(update_while_comparing_releases_the_closed_loop))
    finally:
        loop.close()
        pc.close()
