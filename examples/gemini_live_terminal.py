#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["wrtc>=0.0.1", "sounddevice", "httpx"]
# ///
#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>.
#
#  Dedicated to the public domain under CC0, see the LICENSE file of the examples.
#

"""Talk to Gemini Live from the terminal: your microphone goes to the model, its voice to your speakers.

    this script  <-- WebRTC: voices as audio tracks, events as JSON -->  Gemini Live

    export GEMINI_API_KEY=...
    uv run gemini_live_terminal.py
    uv run gemini_live_terminal.py --voice Kore --instructions "You are a pirate. Keep answers short."

Press Ctrl+C to hang up. The microphone is muted while the assistant speaks, so it doesn't hear itself. With headphones
pass --barge-in to be able to interrupt it, also for the model that listens while it speaks:

    uv run gemini_live_terminal.py --model gemini-live-duplex-1 --barge-in

The API: https://aistudio.google.com/docs/live-api/live-interactions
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
from typing import Callable, TypedDict

import httpx
import sounddevice

import webrtc

API_URL = 'https://generativelanguage.googleapis.com/v1beta/interactions'
SAMPLE_RATE = 48000
FRAME = SAMPLE_RATE // 100  # 10 ms of samples, as WebRTC sends them
VOICE_LEVEL = 0.02  # the peak level above which audio counts as speech
ECHO_TAIL = 0.6  # seconds the microphone stays muted after the assistant stops
MAX_PLAYBACK = 0.5  # seconds of the assistant's audio buffered before the oldest is dropped
CONNECT_LIMIT = 15  # seconds to connect
SILENCE_LIMIT = 10  # seconds of digital silence before the microphone is suspected


class CallError(Exception):
    """The call couldn't be set up, or broke."""


class Message(TypedDict, total=False):
    """An event of the API: the fields used here."""

    event_type: str
    transcript_id: str
    transcription_type: str
    source: str
    text: str
    error: object


async def post(path: str, api_key: str, body: dict[str, object]) -> dict[str, str]:
    """Posts JSON to the API, returns the JSON of the reply."""
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(API_URL + path, headers={'x-goog-api-key': api_key}, json=body)
    except httpx.HTTPError as e:
        msg = f'Could not reach the Gemini API: {e!r}'
        raise CallError(msg) from e

    if response.is_error:
        msg = f'Gemini API returned {response.status_code}: {response.text}'
        raise CallError(msg)

    reply: dict[str, str] = response.json()
    return reply


async def create_interaction(args: argparse.Namespace) -> str:
    """Creates the conversation that connections attach to, returns its id."""
    body: dict[str, object] = {'model': args.model, 'store': False}  # the API can't store live conversations
    if args.instructions:
        body['system_instruction'] = args.instructions
    if args.voice:
        body['generation_config'] = {'speech_config': {'voice': args.voice}}

    reply = await post('', args.api_key, body)
    return reply['id']


