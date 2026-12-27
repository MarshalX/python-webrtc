#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The options of an offer that the specification defines in terms of transceivers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from webrtc.enums import RTCRtpTransceiverDirection
from webrtc.models.rtc_rtp_transceiver_init import RTCRtpTransceiverInit

if TYPE_CHECKING:
    import webrtc


def apply_legacy_offer_option(
    connection: webrtc.RTCPeerConnection, kind: webrtc.MediaType, *, receive: bool | None
) -> None:
    """Applies ``offer_to_receive_audio`` or ``offer_to_receive_video`` to the transceivers of a connection."""
    if receive is None:
        return

    directions = RTCRtpTransceiverDirection
    transceivers = [t for t in connection.get_transceivers() if not t.stopped and t.receiver.track.kind == kind]
    if not receive:
        for transceiver in transceivers:
            if transceiver.direction == directions.sendrecv:
                transceiver.direction = directions.sendonly
            elif transceiver.direction == directions.recvonly:
                transceiver.direction = directions.inactive
    elif not any(t.direction in {directions.sendrecv, directions.recvonly} for t in transceivers):
        _ = connection.add_transceiver(kind, RTCRtpTransceiverInit(direction=directions.recvonly))
