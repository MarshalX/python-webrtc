#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The ICE transports the tests look at, and the values signaled to them."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import webrtc

MIN_PASSWORD_LENGTH = 22
PASSWORD = 'p' * MIN_PASSWORD_LENGTH
CANDIDATE = 'candidate:1 1 udp 2122260223 192.0.2.1 50000 typ host'


def local_parameters(transport: webrtc.RTCIceTransport) -> webrtc.RTCIceParameters:
    parameters = transport.get_local_parameters()
    assert parameters is not None
    return parameters


async def data_channel_ice_transport(pc: webrtc.RTCPeerConnection, label: str) -> webrtc.RTCIceTransport:
    """The ICE transport of a new data channel, once the offer is set locally."""
    pc.create_data_channel(label)
    await pc.set_local_description()
    assert pc.sctp is not None
    return pc.sctp.transport.ice_transport
