#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Key frames asked for by the transformers of senders and receivers."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

import webrtc
from tests.encoded_transform.recorder import TIMEOUT, Frame, Recorder
from tests.encoded_transform.transformed_call import Pair, local_track, transformed_call
from tests.helpers.negotiation import exchange_ice_candidates, exchange_offer
from tests.helpers.waiting import delivered, wait_until
from webrtc.interfaces import rtc_rtp_script_transform


def key_frames(recorder: Recorder) -> int:
    return sum(1 for frame in recorder.frames if getattr(frame, 'type', None) == webrtc.EncodedVideoChunkType.key)


async def transformer_of_unread_sender(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> tuple[webrtc.RTCRtpSender, webrtc.RTCRtpScriptTransformer]:
    """Connects a video sender, then sets a transform nobody reads, once its source is known."""
    started: asyncio.Future[webrtc.RTCRtpScriptTransformer] = asyncio.get_running_loop().create_future()
    sender, _ = await transformed_call(caller, callee, 'video')
    sender.transform = webrtc.RTCRtpScriptTransform(lambda event: started.set_result(event.transformer))
    transformer = await asyncio.wait_for(started, TIMEOUT)
    await wait_until(lambda: transformer._native_obj.associated, 'a source', TIMEOUT)
    return sender, transformer


@pytest.mark.asyncio
async def test_generate_key_frame_makes_the_encoder_send_one(pair: Pair) -> None:
    caller, callee = pair
    sending, receiving = Recorder(), Recorder()
    await transformed_call(caller, callee, 'video', sender_worker=sending, receiver_worker=receiving)
    await receiving.wait_frames(5)
    assert sending.transformer is not None
    assert receiving.transformer is not None

    keys = key_frames(sending)
    await asyncio.wait_for(sending.transformer.generate_key_frame(), TIMEOUT)
    await wait_until(lambda: key_frames(sending) > keys, 'the key frame recorded', TIMEOUT)
    await asyncio.wait_for(sending.transformer.generateKeyFrame(), TIMEOUT)

    with pytest.raises(webrtc.NotFoundError, match="The sender has no layer of rid 'foo'"):
        await sending.transformer.generate_key_frame('foo')
    for rid in ('', 'foo-bar', 'foo_bar', '!?', 'a' * 256):
        with pytest.raises(webrtc.NotAllowedError):
            await sending.transformer.generate_key_frame(rid)
    with pytest.raises(webrtc.InvalidStateError):
        await receiving.transformer.generate_key_frame()


@pytest.mark.asyncio
async def test_generate_key_frame_of_a_simulcast_layer(pair: Pair) -> None:
    """A rid the sender doesn't send is NotFoundError."""
    caller, callee = pair
    sending = Recorder()
    encodings = [webrtc.RTCRtpEncodingParameters(rid='hi'), webrtc.RTCRtpEncodingParameters(rid='lo')]
    init = webrtc.RTCRtpTransceiverInit(direction='sendonly', send_encodings=encodings)
    sender = caller.add_transceiver(await local_track('video'), init).sender
    sender.transform = webrtc.RTCRtpScriptTransform(sending)
    exchange_ice_candidates(caller, callee)
    await exchange_offer(caller, callee)
    answer = await callee.create_answer()
    await callee.set_local_description(answer)
    accept_both_layers = 'a=rid:hi recv\r\na=rid:lo recv\r\na=simulcast:recv hi;lo\r\n'
    await caller.set_remote_description(webrtc.RTCSessionDescriptionInit('answer', answer.sdp + accept_both_layers))

    assert [encoding.rid for encoding in sender.get_parameters().encodings] == ['hi', 'lo']
    await sending.wait_frames(1)
    assert sending.transformer is not None

    await asyncio.wait_for(sending.transformer.generate_key_frame('lo'), TIMEOUT)
    with pytest.raises(webrtc.NotFoundError):
        await sending.transformer.generate_key_frame('mid')

    key_frame_of_hi = sending.transformer.generate_key_frame('hi')
    key_frame_of_lo = sending.transformer.generate_key_frame('lo')
    await asyncio.wait_for(asyncio.gather(key_frame_of_hi, key_frame_of_lo), TIMEOUT)


@pytest.mark.asyncio
async def test_cancelled_generate_key_frame_leaves_the_next_one(pair: Pair) -> None:
    """A cancelled request is skipped when the key frame comes."""
    caller, callee = pair
    sending = Recorder()
    await transformed_call(caller, callee, 'video', sender_worker=sending)
    await sending.wait_frames(1)
    assert sending.transformer is not None

    cancelled = asyncio.ensure_future(sending.transformer.generate_key_frame())
    await asyncio.sleep(0)
    cancelled.cancel()
    await asyncio.wait_for(sending.transformer.generate_key_frame(), TIMEOUT)

    assert cancelled.cancelled()


@pytest.mark.asyncio
async def test_generate_key_frame_of_audio(pair: Pair) -> None:
    caller, callee = pair
    sending = Recorder()

    await transformed_call(caller, callee, 'audio', sender_worker=sending)
    await sending.wait_frames(1)

    assert sending.transformer is not None
    with pytest.raises(webrtc.InvalidStateError):
        await sending.transformer.generate_key_frame()


@pytest.mark.asyncio
async def test_send_key_frame_request_makes_the_sender_send_one(pair: Pair) -> None:
    caller, callee = pair
    sending, receiving = Recorder(), Recorder()
    await transformed_call(caller, callee, 'video', sender_worker=sending, receiver_worker=receiving)
    await receiving.wait_frames(5)
    assert sending.transformer is not None
    assert receiving.transformer is not None

    keys = key_frames(sending)
    await receiving.transformer.send_key_frame_request()
    await receiving.transformer.sendKeyFrameRequest()
    await wait_until(lambda: key_frames(sending) > keys, 'a key frame', TIMEOUT)

    with pytest.raises(webrtc.InvalidStateError):
        await sending.transformer.send_key_frame_request()


def test_key_frame_request_event_has_the_rid_given_or_none() -> None:
    event = webrtc.KeyFrameRequestEvent('keyframerequest')

    assert event.type == 'keyframerequest'
    assert event.rid is None
    assert webrtc.KeyFrameRequestEvent('keyframerequest', 'hi').rid == 'hi'


@pytest.mark.asyncio
async def test_removed_transform_fires_no_more_events(pair: Pair) -> None:
    """An event queued before the removal doesn't reach its handlers."""
    sender, transformer = await transformer_of_unread_sender(*pair)
    events: list[webrtc.KeyFrameRequestEvent] = []
    transformer.on('keyframerequest', events.append)
    transformer._dispatch('keyframerequest')
    assert len(events) == 1

    sender.transform = None
    transformer._dispatch('keyframerequest')

    assert len(events) == 1


@pytest.mark.asyncio
async def test_generate_key_frame_returns_once_the_key_frame_is_read(pair: Pair) -> None:
    """Whoever awaits a key frame finds it read already."""
    _, transformer = await transformer_of_unread_sender(*pair)
    frames: list[Frame] = []
    read_when_generated: list[int] = []

    async def read_first() -> None:
        reader = transformer.readable.get_reader()
        result = await reader.read()
        assert result.value is not None
        frames.append(result.value)

    async def generate() -> None:
        await transformer.generate_key_frame()
        read_when_generated.append(len(frames))

    await asyncio.wait_for(asyncio.gather(generate(), read_first()), TIMEOUT)

    assert read_when_generated == [1]


@pytest.mark.asyncio
async def test_generate_key_frame_settles_when_the_transform_is_removed(pair: Pair) -> None:
    """A pending key frame request rejects on removal."""
    sender, transformer = await transformer_of_unread_sender(*pair)
    request_nobody_reads = asyncio.ensure_future(transformer.generate_key_frame())
    await delivered()
    assert not request_nobody_reads.done()

    sender.transform = None

    with pytest.raises(webrtc.InvalidStateError):
        await asyncio.wait_for(request_nobody_reads, TIMEOUT)


@pytest.mark.asyncio
async def test_cancelled_generate_key_frame_is_left_on_removal(pair: Pair) -> None:
    """Removal rejects pending requests and leaves a cancelled one as is."""
    sender, transformer = await transformer_of_unread_sender(*pair)
    cancelled = asyncio.ensure_future(transformer.generate_key_frame())
    pending = asyncio.ensure_future(transformer.generate_key_frame())
    await delivered()
    cancelled.cancel()
    await asyncio.gather(cancelled, return_exceptions=True)

    sender.transform = None

    with pytest.raises(webrtc.InvalidStateError):
        await asyncio.wait_for(pending, TIMEOUT)
    assert cancelled.cancelled()


@pytest.mark.asyncio
async def test_key_frames_of_a_removed_transform(pair: Pair) -> None:
    """Key frame calls return instead of hanging or raising, but still check what they're called on."""
    caller, callee = pair
    sending, receiving = Recorder(), Recorder()
    sender, receiver = await transformed_call(caller, callee, 'video', sender_worker=sending, receiver_worker=receiving)
    await receiving.wait_frames(1)
    assert sending.transformer is not None
    assert receiving.transformer is not None
    sender.transform = None
    receiver.transform = None
    await asyncio.wait_for(asyncio.gather(sending.done, receiving.done), TIMEOUT)

    await asyncio.wait_for(sending.transformer.generate_key_frame(), TIMEOUT)
    await receiving.transformer.send_key_frame_request()

    with pytest.raises(webrtc.InvalidStateError, match='of a video sender'):
        await receiving.transformer.generate_key_frame()
    with pytest.raises(webrtc.InvalidStateError, match='of a video receiver'):
        await sending.transformer.send_key_frame_request()
    with pytest.raises(webrtc.NotFoundError):
        await sending.transformer.generate_key_frame('foo')


@pytest.mark.asyncio
async def test_key_frame_asked_for_through_a_replaced_transform(pair: Pair) -> None:
    """The encoder still makes it, and the transform set since then reads it."""
    caller, callee = pair
    replaced, current = Recorder(), Recorder()
    sender, _ = await transformed_call(caller, callee, 'video', sender_worker=replaced)
    await replaced.wait_frames(1)
    sender.transform = webrtc.RTCRtpScriptTransform(current)
    await current.wait_frames(5)
    assert replaced.transformer is not None

    keys = key_frames(current)
    await asyncio.wait_for(replaced.transformer.generate_key_frame(), TIMEOUT)

    await wait_until(lambda: key_frames(current) > keys, 'the key frame', TIMEOUT)


@pytest.mark.asyncio
async def test_key_frames_after_the_connection_closes(pair: Pair) -> None:
    """Closing the connection removes its transforms, and their key frame calls return."""
    caller, callee = pair
    sending, receiving = Recorder(), Recorder()
    await transformed_call(caller, callee, 'video', sender_worker=sending, receiver_worker=receiving)
    await receiving.wait_frames(1)
    assert sending.transformer is not None
    assert receiving.transformer is not None

    caller.close()
    callee.close()

    await asyncio.wait_for(sending.transformer.generate_key_frame(), TIMEOUT)
    await receiving.transformer.send_key_frame_request()


@pytest.mark.asyncio
async def test_key_frame_of_a_layer_after_the_connection_closes(caller: webrtc.RTCPeerConnection) -> None:
    """The layers are gone with the connection, but a rid that was one of them isn't reported as unknown."""
    started: asyncio.Future[webrtc.RTCRtpScriptTransformer] = asyncio.get_running_loop().create_future()
    encodings = [webrtc.RTCRtpEncodingParameters(rid='hi'), webrtc.RTCRtpEncodingParameters(rid='lo')]
    init = webrtc.RTCRtpTransceiverInit(send_encodings=encodings)
    sender = caller.add_transceiver(webrtc.MediaType.video, init).sender
    sender.transform = webrtc.RTCRtpScriptTransform(lambda event: started.set_result(event.transformer))
    transformer = await asyncio.wait_for(started, TIMEOUT)

    caller.close()

    await asyncio.wait_for(transformer.generate_key_frame('hi'), TIMEOUT)


@pytest.mark.asyncio
async def test_transform_removed_by_another_thread_as_a_key_frame_is_asked_for(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A removal the call didn't see yet still ends its wait."""
    sender, transformer = await transformer_of_unread_sender(*pair)
    create_request = rtc_rtp_script_transform._KeyFrameRequest

    def remove() -> None:
        sender.transform = None

    def create_request_once_removed(
        rid: str | None, future: asyncio.Future[None]
    ) -> rtc_rtp_script_transform._KeyFrameRequest:
        with ThreadPoolExecutor(1) as executor:
            executor.submit(remove).result()
        return create_request(rid, future)

    monkeypatch.setattr(rtc_rtp_script_transform, '_KeyFrameRequest', create_request_once_removed)

    with pytest.raises(webrtc.InvalidStateError, match='was removed'):
        await asyncio.wait_for(transformer.generate_key_frame(), TIMEOUT)


@pytest.mark.asyncio
async def test_key_frames_of_an_unused_transform() -> None:
    """A transform of no sender or receiver can't ask for key frames."""
    started: asyncio.Future[webrtc.RTCRtpScriptTransformer] = asyncio.get_running_loop().create_future()
    transform = webrtc.RTCRtpScriptTransform(lambda event: started.set_result(event.transformer))
    transformer = await asyncio.wait_for(started, TIMEOUT)

    with pytest.raises(webrtc.InvalidStateError):
        await transformer.generate_key_frame()
    with pytest.raises(webrtc.InvalidStateError):
        await transformer.send_key_frame_request()
    assert transform is not None


@pytest.mark.asyncio
async def test_key_frame_asked_for_from_another_loop(pair: Pair) -> None:
    """The call raises instead of waiting for a future its loop isn't woken for."""
    _, transformer = await transformer_of_unread_sender(*pair)

    with pytest.raises(webrtc.InvalidStateError, match='RTCRtpScriptTransformer belongs to the event loop'):
        await asyncio.to_thread(asyncio.run, asyncio.wait_for(transformer.generate_key_frame(), TIMEOUT))
