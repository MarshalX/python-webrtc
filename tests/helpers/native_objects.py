#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""How many native objects are alive, once a collection settled."""

from __future__ import annotations

import gc
import time
from typing import Callable

import wrtc

SETTLE_TIMEOUT = 2
SETTLE_INTERVAL = 0.05


def collect() -> None:
    """Collects twice: the first pass can free more garbage."""
    gc.collect()
    gc.collect()


def _alive_once_dispatched() -> tuple[dict[str, int], int]:
    wrtc._testing.dispatcher_idle()
    return wrtc._alive(), wrtc._alive_factories()


def settled_alive(released: Callable[[dict[str, int], int], bool] | None = None) -> tuple[dict[str, int], int]:
    """Native object and factory counts, polled until ``released`` (or two equal readings) or a stall in releases."""
    collect()
    alive, factories = _alive_once_dispatched()
    deadline = time.monotonic() + SETTLE_TIMEOUT
    fewest = sum(alive.values()) + factories
    while not (released is not None and released(alive, factories)) and time.monotonic() < deadline:
        time.sleep(SETTLE_INTERVAL)
        gc.collect()
        current = _alive_once_dispatched()
        settled = current == (alive, factories)
        if released is None and settled:
            break

        alive, factories = current
        total = sum(alive.values()) + factories
        still_releasing = total < fewest
        if still_releasing:
            deadline = time.monotonic() + SETTLE_TIMEOUT
            fewest = total
    return alive, factories
