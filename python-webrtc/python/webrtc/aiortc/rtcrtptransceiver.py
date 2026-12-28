#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

import webrtc
from webrtc.aiortc._closing import run_every
from webrtc.aiortc._sdp_sections import MSID, first_group, media_formats, media_section
from webrtc.aiortc._utils import ORTC_UNSUPPORTED
from webrtc.aiortc.rtcrtpreceiver import RTCRtpReceiver
from webrtc.aiortc.rtcrtpsender import RTCRtpSender
from webrtc.aiortc.sdp import parameters_to_sdp

if TYPE_CHECKING:
    from typing_extensions import Self

    from webrtc.aiortc.rtcpeerconnection import RTCPeerConnection
    from webrtc.aiortc.rtcrtpparameters import RTCRtpCodecCapability


def _native_codec(codec: RTCRtpCodecCapability) -> webrtc.RTCRtpCodec:
    fmtp = parameters_to_sdp(codec.parameters)
    return webrtc.RTCRtpCodec(codec.mimeType, codec.clockRate, codec.channels, fmtp if fmtp != '' else None)


def _unique_by_last_position(codecs: list[RTCRtpCodecCapability]) -> list[RTCRtpCodecCapability]:
    unique: list[RTCRtpCodecCapability] = []
    for codec in reversed(codecs):
        if codec not in unique:
            unique.insert(0, codec)
    return unique


class RTCRtpTransceiver:
    _native: webrtc.RTCRtpTransceiver
    _pc: RTCPeerConnection
    _kind: str
    _sender: RTCRtpSender
    _receiver: RTCRtpReceiver
    _stopped: bool
    _direction_when_stopped: str | None
    _has_codec_preferences: bool

    def __init__(self, kind: str, receiver: RTCRtpReceiver, sender: RTCRtpSender, direction: str = 'sendrecv') -> None:
        raise NotImplementedError(ORTC_UNSUPPORTED)

    @classmethod
    def _of(cls, native: webrtc.RTCRtpTransceiver, pc: RTCPeerConnection) -> Self:
        transceiver = cls.__new__(cls)
        transceiver._native = native
        transceiver._pc = pc
        transceiver._kind = str(native.receiver.track.kind)
        transceiver._sender = RTCRtpSender._of(native.sender, transceiver)
        transceiver._receiver = RTCRtpReceiver._of(native.receiver, transceiver)

        transceiver._stopped = False
        transceiver._direction_when_stopped = None
        transceiver._has_codec_preferences = False
        return transceiver

    @property
    def kind(self) -> str:
        return self._kind

    @property
    def mid(self) -> str | None:
        return self._native.mid

    @property
    def receiver(self) -> RTCRtpReceiver:
        return self._receiver

    @property
    def sender(self) -> RTCRtpSender:
        return self._sender

    @property
    def stopped(self) -> bool:
        return self._stopped

    @property
    def currentDirection(self) -> str | None:
        direction = self._native.current_direction
        return str(direction) if direction is not None else None

    @property
    def direction(self) -> str:
        if self._direction_when_stopped is not None:
            return self._direction_when_stopped
        return str(self._native.direction)

    @direction.setter
    def direction(self, direction: str) -> None:
        self._native.direction = webrtc.RTCRtpTransceiverDirection(direction)

    def setCodecPreferences(self, codecs: list[RTCRtpCodecCapability]) -> None:
        sent = RTCRtpSender.getCapabilities(self.kind)
        received = RTCRtpReceiver.getCapabilities(self.kind)
        capabilities = [*sent.codecs, *received.codecs]
        if any(codec not in capabilities for codec in codecs):
            msg = 'Codec is not in capabilities'
            raise ValueError(msg)

        unique = _unique_by_last_position(codecs)
        try:
            self._native.set_codec_preferences([_native_codec(c) for c in unique])
        except webrtc.InvalidModificationError as e:
            raise ValueError(str(e)) from None
        self._has_codec_preferences = unique != []

    async def stop(self) -> None:
        self._pc._join_running_loop()
        await run_every((self._receiver.stop, self._sender.stop, self._stop_native))

    def _stop_native(self) -> None:
        self._direction_when_stopped = self.direction
        if not self._pc._closed:
            self._native.stop()
        self._stopped = True

    def _announced_track_id(self, sdp: str) -> str | None:
        section = media_section(sdp, self.mid) if self.mid is not None else ''
        track_id = first_group(MSID, section)
        if track_id is not None:
            return track_id

        native_track = self._sender._native_track
        return native_track.id if native_track is not None else None

    async def _send_first_answered_codec(self, answer: str) -> None:
        # libwebrtc: a sender takes the offer's first codec, but some peers only decode the answer's (RFC 3264 6.1)
        sender = self._sender._native
        for payload_type in media_formats(media_section(answer, self.mid)):
            parameters = sender.get_parameters()
            codec = next((c for c in parameters.codecs if str(c.payload_type) == payload_type), None)
            if codec is None or parameters.encodings == []:
                continue
            parameters.encodings[0].codec = webrtc.RTCRtpCodec(
                codec.mime_type, codec.clock_rate, codec.channels, codec.sdp_fmtp_line
            )
            with contextlib.suppress(webrtc.InvalidModificationError):
                await sender.set_parameters(parameters)
                return

    def _sending(self) -> bool:
        connected = self._pc._native.connection_state == webrtc.RTCPeerConnectionState.connected
        return connected and self.currentDirection in {'sendrecv', 'sendonly'}


__all__ = ['RTCRtpTransceiver']
