#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Underlying sources the tests read from."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    import webrtc


class Chunks:
    """An underlying source of the given chunks, then closed."""

    def __init__(self, chunks: Iterable[object]) -> None:
        self.chunks = list(chunks)
        self.pulls = 0
        self.canceled: object = None

    def pull(self, controller: webrtc.ReadableStreamDefaultController) -> None:
        self.pulls += 1
        if len(self.chunks) > 0:
            controller.enqueue(self.chunks.pop(0))
        else:
            controller.close()

    def cancel(self, reason: object) -> None:
        self.canceled = reason


class Controlled:
    """An underlying source keeping its controller, for the test to enqueue or error."""

    controller: webrtc.ReadableStreamDefaultController

    def start(self, controller: webrtc.ReadableStreamDefaultController) -> None:
        self.controller = controller
