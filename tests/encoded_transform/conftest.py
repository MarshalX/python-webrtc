#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Fixtures of the encoded transform tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

import webrtc

if TYPE_CHECKING:
    from collections.abc import Iterator

    from tests.encoded_transform.transformed_call import Pair


@pytest.fixture
def pair() -> Iterator[Pair]:
    caller = webrtc.RTCPeerConnection()
    callee = webrtc.RTCPeerConnection()
    yield caller, callee
    caller.close()
    callee.close()
