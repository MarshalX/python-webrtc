#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["wrtc>=0.0.1", "sounddevice", "httpx", "av>=19", "numpy"]
# ///
#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>.
#
#  Dedicated to the public domain under CC0, see the LICENSE file of the examples.
#

"""Show OpenAI GPT-Live your camera or screen while you talk to it from the terminal.

    this script  -- WebRTC: microphone, video -->  GPT-Live
                 <-- WebRTC: voice, transcripts --

    export OPENAI_API_KEY=sk-...
    uv run openai_live_video.py
    uv run openai_live_video.py --screen --instructions "Help me with what's on my screen. Keep answers short."

Press Ctrl+C to hang up. The microphone is muted while the assistant speaks, so it doesn't hear itself. With headphones
pass --barge-in to be able to interrupt it.

GPT-Live takes video in H.264. Where the OS has no encoder, the script downloads Cisco's OpenH264 once, and
--no-openh264 forbids it.

The API: https://developers.openai.com/api/docs/guides/voice-webrtc?api=live#share-video
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import signal
import sys
import threading
import time
from array import array
from typing import TYPE_CHECKING, TypedDict

import av
import httpx
import sounddevice
from av.device import enumerate_input_devices

import webrtc

if TYPE_CHECKING:
    from collections.abc import Iterator

API_URL = 'https://api.openai.com/v1/live/sessions'
SAMPLE_RATE = 48000
FRAME = SAMPLE_RATE // 100  # 10 ms of samples, as WebRTC sends them
VOICE_LEVEL = 0.02  # the peak level above which audio counts as speech
ECHO_TAIL = 0.6  # seconds the microphone stays muted after the assistant stops
MAX_PLAYBACK = 0.5  # seconds of the assistant's audio buffered before the oldest is dropped
SILENCE_LIMIT = 10  # seconds of digital silence before the microphone is suspected
VIDEO_FPS = 30
VIDEO_SIDE = 1280  # pixels of the longest side, the model resizes the frames anyway
CAPTURE_LIMIT = 30  # seconds to wait for the permission to capture
GATHERING_LIMIT = 5  # seconds to wait for ICE candidates
CONNECT_LIMIT = 15  # seconds for the session to start
# who says the transcript of each event
SPEAKERS = {'session.input_transcript.delta': 'You', 'session.output_transcript.delta': 'Assistant'}
# the model delegates what it can't answer itself to this one, and tells its results. Without a delegation, it would
# wait for the results from this script
DELEGATION = {
    'type': 'responses',
    'responses': {
        'model': 'gpt-6-luna',
        'instructions': 'Search the web when current facts are needed. Return short results for a spoken conversation.',
        'tools': [{'type': 'web_search'}],
    },
}


class CallError(Exception):
    """The call couldn't be set up, or broke."""


class Transport(TypedDict):
    """The transport of a new session: the answer."""

    sdp: str


class SessionReply(TypedDict):
    """The reply of the API to a new session: the fields used here."""

    transport: Transport


class Message(TypedDict, total=False):
    """An event of the API: the fields used here."""

    type: str
    delta: str
    usage: object
    error: object


async def create_session(args: argparse.Namespace, offer: str) -> str:
    """Posts the offer to the API, returns the answer."""
    session: dict[str, object] = {'model': args.model, 'delegation': DELEGATION}
    if args.instructions:
        session['instructions'] = args.instructions
    if args.voice:
        session['audio'] = {'output': {'voice': args.voice}}

    headers = {'Authorization': f'Bearer {args.api_key}'}
    body = {'session': session, 'transport': {'type': 'webrtc', 'sdp': offer}}
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(API_URL, headers=headers, json=body)
    except httpx.HTTPError as e:
        msg = f'Could not reach the OpenAI API: {e!r}'
        raise CallError(msg) from e

    if response.is_error:
        msg = f'OpenAI API returned {response.status_code}: {response.text}'
        raise CallError(msg)

    reply: SessionReply = response.json()
    return reply['transport']['sdp']


async def gather_candidates(pc: webrtc.RTCPeerConnection) -> None:
    """Waits for the local ICE candidates, which go in the offer."""
    done = asyncio.Event()

    def on_state(_event: webrtc.Event) -> None:
        if pc.ice_gathering_state == 'complete':
            done.set()

    pc.on('icegatheringstatechange', on_state)
    if pc.ice_gathering_state != 'complete':
        # past the limit, the candidates found so far have to do
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(done.wait(), GATHERING_LIMIT)


