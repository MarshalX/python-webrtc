#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Calls whose media goes through script transforms."""

from __future__ import annotations

from typing import TYPE_CHECKING

import webrtc
from tests.helpers.negotiation import connect

if TYPE_CHECKING:
    from tests.encoded_transform.recorder import Recorder

Pair = tuple[webrtc.RTCPeerConnection, webrtc.RTCPeerConnection]


async def local_track(kind: str) -> webrtc.MediaStreamTrack:
    constraints = webrtc.MediaStreamConstraints(**{kind: True})
    stream = await webrtc.media_devices.get_user_media(constraints)
    return stream.get_tracks()[0]


async def transformed_call(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    kind: str,
    *,
    sender_worker: Recorder | None = None,
    receiver_worker: Recorder | None = None,
) -> tuple[webrtc.RTCRtpSender, webrtc.RTCRtpReceiver]:
    """Sends a track with transforms set before negotiation, and connects."""
    sender = caller.add_track(await local_track(kind))
    if sender_worker is not None:
        sender.transform = webrtc.RTCRtpScriptTransform(sender_worker)

    receivers: list[webrtc.RTCRtpReceiver] = []

    def on_track(event: webrtc.RTCTrackEvent) -> None:
        receivers.append(event.receiver)
        if receiver_worker is not None:
            event.receiver.transform = webrtc.RTCRtpScriptTransform(receiver_worker)

    callee.on('track', on_track)
    await connect(caller, callee)

    assert len(receivers) == 1
    return sender, receivers[0]
