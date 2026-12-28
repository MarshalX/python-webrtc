#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""What the input and the output share of a client."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from pipecat.transports.base_transport import TransportParams

from tests.helpers.waiting import wait_until
from tests.pipecat._client import BrowserClient, add_candidates, connect_client
from tests.pipecat.test_transport import (
    Bot,
    offer_to,
    run_bot,
    session,
    start_client,
    tasks_ended,
    track_status,
)
from webrtc.pipecat.connection import SmallWebRTCConnection

if TYPE_CHECKING:
    import webrtc


@pytest.mark.asyncio
async def test_a_restart_turns_every_source_on_again() -> None:
    async with session() as running:
        await running.client.wait_channel_open()
        input_transport = running.bot.transport.input()
        running.client.send(track_status(1, enabled=False))
        await wait_until(lambda: not input_transport._client.is_enabled('camera'), 'the camera off')

        restarted = await start_client(running.media, tone=660)
        try:
            await offer_to(running.connection, restarted, restart_pc=True)
            await add_candidates(running.connection, restarted)
            running.client.close()

            await wait_until(lambda: len(running.bot.connected) == 2, 'the restarted client')
            assert input_transport._client.is_enabled('camera')
        finally:
            restarted.close()


@pytest.mark.asyncio
async def test_a_close_while_the_audio_starts_ends_the_video_too(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = SmallWebRTCConnection()
    client = BrowserClient()
    bot = Bot(connection, TransportParams(audio_out_enabled=True, video_out_enabled=True))
    video_states: list[str] = []

    async def close_meanwhile(_track: webrtc.MediaStreamTrack | None) -> None:
        await connection.disconnect()
        await wait_until(lambda: bot.disconnected == [connection], 'the bot to see it')

    async def keep_state(track: webrtc.MediaStreamTrack | None) -> None:  # ruff: ignore[unused-async]
        assert track is not None
        video_states.append(track.ready_state)

    monkeypatch.setattr(connection, 'replace_audio_track', close_meanwhile)
    monkeypatch.setattr(connection, 'replace_video_track', keep_state)
    try:
        await connect_client(connection, client)
        await run_bot(bot)
    finally:
        client.close()
    await tasks_ended()

    assert video_states == ['ended']
