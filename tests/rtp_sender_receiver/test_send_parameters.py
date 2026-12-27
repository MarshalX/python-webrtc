#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The parameters and the encodings of senders."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

import webrtc
from tests.helpers.negotiation import exchange_offer, exchange_offer_answer
from tests.helpers.timing import seconds
from tests.helpers.typed import mistyped
from tests.helpers.waiting import delivered, next_task

if TYPE_CHECKING:
    from collections.abc import Callable


def add_simulcast_sender(pc: webrtc.RTCPeerConnection) -> webrtc.RTCRtpSender:
    init = webrtc.RTCRtpTransceiverInit(
        send_encodings=[webrtc.RTCRtpEncodingParameters(rid='hi'), webrtc.RTCRtpEncodingParameters(rid='lo')]
    )
    return pc.add_transceiver(webrtc.MediaType.video, init).sender


def test_video_encodings_scale_down_by_powers_of_2_by_default(pc: webrtc.RTCPeerConnection) -> None:
    """Video encodings scale down by powers of 2 by default, and the parameters of a task share a transaction."""
    sender = add_simulcast_sender(pc)

    parameters = sender.get_parameters()

    assert [e.scale_resolution_down_by for e in parameters.encodings] == [2.0, 1.0]
    assert sender.get_parameters().transaction_id == parameters.transaction_id


def test_encodings_of_native_parameters_are_live(pc: webrtc.RTCPeerConnection) -> None:
    """set_parameters() changes the encodings it reads, without writing them back."""
    sender = add_simulcast_sender(pc)
    _ = sender.get_parameters()
    native = sender._native_obj._lastParameters()
    assert native is not None

    native.encodings[1].maxBitrate = 500_000

    assert [encoding.maxBitrate for encoding in native.encodings] == [None, 500_000]


@pytest.mark.asyncio
async def test_changed_encodings_are_applied_and_read_back(pc: webrtc.RTCPeerConnection) -> None:
    """Changed encodings are applied, and read back in a later task."""
    sender = add_simulcast_sender(pc)
    parameters = sender.get_parameters()
    parameters.encodings[0].max_bitrate = 500_000
    parameters.encodings[1].active = False

    await sender.set_parameters(parameters)
    await next_task()

    changed = sender.get_parameters()
    assert changed.encodings[0].max_bitrate == 500_000
    assert not changed.encodings[1].active


@pytest.mark.asyncio
async def test_send_parameters_out_of_range(pc: webrtc.RTCPeerConnection) -> None:
    """An encoding can't scale the resolution up."""
    sender = add_simulcast_sender(pc)
    parameters = sender.get_parameters()
    parameters.encodings[0].scale_resolution_down_by = 0.5

    with pytest.raises(webrtc.InvalidRangeError):
        await sender.set_parameters(parameters)


@pytest.mark.asyncio
async def test_send_parameters_with_other_encodings(pc: webrtc.RTCPeerConnection) -> None:
    """The number of encodings can't change."""
    sender = add_simulcast_sender(pc)
    parameters = sender.get_parameters()
    parameters.encodings.pop()

    with pytest.raises(webrtc.InvalidModificationError):
        await sender.set_parameters(parameters)


def flip_reduced_size(parameters: webrtc.RTCRtpSendParameters) -> None:
    parameters.rtcp.reduced_size = parameters.rtcp.reduced_size is not True


def add_header_extension(parameters: webrtc.RTCRtpSendParameters) -> None:
    parameters.header_extensions.append(webrtc.RTCRtpHeaderExtensionParameters('urn:example', 14))


def add_codec(parameters: webrtc.RTCRtpSendParameters) -> None:
    parameters.codecs.append(webrtc.RTCRtpCodecParameters(96, 'video/VP8', 90000))


@pytest.mark.asyncio
@pytest.mark.parametrize('change', [flip_reduced_size, add_header_extension, add_codec])
async def test_send_parameters_keep_what_is_negotiated(
    pc: webrtc.RTCPeerConnection, change: Callable[[webrtc.RTCRtpSendParameters], None]
) -> None:
    """The RTCP parameters, header extensions and codecs can't change."""
    sender = add_simulcast_sender(pc)
    parameters = sender.get_parameters()
    change(parameters)

    with pytest.raises(webrtc.InvalidModificationError, match='can not be changed'):
        await sender.set_parameters(parameters)


