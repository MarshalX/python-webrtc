#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Whether dropped objects survive, are collected, or are released with their loop."""

from __future__ import annotations

import asyncio
import weakref
from typing import TYPE_CHECKING, NamedTuple, Protocol

import wrtc
from tests.helpers.native_objects import SETTLE_INTERVAL, SETTLE_TIMEOUT, collect, settled_alive
from tests.helpers.negotiation import release_stranded_candidates

if TYPE_CHECKING:
    from collections.abc import Sequence

Alive = dict[str, int]


class Wrapped(Protocol):
    """A wrapper or a transformer."""

    @property
    def _native_obj(self) -> object: ...


class Tracked(NamedTuple):
    """A weak reference and its ``wrtc._alive()`` type."""

    ref: weakref.ref[object]
    native: str


def track(obj: Wrapped) -> Tracked:
    return Tracked(weakref.ref(obj), type(obj._native_obj).__name__)


def _natively_alive(alive: Alive, before: Alive, dropped: Sequence[Tracked]) -> bool:
    return all(alive.get(t.native, 0) > before.get(t.native, 0) for t in dropped)


def _wrappers_are_gone(dropped: Sequence[Tracked]) -> bool:
    return all(t.ref() is None for t in dropped)


def _survive_a_collection(dropped: Sequence[Tracked], before: Alive) -> bool:
    collect()
    return all(t.ref() is not None for t in dropped) and _natively_alive(wrtc._alive(), before, dropped)


async def stay_alive_while_the_loop_runs(dropped: Sequence[Tracked], before: Alive) -> bool:
    """Whether the objects survive while the loop runs."""
    loop = asyncio.get_running_loop()
    collect()
    alive = wrtc._alive()

    deadline = loop.time() + SETTLE_TIMEOUT
    while loop.time() < deadline:
        await asyncio.sleep(SETTLE_INTERVAL)
        collect()
        current = wrtc._alive()
        if current == alive:
            break
        alive = current

    return _survive_a_collection(dropped, before)


async def are_collected_while_the_loop_runs(dropped: Sequence[Tracked]) -> bool:
    """Whether the wrappers die, unless nothing native was released for the settle wait."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + SETTLE_TIMEOUT
    fewest = sum(wrtc._alive().values())
    while True:
        collect()
        if _wrappers_are_gone(dropped):
            return True

        total = sum(wrtc._alive().values())
        still_releasing = total < fewest
        if still_releasing:
            deadline = loop.time() + SETTLE_TIMEOUT
            fewest = total
        if loop.time() > deadline:
            return False
        await asyncio.sleep(SETTLE_INTERVAL)


def are_released_with_the_loop(dropped: Sequence[Tracked], before: Alive) -> bool:
    """Whether everything died with the loop."""
    release_stranded_candidates()

    def released(alive: Alive, _factories: int) -> bool:
        return _wrappers_are_gone(dropped) and all(count <= before.get(name, 0) for name, count in alive.items())

    alive, factories = settled_alive(released)
    return released(alive, factories)


def survivors(dropped: Sequence[Tracked], before: Alive) -> str:
    """The wrappers alive, and the native counts that differ from those before the test."""
    alive = [t.native for t in dropped if t.ref() is not None]
    changed = {name: count for name, count in wrtc._alive().items() if count != before.get(name, 0)}
    counts = {name: (count, before.get(name, 0)) for name, count in changed.items()}
    return f'wrappers alive: {alive}, native counts (now, before): {counts}'
