#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The transport of a pipeline over the peer connection to one client.

See https://wrtc.marshal.dev/guides/pipecat/.
"""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING, cast

from loguru import logger
from pipecat.frames.frames import (
    ClientConnectedFrame,
    InputTransportMessageFrame,
    InterruptionFrame,
    UserImageRawFrame,
    UserImageRequestFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.transports.base_input import BaseInputTransport
from pipecat.transports.base_output import BaseOutputTransport
from pipecat.transports.base_transport import BaseTransport
from pipecat.transports.video_in_sampler import (
    _capture_framerate,  # ruff: ignore[import-private-name] - samples as other transports do
    _VideoInSamplers,  # ruff: ignore[import-private-name] - samples as other transports do
)

import webrtc
from webrtc.pipecat._audio import AudioReader
from webrtc.pipecat._client import CAM_VIDEO_SOURCE, MIC_AUDIO_SOURCE, SCREEN_VIDEO_SOURCE, Callbacks, _Client
from webrtc.pipecat._tracks import read_track
from webrtc.pipecat._video import video_image
from webrtc.pipecat.connection import SmallWebRTCConnection  # ruff: ignore[typing-only-first-party-import]

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Awaitable, Callable

    from pipecat.frames.frames import (
        CancelFrame,
        EndFrame,
        Frame,
        InputAudioRawFrame,
        OutputAudioRawFrame,
        OutputImageRawFrame,
        OutputTransportMessageFrame,
        OutputTransportMessageUrgentFrame,
        SpriteFrame,
        StartFrame,
    )
    from pipecat.processors.frame_processor import FrameProcessorSetup
    from pipecat.transports.base_transport import TransportParams

_ONLY_PARTICIPANT_ID = 'peer'
_VIDEO_SOURCES = (CAM_VIDEO_SOURCE, SCREEN_VIDEO_SOURCE)


class SmallWebRTCInputTransport(BaseInputTransport):
    """The client's microphone, camera, screen share and app messages; video is read only while captured.

    Args:
        client: Shared with the output.
        params: The transport's parameters.
        **kwargs: Passed to the base class, like ``name``.
    """

    def __init__(self, client: _Client, params: TransportParams, **kwargs: object) -> None:
        super().__init__(params, **kwargs)
        self._client = client
        self._params = params
        self._receive_audio_task: asyncio.Task[None] | None = None
        self._receive_video_tasks: dict[str, asyncio.Task[None]] = {}
        self._video_samplers = _VideoInSamplers()

    def _supports_video_in_source(self, video_source: str) -> bool:  # ruff: ignore[no-self-use]
        return video_source in _VIDEO_SOURCES

    async def setup(self, setup: FrameProcessorSetup) -> None:
        """Connects to the client.

        Args:
            setup: The pipeline's setup.
        """
        await super().setup(setup)
        await self._client.setup(self._params, setup)
        await self._client.connect()

    async def cleanup(self) -> None:
        """Stops reading and disconnects, if it hasn't yet."""
        await super().cleanup()
        await self._stop_reading_and_release_client()

    async def start(self, frame: StartFrame) -> None:
        """Starts reading the microphone.

        Args:
            frame: The start frame.
        """
        await super().start(frame)
        if self._params.audio_in_enabled:
            self._start_audio()
        await self.set_transport_ready(frame)

    async def stop(self, frame: EndFrame) -> None:
        """Stops reading and disconnects.

        Args:
            frame: The end frame.
        """
        await super().stop(frame)
        await self._stop_reading_and_release_client()

    async def cancel(self, frame: CancelFrame) -> None:
        """Stops reading and disconnects right away.

        Args:
            frame: The cancel frame.
        """
        await super().cancel(frame)
        await self._stop_reading_and_release_client()

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        """Processes a frame, answering image requests.

        Args:
            frame: The frame.
            direction: Its direction.
        """
        await super().process_frame(frame, direction)
        if isinstance(frame, UserImageRequestFrame):
            await self.request_participant_image(frame)

    async def push_app_message(self, message: object) -> None:
        """Pushes a client message into the pipeline, both ways.

        Args:
            message: The message.
        """
        logger.trace('An app message of the client: {}', message)
        await self.broadcast_frame(InputTransportMessageFrame, message=message)

    async def request_participant_image(self, frame: UserImageRequestFrame) -> None:
        """Answers an image request with the next frame of its source, the camera by default.

        Args:
            frame: The request.
        """
        logger.debug('An image of the client is requested by {}', frame.user_id)
        if frame.video_source is None:
            frame.video_source = CAM_VIDEO_SOURCE

        if not self._client.is_enabled(frame.video_source):
            await self._answer_image_requests([frame], f"The client isn't sending {frame.video_source} video.")
            return

        if not self._video_samplers.is_capturing(_ONLY_PARTICIPANT_ID, frame.video_source):
            self._video_samplers.capture(_ONLY_PARTICIPANT_ID, frame.video_source, None)
        _ = self._video_samplers.add_request(_ONLY_PARTICIPANT_ID, frame.video_source, frame)
        self._start_video(frame.video_source)

    async def capture_participant_media(self, source: str = CAM_VIDEO_SOURCE, framerate: int | None = None) -> None:
        """Captures a source of the client.

        Args:
            source: ``'camera'``, ``'screenVideo'`` or ``'microphone'``.
            framerate: For video: ``0`` only answers image requests, :obj:`None` passes on every frame.
        """
        if source == MIC_AUDIO_SOURCE:
            if self._params.audio_in_enabled:
                self._start_audio()
            return
        if source in _VIDEO_SOURCES:
            self._video_samplers.capture(_ONLY_PARTICIPANT_ID, source, framerate)
            self._start_video(source)

    async def stop_video(self, video_source: str) -> None:
        """Answers the image requests waiting on a source the client turned off.

        Args:
            video_source: ``'camera'`` or ``'screenVideo'``.
        """
        requests = self._video_samplers.take_requests(_ONLY_PARTICIPANT_ID, video_source)
        await self._answer_image_requests(requests, f'The client turned off its {video_source} video.')

    async def remove_all_video(self) -> None:
        """Stops capturing video, answering the image requests waiting on it."""
        await self._stop_video_tasks()
        requests = self._video_samplers.clear()
        await self._answer_image_requests(requests, 'The client disconnected.')

    def _start_audio(self) -> None:
        if self._receive_audio_task is None:
            self._receive_audio_task = self.create_task(self._receive_audio())

    def _start_video(self, source: str) -> None:
        if self._params.video_in_enabled and source not in self._receive_video_tasks:
            task: asyncio.Task[None] = self.create_task(self._receive_video(source), f'receive_{source}')
            self._receive_video_tasks[source] = task

    async def _receive_audio(self) -> None:
        reader = AudioReader(self._client.audio_in_sample_rate, self._params.audio_in_channels)
        push = cast('Callable[[InputAudioRawFrame], Awaitable[None]]', self.push_audio_frame)
        track: webrtc.MediaStreamTrack | None = None
        try:
            while True:
                track = await self._client.live_track(MIC_AUDIO_SOURCE, ended=track)
                await reader.read(track, push)
        except Exception:  # ruff: ignore[blind-except]
            logger.exception('{} stopped reading the audio of the client', self)

    async def _receive_video(self, source: str) -> None:
        handle = functools.partial(self._handle_video_frame, source)
        track: webrtc.MediaStreamTrack | None = None
        try:
            while True:
                track = await self._client.live_track(source, ended=track)
                await read_track(track, handle, max_buffer_size=1)
        except Exception:  # ruff: ignore[blind-except]
            logger.exception('{} stopped reading the {} video of the client', self, source)

    async def _handle_video_frame(self, source: str, frame: webrtc.AudioData | webrtc.VideoFrame) -> None:
        if not isinstance(frame, webrtc.VideoFrame) or not self._client.is_enabled(source):
            return
        due, request = self._video_samplers.sample(_ONLY_PARTICIPANT_ID, source)
        if not due:
            return

        image = video_image(frame)
        image_frame = UserImageRawFrame(
            user_id=self._client.connection.pc_id, image=image.pixels, size=image.size, format='RGB'
        )
        image_frame.transport_source = source
        if request is not None:
            image_frame.text = request.text
            image_frame.append_to_context = request.append_to_context
            image_frame.request = request
        await self.push_video_frame(image_frame)

    async def _stop_video_tasks(self) -> None:
        tasks = list(self._receive_video_tasks.values())
        self._receive_video_tasks.clear()
        for task in tasks:
            await self.cancel_task(task)

    async def _stop_reading_and_release_client(self) -> None:
        if self._receive_audio_task is not None:
            await self.cancel_task(self._receive_audio_task)
            self._receive_audio_task = None
        await self._stop_video_tasks()
        await self._client.disconnect()


