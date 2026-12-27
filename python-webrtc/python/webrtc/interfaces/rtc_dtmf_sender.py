#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""DTMF tones sent over an audio sender."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

from typing_extensions import override

import wrtc
from webrtc.exceptions import InvalidCharacterError
from webrtc.interfaces.native_events import ToneChange
from webrtc.models.events import RTCDTMFToneChangeEvent, RTCDTMFToneChangeEventInit
from webrtc.runtime.event_target import UniformEventTarget
from webrtc.runtime.native_object import WebRTCObject

if TYPE_CHECKING:
    import webrtc

_TONES = re.compile(r'[0-9A-Da-d#*,]*')

_MIN_DURATION_MS = 40
_MAX_DURATION_MS = 6000
_MIN_INTER_TONE_GAP_MS = 30
_MAX_INTER_TONE_GAP_MS = 6000


class RTCDTMFSender(
    WebRTCObject[wrtc.RTCDTMFSender], UniformEventTarget[Literal['tonechange'], RTCDTMFToneChangeEvent]
):
    """Sends DTMF (telephone keypad) tones over an audio sender, from :attr:`webrtc.RTCRtpSender.dtmf`.

    See :mdn:`RTCDTMFSender`.

    Events:
        tonechange (:obj:`webrtc.RTCDTMFToneChangeEvent`): A tone started playing, or the last one ended
            (with an empty ``tone``).
    """

    __slots__ = ()

    _class = wrtc.RTCDTMFSender

    @override
    def _apply_event(self, name: str, *args: object) -> None:
        change = ToneChange._make(args)
        playout_ended = change.tone == ''
        self._native_obj._surfaceBuffer(change.tones_left, change.insertion, ended=playout_ended)

    @override
    def _create_event(self, name: str, *args: object) -> webrtc.Event | None:
        change = ToneChange._make(args)
        return RTCDTMFToneChangeEvent(name, RTCDTMFToneChangeEventInit(change.tone))

    def insert_dtmf(self, tones: str, duration: int = 100, inter_tone_gap: int = 70) -> None:
        """Queues tones to play, replacing the ones not played yet.

        Durations and gaps out of range are clamped to the nearest limit.

        See :mdn:`RTCDTMFSender/insertDTMF`.

        Args:
            tones (:obj:`str`): The tones: ``0`` to ``9``, ``A`` to ``D`` (any case), ``#``, ``*``, and ``,`` for a
                2-second pause. An empty string cancels the tones not played yet.
            duration (:obj:`int`, optional): The length of each tone in milliseconds, clamped to 40 to 6000.
            inter_tone_gap (:obj:`int`, optional): The pause after each tone in milliseconds, clamped to 30 to 6000.

        Raises:
            webrtc.InvalidStateError: If the sender can't send DTMF now.
            webrtc.InvalidCharacterError: If ``tones`` has another character.
        """
        self._native_obj._checkCanSend()
        if _TONES.fullmatch(tones) is None:
            msg = f'{tones!r} has characters that are not DTMF tones'
            raise InvalidCharacterError(msg)

        duration = min(max(int(duration), _MIN_DURATION_MS), _MAX_DURATION_MS)
        inter_tone_gap = min(max(int(inter_tone_gap), _MIN_INTER_TONE_GAP_MS), _MAX_INTER_TONE_GAP_MS)
        self._native_obj.insertDTMF(tones.upper(), duration, inter_tone_gap)

    @property
    def tone_buffer(self) -> str:
        """:obj:`str`: The tones not played yet, in upper case.

        See :mdn:`RTCDTMFSender/toneBuffer`.
        """
        return self._native_obj.toneBuffer

    @property
    def can_insert_dtmf(self) -> bool:
        """:obj:`bool`: Whether tones can be sent.

        That needs the sender to be negotiated to send with a telephone-event codec.
        See :mdn:`RTCDTMFSender/canInsertDTMF`.
        """
        return self._native_obj.canInsertDTMF

    #: Alias for :attr:`insert_dtmf`
    insertDTMF = insert_dtmf
    #: Alias for :attr:`tone_buffer`
    toneBuffer = tone_buffer
    #: Alias for :attr:`can_insert_dtmf`
    canInsertDTMF = can_insert_dtmf
