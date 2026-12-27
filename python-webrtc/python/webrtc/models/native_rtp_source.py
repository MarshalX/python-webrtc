#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The native form of the sources of received media."""

from __future__ import annotations

from typing import NamedTuple


class NativeRtpSource(NamedTuple):
    """A contributing or synchronization source, as the native receiver returns it.

    Attributes:
        is_synchronization (:obj:`bool`): Whether it is a synchronization source.
        source (:obj:`int`): Its SSRC or CSRC.
        timestamp (:obj:`float`): When its latest packet arrived, in milliseconds since the Unix epoch.
        rtp_timestamp (:obj:`int`): The RTP timestamp of that packet.
        audio_level (:obj:`int`, optional): The audio level of that packet in -dBov.
    """

    is_synchronization: bool
    source: int
    timestamp: float
    rtp_timestamp: int
    audio_level: int | None
