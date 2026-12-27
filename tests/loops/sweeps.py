#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Control over the sweeps, which release the states of closed loops: a collection sweeps, and so does a new state."""

from __future__ import annotations

import contextlib
import gc
from typing import TYPE_CHECKING

from webrtc.runtime.loops import LoopState

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Generator


def make_state_ahead_of_binding(loop: asyncio.AbstractEventLoop) -> None:
    """Makes the state of a loop, and sweeps, so that binding an object to the loop later doesn't."""
    _ = LoopState.of(loop)


@contextlib.contextmanager
def closed_loops_unswept() -> Generator[None, None, None]:
    gc.disable()
    try:
        yield
    finally:
        gc.enable()
