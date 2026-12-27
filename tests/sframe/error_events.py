#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The error events of decryptors, recorded."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from tests.helpers.waiting import wait_until
from tests.sframe.encrypted_call import TIMEOUT

if TYPE_CHECKING:
    import webrtc


class Errors:
    """Records the error events of a decryptor."""

    def __init__(self, target: webrtc.RTCRtpSFrameDecryptor | webrtc.SFrameDecryptorStream) -> None:
        self.events: list[webrtc.SFrameTransformErrorEvent] = []
        self._waiters: list[asyncio.Future[None]] = []
        target.on('error', self._on_error)

    def _on_error(self, event: webrtc.SFrameTransformErrorEvent) -> None:
        self.events.append(event)
        for waiter in self._waiters:
            if not waiter.done():
                waiter.set_result(None)

    async def wait(self) -> webrtc.SFrameTransformErrorEvent:
        if len(self.events) == 0:
            waiter = asyncio.get_running_loop().create_future()
            self._waiters.append(waiter)
            await asyncio.wait_for(waiter, TIMEOUT)
        return self.events[-1]

    async def wait_for(self, error_type: webrtc.SFrameTransformErrorEventType, key_id: int) -> None:
        """Waits for an error of a type and key id, as errors of frames sent before a key change may come first."""

        def arrived() -> bool:
            return any(event.error_type == error_type and event.key_id == key_id for event in self.events)

        await wait_until(arrived, f'a {error_type.value} error of key {key_id}', TIMEOUT)
