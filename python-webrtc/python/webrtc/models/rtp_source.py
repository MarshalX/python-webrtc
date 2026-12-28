#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The contributing and synchronization sources of the media a receiver received."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

from webrtc.utils.dictionary import Dictionary
from webrtc.utils.names import Alias, alias

if TYPE_CHECKING:
    from typing_extensions import Self

    from webrtc.models.native_rtp_source import NativeRtpSource

# spec: RFC 6464 and RFC 6465 levels are in -dBov, and 127 is silence
_SILENCE = 127


def _linear_audio_level(level: int) -> float:
    if level >= _SILENCE:
        return 0.0
    return 10 ** (-level / 20)


@dataclass(frozen=True)
class RTCRtpContributingSource(Dictionary):
    """A contributing source (CSRC) of the media an :obj:`webrtc.RTCRtpReceiver` received in the last 10 seconds.

    Also the base of :obj:`webrtc.RTCRtpSynchronizationSource`.

    See :mdn:`RTCRtpReceiver/getContributingSources`.

    Args:
        timestamp (:obj:`float`): When the latest packet from the source arrived, in milliseconds since
            the Unix epoch, on the same clock as :obj:`webrtc.RTCStats` timestamps.
        source (:obj:`int`): The CSRC or SSRC identifier of the source.
        rtp_timestamp (:obj:`int`): The RTP timestamp of the latest packet from the source.
        audio_level (:obj:`float`, optional): The audio level of the latest packet, linear from 0 (silence) to 1
            (0 dBov). It's converted from the level header extension, and is :obj:`None` if the packet had none.
    """

    timestamp: float
    source: int
    rtp_timestamp: int
    audio_level: float | None = None

    @classmethod
    def _from_native(cls, native: NativeRtpSource) -> Self:
        audio_level = _linear_audio_level(native.audio_level) if native.audio_level is not None else None
        return cls(native.timestamp, native.source, native.rtp_timestamp, audio_level)

    #: Alias for :attr:`rtp_timestamp`
    rtpTimestamp: ClassVar[Alias[int]] = alias('rtp_timestamp')
    #: Alias for :attr:`audio_level`
    audioLevel: ClassVar[Alias[float | None]] = alias('audio_level')


@dataclass(frozen=True)
class RTCRtpSynchronizationSource(RTCRtpContributingSource):
    """A synchronization source (SSRC) of the media an :obj:`webrtc.RTCRtpReceiver` received in the last 10 s.

    It has the members of :obj:`webrtc.RTCRtpContributingSource`.

    See :mdn:`RTCRtpReceiver/getSynchronizationSources`.
    """