async def enable_h264(*, download: bool) -> None:
    """Makes sure that there's an H.264 encoder. Call it before creating connections."""
    capabilities = webrtc.RTCRtpSender.get_capabilities('video')
    if capabilities is not None and any(codec.mime_type.lower() == 'video/h264' for codec in capabilities.codecs):
        return

    if not download:
        msg = 'GPT-Live takes video in H.264, and this OS has no encoder. Run without --no-openh264'
        raise CallError(msg)
    try:
        await webrtc.openh264.install()
    except (RuntimeError, OSError) as e:
        msg = f'Could not install OpenH264: {e}'
        raise CallError(msg) from e


def open_camera() -> av.container.InputContainer:
    """Opens the video stream of the default camera."""
    if sys.platform == 'darwin':
        return av.open('default', format='avfoundation', options={'framerate': str(VIDEO_FPS)})

    if sys.platform == 'win32':
        cameras = [device.name for device in enumerate_input_devices('dshow') if 'video' in device.media_types]
        if len(cameras) == 0:
            msg = 'There is no camera'
            raise CallError(msg)
        return av.open(f'video={cameras[0]}', format='dshow')

    return av.open('/dev/video0', format='v4l2')


def open_screen() -> av.container.InputContainer:
    """Opens the video stream of the main screen."""
    options = {'framerate': str(VIDEO_FPS)}
    if sys.platform == 'darwin':
        return av.open('Capture screen 0', format='avfoundation', options={**options, 'capture_cursor': '1'})
    if sys.platform == 'win32':
        return av.open('desktop', format='gdigrab', options=options)
    return av.open(os.environ.get('DISPLAY', ':0'), format='x11grab', options=options)


async def open_capture(console: Console, *, screen: bool) -> Iterator[av.VideoFrame]:
    """Opens the camera or the screen, returns its frames."""
    deadline = time.monotonic() + CAPTURE_LIMIT
    waiting = False
    while True:
        try:
            # opening waits for the first frame, so it's done on a thread
            capture = await asyncio.to_thread(open_screen if screen else open_camera)
        except av.FFmpegError as e:
            if time.monotonic() > deadline:
                msg = f'Could not capture the video, check the permission: {e}'
                raise CallError(msg) from e
        else:
            return capture.decode(video=0)

        # the first run may fail until the user gives the permission that the OS asks for
        if not waiting:
            console.log('Waiting for the video, allow access to it if asked...')
            waiting = True
        await asyncio.sleep(1)


def next_frame(capture: Iterator[av.VideoFrame], started: float) -> webrtc.VideoFrame:
    """Waits for the next captured frame, scales it down to the size limit."""
    captured = next(capture, None)
    if captured is None:
        msg = 'The video stopped'
        raise CallError(msg)

    scale = min(1, VIDEO_SIDE / max(captured.width, captured.height))
    # I420 needs even sides
    width = int(captured.width * scale) // 2 * 2
    height = int(captured.height * scale) // 2 * 2
    i420 = captured.reformat(width, height, format='yuv420p', interpolation='AREA').to_ndarray().tobytes()

    timestamp = int((time.monotonic() - started) * 1_000_000)
    init = webrtc.VideoFrameBufferInit(format='I420', coded_width=width, coded_height=height, timestamp=timestamp)
    return webrtc.VideoFrame(i420, init)


class Microphone:
    """Captures 10 ms chunks of 16-bit mono audio."""

    def __init__(self) -> None:
        self.chunks: asyncio.Queue[bytes] = asyncio.Queue()
        self._loop = asyncio.get_running_loop()
        self._stream = sounddevice.RawInputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype='int16', blocksize=FRAME, callback=self._on_audio
        )

    def _on_audio(self, data: memoryview, *_: object) -> None:
        # called on a thread of the audio device
        self._loop.call_soon_threadsafe(self.chunks.put_nowait, bytes(data))

    def start(self) -> None:
        """Starts capturing."""
        self._stream.start()

    def close(self) -> None:
        """Releases the device."""
        self._stream.close()


class Speakers:
    """Plays 16-bit audio from a small buffer."""

    def __init__(self) -> None:
        self._stream: sounddevice.RawOutputStream | None = None
        self._buffer = bytearray()
        self._lock = threading.Lock()

    def play(self, samples: bytes | bytearray, sample_rate: int, channels: int) -> None:
        """Queues samples. The first ones open the device, in their format."""
        if self._stream is None:
            self._stream = sounddevice.RawOutputStream(
                samplerate=sample_rate, channels=channels, dtype='int16', callback=self._on_need
            )
            self._stream.start()

        limit = int(sample_rate * MAX_PLAYBACK) * channels * 2
        with self._lock:
            self._buffer += samples
            excess = max(0, len(self._buffer) - limit)
            del self._buffer[:excess]

    def clear(self) -> None:
        """Drops what hasn't played yet."""
        with self._lock:
            self._buffer.clear()

    def _on_need(self, out: memoryview, *_: object) -> None:
        # called on a thread of the audio device
        with self._lock:
            chunk = self._buffer[: len(out)]
            del self._buffer[: len(out)]
        out[:] = chunk.ljust(len(out), b'\0')

    def close(self) -> None:
        """Releases the device."""
        if self._stream is not None:
            self._stream.close()


