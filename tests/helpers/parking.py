#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Native threads held at a named point, so a test can look at what is between two of their steps."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

import wrtc
from tests.helpers.timing import seconds

if TYPE_CHECKING:
    from collections.abc import Generator

LIMIT = seconds(10)


class ParkingPoint:
    """A point of the native code, by the name in its ``Parking::StopHereIfHeld``."""

    def __init__(self, name: str) -> None:
        self._name = name

    def wait_for_thread(self) -> None:
        """Waits until a thread is held here."""
        assert wrtc._testing.parked(self._name, LIMIT), f'no thread came to {self._name}'

    async def thread_arrives(self) -> None:
        """Waits until a thread is held here, while the loop runs."""
        await asyncio.to_thread(self.wait_for_thread)


@contextlib.contextmanager
def parked(name: str) -> Generator[ParkingPoint, None, None]:
    """Holds the threads that come to a point until the end of the block.

    If the loop may wait for a held thread meanwhile, as in a handler, leave the block on another thread.

    Yields:
        ParkingPoint: The point.
    """
    wrtc._testing.park(name)
    try:
        yield ParkingPoint(name)
    finally:
        wrtc._testing.release(name)
