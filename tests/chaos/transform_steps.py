#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Steps of encoded transforms, SFrame and encoded frames."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

import webrtc
from tests.chaos.pools import State
from tests.helpers.media import copy_frame

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

    import wrtc


def _ignore_rejection_without_the_transform(future: asyncio.Future[None]) -> None:
    if not future.cancelled():
        _ = future.exception()


class TransformSteps(State):
    """Steps of encoded transforms, SFrame and encoded frames."""

    def _parts(self) -> list[webrtc.RTCRtpSender | webrtc.RTCRtpReceiver]:
        return [part for pc in self.connections for part in (*pc.get_senders(), *pc.get_receivers())]

    def _worker_of_a_random_mode(self) -> Callable[[webrtc.RTCTransformEvent], Coroutine[object, object, None]]:
        mode = self.random.choice(['pass', 'drop', 'hold', 'idle'])

        async def worker(event: webrtc.RTCTransformEvent) -> None:
            transformer = event.transformer
            self.transformers.append(transformer)
            if mode == 'idle':
                return
            reader = transformer.readable.get_reader()
            writer = transformer.writable.get_writer()
            while True:
                result = await reader.read()
                if result.done or result.value is None:
                    return
                if mode == 'hold' and len(self.encoded) < 200:
                    self.encoded.append(result.value)
                elif mode == 'pass':
                    writer.write(result.value).add_done_callback(_ignore_rejection_without_the_transform)

        return worker

    async def script_transform(self) -> None:
        part = self.pick(self._parts())
        if part is not None:
            part.transform = webrtc.RTCRtpScriptTransform(self._worker_of_a_random_mode())

    async def sframe_transform(self) -> None:
        part = self.pick(self._parts())
        if part is None:
            return
        suite = self.random.choice(list(webrtc.SFrameCipherSuite))
        key_length = self.random.choice([0, 16, 32])
        key = bytes(self.random.randrange(256) for _ in range(key_length))
        if isinstance(part, webrtc.RTCRtpSender):
            encryptor = webrtc.RTCRtpSFrameEncryptor(webrtc.RTCRtpSFrameEncryptorOptions(suite))
            if self.random.random() < 0.8:
                await encryptor.set_encryption_key(key, self.random.randrange(4))
            part.transform = encryptor
        else:
            decryptor = webrtc.RTCRtpSFrameDecryptor(webrtc.SFrameTransformOptions(suite))
            await decryptor.add_decryption_key(key, self.random.randrange(4))
            decryptor.on('error', self.random.choice([self.handler(), self._keep_frame]))
            part.transform = decryptor

    def _keep_frame(self, event: webrtc.SFrameTransformErrorEvent) -> None:
        if isinstance(event.frame, (webrtc.RTCEncodedVideoFrame, webrtc.RTCEncodedAudioFrame)):
            self.encoded.append(event.frame)

    async def remove_transform(self) -> None:
        part = self.pick(self._parts())
        if part is not None:
            part.transform = None

    async def rotate_key(self) -> None:
        part = self.pick(self._parts())
        transform = part.transform if part is not None else None
        key = bytes(range(self.random.choice([1, 16])))
        key_id = self.random.randrange(4)
        if isinstance(transform, webrtc.RTCRtpSFrameEncryptor):
            await transform.set_encryption_key(key, key_id)
        elif isinstance(transform, webrtc.RTCRtpSFrameDecryptor):
            if self.random.random() < 0.5:
                await transform.add_decryption_key(key, key_id)
            else:
                await transform.remove_decryption_key(key_id)

    async def write_frame(self) -> None:
        """Writes a held frame, or a copy, to any transformer: frames of others are dropped."""
        frame = self.pick(self.encoded)
        transformer = self.pick(self.transformers)
        if frame is None or transformer is None:
            return

        if self.random.random() < 0.3:
            frame = copy_frame(frame)
        if self.random.random() < 0.5:
            frame.data = bytearray(self.random.randrange(2000))
        native = frame._native
        if self.random.random() < 0.5 and native is not None:
            self._write_past_the_checks_of_python(transformer, native)
            return
        if not transformer.writable.locked:
            writer = transformer.writable.get_writer()
            writer.write(frame).add_done_callback(_ignore_rejection_without_the_transform)
            writer.release_lock()

    @staticmethod
    def _write_past_the_checks_of_python(
        transformer: webrtc.RTCRtpScriptTransformer, native: wrtc.RTCEncodedFrame
    ) -> None:
        transformer._native_obj.write(native, None)

    async def use_encoded_frame(self) -> None:
        frame = self.pick(self.encoded)
        if frame is None:
            return

        _ = frame.data
        _ = frame.get_metadata()
        if self.random.random() < 0.3:
            self.encoded.append(copy_frame(frame))
        if self.random.random() < 0.3:
            self.drop(self.encoded)

    async def key_frame(self) -> None:
        transformer = self.pick(self.transformers)
        if transformer is not None:
            request = self.random.choice([transformer.generate_key_frame, transformer.send_key_frame_request])
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(request(), 0.2)

    async def sframe_stream(self) -> None:
        suite = self.random.choice(list(webrtc.SFrameCipherSuite))
        encryptor = webrtc.SFrameEncryptorStream(webrtc.SFrameTransformOptions(suite))
        decryptor = webrtc.SFrameDecryptorStream(webrtc.SFrameTransformOptions(suite))
        decryptor.on('error', self.handler())
        await encryptor.set_encryption_key(b'key', 5)
        await decryptor.add_decryption_key(b'key', self.random.choice([5, 6]))

        writer = encryptor.writable.get_writer()
        blank = bytes(self.random.randrange(100))
        held = [frame for frame in self.encoded[-3:] if self.random.random() < 0.5]
        for chunk in [blank, *held]:
            writer.write(chunk).add_done_callback(_ignore_rejection_without_the_transform)
        if self.random.random() < 0.5:
            reader = encryptor.readable.pipe_through(decryptor).get_reader()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(reader.read(), 0.2)

    async def drop_transformer(self) -> None:
        self.drop(self.transformers)
