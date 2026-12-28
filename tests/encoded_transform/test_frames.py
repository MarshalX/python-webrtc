#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Encoded frames of a script transform: their data and metadata, copies, and the rules of writing them."""

from __future__ import annotations

import time

import pytest

import webrtc
from tests.encoded_transform.marks import MARK, mark, unmark
from tests.encoded_transform.recorder import TIMEOUT, Frame, Recorder
from tests.encoded_transform.transformed_call import Pair, local_track, transformed_call
from tests.helpers.media import wait_until_unmuted
from tests.helpers.negotiation import connect
from tests.helpers.typed import mistyped
from tests.helpers.waiting import wait_progressing, wait_until


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['video', 'audio'])
async def test_frames_pass_through_transforms(pair: Pair, kind: str) -> None:
    """The receiver's transform sees what the sender's transform changed, and removes it before decoding."""
    caller, callee = pair
    sending, receiving = Recorder(mark), Recorder(unmark)
    marked: list[bool] = []

    def check(frame: Frame) -> None:
        # libwebrtc: padding-only audio packets reach the transform as empty frames
        if len(frame.data) > 0:
            marked.append(frame.data[-1] == MARK)
        unmark(frame)

    receiving.change = check

    _, receiver = await transformed_call(caller, callee, kind, sender_worker=sending, receiver_worker=receiving)
    await wait_progressing(lambda: min(len(marked), 20), lambda: len(marked) >= 20, 'frames with data', stall=TIMEOUT)

    assert sum(marked) >= 15
    frame_class = webrtc.RTCEncodedVideoFrame if kind == 'video' else webrtc.RTCEncodedAudioFrame
    assert all(isinstance(frame, frame_class) for frame in sending.frames + receiving.frames)
    await wait_until_unmuted(receiver.track)


@pytest.mark.asyncio
async def test_metadata_of_a_sent_video_frame(pair: Pair) -> None:
    caller, callee = pair
    sending, receiving = Recorder(), Recorder()

    await transformed_call(caller, callee, 'video', sender_worker=sending, receiver_worker=receiving)
    await receiving.wait_frames(5)

    first = sending.frames[0]
    assert isinstance(first, webrtc.RTCEncodedVideoFrame)
    assert first.type == webrtc.EncodedVideoChunkType.key
    sent = first.get_metadata()
    assert isinstance(sent, webrtc.RTCEncodedVideoFrameMetadata)
    assert sent.mime_type is not None
    assert sent.mime_type.startswith('video/')
    assert sent.width == 640
    assert sent.height == 480
    assert sent.synchronization_source is not None
    assert sent.payload_type is not None
    assert sent.rtp_timestamp is not None
    assert sent.receive_time is None
    assert sent.capture_time is not None
    assert abs(sent.capture_time - time.time() * 1000) < 60_000
    assert sent.synchronizationSource == sent.synchronization_source

    received = receiving.frames[0].get_metadata()
    assert isinstance(received, webrtc.RTCEncodedVideoFrameMetadata)
    assert received.synchronization_source == sent.synchronization_source
    assert received.receive_time is not None
    assert abs(received.receive_time - time.time() * 1000) < 60_000

    received.width = 1
    again = receiving.frames[0].get_metadata()
    assert isinstance(again, webrtc.RTCEncodedVideoFrameMetadata)
    assert again.width != 1


@pytest.mark.asyncio
async def test_metadata_of_a_received_audio_frame(pair: Pair) -> None:
    caller, callee = pair
    receiving = Recorder()

    await transformed_call(caller, callee, 'audio', receiver_worker=receiving)
    await receiving.wait_frames(5)

    metadata = receiving.frames[-1].get_metadata()
    assert isinstance(metadata, webrtc.RTCEncodedAudioFrameMetadata)
    assert metadata.mime_type == 'audio/opus'
    assert metadata.sequence_number is not None
    assert metadata.contributing_sources == []
    assert metadata.audio_level is None or 0 <= metadata.audio_level <= 1
    assert not hasattr(receiving.frames[-1], 'type')


ABS_CAPTURE_TIME = 'http://www.webrtc.org/experiments/rtp-hdrext/abs-capture-time'


def negotiate_abs_capture_time(transceiver: webrtc.RTCRtpTransceiver) -> None:
    extensions = transceiver.get_header_extensions_to_negotiate()
    for extension in extensions:
        if extension.uri == ABS_CAPTURE_TIME:
            extension.direction = webrtc.RTCRtpTransceiverDirection.sendrecv
    transceiver.set_header_extensions_to_negotiate(extensions)


@pytest.mark.asyncio
async def test_metadata_of_the_absolute_capture_time(pair: Pair) -> None:
    """A received frame has the sender's capture time and clock offset."""
    caller, callee = pair
    sending, receiving = Recorder(), Recorder()
    sender = caller.add_track(await local_track('video'))
    sender.transform = webrtc.RTCRtpScriptTransform(sending)
    negotiate_abs_capture_time(caller.get_transceivers()[0])

    def on_track(event: webrtc.RTCTrackEvent) -> None:
        negotiate_abs_capture_time(event.transceiver)
        event.receiver.transform = webrtc.RTCRtpScriptTransform(receiving)

    callee.on('track', on_track)

    await connect(caller, callee)
    await receiving.wait_frames(5)

    received = receiving.frames[-1].get_metadata()
    sent_metadata = (frame.get_metadata() for frame in sending.frames)
    sent = next(metadata for metadata in sent_metadata if metadata.rtp_timestamp == received.rtp_timestamp)
    assert received.sender_capture_time_offset is not None
    assert received.capture_time is not None
    assert sent.capture_time is not None
    one_second_in_ms = 1000
    assert abs(received.capture_time - sent.capture_time) < one_second_in_ms


