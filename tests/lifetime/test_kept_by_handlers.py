#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""What event handlers keep alive, and until when."""

from __future__ import annotations

import asyncio
import inspect
import weakref
from typing import TYPE_CHECKING

import pytest

import webrtc
from tests.helpers.dispatcher import wait_for_dispatcher_collections
from tests.helpers.native_objects import collect
from tests.helpers.timing import seconds
from tests.helpers.waiting import delivered, wait_until
from tests.lifetime.alive_objects import alive_factories, released

if TYPE_CHECKING:
    from collections.abc import Callable


pytestmark = pytest.mark.usefixtures('collected')


def connection_with_a_handler_referencing_it(delivered: asyncio.Future[None]) -> weakref.ref[webrtc.RTCPeerConnection]:
    pc = webrtc.RTCPeerConnection()

    @pc.on('negotiationneeded')
    def on_negotiation(_event: webrtc.Event) -> None:
        pc.get_transceivers()
        if not delivered.done():
            delivered.set_result(None)

    pc.add_transceiver(webrtc.MediaType.audio)
    return weakref.ref(pc)


@pytest.mark.unclosed
@pytest.mark.parametrize('closed', [True, False])
def test_handlers_referencing_their_connection_keep_it_until_close_or_loop_release(*, closed: bool) -> None:
    """Self-referencing handler keeps the connection until close."""
    baseline = alive_factories()

    async def scenario() -> weakref.ref[webrtc.RTCPeerConnection]:
        delivered = asyncio.get_running_loop().create_future()
        ref = connection_with_a_handler_referencing_it(delivered)
        await asyncio.wait_for(delivered, seconds(5))
        collect()
        pc = ref()
        assert pc is not None

        if closed:
            pc.close()
            del pc
            collect()
            assert ref() is None
        return ref

    ref = asyncio.run(scenario())
    collect()

    assert ref() is None
    assert alive_factories() == baseline


def generators_with_ended_handlers() -> tuple[weakref.ref[object], ...]:
    audio = webrtc.MediaStreamTrackGenerator('audio')
    video = webrtc.VideoTrackGenerator()
    audio.on('ended', lambda _: audio.kind)
    video.track.on('ended', lambda _: video.track)
    return weakref.ref(audio), weakref.ref(video), weakref.ref(video.track)


def stop_tracks(refs: list[weakref.ref[object]]) -> None:
    for ref in refs:
        track = ref()
        if isinstance(track, webrtc.MediaStreamTrack):
            track.stop()


@pytest.mark.parametrize('stopped', [True, False])
def test_generators_are_collected_once_stopped_or_their_loop_closes(*, stopped: bool) -> None:
    """Live track with ended handler kept until stop."""
    baseline = alive_factories()

    async def scenario() -> list[weakref.ref[object]]:
        refs = [ref for _ in range(10) for ref in generators_with_ended_handlers()]
        await delivered()
        collect()
        assert all(ref() is not None for ref in refs)

        if stopped:
            stop_tracks(refs)
            collect()
            assert [ref for ref in refs if ref() is not None] == []
        return refs

    refs = asyncio.run(scenario())
    wait_for_dispatcher_collections()
    collect()

    assert [ref for ref in refs if ref() is not None] == []
    assert alive_factories() == baseline


async def processor_with_handler_on_its_track() -> webrtc.MediaStreamTrackProcessor:
    track = (await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(video=True))).get_tracks()[0]
    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track))
    track.on('ended', lambda _: processor.readable)
    track.stop()
    return processor


async def stream_with_handler_on_its_track() -> webrtc.MediaStream:
    stream = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(audio=True))
    track = stream.get_tracks()[0]
    track.on('ended', lambda _: stream.id)
    track.stop()
    return stream