@pytest.mark.asyncio
async def test_a_negative_framerate_is_a_range_error(pc: webrtc.RTCPeerConnection) -> None:
    sender = add_simulcast_sender(pc)
    parameters = sender.get_parameters()
    parameters.encodings[0].max_framerate = -1

    with pytest.raises(webrtc.InvalidRangeError):
        await sender.set_parameters(parameters)


def test_scale_resolution_down_by_defaults_to_1_once_one_is_set(pc: webrtc.RTCPeerConnection) -> None:
    encodings = [
        webrtc.RTCRtpEncodingParameters(rid='hi'),
        webrtc.RTCRtpEncodingParameters(rid='lo', scale_resolution_down_by=4),
    ]
    init = webrtc.RTCRtpTransceiverInit(send_encodings=encodings)

    sender = pc.add_transceiver(webrtc.MediaType.video, init).sender

    assert [e.scale_resolution_down_by for e in sender.get_parameters().encodings] == [1.0, 4.0]


def _without_simulcast(sdp: str) -> str:
    lines = sdp.splitlines(keepends=True)
    return ''.join(line for line in lines if not line.startswith(('a=rid:', 'a=simulcast:')))


@pytest.mark.asyncio
async def test_send_parameters_of_simulcast_negotiated_away(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Parameters from before simulcast was negotiated away can't be set."""
    sender = add_simulcast_sender(caller)
    parameters = sender.get_parameters()
    await exchange_offer(caller, callee)
    answer = await callee.create_answer()
    await callee.set_local_description(answer)
    await caller.set_remote_description(webrtc.RTCSessionDescriptionInit('answer', _without_simulcast(answer.sdp)))

    with pytest.raises(webrtc.InvalidModificationError, match='encodings of the sender changed'):
        await sender.set_parameters(parameters)
    assert [e.rid for e in sender.get_parameters().encodings] == ['hi']


@pytest.mark.asyncio
async def test_parameters_of_an_earlier_task(pc: webrtc.RTCPeerConnection) -> None:
    """The last parameters can be set after their task, but only once."""
    sender = add_simulcast_sender(pc)
    parameters = sender.get_parameters()
    await next_task()

    await sender.set_parameters(parameters)
    with pytest.raises(webrtc.InvalidStateError):
        await sender.set_parameters(parameters)


@pytest.mark.asyncio
async def test_parameters_replaced_in_a_later_task(pc: webrtc.RTCPeerConnection) -> None:
    """Once the loop has run what was ready, there are new parameters, which the earlier ones can't be set over."""
    sender = add_simulcast_sender(pc)
    parameters = sender.get_parameters()

    await delivered()

    assert sender.get_parameters().transaction_id != parameters.transaction_id
    with pytest.raises(webrtc.InvalidModificationError):
        await sender.set_parameters(parameters)


def test_parameters_expire_before_a_later_timer_of_asyncio(pc: webrtc.RTCPeerConnection) -> None:
    """A timer without a delay is a later task on asyncio's loops; uvloop runs it like a callback of the same task."""
    sender = add_simulcast_sender(pc)

    async def parameters_around_a_timer() -> tuple[str, str]:
        before = sender.get_parameters().transaction_id
        await next_task()
        return before, sender.get_parameters().transaction_id

    loop = asyncio.SelectorEventLoop()
    try:
        before, after = loop.run_until_complete(parameters_around_a_timer())
    finally:
        loop.close()

    assert before != after


@pytest.mark.parametrize(
    ('rids', 'error'),
    [
        (['a', 'a'], 'needs a distinct rid'),
        (['a', None], 'needs a distinct rid'),
        (['no-dash'], 'not a valid rid'),
        ([''], 'not a valid rid'),
    ],
    ids=['duplicate rid', 'missing rid', 'invalid rid', 'empty rid'],
)
def test_rids_are_unique_alphanumeric_and_there_when_needed(
    pc: webrtc.RTCPeerConnection, rids: list[str | None], error: str
) -> None:
    """The rids of send encodings are unique, present when there are several, and alphanumeric."""
    init = webrtc.RTCRtpTransceiverInit(send_encodings=[webrtc.RTCRtpEncodingParameters(rid=rid) for rid in rids])

    with pytest.raises(TypeError, match=error):
        pc.add_transceiver(webrtc.MediaType.video, init)


def test_send_encoding_of_an_unknown_codec(pc: webrtc.RTCPeerConnection) -> None:
    """The codec of a send encoding must be one the sender supports."""
    unknown = webrtc.RTCRtpEncodingParameters(codec=webrtc.RTCRtpCodec('audio/unknown', 8000))
    init = webrtc.RTCRtpTransceiverInit(send_encodings=[unknown])

    with pytest.raises(webrtc.OperationError):
        pc.add_transceiver(webrtc.MediaType.audio, init)


def test_send_encoding_codec_matches_its_parameters(pc: webrtc.RTCPeerConnection) -> None:
    """The fmtp parameters match in any order."""
    capabilities = webrtc.RTCRtpSender.get_capabilities(webrtc.MediaType.audio)
    assert capabilities is not None
    opus = next(c for c in capabilities.codecs if c.mime_type == 'audio/opus')
    assert opus.sdp_fmtp_line == 'minptime=10;useinbandfec=1'

    reordered = webrtc.RTCRtpCodec('audio/opus', 48000, 2, 'useinbandfec=1; minptime=10')
    init = webrtc.RTCRtpTransceiverInit(send_encodings=[webrtc.RTCRtpEncodingParameters(codec=reordered)])
    (encoding,) = pc.add_transceiver(webrtc.MediaType.audio, init).sender.get_parameters().encodings
    assert encoding.codec == opus

    red_with_a_nameless_parameter = webrtc.RTCRtpCodec('audio/red', 48000, 2, '111/111')
    init = webrtc.RTCRtpTransceiverInit(
        send_encodings=[webrtc.RTCRtpEncodingParameters(codec=red_with_a_nameless_parameter)]
    )
    with pytest.raises(webrtc.OperationError, match='audio/red can not be sent'):
        pc.add_transceiver(webrtc.MediaType.audio, init)


@pytest.mark.asyncio
async def test_set_parameters_codec_without_a_mime_type(pc: webrtc.RTCPeerConnection) -> None:
    """A codec that isn't type/subtype matches no codec."""
    sender = pc.add_transceiver(webrtc.MediaType.audio).sender
    cases = [
        (webrtc.RTCRtpCodec('opus', 48000, 2), 'not a valid MIME type'),
        (webrtc.RTCRtpCodec('audio/x', 8000), 'unsupported codec'),
    ]
    for codec, error in cases:
        parameters = sender.get_parameters()
        parameters.encodings[0].codec = codec
        with pytest.raises(webrtc.InvalidModificationError, match=error):
            await sender.set_parameters(parameters)


@pytest.mark.asyncio
async def test_parameters_set_after_a_description(pc: webrtc.RTCPeerConnection) -> None:
    """Parameters got before a description is set can be set after it."""
    sender = pc.add_transceiver(webrtc.MediaType.audio).sender
    parameters = sender.get_parameters()
    parameters.encodings[0].max_bitrate = 32000

    await pc.set_local_description()
    await sender.set_parameters(parameters)

    assert sender.get_parameters().encodings[0].max_bitrate == 32000


@pytest.mark.asyncio
async def test_key_frame_options_are_one_per_encoding(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A key frame is requested per encoding."""
    sender = caller.add_transceiver(webrtc.MediaType.video).sender
    await exchange_offer_answer(caller, callee)
    key_frame = webrtc.RTCEncodingOptions(key_frame=True)

    with pytest.raises(webrtc.InvalidModificationError):
        await sender.set_parameters(
            sender.get_parameters(), webrtc.RTCSetParameterOptions([key_frame, webrtc.RTCEncodingOptions()])
        )
    await sender.set_parameters(sender.get_parameters(), webrtc.RTCSetParameterOptions([key_frame]))


@pytest.mark.asyncio
async def test_set_parameters_with_default_options(pc: webrtc.RTCPeerConnection) -> None:
    """Empty encoding options, the default, are the same as none."""
    sender = add_simulcast_sender(pc)
    await sender.set_parameters(sender.get_parameters(), webrtc.RTCSetParameterOptions())
    await sender.set_parameters(sender.get_parameters(), webrtc.RTCSetParameterOptions.from_json({}))


@pytest.mark.asyncio
async def test_a_rolled_back_sender_can_change_its_encodings(pc: webrtc.RTCPeerConnection) -> None:
    """A sender rolled back out of its offer has its encodings again, which can be changed as before the offer."""
    sender = add_simulcast_sender(pc)
    before = sender.get_parameters()
    before.encodings[0].max_bitrate = 123_000
    await sender.set_parameters(before)
    rids = [encoding.rid for encoding in before.encodings]

    await pc.set_local_description()
    await pc.set_local_description(webrtc.RTCSessionDescriptionInit('rollback'))

    parameters = sender.get_parameters()
    assert [encoding.rid for encoding in parameters.encodings] == rids
    assert parameters.encodings[0].max_bitrate == 123_000
    await asyncio.wait_for(sender.set_parameters(parameters), seconds(5))
    await pc.set_local_description()
    assert pc.local_description is not None
    assert 'a=simulcast:send' in pc.local_description.sdp


def test_booleans_are_doubles(pc: webrtc.RTCPeerConnection) -> None:
    """WebIDL converts true to 1."""
    encoding = webrtc.RTCRtpEncodingParameters(max_framerate=True, scale_resolution_down_by=True)

    sender = pc.add_transceiver('video', webrtc.RTCRtpTransceiverInit(send_encodings=[encoding])).sender

    [sent] = sender.get_parameters().encodings
    assert (sent.max_framerate, sent.scale_resolution_down_by) == (1.0, 1.0)


@pytest.mark.parametrize(
    'encoding',
    [
        lambda: webrtc.RTCRtpEncodingParameters(max_bitrate=-1),
        lambda: webrtc.RTCRtpEncodingParameters(max_bitrate=2**32),
        lambda: webrtc.RTCRtpEncodingParameters(max_bitrate=mistyped(1.5)),
        lambda: webrtc.RTCRtpEncodingParameters(max_framerate=float('inf')),
        lambda: webrtc.RTCRtpEncodingParameters(scale_resolution_down_by=float('nan')),
    ],
)
def test_encodings_have_their_webidl_types(
    pc: webrtc.RTCPeerConnection, encoding: Callable[[], webrtc.RTCRtpEncodingParameters]
) -> None:
    """An [EnforceRange] unsigned long and restricted doubles: other values are a TypeError, not sent to libwebrtc."""
    with pytest.raises(TypeError):
        pc.add_transceiver(webrtc.MediaType.video, webrtc.RTCRtpTransceiverInit(send_encodings=[encoding()]))


def test_encoding_bitrate_beyond_an_int_is_no_limit(pc: webrtc.RTCPeerConnection) -> None:
    init = webrtc.RTCRtpTransceiverInit(send_encodings=[webrtc.RTCRtpEncodingParameters(max_bitrate=2**32 - 1)])

    sender = pc.add_transceiver(webrtc.MediaType.video, init).sender

    assert sender.get_parameters().encodings[0].max_bitrate == 2**31 - 1


def test_a_transceiver_init_comes_from_its_json_form(pc: webrtc.RTCPeerConnection) -> None:
    """From the JSON form, with camelCase or snake_case names, the encodings too; unknown members are ignored."""
    init = webrtc.RTCRtpTransceiverInit.from_json({
        'direction': 'sendonly',
        'sendEncodings': [{'rid': 'a', 'maxBitrate': 100000}, {'rid': 'b'}],
        'x': 1,
    })

    transceiver = pc.add_transceiver(webrtc.MediaType.video, init)

    assert transceiver.direction == webrtc.RTCRtpTransceiverDirection.sendonly
    encodings = transceiver.sender.get_parameters().encodings
    assert [(e.rid, e.max_bitrate) for e in encodings] == [('a', 100000), ('b', None)]


def test_add_transceiver_closed_check_comes_first(pc: webrtc.RTCPeerConnection) -> None:
    """A closed connection raises InvalidStateError first."""
    pc.close()
    init = webrtc.RTCRtpTransceiverInit(send_encodings=[webrtc.RTCRtpEncodingParameters(rid='no-dash')])

    with pytest.raises(webrtc.InvalidStateError):
        pc.add_transceiver(webrtc.MediaType.video, init)
