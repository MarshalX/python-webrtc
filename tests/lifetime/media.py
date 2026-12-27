#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Media of the lifetime tests: a microphone stream, and a track received."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import webrtc

if TYPE_CHECKING:
    from collections.abc import Awaitable


async def received_track_event(event: Awaitable[webrtc.Event]) -> webrtc.RTCTrackEvent:
    received = await event
    assert isinstance(received, webrtc.RTCTrackEvent)
    return received


def user_audio_stream() -> webrtc.MediaStream:
    """A microphone stream, from a loop of its own."""
    return asyncio.run(webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(audio=True)))
