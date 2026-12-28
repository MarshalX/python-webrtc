#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Messages of open data channels: text, bytes and blobs."""

from __future__ import annotations

import asyncio

import pytest

import webrtc
from tests.helpers.timing import seconds
from tests.helpers.typed import mistyped
from tests.helpers.waiting import wait_for_event
from tests.rtc_data_channel.open_channels import Negotiation, max_message_size, open_pair


@pytest.mark.asyncio
@pytest.mark.parametrize('options', [{}, {'negotiated': True, 'id': 3}], ids=['announced', 'negotiated'])
async def test_messages_both_ways(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, options: Negotiation
) -> None:
    """Both ends of an announced or negotiated channel have its options and id, and messages arrive in order."""
    channel, remote = await open_pair(caller, callee, protocol='proto', **options)

    assert remote.label == 'chat'
    assert remote.protocol == 'proto'
    assert channel.ready_state == remote.ready_state == webrtc.RTCDataChannelState.open
    assert channel.id == remote.id

    received: list[str | bytes | webrtc.Blob] = []
    got_all = asyncio.get_running_loop().create_future()

    @remote.on('message')
    def on_message(event: webrtc.MessageEvent) -> None:
        received.append(event.data)
        if len(received) == 3 and not got_all.done():
            got_all.set_result(None)

    channel.send('text')
    channel.send(b'\x00\x01')
    channel.send(bytearray(b'\x02'))
    await asyncio.wait_for(got_all, seconds(5))

    assert received == ['text', b'\x00\x01', b'\x02']


@pytest.mark.asyncio
async def test_native_send_takes_only_bytes(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    """The native send reads its data without the GIL, so it refuses a bytearray that could be resized meanwhile."""
    channel, _ = await open_pair(caller, callee)
    native = channel._native_obj
    for data in (bytearray(b'data'), 'data'):
        with pytest.raises(TypeError):
            native.send(data, binary=True)  # pyrefly: ignore[bad-argument-type]


@pytest.mark.asyncio
async def test_messages_round_trip(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    """Text and binary messages arrive unchanged, empty and as large as the SCTP transport takes."""
    channel, remote = await open_pair(caller, callee)
    large = 256 * 1024
    assert max_message_size(caller) >= large
    messages: list[str | bytes] = [
        '',
        b'',
        'héllo, мир, 世界 🎉',
        bytes(range(256)) * (large // 256),
        'é' * (large // 2),
        '\x00text',
    ]
    with_lone_surrogate = 'a\ud800b'
    with_replacement_character = 'a\ufffdb'
    received: list[str | bytes | webrtc.Blob] = []
    got_all = asyncio.get_running_loop().create_future()

    @remote.on('message')
    def on_message(event: webrtc.MessageEvent) -> None:
        received.append(event.data)
        if len(received) == len(messages) + 1 and not got_all.done():
            got_all.set_result(None)

    for message in messages:
        channel.send(message)
    channel.send(with_lone_surrogate)
    await asyncio.wait_for(got_all, seconds(10))

    assert received == [*messages, with_replacement_character]


@pytest.mark.asyncio
async def test_once_handles_the_first_message_only(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    channel, remote = await open_pair(caller, callee)
    first: list[str | bytes | webrtc.Blob] = []

    def is_b(event: webrtc.Event) -> bool:
        return isinstance(event, webrtc.MessageEvent) and event.data == 'b'

    remote.once('message', lambda event: first.append(event.data))
    second = wait_for_event(remote, 'message', predicate=is_b)

    channel.send('a')
    channel.send('b')
    await second

    assert first == ['a']
    assert 'message' not in remote.event_names()


@pytest.mark.asyncio
async def test_binary_messages_arrive_as_bytes_or_as_a_blob(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Binary messages arrive as bytes, or as a Blob once binary_type is 'blob'; a Blob is sent as binary."""
    channel, remote = await open_pair(caller, callee)
    assert remote.binary_type == webrtc.BinaryType.arraybuffer == remote.binaryType

    first = wait_for_event(remote, 'message')
    channel.send(b'\x01\x02')
    message = await first
    assert isinstance(message, webrtc.MessageEvent)
    assert message.data == b'\x01\x02'

    remote.binary_type = 'blob'
    assert remote.binaryType == webrtc.BinaryType.blob
    second = wait_for_event(remote, 'message')
    channel.send(webrtc.Blob([b'\x03', 'a', webrtc.Blob([b'\x04'])]))
    message = await second
    assert isinstance(message, webrtc.MessageEvent)
    blob = message.data
    assert isinstance(blob, webrtc.Blob)
    assert blob.size == 3
    assert await blob.array_buffer() == b'\x03a\x04'

    text = wait_for_event(remote, 'message')
    channel.send('text')
    message = await text
    assert isinstance(message, webrtc.MessageEvent)
    assert message.data == 'text'

    with pytest.raises(ValueError, match='not a valid BinaryType'):
        remote.binary_type = mistyped('buffer')
    assert remote.binary_type == webrtc.BinaryType.blob


@pytest.mark.asyncio
async def test_binary_type_back_to_arraybuffer(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    channel, remote = await open_pair(caller, callee)

    remote.binary_type = 'blob'
    remote.binary_type = 'arraybuffer'

    assert remote.binary_type == webrtc.BinaryType.arraybuffer
    received = wait_for_event(remote, 'message')
    channel.send(b'\x05')
    message = await received
    assert isinstance(message, webrtc.MessageEvent)
    assert message.data == b'\x05'
