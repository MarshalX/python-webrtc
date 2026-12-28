#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Reads the tracks of a client."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import webrtc

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


async def read_track(
    track: webrtc.MediaStreamTrack,
    handle: Callable[[webrtc.AudioData | webrtc.VideoFrame], Awaitable[None]],
    *,
    max_buffer_size: int | None = None,
) -> None:
    """Hands each frame or audio chunk of a track to a function, closing it after, until the track ends.

    Args:
        track: The track.
        handle: The function.
        max_buffer_size: How many items wait before the oldest is dropped; the processor's default if :obj:`None`.
    """
    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track, max_buffer_size))
    reader = processor.readable.get_reader()
    loop = asyncio.get_running_loop()
    try:
        while True:
            result = await reader.read()
            media = result.value
            if result.done or media is None:
                return
            with media:
                await handle(media)
    finally:
        if not loop.is_closed():
            _ = asyncio.gather(reader.cancel(), return_exceptions=True)
            reader.release_lock()