class Connection:
    """A WebRTC connection to an interaction. A long conversation goes through several."""

    def __init__(
        self,
        microphone: webrtc.MediaStreamTrack,
        on_voice: Callable[[webrtc.MediaStreamTrack], None],
        on_message: Callable[[Message], None],
    ) -> None:
        self.opened = asyncio.Event()
        self.closed = asyncio.Event()
        self._on_voice = on_voice
        self._on_message = on_message

        self._pc = webrtc.RTCPeerConnection()
        self._pc.on('connectionstatechange', self._on_state)
        self._pc.on('track', self._on_track)
        self._pc.on('datachannel', self._on_server_channel)

        self._pc.add_track(microphone)
        # Google's own client offers to receive video too, even for a voice call
        self._pc.add_transceiver('video', webrtc.RTCRtpTransceiverInit(direction='recvonly'))

        self._events = self._pc.create_data_channel('events')
        self._events.on('open', lambda _event: self.opened.set())
        self._listen(self._events)

    async def open(self, interaction_id: str, api_key: str) -> None:
        """Exchanges the descriptions with the API and waits for the connection."""
        # the offer has no ICE candidates: the server has a public address and learns ours from the checks
        offer = await self._pc.create_offer()
        await self._pc.set_local_description(offer)

        reply = await post(f'/{interaction_id}:webrtc', api_key, {'offer_sdp': offer.sdp})
        answer = webrtc.RTCSessionDescriptionInit('answer', reply['answer_sdp'])
        await self._pc.set_remote_description(answer)

        try:
            await asyncio.wait_for(self.opened.wait(), CONNECT_LIMIT)
        except asyncio.TimeoutError:
            msg = f'No connection in {CONNECT_LIMIT} s, a firewall may block WebRTC'
            raise CallError(msg) from None

    def send(self, event_type: str) -> None:
        """Sends an event without fields."""
        self._events.send(json.dumps({'event_type': event_type}))

    def close(self) -> None:
        """Closes the connection, the interaction stays."""
        self._pc.close()
        self.closed.set()

    def _on_state(self, _event: webrtc.Event) -> None:
        if self._pc.connection_state == 'failed':
            self.closed.set()

    def _on_track(self, event: webrtc.RTCTrackEvent) -> None:
        if event.track.kind == 'audio':
            self._on_voice(event.track)

    def _on_server_channel(self, event: webrtc.RTCDataChannelEvent) -> None:
        # the server opens an event channel of its own and uses it instead of ours
        if event.channel.label == 'events':
            self._events = event.channel
            self._listen(event.channel)

    def _listen(self, channel: webrtc.RTCDataChannel) -> None:
        def on_message(event: webrtc.MessageEvent) -> None:
            if isinstance(event.data, (str, bytes)):
                message: Message = json.loads(event.data)
                self._on_message(message)

        def on_close(_event: webrtc.Event) -> None:
            if channel is self._events:
                self.closed.set()

        channel.on('message', on_message)
        channel.on('close', on_close)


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
    """A conversation with the model, from the first connection to hanging up."""

    def __init__(self, args: argparse.Namespace, console: Console) -> None:
        self.args = args
        self.console = console
        self.microphone = Microphone()
        self.microphone_track = webrtc.MediaStreamTrackGenerator('audio')
        self.speakers = Speakers()
        self.connection: Connection | None = None
        self.tasks: list[asyncio.Task[None]] = []
        self.speaking: dict[str, str] = {}  # who says each transcript, by its id
        self.assistant_spoke_at = 0.0
        self.reconnecting = False  # the server asked for a new connection
        self.completed = asyncio.Event()

    async def run(self) -> None:
        """Talks until the interaction completes. Cancel it to hang up."""
        self.console.log(f'Calling {self.args.model}...')
        interaction_id = await create_interaction(self.args)

        connection = await self._connect(interaction_id)
        self.console.log('Connected, say something! (Ctrl+C to hang up)')
        self.microphone.start()
        self.tasks.append(asyncio.create_task(self._send_microphone()))

        while True:
            await connection.closed.wait()
            connection.close()
            if self.completed.is_set():
                return
            if not self.reconnecting:
                msg = 'The connection is lost'
                raise CallError(msg)

            self.console.log('The server asked to reconnect...')
            connection = await self._connect(interaction_id)

    async def close(self) -> None:
        """Ends the interaction, then releases everything."""
        if self.connection is not None:
            await self._complete(self.connection)
            self.connection.close()

        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

        self.microphone.close()
        self.speakers.close()
        self.console.log('Bye!')

    async def _connect(self, interaction_id: str) -> Connection:
        self.reconnecting = False
        self.connection = Connection(self.microphone_track, self._on_voice, self._on_message)
        await self.connection.open(interaction_id, self.args.api_key)
        return self.connection

    async def _complete(self, connection: Connection) -> None:
        """Asks the server to end the interaction, if it's still there to ask."""
        if not connection.opened.is_set() or connection.closed.is_set():
            return

        self.console.log('Hanging up...')
        connection.send('interaction.complete')
        try:
            await asyncio.wait_for(self.completed.wait(), 5)
        except asyncio.TimeoutError:
            self.console.log("The server didn't confirm the end of the call")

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

    def _on_voice(self, track: webrtc.MediaStreamTrack) -> None:
        self.tasks.append(asyncio.create_task(self._play(track)))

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

    def _on_message(self, message: Message) -> None:
        kind = message.get('event_type')
        if kind == 'output.transcript.start':
            speaker = 'You' if message.get('source') == 'user' else 'Assistant'
            self.speaking[message.get('transcript_id', '')] = speaker
        elif kind == 'output.transcript.delta':
            self._on_transcript(message)
        elif kind == 'output.interrupted':
            self.speakers.clear()
        elif kind == 'interaction.requires_reconnection':
            # the server closes the connection next
            self.reconnecting = True
        elif kind == 'interaction.completed':
            self.completed.set()
            if self.connection is not None:
                self.connection.close()
        elif kind == 'error':
            self.console.log(f'API error: {message.get("error")}')
        else:
            self.console.debug(f'Event {kind}')

    def _on_transcript(self, message: Message) -> None:
        # interim text is a guess, the final one follows
        if message.get('transcription_type') != 'interim':
            speaker = self.speaking.get(message.get('transcript_id', ''), 'Assistant')
            self.console.transcript(speaker, message.get('text', ''))


def peak(samples: bytes | bytearray) -> float:
    """The peak level of 16-bit samples, from 0 to 1."""
    return max((abs(value) for value in array('h', samples)), default=0) / 32768


def parse_args() -> argparse.Namespace:
    """The options of the command line."""
    parser = argparse.ArgumentParser(description='Voice chat with Gemini Live over WebRTC.')
    parser.add_argument('--api-key', default=os.environ.get('GEMINI_API_KEY'), help='default: $GEMINI_API_KEY')
    parser.add_argument('--model', default='gemini-live-1', help='gemini-live-1, the default, or gemini-live-duplex-1')
    parser.add_argument('--instructions', help='the system prompt')
    parser.add_argument('--voice', help='Fola, Kore, Puck, ...')
    parser.add_argument('--barge-in', action='store_true', help='keep the microphone open while the assistant speaks')
    parser.add_argument('-v', '--verbose', action='store_true', help='log the other events of the API too')
    args = parser.parse_args()

    if not args.api_key:
        parser.error('set GEMINI_API_KEY or pass --api-key')
    return args


async def main() -> None:
    """Runs a call until Ctrl+C."""
    args = parse_args()
    console = Console(verbose=args.verbose)
    call = LiveCall(args, console)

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
