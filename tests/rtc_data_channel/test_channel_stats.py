#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The stats of data channels."""

from __future__ import annotations

import asyncio
from typing import Callable, cast

import pytest

import webrtc
from tests.helpers.stats_reports import stats_of_type
from tests.helpers.waiting import wait_for_event
from tests.rtc_data_channel.open_channels import open_pair
from webrtc.runtime import native_calls
from webrtc.runtime.loops import LoopState


@pytest.mark.asyncio
async def test_stats_are_current(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    """The stats of a channel count a message right after it's received."""
    channel, remote = await open_pair(caller, callee)

    async def bytes_received() -> int | None:
        [stats] = stats_of_type(await callee.get_stats(), 'data-channel')
        assert isinstance(stats, webrtc.RTCDataChannelStats)
        return stats.bytes_received

    before = await bytes_received()
    received = wait_for_event(remote, 'message')

    channel.send('hello')
    await received
    after = await bytes_received()

    assert before is not None
    assert after == before + 5


@pytest.mark.asyncio
async def test_concurrent_stats_share_a_collection(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stats requests of one loop iteration share a collection, one after an observed message starts another."""
    channel, remote = await open_pair(caller, callee)
    started: list[str] = []
    start = native_calls._start_native

    def record_stats_requests(state: LoopState, method: Callable[..., None], *args: object) -> asyncio.Future[object]:
        if method.__name__ == 'getStats':
            started.append(method.__name__)
        return start(state, method, *args)

    monkeypatch.setattr(native_calls, '_start_native', record_stats_requests)

    reports = await asyncio.gather(*(callee.get_stats() for _ in range(5)))

    assert started == ['getStats']
    distinct_reports = {id(report) for report in reports}
    assert len(distinct_reports) == len(reports)
    every_stats = [stats for report in reports for stats in report.values()]
    assert len({id(stats) for stats in every_stats}) == len(every_stats)

    received = wait_for_event(remote, 'message')
    channel.send('hello')
    await received
    [stats] = stats_of_type(await callee.get_stats(), 'data-channel')

    assert started == ['getStats', 'getStats']
    assert isinstance(stats, webrtc.RTCDataChannelStats)
    assert stats.messages_received == 1


def leave_a_batch_open_until_the_message(state: LoopState, pc: webrtc.RTCPeerConnection) -> None:
    state.batches[pc] = asyncio.get_running_loop().create_future()


@pytest.mark.asyncio
async def test_a_delivered_message_ends_the_stats_batch(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """A stats request made in a message handler doesn't join one started before the message, in any loop."""
    channel, remote = await open_pair(caller, callee)
    state = LoopState.of(asyncio.get_running_loop())
    batched: list[bool] = []

    @remote.on('message')
    def on_message(_: object) -> None:
        batched.append(callee in state.batches)

    received = wait_for_event(remote, 'message')
    leave_a_batch_open_until_the_message(state, callee)

    channel.send('hello')
    await received

    assert batched == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize('label', ['a"b', 'back\\slash', 'line\nbreak', '\x01', 'привет'])
async def test_stats_of_a_label_json_escapes(caller: webrtc.RTCPeerConnection, label: str) -> None:
    caller.create_data_channel(label, webrtc.RTCDataChannelInit(protocol=label))

    report = await caller.get_stats()

    channels = cast('list[webrtc.RTCDataChannelStats]', stats_of_type(report, 'data-channel'))
    assert [(stats.label, stats.protocol) for stats in channels] == [(label, label)]