class Console:
    """Prints status lines and live transcripts, which share the terminal."""

    def __init__(self, *, verbose: bool) -> None:
        self._verbose = verbose
        self._speaker: str | None = None  # whose transcript the current line is

    def log(self, text: str) -> None:
        """Prints a status line."""
        if self._speaker is not None:
            print()
            self._speaker = None
        print(f'{time.strftime("%H:%M:%S")}  {text}', flush=True)

    def debug(self, text: str) -> None:
        """Prints a status line in verbose mode only."""
        if self._verbose:
            self.log(text)

    def transcript(self, speaker: str, text: str) -> None:
        """Continues the speaker's line, or starts one."""
        if speaker != self._speaker:
            print(f'\n{speaker}: ', end='')
            self._speaker = speaker
        print(text, end='', flush=True)


class LiveCall:
    """A conversation with the model."""

    def __init__(self, args: argparse.Namespace, console: Console) -> None:
        self.args = args
        self.console = console
        self.microphone = Microphone()
        self.speakers = Speakers()
        self.tasks: list[asyncio.Task[None]] = []
        self.assistant_spoke_at = 0.0
        self.started = asyncio.Event()
        self.ended = asyncio.Event()  # the session or the connection is over

        self.microphone_track = webrtc.MediaStreamTrackGenerator('audio')
        self.video = webrtc.VideoTrackGenerator()
        self.video.track.content_hint = 'detail'  # on a slow network, fewer frames rather than blurry ones

        self.pc = webrtc.RTCPeerConnection()
        self.pc.on('connectionstatechange', self._on_state)
        self.pc.on('track', self._on_track)
        self.pc.add_track(self.microphone_track)
        self.pc.add_transceiver(self.video.track, webrtc.RTCRtpTransceiverInit(direction='sendonly'))

        self.events = self.pc.create_data_channel('oai-events')
        self.events.on('message', self._on_message)
        self.events.on('close', self._on_events_close)

    async def run(self) -> None:
        """Talks until the session ends. Cancel it to hang up."""
        capture = await open_capture(self.console, screen=self.args.screen)

        self.console.log(f'Calling {self.args.model}...')
        await self._connect()

        source = 'screen' if self.args.screen else 'camera'
        self.console.log(f'The model sees your {source}, say something! (Ctrl+C to hang up)')
        self.microphone.start()
        self.tasks.append(asyncio.create_task(self._send_microphone()))

        await self._send_video(capture)

    async def close(self) -> None:
        """Ends the session, then releases everything."""
        if self.started.is_set() and not self.ended.is_set():
            self.console.log('Hanging up...')
            self.events.send(json.dumps({'type': 'session.close'}))
            try:
                await asyncio.wait_for(self.ended.wait(), 5)
            except asyncio.TimeoutError:
                self.console.log("The server didn't confirm the end of the call")

        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

        self.pc.close()
        self.microphone.close()
        self.speakers.close()
        self.console.log('Bye!')

    async def _connect(self) -> None:
        """Exchanges the descriptions with the API and waits for the session to start."""
        await self.pc.set_local_description(await self.pc.create_offer())
        await gather_candidates(self.pc)
        if self.pc.local_description is None:
            msg = 'No local description'
            raise CallError(msg)

        answer = await create_session(self.args, self.pc.local_description.sdp)
        await self.pc.set_remote_description(webrtc.RTCSessionDescriptionInit('answer', answer))

        try:
            await asyncio.wait_for(self.started.wait(), CONNECT_LIMIT)
        except asyncio.TimeoutError:
            msg = f'The session did not start in {CONNECT_LIMIT} s, a firewall may block WebRTC'
            raise CallError(msg) from None

    async def _send_video(self, capture: Iterator[av.VideoFrame]) -> None:
        """Streams the captured video to the model until the session ends."""
        writer = self.video.writable.get_writer()
        started = time.monotonic()

        while not self.ended.is_set():
            # waits for the camera or the screen, so it's done on a thread
            frame = await asyncio.to_thread(next_frame, capture, started)
            await writer.write(frame)

    async def _send_microphone(self) -> None:
        """Sends the microphone to the model, silence instead while the assistant speaks."""
        writer = self.microphone_track.writable.get_writer()
        silence = bytes(FRAME * 2)
        heard = False
        frames = 0

        while True:
            chunk = await self.microphone.chunks.get()
            heard = heard or any(chunk)
            if not heard and frames == SILENCE_LIMIT * SAMPLE_RATE:
                self.console.log('The microphone gives only silence, check its permission')

            init = webrtc.AudioDataInit(
                format='s16',
                sample_rate=SAMPLE_RATE,
                number_of_frames=FRAME,
                number_of_channels=1,
                timestamp=frames * 1_000_000 // SAMPLE_RATE,
                data=silence if self._is_muted() else chunk,
            )
            await writer.write(webrtc.AudioData(init))
            frames += FRAME

    def _is_muted(self) -> bool:
        since_assistant = time.monotonic() - self.assistant_spoke_at
        return not self.args.barge_in and since_assistant < ECHO_TAIL

    async def _play(self, track: webrtc.MediaStreamTrack) -> None:
        """Plays the assistant's voice."""
        processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track))
        options = webrtc.AudioDataCopyToOptions(plane_index=0, format='s16')

        async for data in processor.readable:
            if not isinstance(data, webrtc.AudioData):
                msg = f'expected audio data, not {data!r}'
                raise TypeError(msg)

            with data:
                samples = bytearray(data.allocation_size(options))
                data.copy_to(samples, options)
                self.speakers.play(samples, int(data.sample_rate), data.number_of_channels)

            if peak(samples) > VOICE_LEVEL:
                self.assistant_spoke_at = time.monotonic()

    def _on_state(self, _event: webrtc.Event) -> None:
        if self.pc.connection_state == 'failed':
            self.ended.set()

    def _on_events_close(self, _event: webrtc.Event) -> None:
        if self.started.is_set() and not self.ended.is_set():
            self.console.log('The connection is lost')
        self.ended.set()

    def _on_track(self, event: webrtc.RTCTrackEvent) -> None:
        self.tasks.append(asyncio.create_task(self._play(event.track)))

    def _on_message(self, event: webrtc.MessageEvent) -> None:
        if not isinstance(event.data, (str, bytes)):
            return
        message: Message = json.loads(event.data)

        kind = message.get('type', '')
        if kind == 'session.started':
            self.started.set()
        elif kind in SPEAKERS:
            self.console.transcript(SPEAKERS[kind], message.get('delta', ''))
        elif kind == 'session.delegation.created':
            self.console.log('The assistant is looking it up...')
        elif kind == 'session.closed':
            self.console.log(f'The session is closed, usage: {message.get("usage")}')
            self.ended.set()
        elif kind == 'error':
            self.console.log(f'API error: {message.get("error")}')
        elif kind != 'response.event':  # the progress of a delegation, many a second
            self.console.debug(f'Event {kind}')


