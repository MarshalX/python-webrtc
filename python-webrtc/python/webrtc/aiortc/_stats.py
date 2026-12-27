#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

from typing import TYPE_CHECKING, TypeVar

from typing_extensions import TypedDict

import webrtc
from webrtc.aiortc._utils import DEFAULT_SAMPLE_RATE, datetime_of
from webrtc.aiortc.mediastreams import VIDEO_CLOCK_RATE
from webrtc.aiortc.stats import (
    RTCInboundRtpStreamStats,
    RTCOutboundRtpStreamStats,
    RTCRemoteInboundRtpStreamStats,
    RTCRemoteOutboundRtpStreamStats,
    RTCStatsReport,
    RTCTransportStats,
)

if TYPE_CHECKING:
    import datetime as dt

    from webrtc.aiortc.stats import RTCStats

_RTCP_FRACTION_LOST_STEPS = 256
_MAX_BYTE = 255
_T = TypeVar('_T')


def _value_or(value: _T | None, default: _T) -> _T:
    return value if value is not None else default


class _StreamFields(TypedDict, closed=True):
    timestamp: dt.datetime
    type: str
    id: str
    ssrc: int
    kind: str
    transportId: str


class _ReceivedFields(TypedDict, closed=True):
    packetsReceived: int
    packetsLost: int
    jitter: int


class _SentFields(TypedDict, closed=True):
    packetsSent: int
    bytesSent: int


def _stream_fields(stats: webrtc.RTCRtpStreamStats) -> _StreamFields:
    return _StreamFields(
        timestamp=datetime_of(stats.timestamp),
        type=str(stats.type),
        id=stats.id,
        ssrc=stats.ssrc,
        kind=stats.kind,
        transportId=_value_or(stats.transport_id, ''),
    )


def _clock_rate(stats: webrtc.RTCReceivedRtpStreamStats, report: webrtc.RTCStatsReport) -> int:
    codec = report.get(stats.codec_id) if stats.codec_id is not None else None
    if isinstance(codec, webrtc.RTCCodecStats) and codec.clock_rate is not None:
        return codec.clock_rate
    return VIDEO_CLOCK_RATE if stats.kind == 'video' else DEFAULT_SAMPLE_RATE


def _received_fields(stats: webrtc.RTCReceivedRtpStreamStats, report: webrtc.RTCStatsReport) -> _ReceivedFields:
    jitter_seconds = _value_or(stats.jitter, 0.0)
    return _ReceivedFields(
        packetsReceived=_value_or(stats.packets_received, 0),
        packetsLost=_value_or(stats.packets_lost, 0),
        jitter=round(jitter_seconds * _clock_rate(stats, report)),
    )


def _sent_fields(stats: webrtc.RTCSentRtpStreamStats) -> _SentFields:
    return _SentFields(packetsSent=_value_or(stats.packets_sent, 0), bytesSent=_value_or(stats.bytes_sent, 0))


def _rtcp_fraction_lost(stats: webrtc.RTCRemoteInboundRtpStreamStats) -> int:
    steps = round(_value_or(stats.fraction_lost, 0.0) * _RTCP_FRACTION_LOST_STEPS)
    return min(_MAX_BYTE, steps)


def _transport_stats(stats: webrtc.RTCTransportStats) -> RTCTransportStats:
    return RTCTransportStats(
        timestamp=datetime_of(stats.timestamp),
        type=str(stats.type),
        id=stats.id,
        packetsSent=_value_or(stats.packets_sent, 0),
        packetsReceived=_value_or(stats.packets_received, 0),
        bytesSent=_value_or(stats.bytes_sent, 0),
        bytesReceived=_value_or(stats.bytes_received, 0),
        iceRole=str(stats.ice_role) if stats.ice_role is not None else '',
        dtlsState=str(stats.dtls_state),
    )


def _converted_stats(  # ruff: ignore[too-many-return-statements]
    stats: webrtc.RTCStats, report: webrtc.RTCStatsReport, track_ids: dict[str | None, str]
) -> RTCStats | None:
    if isinstance(stats, webrtc.RTCInboundRtpStreamStats):
        return RTCInboundRtpStreamStats(**_stream_fields(stats), **_received_fields(stats, report))

    if isinstance(stats, webrtc.RTCRemoteInboundRtpStreamStats):
        return RTCRemoteInboundRtpStreamStats(
            **_stream_fields(stats),
            **_received_fields(stats, report),
            roundTripTime=_value_or(stats.round_trip_time, 0.0),
            fractionLost=_rtcp_fraction_lost(stats),
        )

    if isinstance(stats, webrtc.RTCOutboundRtpStreamStats):
        return RTCOutboundRtpStreamStats(
            **_stream_fields(stats), **_sent_fields(stats), trackId=track_ids.get(stats.mid, '')
        )

    if isinstance(stats, webrtc.RTCRemoteOutboundRtpStreamStats):
        milliseconds = stats.remote_timestamp
        remote_timestamp = datetime_of(milliseconds) if milliseconds is not None else None
        return RTCRemoteOutboundRtpStreamStats(
            **_stream_fields(stats), **_sent_fields(stats), remoteTimestamp=remote_timestamp
        )

    if isinstance(stats, webrtc.RTCTransportStats):
        return _transport_stats(stats)
    return None


def converted_report(report: webrtc.RTCStatsReport, track_ids: dict[str | None, str]) -> RTCStatsReport:
    converted = RTCStatsReport()
    for stats in report.values():
        item = _converted_stats(stats, report, track_ids)
        if item is not None:
            converted.add(item)
    return converted
