#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""What an event loop or a connection keeps alive."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing_extensions import Never

    from webrtc.runtime.event_target import EventTarget


class Kept:
    """The objects their owner keeps alive, until the owner ends.

    It needs no lock. Adding stores the object, then looks whether the owner ended; ending does the opposite, so
    whichever comes last sees the other.
    """

    __slots__ = ('_ended', '_objects')

    def __init__(self) -> None:
        self._objects: set[EventTarget[Never]] = set()
        self._ended = False

    def add(self, target: EventTarget[Never]) -> None:
        """Keeps an object alive, unless the owner ended."""
        self._objects.add(target)
        if self._ended:
            self._objects.clear()

    def discard(self, target: EventTarget[Never]) -> None:
        """Lets go of an object, if it's kept."""
        self._objects.discard(target)

    def end(self) -> None:
        """Lets go of every object, and of those added later."""
        self._ended = True
        self._objects.clear()

    def objects(self) -> list[EventTarget[Never]]:
        """Returns the objects kept now."""
        return list(self._objects)

    def __contains__(self, target: EventTarget[Never]) -> bool:
        return target in self._objects
