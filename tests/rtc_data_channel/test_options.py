#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Creating data channels: their options, labels and ids, and what is refused."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

import webrtc
import wrtc
from tests.helpers.negotiation import connect
from tests.helpers.typed import mistyped
from tests.helpers.waiting import wait_until

if TYPE_CHECKING:
    from tests.rtc_data_channel.open_channels import ChannelOptions


@pytest.mark.parametrize(
    ('init', 'error'),
    [
        ({'max_packet_life_time': 1, 'max_retransmits': 1}, 'can not both be set'),
        ({'negotiated': True}, 'needs an id'),
        ({'negotiated': True, 'id': 65535}, 'id must be from 0 to 65534'),
        ({'id': 65536}, 'id must be from 0 to 65535'),
        ({'max_retransmits': -1}, 'max_retransmits must be from 0 to 65535'),
        ({'max_packet_life_time': 65536}, 'max_packet_life_time must be from 0 to 65535'),
        ({'protocol': 'x' * 65536}, 'protocol is longer than 65535 bytes'),
    ],
    ids=['both limits', 'negotiated without id', 'reserved id', 'id out of range', 'negative', 'too long', 'protocol'],
)
def test_invalid_options_are_a_type_error(pc: webrtc.RTCPeerConnection, init: ChannelOptions, error: str) -> None:
    """Invalid options raise TypeError."""
    with pytest.raises(TypeError, match=error):
        pc.create_data_channel('x', webrtc.RTCDataChannelInit(**init))


def test_id_is_ignored_unless_negotiated(pc: webrtc.RTCPeerConnection) -> None:
    """The id of a channel that isn't negotiated is chosen once SCTP is up."""
    channel = pc.create_data_channel('x', webrtc.RTCDataChannelInit(id=65535))

    assert channel.id is None


def test_a_label_over_65535_bytes_is_a_type_error(pc: webrtc.RTCPeerConnection) -> None:
    """A label longer than 65535 bytes in UTF-8 raises TypeError."""
    with pytest.raises(TypeError, match='label is longer than 65535 bytes'):
        pc.create_data_channel('я' * 32768)


def test_two_negotiated_channels_can_not_have_one_id(pc: webrtc.RTCPeerConnection) -> None:
    """Two negotiated channels can't have the same id."""
    pc.create_data_channel('taken', webrtc.RTCDataChannelInit(negotiated=True, id=1))

    with pytest.raises(webrtc.OperationError):
        pc.create_data_channel('again', webrtc.RTCDataChannelInit(negotiated=True, id=1))


@pytest.mark.asyncio
async def test_priority_of_a_remote_channel(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    """A peer may announce any number as the priority, which reads as the range it is in."""
    expected = {
        0: webrtc.RTCPriorityType.very_low,
        128: webrtc.RTCPriorityType.very_low,
        129: webrtc.RTCPriorityType.low,
        150: webrtc.RTCPriorityType.low,
        256: webrtc.RTCPriorityType.low,
        257: webrtc.RTCPriorityType.medium,
        512: webrtc.RTCPriorityType.medium,
        513: webrtc.RTCPriorityType.high,
        65535: webrtc.RTCPriorityType.high,
    }
    priorities: dict[int, webrtc.RTCPriorityType] = {}

    @callee.on('datachannel')
    def on_channel(event: webrtc.RTCDataChannelEvent) -> None:
        priorities[int(event.channel.label)] = event.channel.priority

    for number in expected:
        wrtc._testing.announce_data_channel(caller._native_obj, str(number), number)
    await connect(caller, callee)
    await wait_until(lambda: len(priorities) == len(expected), 'the channels')

    assert priorities == expected


def test_a_new_channel_has_its_options_and_is_connecting(pc: webrtc.RTCPeerConnection) -> None:
    """A new channel has its options and is connecting, and only sends text and bytes."""
    init = webrtc.RTCDataChannelInit(priority=webrtc.RTCPriorityType.high, ordered=False)

    channel = pc.create_data_channel('x', init)

    assert channel.priority == webrtc.RTCPriorityType.high
    assert channel.ordered is False
    assert channel.ready_state == webrtc.RTCDataChannelState.connecting
    with pytest.raises(TypeError):
        channel.send(mistyped(42))


@pytest.mark.parametrize(
    ('options', 'expected'),
    [
        ({}, (None, None, False)),
        ({'max_packet_life_time': 100}, (100, None, False)),
        ({'max_retransmits': 2}, (None, 2, False)),
        ({'negotiated': True, 'id': 1}, (None, None, True)),
    ],
    ids=['defaults', 'life time', 'retransmits', 'negotiated'],
)
def test_reliability_and_negotiated_reflect_the_init(
    pc: webrtc.RTCPeerConnection, options: ChannelOptions, expected: tuple[int | None, int | None, bool]
) -> None:
    """Unlimited and announced by default."""
    channel = pc.create_data_channel('x', webrtc.RTCDataChannelInit(**options))

    assert (channel.max_packet_life_time, channel.max_retransmits, channel.negotiated) == expected


def test_create_data_channel_on_closed_connection(pc: webrtc.RTCPeerConnection) -> None:
    """A closed connection can't create channels."""
    pc.close()

    with pytest.raises(webrtc.InvalidStateError):
        pc.create_data_channel('x')


def test_lone_surrogate_label_is_replaced(pc: webrtc.RTCPeerConnection) -> None:
    """A lone surrogate label becomes U+FFFD."""
    channel = pc.create_data_channel('\ud800')

    assert channel.label == '�'


def test_closed_check_comes_before_the_label_check(pc: webrtc.RTCPeerConnection) -> None:
    """A closed connection raises InvalidStateError first."""
    pc.close()

    with pytest.raises(webrtc.InvalidStateError):
        pc.create_data_channel('x' * 70000)
