#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Steps of threads, the garbage collector and the loop."""

from __future__ import annotations

import asyncio
import gc
import threading

from tests.chaos.pools import State


class LoopSteps(State):
    """Steps of threads, the garbage collector and the loop."""

    async def reader_thread(self) -> None:
        """A thread reading the objects while the loop goes on."""
        connections = list(self.connections)
        tracks = list(self.tracks)

        def read() -> None:
            for _ in range(50):
                for pc in connections:
                    _ = pc.connection_state, pc.get_transceivers(), pc.sctp
                for track in tracks:
                    _ = track.ready_state, track.muted, track.enabled

        thread = threading.Thread(target=read, daemon=True)
        thread.start()
        self.tasks.append(thread)

    @staticmethod
    async def collect() -> None:
        gc.collect()

    async def pause(self) -> None:
        await asyncio.sleep(self.random.random() * 0.05)