def processor_of_generator_with_handler() -> webrtc.MediaStreamTrackProcessor:
    generator = webrtc.MediaStreamTrackGenerator('video')
    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(generator))
    generator.on('ended', lambda _: processor.readable)
    generator.stop()
    return processor


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'create',
    [processor_with_handler_on_its_track, stream_with_handler_on_its_track, processor_of_generator_with_handler],
)
async def test_handlers_of_owned_tracks_do_not_keep_owners_alive(create: Callable[[], object]) -> None:
    """Ended track handlers keep nothing alive."""
    baseline = alive_factories()
    refs: list[weakref.ref[object]] = []
    for _ in range(5):
        created = create()
        if inspect.isawaitable(created):
            created = await created
        refs.append(weakref.ref(created))
    del created

    await wait_until(lambda: released(*refs) and alive_factories() == baseline, 'the owners collected')

    assert [ref for ref in refs if ref() is not None] == []
    assert alive_factories() == baseline


async def stream_with_a_handler_on_its_live_track() -> weakref.ref[webrtc.MediaStream]:
    stream = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(audio=True))
    stream.get_tracks()[0].on('ended', lambda _: stream.id)
    return weakref.ref(stream)


def test_handler_of_a_live_track_keeps_its_stream_until_its_loop_closes() -> None:
    """Live track handler keeps its stream alive."""
    baseline = alive_factories()

    async def scenario() -> weakref.ref[webrtc.MediaStream]:
        ref = await stream_with_a_handler_on_its_live_track()
        await delivered()
        collect()
        assert ref() is not None
        return ref

    ref = asyncio.run(scenario())
    collect()

    assert ref() is None
    assert alive_factories() == baseline


async def owner_with_handler_on_its_track(
    part: str, *, holds_track: bool
) -> tuple[webrtc.RTCPeerConnection, webrtc.RTCRtpSender | webrtc.RTCRtpReceiver]:
    pc = webrtc.RTCPeerConnection()
    owner: webrtc.RTCRtpSender | webrtc.RTCRtpReceiver
    if part == 'sender':
        stream = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(audio=True))
        owner = pc.add_track(stream.get_tracks()[0])
    else:
        owner = pc.add_transceiver(webrtc.MediaType.audio).receiver
    track = owner.track
    assert track is not None

    def on_ended(_event: webrtc.Event) -> object:
        parts_of_a_track_event = (owner.track, track)
        return parts_of_a_track_event if holds_track else owner.track

    track.on('ended', on_ended)
    return pc, owner


@pytest.mark.asyncio
@pytest.mark.parametrize('holds_track', [False, True])
@pytest.mark.parametrize('part', ['sender', 'receiver'])
async def test_a_handler_of_an_ended_track_keeps_no_sender_or_receiver(part: str, *, holds_track: bool) -> None:
    """Handlers of a track are released once it ends, so they don't keep its sender or receiver alive."""
    baseline = alive_factories()

    async def create() -> weakref.ref[webrtc.RTCRtpSender | webrtc.RTCRtpReceiver]:
        pc, owner = await owner_with_handler_on_its_track(part, holds_track=holds_track)
        pc.close()
        if part == 'sender':
            track_outliving_the_connection = owner.track
            assert track_outliving_the_connection is not None
            track_outliving_the_connection.stop()
        return weakref.ref(owner)

    ref = await create()
    await wait_until(lambda: released(ref) and alive_factories() == baseline, 'the owner collected')

    assert ref() is None
    assert alive_factories() == baseline


@pytest.mark.asyncio
async def test_handlers_of_a_live_track_keep_its_sender_alive() -> None:
    """A live track keeps the handlers that may still be called, until it's stopped."""
    baseline = alive_factories()

    async def create() -> weakref.ref[webrtc.RTCRtpSender | webrtc.RTCRtpReceiver]:
        pc, owner = await owner_with_handler_on_its_track('sender', holds_track=False)
        pc.close()
        return weakref.ref(owner)

    ref = await create()
    await delivered()
    collect()

    sender = ref()
    assert sender is not None
    track = sender.track
    assert track is not None
    track.stop()
    del sender, track
    collect()

    assert ref() is None
    assert alive_factories() == baseline
