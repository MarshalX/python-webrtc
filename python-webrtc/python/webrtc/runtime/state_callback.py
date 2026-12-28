#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The callbacks this library schedules on an event loop."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from webrtc.runtime.loops import LoopState


class StateCallback:
    """A callback of a loop's state. A loop that ends without calling it drops it, which releases the state.

    Args:
        state (:obj:`LoopState`): The state.
    """

    __slots__ = ('state',)

    def __init__(self, state: LoopState) -> None:
        self.state = state

    def __del__(self) -> None:
        if self.state.loop_ended():
            self.state.release()
