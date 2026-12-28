#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Types the tests share, and values of a wrong one."""

from __future__ import annotations

from typing import Callable, TypeVar, cast

import webrtc

CreatePC = Callable[..., webrtc.RTCPeerConnection]
_T = TypeVar('_T')


def mistyped(value: object) -> _T:
    """A value of the wrong type, passed where a test checks that the library rejects it at runtime."""
    return cast('_T', value)
