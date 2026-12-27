#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The objects the steps work on."""

from __future__ import annotations

import gc
import random
import threading
import time
from typing import TYPE_CHECKING, NamedTuple, TypeVar

import webrtc

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Callable

T = TypeVar('T')
COLLECTION_INTERVAL_SPARING_THE_LOOP = 1


class ProcessorReader(NamedTuple):
    processor: webrtc.MediaStreamTrackProcessor
    reader: webrtc.ReadableStreamDefaultReader[webrtc.VideoFrame | webrtc.AudioData]


class GeneratorWriter(NamedTuple):
    writer: webrtc.WritableStreamDefaultWriter
    kind: str


class State:
    """The objects the steps work on, and what the steps share."""

    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)
        self.workers_lock = threading.Lock()
        self.connections: list[webrtc.RTCPeerConnection] = []
        self.channels: list[webrtc.RTCDataChannel] = []
        self.tracks: list[webrtc.MediaStreamTrack] = []
        self.processors: list[ProcessorReader] = []
        self.generators: list[GeneratorWriter] = []
        self.frames: list[webrtc.VideoFrame] = []
        self.tasks: list[threading.Thread | asyncio.Future[None]] = []
        self.transformers: list[webrtc.RTCRtpScriptTransformer] = []
        self.encoded: list[webrtc.RTCEncodedVideoFrame | webrtc.RTCEncodedAudioFrame] = []

    def pick(self, pool: list[T]) -> T | None:
        with self.workers_lock:
            return self.random.choice(pool) if len(pool) > 0 else None

    def pick_sender(self) -> tuple[webrtc.RTCPeerConnection, webrtc.RTCRtpSender] | None:
        """A connection and one of its senders, read once: another worker's close() empties them."""
        pc = self.pick(self.connections)
        if pc is None:
            return None
        senders = pc.get_senders()
        if len(senders) == 0:
            return None
        return pc, self.random.choice(senders)

    def drop(self, pool: list[T]) -> None:
        with self.workers_lock:
            if len(pool) > 0:
                pool.pop(self.random.randrange(len(pool)))

    def handler(self) -> Callable[[webrtc.Event], str | None]:
        """A handler doing something to a random object: closing, raising, referencing (a cycle), collecting."""
        target = self.pick([*self.connections, *self.channels, *self.tracks])
        action = self.random.randrange(5)
        last_collected = float('-inf')

        def handle(_event: webrtc.Event) -> str | None:
            nonlocal last_collected
            if action == 0 and target is not None:
                if isinstance(target, webrtc.MediaStreamTrack):
                    target.stop()
                else:
                    target.close()
            elif action == 1:
                msg = 'a handler raises'
                raise RuntimeError(msg)
            elif action == 2 and time.monotonic() - last_collected > COLLECTION_INTERVAL_SPARING_THE_LOOP:
                last_collected = time.monotonic()
                gc.collect()
            elif action == 3:
                return repr(target)
            return None

        return handle
