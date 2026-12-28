#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""What the tests look for in a stats report."""

from __future__ import annotations

import webrtc


def stats_of_type(report: webrtc.RTCStatsReport, stats_type: str) -> list[webrtc.RTCStats]:
    """The stats of a type in a report."""
    return [stats for stats in report.values() if stats.type == stats_type]


async def available_outgoing_bitrate(pc: webrtc.RTCPeerConnection) -> float | None:
    """The bandwidth estimate of the selected candidate pair, the only one that has it."""
    report = await pc.get_stats()
    for transport in stats_of_type(report, 'transport'):
        assert isinstance(transport, webrtc.RTCTransportStats)
        if transport.selected_candidate_pair_id is None:
            continue
        pair = report[transport.selected_candidate_pair_id]
        assert isinstance(pair, webrtc.RTCIceCandidatePairStats)
        return pair.available_outgoing_bitrate
    return None
