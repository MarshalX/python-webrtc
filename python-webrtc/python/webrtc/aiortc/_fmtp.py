#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The parameters of a codec in an fmtp line."""

from __future__ import annotations

from typing import TYPE_CHECKING

from webrtc.aiortc.sdp import parameters_from_sdp

if TYPE_CHECKING:
    from webrtc.aiortc.rtcrtpparameters import ParametersDict


def fmtp_parameters(fmtp: str | None) -> ParametersDict:
    return parameters_from_sdp(fmtp) if fmtp is not None and fmtp != '' else {}
