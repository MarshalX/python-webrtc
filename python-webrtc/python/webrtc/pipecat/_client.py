#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The client behind a connection, shared by the input and the output."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from loguru import logger
from pipecat.utils.shared import acquires, releases

import webrtc
from webrtc.pipecat._audio import AudioPacer
from webrtc.pipecat._video import VideoWriter
from webrtc.pipecat.connection import (
    AUDIO_TRANSCEIVER_INDEX,
    SCREEN_VIDEO_TRANSCEIVER_INDEX,
    VIDEO_TRANSCEIVER_INDEX,
)
from webrtc.utils.tasks import settle

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pipecat.frames.frames import (
        OutputAudioRawFrame,
        OutputImageRawFrame,
        OutputTransportMessageFrame,
        OutputTransportMessageUrgentFrame,
    )
    from pipecat.processors.frame_processor import FrameProcessorSetup
    from pipecat.transports.base_transport import TransportParams

    from webrtc.pipecat.connection import SmallWebRTCConnection

CAM_VIDEO_SOURCE = 'camera'
SCREEN_VIDEO_SOURCE = 'screenVideo'
MIC_AUDIO_SOURCE = 'microphone'
_USED_BY_INPUT_AND_OUTPUT = 'connection'
_SOURCES_BY_RECEIVER = {
    AUDIO_TRANSCEIVER_INDEX: MIC_AUDIO_SOURCE,
    VIDEO_TRANSCEIVER_INDEX: CAM_VIDEO_SOURCE,
    SCREEN_VIDEO_TRANSCEIVER_INDEX: SCREEN_VIDEO_SOURCE,
}


@dataclass
class Callbacks:
    on_client_connected: Callable[[SmallWebRTCConnection], Awaitable[None]]
    on_client_disconnected: Callable[[SmallWebRTCConnection], Awaitable[None]]
    on_app_message: Callable[[object, str], Awaitable[None]]
    on_track_status: Callable[[str, bool], Awaitable[None]]


