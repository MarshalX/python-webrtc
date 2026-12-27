#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Wrappers: one for each native object, of its class, equal to itself only, and without attributes of its own."""

from __future__ import annotations

import gc
import re

import pytest

import webrtc
import wrtc
from tests.helpers.isolation import isolated
from tests.helpers.native_objects import collect
from tests.helpers.negotiation import connect, exchange_offer_answer
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_for_event, wait_until
from tests.lifetime.media import received_track_event
from webrtc.runtime import lifetime

pytestmark = pytest.mark.usefixtures('collected')


def test_a_transceiver_and_its_parts_are_equal_each_time_they_are_read() -> None:
    """The same transceiver, sender, receiver and track are wrapped by the same native wrappers."""
    pc = webrtc.RTCPeerConnection()
    transceiver = pc.add_transceiver(webrtc.MediaType.audio)
    collect()

    assert pc.get_transceivers()[0] == transceiver
    assert pc.get_senders()[0] == transceiver.sender
    assert pc.get_receivers()[0] == transceiver.receiver
    assert transceiver.receiver.track == transceiver.receiver.track

    pc.close()


def test_a_sender_and_its_track_are_the_same_objects_after_a_collection(audio_stream: webrtc.MediaStream) -> None:
    """A sender and its track are the same objects after a collection."""
    pc = webrtc.RTCPeerConnection()
    track = audio_stream.get_tracks()[0]
    sender = pc.add_track(track)
    collect()

    assert pc.get_senders()[0] == sender
    assert sender.track == track

    pc.close()


def test_repr_is_the_class_and_the_address(pc: webrtc.RTCPeerConnection) -> None:
    assert re.fullmatch(r'<webrtc\.RTCPeerConnection object at 0x[0-9a-f]+>', repr(pc)) is not None


def test_wrappers_are_canonical() -> None:
    """One wrapper per native object, across gc."""
    pc = webrtc.RTCPeerConnection()
    transceiver = pc.add_transceiver(webrtc.MediaType.audio)
    assert pc.get_transceivers()[0] is transceiver
    assert pc.get_senders()[0] is transceiver.sender
    assert transceiver.receiver.track is transceiver.receiver.track

    collect()

    assert pc.get_transceivers()[0] is transceiver
    assert pc.get_receivers()[0] is transceiver.receiver
    assert webrtc.RTCPeerConnection._wrap(pc._native_obj) is pc
    pc.close()


def test_constructed_objects_are_their_wrappers(audio_stream: webrtc.MediaStream) -> None:
    """Getters return the constructed object."""
    pc = webrtc.RTCPeerConnection()
    generator = webrtc.MediaStreamTrackGenerator('audio')
    track = audio_stream.get_tracks()[0]

    assert pc.add_track(generator).track is generator
    assert pc.add_track(track).track is track
    stream = webrtc.MediaStream([track])
    assert stream.get_tracks()[0] is track

    pc.close()


@pytest.mark.asyncio
async def test_events_carry_the_objects_of_the_getters(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """Track event objects match the getters."""
    caller.add_track(audio_stream.get_tracks()[0], audio_stream)
    received = wait_for_event(callee, 'track')
    await exchange_offer_answer(caller, callee)
    event = await received_track_event(received)

    assert event.transceiver is callee.get_transceivers()[0]
    assert event.receiver is event.transceiver.receiver
    assert event.track is event.receiver.track
    assert event.streams[0].get_tracks()[0] is event.track

    transform = webrtc.RTCRtpScriptTransform(lambda _event: None)
    event.receiver.transform = transform
    assert event.receiver.transform is transform

    decryptor = webrtc.RTCRtpSFrameDecryptor(webrtc.SFrameTransformOptions('AES_128_GCM_SHA256_128'))
    event.receiver.transform = decryptor
    assert event.receiver.transform is decryptor


@pytest.mark.asyncio
async def test_candidates_are_the_same_objects_each_time() -> None:
    """Candidates match the event objects."""
    transport = webrtc.RTCIceTransport()
    gathered: list[webrtc.RTCIceCandidate] = []

    def on_candidate(event: webrtc.RTCPeerConnectionIceEvent) -> None:
        if event.candidate is not None:
            gathered.append(event.candidate)

    def end_of_candidates(event: webrtc.Event) -> bool:
        assert isinstance(event, webrtc.RTCPeerConnectionIceEvent)
        return event.candidate is None

    transport.on('icecandidate', on_candidate)
    done = wait_for_event(transport, 'icecandidate', predicate=end_of_candidates)

    transport.gather()
    await done

    candidates = transport.get_local_candidates()
    assert len(candidates) == len(gathered) > 0
    assert all(candidate is event_candidate for candidate, event_candidate in zip(candidates, gathered))
    transport.stop()


def test_the_wrapper_of_a_native_object_gets_the_class_of_its_kind() -> None:
    """Unwrapped native objects get the registered class."""
    options = webrtc.SFrameTransformOptions('AES_128_GCM_SHA256_128')
    decryptor = webrtc.RTCRtpSFrameDecryptor(options)

    assert lifetime.wrapper_of(decryptor._native_obj) is decryptor
    assert isinstance(lifetime.wrapper_of(wrtc.SFrameTransform(1, encrypting=False)), webrtc.RTCRtpSFrameDecryptor)
    assert isinstance(lifetime.wrapper_of(wrtc.SFrameTransform(1, encrypting=True)), webrtc.RTCRtpSFrameEncryptor)
    assert isinstance(lifetime.wrapper_of(wrtc.TrackGenerator('audio').track), webrtc.MediaStreamTrack)
    native_without_an_api_class = wrtc.TrackGenerator('audio')
    with pytest.raises(TypeError, match='no wrapper class is registered for TrackGenerator'):
        lifetime.wrapper_of(native_without_an_api_class)


def test_wrappers_equal_the_wrappers_of_their_native_object_only() -> None:
    """Not equal to other objects or to the native object itself."""
    first, second = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()

    assert first == webrtc.RTCPeerConnection._wrap(first._native_obj)
    assert first != second
    assert first != first._native_obj

    first.close()
    second.close()


async def _objects_of_a_connection() -> list[object]:
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    stream = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(audio=True))
    sender = caller.add_track(stream.get_tracks()[0], stream)
    channel = caller.create_data_channel('slots')
    await connect(caller, callee)

    sctp = caller.sctp
    assert sctp is not None
    return [
        caller,
        callee,
        channel,
        sctp,
        sctp.transport,
        sctp.transport.ice_transport,
        sender.dtmf,
        sender,
        *callee.get_receivers(),
        *caller.get_transceivers(),
        *stream.get_tracks(),
        stream,
    ]


