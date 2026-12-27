#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Calls whose media goes through script or SFrame transforms, and the workers of these."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Union

import webrtc
from tests.helpers.negotiation import connect
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_progressing, wait_until

if TYPE_CHECKING:
    from collections.abc import Iterable

TIMEOUT = seconds(15)
KEY = bytes(range(16))
OTHER_KEY = bytes(range(1, 17))
SUITE = webrtc.SFrameCipherSuite.AES_128_GCM_SHA256_128
Frame = Union[webrtc.RTCEncodedVideoFrame, webrtc.RTCEncodedAudioFrame]


def ignore_rejection(write: asyncio.Future[None]) -> None:
    """Retrieves a write's outcome, so a rejection isn't logged."""
    if not write.cancelled():
        _ = write.exception()


class Worker:
    """Passes frames through, keeping the first ``hold`` ones; references ``owner`` (like its connection)."""

    def __init__(self, *, hold: int = 0, write: bool = True, owner: object = None) -> None:
        loop = asyncio.get_running_loop()
        self.hold = hold
        self.write = write
        self.owner = owner
        self.held: list[Frame] = []
        self.count = 0
        self.transformer: webrtc.RTCRtpScriptTransformer | None = None
        self.writer: webrtc.WritableStreamDefaultWriter[Frame] | None = None
        self.flowing: asyncio.Future[None] = loop.create_future()
        self.ended: asyncio.Future[None] = loop.create_future()

    async def __call__(self, event: webrtc.RTCTransformEvent) -> None:
        self.transformer = event.transformer
        reader = event.transformer.readable.get_reader()
        writer = event.transformer.writable.get_writer()
        self.writer = writer
        try:
            while True:
                result = await reader.read()
                if result.done:
                    break
                frame = result.value
                assert frame is not None
                self.count += 1
                if self.count >= 5 and not self.flowing.done():
                    self.flowing.set_result(None)

                if len(self.held) < self.hold:
                    self.held.append(frame)
                elif self.write:
                    writer.write(frame).add_done_callback(ignore_rejection)
        finally:
            self.ended.set_result(None)


def frames(workers: Iterable[Worker], up_to: int) -> int:
    """The frames the workers read, up to a count each: progress that stops once they have what's awaited."""
    return sum(min(w.count, up_to) for w in workers)


def all_done(futures: Iterable[asyncio.Future[None]]) -> bool:
    return all(future.done() for future in futures)


async def all_ended(workers: Iterable[Worker | Piped]) -> None:
    await asyncio.wait_for(asyncio.gather(*(w.ended for w in workers)), TIMEOUT)


async def media() -> list[webrtc.MediaStreamTrack]:
    constraints = webrtc.MediaStreamConstraints(audio=True, video=True)
    return (await webrtc.media_devices.get_user_media(constraints)).get_tracks()


async def script_call(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    *,
    hold: int = 0,
    owner: object = None,
) -> list[Worker]:
    """Sends audio and video through script transforms on both ends, and waits for frames to flow."""
    workers: list[Worker] = []
    for track in await media():
        sending = Worker(hold=hold, owner=owner)
        caller.add_track(track).transform = webrtc.RTCRtpScriptTransform(sending)
        workers.append(sending)

    def on_track(event: webrtc.RTCTrackEvent) -> None:
        receiving = Worker(hold=hold, owner=owner)
        event.receiver.transform = webrtc.RTCRtpScriptTransform(receiving)
        workers.append(receiving)

    callee.on('track', on_track)
    await connect(caller, callee)

    await wait_until(lambda: len(workers) == 4, 'the transforms of the receivers', TIMEOUT)
    await wait_progressing(
        lambda: frames(workers, 5), lambda: all_done(w.flowing for w in workers), 'frames', stall=TIMEOUT
    )
    return workers


async def sframe_call(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, *, decryption_key: bytes = KEY
) -> list[webrtc.RTCRtpSFrameDecryptor]:
    """Sends audio and video encrypted with SFrame, decrypted with a key (the wrong one makes errors)."""
    for track in await media():
        encryptor = webrtc.RTCRtpSFrameEncryptor(webrtc.RTCRtpSFrameEncryptorOptions(SUITE))
        await encryptor.set_encryption_key(KEY, 1)
        caller.add_track(track).transform = encryptor

    decryptors: list[webrtc.RTCRtpSFrameDecryptor] = []

    async def on_track(event: webrtc.RTCTrackEvent) -> None:
        decryptor = webrtc.RTCRtpSFrameDecryptor(webrtc.SFrameTransformOptions(SUITE))
        event.receiver.transform = decryptor
        decryptors.append(decryptor)
        await decryptor.add_decryption_key(decryption_key, 1)

    callee.on('track', on_track)
    await connect(caller, callee)
    await wait_until(lambda: len(decryptors) == 2, 'the decryptors', TIMEOUT)
    return decryptors


class Piped:
    """A worker piping its frames through SFrame streams, which the test drops midway."""

    def __init__(self) -> None:
        self.encryptor = webrtc.SFrameEncryptorStream(webrtc.SFrameTransformOptions(SUITE))
        self.decryptor = webrtc.SFrameDecryptorStream(webrtc.SFrameTransformOptions(SUITE))
        self.decryptor.on('error', lambda _event: None)
        self.started: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.ended: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    async def __call__(self, event: webrtc.RTCTransformEvent) -> None:
        await self.encryptor.set_encryption_key(KEY, 3)
        await self.decryptor.add_decryption_key(KEY, 3)
        transformer = event.transformer
        self.started.set_result(None)

        with contextlib.suppress(Exception):
            through = transformer.readable.pipe_through(self.encryptor)
            through = through.pipe_through(self.decryptor)
            await through.pipe_to(transformer.writable)
        self.ended.set_result(None)
