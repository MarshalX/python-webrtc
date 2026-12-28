#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

from typing import TYPE_CHECKING

from typing_extensions import Never

if TYPE_CHECKING:
    from collections.abc import Callable

    import webrtc


class NativeHandlers:
    """The handlers of a native object that emit its events again, aiortc's way.

    An event costs a task, so most are bound only once the application listens to them.

    Args:
        native: The native object.
        handlers: The handler of each event.
        always: The events bound from the start.
    """

    def __init__(
        self,
        native: webrtc.RTCPeerConnection | webrtc.RTCDataChannel,
        handlers: dict[str, Callable[[Never], object]],
        *,
        always: set[str],
    ) -> None:
        self._native = native
        self._handlers = handlers
        self._wanted = set(always)
        self._bound: set[str] = set()

    def listen(self, event: str, bind: Callable[[], None]) -> None:
        """Wants an event from now on, and calls ``bind``; if that is refused, the event isn't wanted after all.

        Args:
            event: The event the application listens to, native or not.
            bind: Calls :meth:`bind`, now or once a loop runs.
        """
        if event not in self._handlers or event in self._wanted:
            return

        self._wanted.add(event)
        try:
            bind()
        except BaseException:
            self._wanted.discard(event)
            raise

    def is_waiting(self, event: str) -> bool:
        """Whether the event is wanted, but not bound yet."""
        return event in self._wanted and event not in self._bound

    def bind(self) -> None:
        """Binds the events that are waiting, on the running loop."""
        for event in self._wanted - self._bound:
            self._native.on(event, self._handlers[event])  # pyrefly: ignore[no-matching-overload]
            self._bound.add(event)
