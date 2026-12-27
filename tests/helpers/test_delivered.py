#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The wait for what libwebrtc queued so far."""

from __future__ import annotations

import pytest

import webrtc
from tests.helpers.parking import parked
from tests.helpers.waiting import delivered, next_task


@pytest.mark.asyncio
async def test_delivered_waits_for_queued_events(pc: webrtc.RTCPeerConnection) -> None:
    """Events libwebrtc queued before it are delivered, their handlers called, even if nothing woke the loop."""
    transceiver = pc.add_transceiver(webrtc.MediaType.audio)
    calls: list[str] = []
    transceiver.receiver.track.on('ended', lambda event: calls.append(event.type))

    with parked('dispatcher.wake'):
        transceiver.stop()
        await next_task()
        assert calls == []

        await delivered()
        assert calls == ['ended']
