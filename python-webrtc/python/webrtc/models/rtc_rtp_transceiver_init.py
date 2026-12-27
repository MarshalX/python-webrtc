#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The options of a new transceiver."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar

import wrtc
from webrtc.enums import RTCRtpTransceiverDirection, RTCRtpTransceiverDirectionValue
from webrtc.exceptions import OperationError
from webrtc.models.rtp_parameters import RTCRtpCapabilities, RTCRtpCodec, RTCRtpEncodingParameters
from webrtc.utils.dictionary import Dictionary
from webrtc.utils.names import Alias, alias

if TYPE_CHECKING:
    import webrtc

_VALID_RID = re.compile(r'[A-Za-z0-9]{1,16}')


@dataclass
class RTCRtpTransceiverInit(Dictionary):
    """The options of a new transceiver, for :meth:`webrtc.RTCPeerConnection.add_transceiver`.

    It isn't changed by the call, so it can be reused. See :mdn:`RTCPeerConnection/addTransceiver`.

    Args:
        direction (:obj:`webrtc.RTCRtpTransceiverDirection`, optional): The preferred direction of the transceiver,
            or its value. It's ``sendrecv`` by default.
        streams (:obj:`list` of :obj:`webrtc.MediaStream`, optional): The local streams that the remote peer
            receives the sender's track in. They're signaled by their ids.
        send_encodings (:obj:`list` of :obj:`webrtc.RTCRtpEncodingParameters`, optional): The encodings of the
            sender, one per simulcast layer. With several, each needs a distinct ``rid``.

    Raises:
        ValueError: If the direction isn't a member of :obj:`webrtc.RTCRtpTransceiverDirection`.
    """

    direction: RTCRtpTransceiverDirection | RTCRtpTransceiverDirectionValue = RTCRtpTransceiverDirection.sendrecv
    streams: list[webrtc.MediaStream] = field(default_factory=list)
    send_encodings: list[RTCRtpEncodingParameters] = field(default_factory=list)

    _nested_types: ClassVar[dict[str, type[Dictionary]]] = {'send_encodings': RTCRtpEncodingParameters}

    def __post_init__(self) -> None:
        self.direction = RTCRtpTransceiverDirection(self.direction)

    def _check_send_encodings(self, kind: webrtc.MediaType) -> None:
        _check_rids([encoding.rid for encoding in self.send_encodings])

        codecs = [encoding.codec for encoding in self.send_encodings if encoding.codec is not None]
        if len(codecs) > 0:
            _check_can_send(codecs, kind)

    def _to_native(self, encodings_for_kind: list[RTCRtpEncodingParameters]) -> wrtc.RtpTransceiverInit:
        native = wrtc.RtpTransceiverInit()
        native.direction = self.direction
        native.sendEncodings = [encoding._to_native() for encoding in encodings_for_kind]
        native.streamIds = [stream.id for stream in self.streams]
        return native

    #: Alias for :attr:`send_encodings`
    sendEncodings: ClassVar[Alias[list[RTCRtpEncodingParameters]]] = alias('send_encodings')


def _check_rids(rids: list[str | None]) -> None:
    for rid in rids:
        if rid is not None and _VALID_RID.fullmatch(rid) is None:
            msg = f'{rid!r} is not a valid rid: 1 to 16 letters and digits'
            raise TypeError(msg)

    all_distinct = None not in rids and len(set(rids)) == len(rids)
    if len(rids) > 1 and not all_distinct:
        msg = 'every encoding needs a distinct rid when there are several'
        raise TypeError(msg)


def _check_can_send(codecs: list[RTCRtpCodec], kind: webrtc.MediaType) -> None:
    capabilities = RTCRtpCapabilities._supported(wrtc.RTCRtpSender, kind)
    supported: list[RTCRtpCodec] = capabilities.codecs if capabilities is not None else []
    for codec in codecs:
        if not any(candidate._matches(codec) for candidate in supported):
            msg = f'{codec.mime_type} can not be sent'
            raise OperationError(msg)