def peak(samples: bytes | bytearray) -> float:
    """The peak level of 16-bit samples, from 0 to 1."""
    return max((abs(value) for value in array('h', samples)), default=0) / 32768


def parse_args() -> argparse.Namespace:
    """The options of the command line."""
    parser = argparse.ArgumentParser(description='Show OpenAI GPT-Live your camera or screen while you talk.')
    parser.add_argument('--api-key', default=os.environ.get('OPENAI_API_KEY'), help='default: $OPENAI_API_KEY')
    parser.add_argument('--model', default='gpt-live-1.2', help='default: gpt-live-1.2, which takes video')
    parser.add_argument('--screen', action='store_true', help='show the main screen instead of the camera')
    parser.add_argument('--instructions', help='the system prompt')
    parser.add_argument('--voice', help='quartz, ripple, vesper, willow, stone, gleam, ...')
    parser.add_argument('--barge-in', action='store_true', help='keep the microphone open while the assistant speaks')
    parser.add_argument(
        '--no-openh264',
        action='store_true',
        help=f"don't download Cisco's OpenH264 where the OS has no H.264. {webrtc.openh264.NOTICE} "
        'License: https://www.openh264.org/BINARY_LICENSE.txt',
    )
    parser.add_argument('-v', '--verbose', action='store_true', help='log the other events of the API too')
    args = parser.parse_args()

    if not args.api_key:
        parser.error('set OPENAI_API_KEY or pass --api-key')
    return args


async def main() -> None:
    """Runs a call until Ctrl+C."""
    args = parse_args()
    console = Console(verbose=args.verbose)
    try:
        await enable_h264(download=not args.no_openh264)
        call = LiveCall(args, console)
    except CallError as e:
        console.log(str(e))
        sys.exit(1)

    talking = asyncio.ensure_future(call.run())
    # on Windows, Ctrl+C raises KeyboardInterrupt instead
    with contextlib.suppress(NotImplementedError):
        asyncio.get_running_loop().add_signal_handler(signal.SIGINT, talking.cancel)

    try:
        await talking
    except asyncio.CancelledError:
        pass  # hung up
    except CallError as e:
        console.log(str(e))
        sys.exit(1)
    finally:
        await call.close()


if __name__ == '__main__':
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
