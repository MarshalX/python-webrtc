#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""A mark at the end of frames, set by the transform of a sender."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tests.encoded_transform.recorder import Frame

MARK = 0xAB


def mark(frame: Frame) -> None:
    frame.data.append(MARK)


def unmark(frame: Frame) -> None:
    if len(frame.data) > 0 and frame.data[-1] == MARK:
        del frame.data[-1]