class SmallWebRTCOutputTransport(BaseOutputTransport):
    """The bot's audio, video and app messages; writing audio takes as long as playing it.

    Args:
        client: Shared with the input.
        params: The transport's parameters.
        **kwargs: Passed to the base class, like ``name``.
    """

    def __init__(self, client: _Client, params: TransportParams, **kwargs: object) -> None:
        super().__init__(params, **kwargs)
        self._client = client
        self._params = params

    async def setup(self, setup: FrameProcessorSetup) -> None:
        """Connects to the client.

        Args:
            setup: The pipeline's setup.
        """
        await super().setup(setup)
        await self._client.setup(self._params, setup)
        await self._client.connect()

    async def cleanup(self) -> None:
        """Disconnects, if it hasn't yet."""
        await super().cleanup()
        await self._client.disconnect()

    async def start(self, frame: StartFrame) -> None:
        """Starts the output.

        Args:
            frame: The start frame.
        """
        await super().start(frame)
        await self.set_transport_ready(frame)

    async def stop(self, frame: EndFrame) -> None:
        """Sends what's left and disconnects.

        Args:
            frame: The end frame.
        """
        await super().stop(frame)
        await self._client.disconnect()

    async def cancel(self, frame: CancelFrame) -> None:
        """Disconnects right away.

        Args:
            frame: The cancel frame.
        """
        await super().cancel(frame)
        await self._client.disconnect()

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        """Processes a frame; an interruption also stops audio catching up on a stall.

        Args:
            frame: The frame.
            direction: Its direction.
        """
        if isinstance(frame, InterruptionFrame):
            self._client.interrupt_audio()
        await super().process_frame(frame, direction)

    async def send_message(self, frame: OutputTransportMessageFrame | OutputTransportMessageUrgentFrame) -> None:
        """Sends a message over the data channel, held until it opens.

        Args:
            frame: The message.
        """
        self._client.send_message(frame)

    async def write_audio_frame(self, frame: OutputAudioRawFrame) -> bool:
        """Sends audio, returning once it's sent.

        Args:
            frame: The audio, at the output's rate.

        Returns:
            Whether it was sent: not while the client isn't connected.
        """
        return await self._client.write_audio(frame)

    async def write_video_frame(self, frame: OutputImageRawFrame) -> bool:
        """Sends an image.

        Args:
            frame: The image, ``RGB`` or ``RGBA``.

        Returns:
            Whether it was sent: not while the client isn't connected, or for another format.
        """
        return await self._client.write_video(frame)