async def _objects_without_a_connection() -> list[object]:
    generator = webrtc.MediaStreamTrackGenerator('video')
    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(generator))
    transformers: list[webrtc.RTCRtpScriptTransformer] = []
    transform = webrtc.RTCRtpScriptTransform(lambda event: transformers.append(event.transformer))
    await wait_until(lambda: len(transformers) == 1, 'the transformer')

    options = webrtc.SFrameTransformOptions('AES_128_GCM_SHA256_128')
    return [
        generator,
        processor,
        transform,
        transformers[0],
        webrtc.RTCRtpSFrameEncryptor(webrtc.RTCRtpSFrameEncryptorOptions('AES_128_GCM_SHA256_128')),
        webrtc.RTCRtpSFrameDecryptor(options),
        webrtc.SFrameEncryptorStream(options),
        webrtc.SFrameDecryptorStream(options),
        await webrtc.RTCPeerConnection.generate_certificate('ECDSA'),
        webrtc.RTCSessionDescription('offer'),
        webrtc.media_devices,
        webrtc.RTCIceTransport(),
    ]


def _public_classes_derived_from(bases: tuple[type, ...]) -> set[type]:
    exported = (getattr(webrtc, name) for name in webrtc.__all__)
    return {cls for cls in exported if isinstance(cls, type) and issubclass(cls, bases)}


@pytest.mark.asyncio
async def test_wrappers_take_no_attributes() -> None:
    """Wrappers declare slots."""
    objects = [*await _objects_of_a_connection(), *await _objects_without_a_connection()]
    bases = (webrtc.WebRTCObject, webrtc.EventTarget)
    public = _public_classes_derived_from(bases)

    assert {type(obj) for obj in objects} >= public - {*bases, webrtc.UniformEventTarget}
    name = 'unknown'
    for obj in objects:
        with pytest.raises(AttributeError):
            setattr(obj, name, 1)

    for obj in objects:
        if isinstance(obj, webrtc.RTCPeerConnection):
            obj.close()
        elif isinstance(obj, webrtc.MediaStreamTrack):
            obj.stop()


class _WrapsWhenCollected:
    def __init__(self, native: wrtc.MediaStreamTrack, wrapped: list[webrtc.MediaStreamTrack]) -> None:
        self._native = native
        self._wrapped = wrapped
        self._cycle = self

    def __del__(self) -> None:
        self._wrapped.append(webrtc.MediaStreamTrack._wrap(self._native))


def _collect_while_wrapping() -> None:
    native = wrtc.TrackGenerator('audio').track
    create = webrtc.MediaStreamTrack._init_native

    def collect_under_the_lock(self: webrtc.MediaStreamTrack, native_obj: wrtc.MediaStreamTrack | None) -> None:
        monkeypatch.undo()
        _WrapsWhenCollected(native, wrapped)
        gc.collect()
        create(self, native_obj)

    wrapped: list[webrtc.MediaStreamTrack] = []
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(webrtc.MediaStreamTrack, '_init_native', collect_under_the_lock)
    wrapper = webrtc.MediaStreamTrack._wrap(native)

    assert wrapped == [wrapper]
    assert webrtc.MediaStreamTrack._wrap(native) is wrapper


@isolated(timeout=seconds(30))
def test_a_finalizer_wraps_the_object_being_wrapped() -> None:
    """A collection as a wrapper is made neither deadlocks nor makes a second wrapper."""
    _collect_while_wrapping()