class _Client:
    def __init__(self, connection: SmallWebRTCConnection, callbacks: Callbacks) -> None:
        self.connection = connection
        self._callbacks = callbacks
        self._params: TransportParams | None = None
        self.audio_in_sample_rate = 0
        self.audio_out_sample_rate = 0

        self._connected_pc: webrtc.RTCPeerConnection | None = None
        self._closing = False
        self._tracks: dict[str, webrtc.MediaStreamTrack | None] = dict.fromkeys(_SOURCES_BY_RECEIVER.values())
        self._enabled = dict.fromkeys(_SOURCES_BY_RECEIVER.values(), True)
        self._waits_for_tracks: list[asyncio.Future[None]] = []
        self._audio_out: AudioPacer | None = None
        self._video_out: VideoWriter | None = None
        # race: app messages come while on_client_connected is still handled, and wait for it
        self._handling_connected = asyncio.Lock()
        self._left_before_the_bot = connection.closed

        connection.add_event_handler('connected', self._on_connected)
        connection.add_event_handler('closed', self._on_closed)
        connection.add_event_handler('track-started', self._on_track_started)
        connection.add_event_handler('track-status', self._on_track_status)
        connection.add_event_handler('app-message', self._on_app_message)

    async def setup(self, params: TransportParams, setup: FrameProcessorSetup) -> None:
        self._params = params
        self.audio_in_sample_rate = params.audio_in_sample_rate or setup.audio_in_sample_rate
        self.audio_out_sample_rate = params.audio_out_sample_rate or setup.audio_out_sample_rate

    @acquires(_USED_BY_INPUT_AND_OUTPUT)
    async def connect(self) -> None:
        logger.info('Connecting to the client of {}', self.connection.pc_id)
        await self.connection.connect()
        if self._left_before_the_bot:
            self._left_before_the_bot = False
            await self._on_closed(self.connection)

    @releases(_USED_BY_INPUT_AND_OUTPUT)
    async def disconnect(self) -> None:
        if not self._closing:
            logger.info('Disconnecting from the client of {}', self.connection.pc_id)
            self._closing = True
            await self.connection.disconnect()
        await self._close_outputs()

    def can_send(self) -> bool:
        return self.connection.is_connected() and not self._closing

    def is_enabled(self, source: str) -> bool:
        """Whether the client offered a source and hasn't turned it off."""
        return self._tracks[source] is not None and self._enabled[source]

    async def live_track(self, source: str, *, ended: webrtc.MediaStreamTrack | None = None) -> webrtc.MediaStreamTrack:
        """Waits for a live track of a source other than ``ended``, whose state may not say ended yet."""
        while True:
            track = self._tracks[source]
            if track is not None and track is not ended and track.ready_state == webrtc.MediaStreamTrackState.live:
                return track
            tracks_changed: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._waits_for_tracks.append(tracks_changed)
            await tracks_changed

    async def write_audio(self, frame: OutputAudioRawFrame) -> bool:
        pacer = self._audio_out
        if pacer is None or not self.can_send():
            return False
        return await pacer.write(frame.audio, frame.num_channels)

    def interrupt_audio(self) -> None:
        if self._audio_out is not None:
            self._audio_out.interrupt()

    async def write_video(self, frame: OutputImageRawFrame) -> bool:
        writer = self._video_out
        if writer is None or not self.can_send():
            return False
        return await writer.write(frame)

    def send_message(self, frame: OutputTransportMessageFrame | OutputTransportMessageUrgentFrame) -> None:
        if self._closing:
            logger.debug('Disconnecting, dropping a message to the client: {}', frame.message)
            return
        self.connection.send_app_message(frame.message)

    async def _on_connected(self, connection: SmallWebRTCConnection) -> None:
        pc = connection.pc
        recovered = pc is self._connected_pc
        if self._params is None or self._closing or recovered:
            return

        async with self._handling_connected:
            left_while_waiting = self._closing or connection.closed or pc is not connection.pc
            if left_while_waiting:
                return

            logger.debug('The client of {} connected', connection.pc_id)
            self._connected_pc = pc
            self._forget_turned_off_sources()
            self._take_tracks_the_bot_reads(self._params)
            self._create_outputs(self._params)
            await self._send_outputs_on_current_connection()

            stayed_meanwhile = self._connected_pc is pc and not self._closing and not connection.closed
            if stayed_meanwhile:
                await self._callbacks.on_client_connected(connection)

    async def _on_track_started(self, connection: SmallWebRTCConnection, _track: webrtc.MediaStreamTrack) -> None:
        added_by_renegotiation = connection.pc is self._connected_pc
        if self._params is not None and added_by_renegotiation and not self._closing:
            self._take_tracks_the_bot_reads(self._params)

    async def _on_closed(self, connection: SmallWebRTCConnection) -> None:
        logger.debug('The connection {} closed', connection.pc_id)
        self._connected_pc = None
        self._set_tracks(dict.fromkeys(self._tracks))
        await self._close_outputs()
        if not self._closing:
            await self._callbacks.on_client_disconnected(connection)

    async def _on_track_status(self, _connection: SmallWebRTCConnection, receiver_index: int, enabled: bool) -> None:
        source = _SOURCES_BY_RECEIVER.get(receiver_index)
        if source is None:
            return
        self._enabled[source] = enabled
        await self._callbacks.on_track_status(source, enabled)

    async def _on_app_message(self, connection: SmallWebRTCConnection, message: object) -> None:
        async with self._handling_connected:
            await self._callbacks.on_app_message(message, connection.pc_id)

    def _forget_turned_off_sources(self) -> None:
        self._enabled = dict.fromkeys(self._enabled, True)

    def _take_tracks_the_bot_reads(self, params: TransportParams) -> None:
        tracks: dict[str, webrtc.MediaStreamTrack | None] = dict.fromkeys(self._tracks)
        if params.audio_in_enabled:
            tracks[MIC_AUDIO_SOURCE] = self.connection.audio_input_track()
        if params.video_in_enabled:
            tracks[CAM_VIDEO_SOURCE] = self.connection.video_input_track()
            tracks[SCREEN_VIDEO_SOURCE] = self.connection.screen_video_input_track()
        self._set_tracks(tracks)

    def _set_tracks(self, tracks: dict[str, webrtc.MediaStreamTrack | None]) -> None:
        self._tracks = tracks
        waits = self._waits_for_tracks.copy()
        self._waits_for_tracks.clear()
        for wait in waits:
            settle(wait, None)

    def _create_outputs(self, params: TransportParams) -> None:
        if params.audio_out_enabled and self._audio_out is None:
            self._audio_out = AudioPacer(self.audio_out_sample_rate, auto_silence=params.audio_out_auto_silence)
        if params.video_out_enabled and self._video_out is None:
            self._video_out = VideoWriter()

    async def _send_outputs_on_current_connection(self) -> None:
        audio_out = self._audio_out
        video_out = self._video_out
        if audio_out is not None:
            await self.connection.replace_audio_track(audio_out.track)
        if video_out is not None:
            await self.connection.replace_video_track(video_out.track)

    async def _close_outputs(self) -> None:
        audio_out, self._audio_out = self._audio_out, None
        video_out, self._video_out = self._video_out, None
        if audio_out is not None:
            await audio_out.close()
        if video_out is not None:
            video_out.close()