class SmallWebRTCTransport(BaseTransport):
    """A transport over the peer connection to one client, for its audio, video and app messages.

    Events: ``on_client_connected(transport, connection)``, again after a restart;
    ``on_client_disconnected(transport, connection)``, when the client leaves, not the bot;
    ``on_app_message(transport, message, sender)``, where ``sender`` is the ``pc_id``.

    Args:
        webrtc_connection: The connection to the client.
        params: The transport's parameters.
        input_name: The input processor's name.
        output_name: The output processor's name.

    Example::

        transport = SmallWebRTCTransport(webrtc_connection=connection, params=TransportParams(audio_in_enabled=True))


        @transport.event_handler('on_client_connected')
        async def on_client_connected(transport, connection): ...
    """

    def __init__(
        self,
        webrtc_connection: SmallWebRTCConnection,
        params: TransportParams,
        input_name: str | None = None,
        output_name: str | None = None,
    ) -> None:
        super().__init__(input_name=input_name, output_name=output_name)
        self._params = params
        callbacks = Callbacks(
            on_client_connected=self._on_client_connected,
            on_client_disconnected=self._on_client_disconnected,
            on_app_message=self._on_app_message,
            on_track_status=self._on_track_status,
        )
        self._client = _Client(webrtc_connection, callbacks)
        self._input: SmallWebRTCInputTransport | None = None
        self._output: SmallWebRTCOutputTransport | None = None

        self._register_event_handler('on_app_message')
        self._register_event_handler('on_client_connected')
        self._register_event_handler('on_client_disconnected')

    def get_client_id(self, client: SmallWebRTCConnection) -> str:  # ruff: ignore[no-self-use]
        """The id of a client: its ``pc_id``.

        Args:
            client: The connection to the client.

        Returns:
            The id.
        """
        return client.pc_id

    def input(self) -> SmallWebRTCInputTransport:
        """The input processor, created on the first call.

        Returns:
            The input.
        """
        if self._input is None:
            self._input = SmallWebRTCInputTransport(
                self._client, self._params, name=cast('str | None', self._input_name)
            )
        return self._input

    def output(self) -> SmallWebRTCOutputTransport:
        """The output processor, created on the first call.

        Returns:
            The output.
        """
        if self._output is None:
            self._output = SmallWebRTCOutputTransport(
                self._client, self._params, name=cast('str | None', self._output_name)
            )
        return self._output

    async def send_image(self, frame: OutputImageRawFrame | SpriteFrame) -> None:
        """Queues an image to the output.

        Args:
            frame: The image.
        """
        if self._output is not None:
            await self._output.queue_frame(frame, FrameDirection.DOWNSTREAM)

    async def send_audio(self, frame: OutputAudioRawFrame) -> None:
        """Queues audio to the output.

        Args:
            frame: The audio.
        """
        if self._output is not None:
            await self._output.queue_frame(frame, FrameDirection.DOWNSTREAM)

    async def capture_participant_video(
        self,
        participant_id: str,  # ruff: ignore[unused-method-argument]
        framerate: int | None = 30,
        video_source: str = CAM_VIDEO_SOURCE,
        *,
        on_request_only: bool = False,
    ) -> None:
        """Captures the client's camera or screen share, overriding ``video_in_sources`` for it.

        Args:
            participant_id: Unused: there's one client.
            framerate: Frames per second, or :obj:`None` for every frame.
            video_source: ``'camera'`` or ``'screenVideo'``.
            on_request_only: Whether to pass on only the frames that answer image requests.
        """
        rate = _capture_framerate(framerate, on_request_only, 'SmallWebRTCTransport.capture_participant_video')
        if self._input is not None:
            await self._input.capture_participant_media(source=video_source, framerate=rate)

    async def capture_participant_audio(self, audio_source: str = MIC_AUDIO_SOURCE) -> None:
        """Captures the client's microphone, if the input doesn't read it yet.

        Args:
            audio_source: ``'microphone'``.
        """
        if self._input is not None:
            await self._input.capture_participant_media(source=audio_source)

    async def _on_app_message(self, message: object, sender: str) -> None:
        if self._input is not None:
            await self._input.push_app_message(message)
        await self._call_event_handler('on_app_message', message, sender)

    async def _on_client_connected(self, connection: SmallWebRTCConnection) -> None:
        if self._input is not None:
            await self._capture_sources_handlers_may_override(self._input)

        await self._call_event_handler('on_client_connected', connection)
        if self._input is not None:
            await self._input.push_frame(ClientConnectedFrame())

    async def _capture_sources_handlers_may_override(self, input_transport: SmallWebRTCInputTransport) -> None:
        for video_source, source_params in self._params.video_in_sources.items():
            if input_transport._supports_video_in_source(video_source):  # ruff: ignore[private-member-access] the framework's
                framerate = 0 if source_params.on_request_only else source_params.framerate
                await input_transport.capture_participant_media(source=video_source, framerate=framerate)

    async def _on_client_disconnected(self, connection: SmallWebRTCConnection) -> None:
        if self._input is not None:
            await self._input.remove_all_video()
        await self._call_event_handler('on_client_disconnected', connection)

    async def _on_track_status(self, source: str, enabled: bool) -> None:
        if self._input is not None and source != MIC_AUDIO_SOURCE and not enabled:
            await self._input.stop_video(source)


__all__ = [
    'CAM_VIDEO_SOURCE',
    'MIC_AUDIO_SOURCE',
    'SCREEN_VIDEO_SOURCE',
    'SmallWebRTCInputTransport',
    'SmallWebRTCOutputTransport',
    'SmallWebRTCTransport',
]
