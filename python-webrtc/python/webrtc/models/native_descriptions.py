#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The descriptions that a connection takes, in their native form."""

from __future__ import annotations

from typing import Union

import wrtc
from webrtc.models.rtc_session_description import RTCSessionDescription
from webrtc.models.rtc_session_description_init import RTCLocalSessionDescriptionInit, RTCSessionDescriptionInit

_Description = Union[RTCSessionDescription, RTCSessionDescriptionInit]


def description_init(description: _Description) -> wrtc.RTCSessionDescriptionInit:
    """The native form of a description to set."""
    if isinstance(description, RTCSessionDescription):
        return wrtc.RTCSessionDescriptionInit(description.type, description.sdp)
    if isinstance(description, RTCSessionDescriptionInit):
        return description._to_native()
    msg = f'expected an RTCSessionDescription, not {type(description).__name__}'
    raise TypeError(msg)


def local_init(
    description: _Description | RTCLocalSessionDescriptionInit | None,
) -> wrtc.RTCSessionDescriptionInit | None:
    """The native form of a local description to set, None if the connection has to create it."""
    if description is None:
        return None
    if not isinstance(description, RTCLocalSessionDescriptionInit):
        return description_init(description)

    if description.type is not None:
        return wrtc.RTCSessionDescriptionInit(description.type, description.sdp)
    if description.sdp != '':
        msg = 'the type of a description is required'
        raise TypeError(msg)
    return None
