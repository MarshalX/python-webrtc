#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""A connection whose event loop was closed under it, disconnected on the next loop."""

from __future__ import annotations

import asyncio
import gc
import logging
from typing import TYPE_CHECKING, cast

import pytest
from pipecat.frames.frames import OutputAudioRawFrame
from pipecat.transports.base_transport import TransportParams

import webrtc
from tests.helpers.waiting import wait_until
from tests.pipecat._client import BrowserClient
from tests.pipecat.test_transport import problems
from webrtc.pipecat._client import Callbacks, _Client  # ruff: ignore[import-private-name]
from webrtc.pipecat._tracks import read_track  # ruff: ignore[import-private-name]
from webrtc.pipecat.connection import SmallWebRTCConnection

if TYPE_CHECKING:
    from collections.abc import Generator

    from pipecat.processors.frame_processor import FrameProcessorSetup

__all__ = ['problems']

RATE = 16000


@pytest.fixture
def loops() -> Generator[tuple[asyncio.AbstractEventLoop, asyncio.AbstractEventLoop], None, None]:
    first, second = asyncio.new_event_loop(), asyncio.new_event_loop()
    yield first, second
    first.close()
    second.close()


async def answer(client: BrowserClient) -> SmallWebRTCConnection:
    connection = SmallWebRTCConnection()
    offer = await client.offer()
    await connection.initialize(sdp=offer['sdp'], type=offer['type'])
    return connection


@pytest.mark.parametrize('state', ['new', 'connected'])
def test_a_connection_disconnects_on_the_next_loop(
    loops: tuple[asyncio.AbstractEventLoop, asyncio.AbstractEventLoop], caplog: pytest.LogCaptureFixture, state: str
) -> None:
    """Its timeouts were still running, and end without a warning of asyncio."""
    first, second = loops

    async def start() -> tuple[SmallWebRTCConnection, BrowserClient]:
        client = BrowserClient()
        connection = await answer(client)
        if state == 'connected':
            await client.accept(connection.get_answer())
            await client.wait_connected()
        return connection, client

    connection, client = first.run_until_complete(start())
    first.close()

    second.run_until_complete(connection.disconnect())

    assert connection.closed
    assert connection.pc.connection_state == webrtc.RTCPeerConnectionState.closed
    client.close()
    del connection
    gc.collect()
    messages = [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]
    caplog.clear()
    assert [message for message in messages if '_time_out_' in message] == []


def test_a_connection_whose_answer_waited_disconnects_on_the_next_loop(
    loops: tuple[asyncio.AbstractEventLoop, asyncio.AbstractEventLoop], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loop was closed while ``initialize()`` waited for the bot's candidates."""
    first, second = loops

    def never_ready(_connection: SmallWebRTCConnection) -> bool:
        return False

    monkeypatch.setattr(SmallWebRTCConnection, '_answer_is_ready', never_ready)

    async def start() -> tuple[SmallWebRTCConnection, BrowserClient, asyncio.Task[None]]:
        client = BrowserClient()
        connection = SmallWebRTCConnection()
        offer = await client.offer()
        answering = asyncio.ensure_future(connection.initialize(sdp=offer['sdp'], type=offer['type']))
        await wait_until(lambda: connection.pc.ice_gathering_state == 'complete', 'the gathering')
        return connection, client, answering

    connection, client, answering = first.run_until_complete(start())
    assert not answering.done()
    first.close()

    second.run_until_complete(connection.disconnect())

    assert connection.closed
    assert connection.pc.connection_state == webrtc.RTCPeerConnectionState.closed
    client.close()


class Bot:
    """What a bot does with a client, without a pipeline: it reads the microphone, waits for a camera and talks."""

    def __init__(self, connection: SmallWebRTCConnection) -> None:
        self.disconnected: list[SmallWebRTCConnection] = []
        self.client = _Client(connection, Callbacks(self._ignore, self._on_disconnected, self._ignore, self._ignore))
        self.doing: list[asyncio.Future[object]] = []
        self.chunks_read = 0

    async def _ignore(self, *_args: object) -> None:
        pass

    async def _on_disconnected(self, connection: SmallWebRTCConnection) -> None:
        self.disconnected.append(connection)

    async def start(self) -> None:
        params = TransportParams(
            audio_in_enabled=True,
            audio_in_sample_rate=RATE,
            audio_out_enabled=True,
            audio_out_sample_rate=RATE,
            video_out_enabled=True,
        )
        setup_unused_with_both_rates = cast('FrameProcessorSetup', None)
        await self.client.setup(params, setup_unused_with_both_rates)
        await self.client.connect()

        microphone = await self.client.live_track('microphone')
        ten_seconds = OutputAudioRawFrame(bytes(10 * RATE * 2), RATE, 1)
        self.doing = [
            asyncio.ensure_future(read_track(microphone, self._count)),
            asyncio.ensure_future(self.client.live_track('camera')),
            asyncio.ensure_future(self.client.write_audio(ten_seconds)),
        ]
        await wait_until(lambda: self.chunks_read > 0, 'the microphone')

    async def _count(self, _media: webrtc.AudioData | webrtc.VideoFrame) -> None:
        self.chunks_read += 1


def test_the_media_of_a_bot_ends_on_the_next_loop(
    loops: tuple[asyncio.AbstractEventLoop, asyncio.AbstractEventLoop],
    caplog: pytest.LogCaptureFixture,
    problems: list[str],
) -> None:
    first, second = loops

    async def start() -> tuple[Bot, BrowserClient]:
        client = BrowserClient()
        microphone = webrtc.MediaStreamTrackGenerator('audio')
        await client.microphone.sender.replace_track(microphone)
        connection = await answer(client)
        await client.accept(connection.get_answer())
        await client.wait_connected()

        bot = Bot(connection)
        await bot.start()
        return bot, client

    bot, client = first.run_until_complete(start())
    audio, video = bot.client._audio_out, bot.client._video_out
    assert audio is not None
    assert video is not None
    first.close()

    async def disconnect(bot: Bot) -> None:
        await bot.client.connection.disconnect()
        await wait_until(lambda: len(bot.disconnected) == 1, 'the bot to see it')

    second.run_until_complete(disconnect(bot))
    assert audio.track.ready_state == 'ended'
    assert video.track.ready_state == 'ended'

    client.close()
    del bot, audio, video
    gc.collect()
    messages = [record.getMessage() for record in caplog.records]
    caplog.clear()
    assert [message for message in messages if 'AudioPacer' in message] == []
    assert problems == []


def test_a_reader_ends_quietly_when_it_is_collected(
    loops: tuple[asyncio.AbstractEventLoop, asyncio.AbstractEventLoop],
) -> None:
    """Python closes the coroutine of a task that its closed loop left, and an error then is logged by the transport."""
    first, _second = loops

    async def ignore(_media: webrtc.AudioData | webrtc.VideoFrame) -> None:
        pass

    async def start() -> asyncio.Task[None]:
        reading = asyncio.ensure_future(read_track(webrtc.MediaStreamTrackGenerator('audio'), ignore))
        await asyncio.sleep(0)
        return reading

    reading = first.run_until_complete(start())
    first.close()

    coroutine = reading.get_coro()
    assert coroutine is not None
    coroutine.close()
    assert not reading.done()