@pytest.mark.asyncio
async def test_a_copy_has_its_own_data_and_the_metadata_given(pair: Pair) -> None:
    caller, callee = pair
    sending = Recorder(write=False)
    await transformed_call(caller, callee, 'video', sender_worker=sending)
    await sending.wait_frames(1)
    frame = sending.frames[0]
    assert isinstance(frame, webrtc.RTCEncodedVideoFrame)

    clone = webrtc.RTCEncodedVideoFrame(frame)

    assert repr(clone).startswith('<webrtc.RTCEncodedVideoFrame object at 0x')
    assert clone.type == frame.type
    assert clone.data == frame.data
    assert clone.data is not frame.data
    assert clone.get_metadata() == frame.get_metadata()

    options = webrtc.RTCEncodedVideoFrameOptions(webrtc.RTCEncodedVideoFrameMetadata(width=7, dependencies=[1, 2]))
    changed = webrtc.RTCEncodedVideoFrame(frame, options)

    expected = frame.get_metadata()
    expected.width = 7
    expected.dependencies = [1, 2]
    assert changed.get_metadata() == expected

    with pytest.raises(TypeError):
        webrtc.RTCEncodedAudioFrame(mistyped(frame))


@pytest.mark.asyncio
async def test_data_is_a_bytearray_and_takes_only_bytes(pair: Pair) -> None:
    caller, callee = pair
    sending = Recorder(write=False)
    await transformed_call(caller, callee, 'audio', sender_worker=sending)
    await sending.wait_frames(1)
    frame = sending.frames[0]

    data = frame.data
    assert isinstance(data, bytearray)
    assert frame.data is data

    frame.data = b'\x01\x02'
    assert frame.data == bytearray(b'\x01\x02')

    shared = bytearray(b'\x03')
    frame.data = shared
    assert frame.data is shared

    frame.data = memoryview(b'\x04\x05')[::1]
    assert frame.data == bytearray(b'\x04\x05')

    with pytest.raises(TypeError):
        frame.data = mistyped('text')
    with pytest.raises(TypeError):
        frame.data = memoryview(b'abcd')[::2]


@pytest.mark.asyncio
async def test_changed_data_is_received(pair: Pair) -> None:
    """Data changed in place, or replaced by bytes or a memoryview, is what the receiver's transform reads."""
    caller, callee = pair
    written = 0

    def change(frame: Frame) -> None:
        nonlocal written
        written += 1
        if written % 3 == 0:
            frame.data[:] = b'in place'
        elif written % 3 == 1:
            frame.data = b'bytes'
        else:
            frame.data = memoryview(b'a memoryview')

    payloads: set[bytes] = set()
    receiving = Recorder(lambda frame: payloads.add(bytes(frame.data)))

    await transformed_call(caller, callee, 'audio', sender_worker=Recorder(change), receiver_worker=receiving)

    changed = {b'in place', b'bytes', b'a memoryview'}
    await wait_until(lambda: changed <= payloads, 'each changed payload', TIMEOUT)


@pytest.mark.asyncio
async def test_written_frame_is_detached(pair: Pair) -> None:
    caller, callee = pair
    sending = Recorder()

    await transformed_call(caller, callee, 'audio', sender_worker=sending)
    await sending.wait_frames(2)

    frame = sending.frames[0]
    assert frame.data == bytearray()
    assert frame.get_metadata().mime_type == 'audio/opus'
    with pytest.raises(webrtc.DataCloneError):
        webrtc.RTCEncodedAudioFrame(mistyped(frame))


@pytest.mark.asyncio
async def test_copies_and_frames_out_of_order_or_twice_are_dropped(pair: Pair) -> None:
    """Copies, frames written twice or out of order, and frames of another transformer are dropped."""
    caller, callee = pair
    payloads: list[bytes] = []
    receiving = Recorder(lambda frame: payloads.append(bytes(frame.data)))
    sending = Recorder(write=False)
    await transformed_call(caller, callee, 'audio', sender_worker=sending, receiver_worker=receiving)
    await sending.wait_frames(3)
    assert sending.transformer is not None
    writer = sending.transformer.writable.get_writer()
    first, second, third = sending.frames[:3]

    copy = webrtc.RTCEncodedAudioFrame(mistyped(first))
    copy.data = bytearray(b'copy')
    await writer.write(copy)
    second.data = bytearray(b'accepted')
    await writer.write(second)
    second.data = bytearray(b'twice')
    await writer.write(second)
    first.data = bytearray(b'reordered')
    await writer.write(first)
    assert third.get_metadata().mime_type == 'audio/opus'
    third.data = bytearray(b'after the dropped ones')
    await writer.write(third)
    await wait_until(lambda: b'after the dropped ones' in payloads, 'the frame written last', TIMEOUT)

    assert b'accepted' in payloads
    assert {b'copy', b'twice', b'reordered'}.isdisjoint(payloads)

    with pytest.raises(TypeError):
        await writer.write(mistyped(None))


@pytest.mark.asyncio
async def test_frame_of_another_transformer_is_left_untouched(pair: Pair) -> None:
    """It isn't written, and stays writable to its own transformer."""
    caller, callee = pair
    receiving = Recorder(write=False)
    sending = Recorder(write=False)
    await transformed_call(caller, callee, 'audio', sender_worker=sending, receiver_worker=receiving)
    await sending.wait_frames(1)
    assert sending.transformer is not None
    assert receiving.transformer is not None
    frame = sending.frames[0]
    data = bytes(frame.data)

    await receiving.transformer.writable.get_writer().write(frame)
    assert bytes(frame.data) == data

    await sending.transformer.writable.get_writer().write(frame)
    await wait_until(lambda: data in {bytes(received.data) for received in receiving.frames}, 'the frame', TIMEOUT)
