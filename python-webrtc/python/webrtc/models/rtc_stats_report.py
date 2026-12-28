#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The report of ``get_stats()``, read from the JSON of the engine."""

from __future__ import annotations

import copy
import json
import warnings
from collections.abc import Iterable, Iterator, Mapping
from typing import TYPE_CHECKING

from webrtc.models.rtc_stats import (
    RTCAudioPlayoutStats,
    RTCAudioSourceStats,
    RTCCertificateStats,
    RTCCodecStats,
    RTCDataChannelStats,
    RTCIceCandidatePairStats,
    RTCIceCandidateStats,
    RTCInboundRtpStreamStats,
    RTCMediaSourceStats,
    RTCOutboundRtpStreamStats,
    RTCPeerConnectionStats,
    RTCRemoteInboundRtpStreamStats,
    RTCRemoteOutboundRtpStreamStats,
    RTCStats,
    RTCTransportStats,
    RTCVideoSourceStats,
)

if TYPE_CHECKING:
    import webrtc

_STATS_BY_TYPE: Mapping[str, type[RTCStats]] = {
    'codec': RTCCodecStats,
    'inbound-rtp': RTCInboundRtpStreamStats,
    'outbound-rtp': RTCOutboundRtpStreamStats,
    'remote-inbound-rtp': RTCRemoteInboundRtpStreamStats,
    'remote-outbound-rtp': RTCRemoteOutboundRtpStreamStats,
    'media-playout': RTCAudioPlayoutStats,
    'peer-connection': RTCPeerConnectionStats,
    'data-channel': RTCDataChannelStats,
    'transport': RTCTransportStats,
    'candidate-pair': RTCIceCandidatePairStats,
    'local-candidate': RTCIceCandidateStats,
    'remote-candidate': RTCIceCandidateStats,
    'certificate': RTCCertificateStats,
}
_MEDIA_SOURCE_STATS_BY_KIND: Mapping[object, type[RTCStats]] = {
    'audio': RTCAudioSourceStats,
    'video': RTCVideoSourceStats,
}


def _stats_class_of(entry: Mapping[str, object]) -> type[RTCStats]:
    stats_type = entry.get('type')
    if stats_type == 'media-source':
        return _MEDIA_SOURCE_STATS_BY_KIND.get(entry.get('kind'), RTCMediaSourceStats)
    if not isinstance(stats_type, str):
        return RTCStats
    return _STATS_BY_TYPE.get(stats_type, RTCStats)


_TYPES_WARNED_ABOUT: set[object] = set()
_MICROSECONDS_PER_MILLISECOND = 1000


def _create_stats(entry: Mapping[str, object]) -> RTCStats:
    try:
        return _stats_class_of(entry).from_json(entry)
    except TypeError as error:
        stats_type = entry.get('type')
        if stats_type not in _TYPES_WARNED_ABOUT:
            _TYPES_WARNED_ABOUT.add(stats_type)
            msg = f'{stats_type!r} stats lack a required member, left as RTCStats: {error}'
            warnings.warn(msg, RuntimeWarning, stacklevel=2)
        return RTCStats.from_json(entry)


def _normalize_entry(entry: dict[str, object], track_ids_by_native_id: Mapping[str, str]) -> None:
    timestamp = entry.get('timestamp')
    if isinstance(timestamp, (int, float)):
        entry['timestamp'] = timestamp / _MICROSECONDS_PER_MILLISECOND

    stats_type = entry.get('type')
    track_id = entry.get('trackIdentifier')
    if stats_type == 'inbound-rtp' and isinstance(track_id, str) and track_id in track_ids_by_native_id:
        entry['trackIdentifier'] = track_ids_by_native_id[track_id]

    # libwebrtc: the address of a candidate that isn't exposed, like a peer-reflexive one, is empty
    if stats_type in {'local-candidate', 'remote-candidate'} and entry.get('address') == '':
        entry['address'] = None


def _copy_stats(stats: RTCStats) -> RTCStats:
    copied = copy.copy(stats)
    for name, value in vars(copied).items():
        if isinstance(value, dict):
            setattr(copied, name, dict(value))
    return copied


class RTCStatsReport(Mapping[str, RTCStats]):
    """The stats of a connection, a sender or a receiver, as a read-only mapping of stats ids to stats.

    Each value is the dictionary of its type, like :obj:`webrtc.RTCInboundRtpStreamStats` for ``'inbound-rtp'``.
    The ``track_identifier`` of inbound RTP stats is the :attr:`webrtc.MediaStreamTrack.id` of the remote track, and
    the ``address`` of a candidate is :obj:`None` when it isn't exposed, like for peer-reflexive ones.

    See :mdn:`RTCStatsReport`.

    Args:
        stats (:obj:`dict` of :obj:`str` to :obj:`webrtc.RTCStats`): The stats, by their ids.
    """

    def __init__(self, stats: Mapping[str, RTCStats]) -> None:
        self._stats = dict(stats)

    @classmethod
    def _from_native(cls, report: str, receivers: Iterable[webrtc.RTCRtpReceiver] = ()) -> RTCStatsReport:
        track_ids_by_native_id = {receiver.track._native_obj._nativeId: receiver.track.id for receiver in receivers}
        entries: list[dict[str, object]] = json.loads(report if report != '' else '[]')
        for entry in entries:
            _normalize_entry(entry, track_ids_by_native_id)

        all_stats = [_create_stats(entry) for entry in entries]
        return cls({stats.id: stats for stats in all_stats})

    def _copy(self) -> RTCStatsReport:
        return RTCStatsReport({stats_id: _copy_stats(stats) for stats_id, stats in self._stats.items()})

    def __getitem__(self, stats_id: str) -> RTCStats:
        return self._stats[stats_id]

    def __iter__(self) -> Iterator[str]:
        return iter(self._stats)

    def __len__(self) -> int:
        return len(self._stats)

    def __repr__(self) -> str:
        return f'RTCStatsReport({len(self)} stats)'
