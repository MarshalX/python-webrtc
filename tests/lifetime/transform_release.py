#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Whether transforms, frames and what they reference are released."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import wrtc
from tests.helpers.native_objects import collect, settled_alive
from tests.helpers.waiting import QUIET_PERIOD

if TYPE_CHECKING:
    import weakref
    from collections.abc import Iterable, Sequence

SECONDS_WITHOUT_A_RELEASE_IN_A_LEAK = 10


def survivors(refs: Iterable[weakref.ref[object]]) -> list[weakref.ref[object]]:
    return [ref for ref in refs if ref() is not None]


async def settled(baseline: dict[str, int]) -> dict[str, int]:
    """What's alive once back to the baseline, or once nothing was released for a while: queued events go first."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + SECONDS_WITHOUT_A_RELEASE_IN_A_LEAK
    fewest = sum(wrtc._alive().values())
    while True:
        await asyncio.sleep(QUIET_PERIOD)
        collect()
        alive = wrtc._alive()
        # race: a sleep may outlast the deadline, so what it released is looked at first
        total = sum(alive.values())
        still_releasing = total < fewest
        if still_releasing:
            fewest = total
            deadline = loop.time() + SECONDS_WITHOUT_A_RELEASE_IN_A_LEAK
        if alive == baseline or loop.time() > deadline:
            return alive


def released_with_the_loop(refs: Sequence[weakref.ref[object]], baseline: dict[str, int], factories: int) -> bool:
    """Whether everything died with the loop."""

    def released(alive: dict[str, int], factories_alive: int) -> bool:
        within = all(count <= baseline.get(name, 0) for name, count in alive.items())
        return within and factories_alive <= factories and all(ref() is None for ref in refs)

    alive, factories_alive = settled_alive(released)
    return released(alive, factories_alive)
