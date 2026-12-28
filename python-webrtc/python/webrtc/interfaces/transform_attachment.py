#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Attaches transforms to the senders and receivers of a connection."""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeVar, Union

import wrtc
from webrtc.enums import MediaType, RTCRtpTransceiverDirection
from webrtc.interfaces.rtc_rtp_script_transform import RTCRtpScriptTransform
from webrtc.runtime import lifetime
from webrtc.runtime.event_target import EventTarget

if TYPE_CHECKING:
    from typing_extensions import Never

    import webrtc

    _Transform = Union[webrtc.RTCRtpScriptTransform, webrtc.RTCRtpSFrameEncryptor, webrtc.RTCRtpSFrameDecryptor]

_SFrameTransformT = TypeVar('_SFrameTransformT', bound='webrtc.RTCRtpSFrameEncryptor | webrtc.RTCRtpSFrameDecryptor')

_DEPENDENCY_DESCRIPTOR = 'https://aomediacodec.github.io/av1-rtp-spec/#dependency-descriptor-rtp-header-extension'


def wrapped_transform(
    part: wrtc.RTCRtpSender | wrtc.RTCRtpReceiver,
    *,
    sframe: type[_SFrameTransformT],
    connection: webrtc.RTCPeerConnection | None,
) -> webrtc.RTCRtpScriptTransform | _SFrameTransformT | None:
    """The transform of a sender or receiver, whose SFrame transforms are of the given class."""
    native = part.transform
    if isinstance(native, wrtc.SFrameTransform):
        return sframe._wrap(native, connection=connection)
    if isinstance(native, wrtc.RTCRtpScriptTransform):
        return RTCRtpScriptTransform._wrap(native, connection=connection)
    return None


def _native_transform(
    transform: _Transform | None, sframe: type[webrtc.RTCRtpSFrameEncryptor | webrtc.RTCRtpSFrameDecryptor]
) -> wrtc._RtpTransform | None:
    if transform is None:
        return None
    if not isinstance(transform, (RTCRtpScriptTransform, sframe)):
        msg = (
            f'transform must be an RTCRtpScriptTransform, an {sframe.__name__} or None, not {type(transform).__name__}'
        )
        raise TypeError(msg)
    return transform._native_obj


def _event_target_of(transform: object) -> EventTarget[Never] | None:
    if isinstance(transform, RTCRtpScriptTransform):
        return transform._transformer_unless_recreated
    return transform if isinstance(transform, EventTarget) else None


def set_transform(
    part: wrtc.RTCRtpSender | wrtc.RTCRtpReceiver,
    transform: _Transform | None,
    *,
    sframe: type[webrtc.RTCRtpSFrameEncryptor | webrtc.RTCRtpSFrameDecryptor],
    connection: webrtc.RTCPeerConnection | None,
) -> None:
    """Sets a sender or receiver transform; the new one is kept while it has handlers, the old one is let go."""
    native = _native_transform(transform, sframe)
    target = _event_target_of(transform)
    previous_at_the_swap = part._setTransform(native)
    # race: only the part that got the transform sets its connection, another one may have tried to
    if transform is not None and transform._connection is None:
        transform._connection = connection
    replaced = None
    if isinstance(previous_at_the_swap, (wrtc.RTCRtpScriptTransform, wrtc.SFrameTransform)):
        replaced = _event_target_of(lifetime.find(previous_at_the_swap))
    for changed in (replaced, target):
        if changed is not None:
            changed._keep()
    if isinstance(transform, sframe) and connection is not None:
        _negotiate_key_frame_marks_outside_encrypted_payload(connection, part)


def _negotiate_key_frame_marks_outside_encrypted_payload(
    connection: webrtc.RTCPeerConnection, part: wrtc.RTCRtpSender | wrtc.RTCRtpReceiver
) -> None:
    transceiver = _transceiver_of(connection, part)
    if transceiver is None or transceiver.kind != MediaType.video:
        return
    extensions = transceiver.getHeaderExtensionsToNegotiate()
    for extension in extensions:
        if extension.uri == _DEPENDENCY_DESCRIPTOR and extension.direction == RTCRtpTransceiverDirection.stopped:
            extension.direction = RTCRtpTransceiverDirection.sendrecv
    transceiver.setHeaderExtensionsToNegotiate(extensions)


def _transceiver_of(
    connection: webrtc.RTCPeerConnection, part: wrtc.RTCRtpSender | wrtc.RTCRtpReceiver
) -> wrtc.RTCRtpTransceiver | None:
    for transceiver in connection._native_obj.getTransceivers():
        if part in {transceiver.sender, transceiver.receiver}:
            return transceiver
    return None
