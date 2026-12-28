#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Stats of a connection, its senders and its receivers."""

from __future__ import annotations

import json
import time
import warnings

import pytest

import webrtc
from tests.helpers.media import wait_until_unmuted
from tests.helpers.negotiation import connect
from tests.helpers.stats_reports import stats_of_type
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_for_event, wait_until
from webrtc.models import rtc_stats_report

ICE_TYPES = {'candidate-pair', 'local-candidate', 'remote-candidate'}


async def send_audio(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, stream: webrtc.MediaStream
) -> webrtc.MediaStreamTrack:
    """Connects, sending the audio of the stream, and returns the remote track once media arrives."""
    caller.add_track(stream.get_tracks()[0], stream)
    track_event = wait_for_event(callee, 'track')

    await connect(caller, callee)

    event = await track_event
    assert isinstance(event, webrtc.RTCTrackEvent)
    remote = event.track
    await wait_until_unmuted(remote)
    return remote


def ice_free_ids(report: webrtc.RTCStatsReport) -> set[str]:
    """The ids of the stats in a report, but of its candidate pair and candidates."""
    return {stats.id for stats in report.values() if stats.type not in ICE_TYPES}


@pytest.mark.asyncio
async def test_a_connection_reports_its_stats_as_their_dictionaries(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """A report of the connection has its stats, as the dictionaries of their types, with timestamps in milliseconds."""
    await send_audio(caller, callee, audio_stream)

    report = await caller.get_stats()
    assert isinstance(report, webrtc.RTCStatsReport)
    assert all(isinstance(stats, webrtc.RTCPeerConnectionStats) for stats in stats_of_type(report, 'peer-connection'))

    outbound = stats_of_type(report, webrtc.RTCStatsType.outbound_rtp)[0]
    assert isinstance(outbound, webrtc.RTCOutboundRtpStreamStats)
    assert outbound.kind == 'audio'
    assert outbound.type is webrtc.RTCStatsType.outbound_rtp
    assert abs(outbound.timestamp - time.time() * 1000) < 60_000

    [transport] = stats_of_type(report, 'transport')
    assert isinstance(transport, webrtc.RTCTransportStats)
    assert transport.dtls_state is webrtc.RTCDtlsTransportState.connected
    assert transport.dtlsState is transport.dtls_state

    [source] = stats_of_type(report, 'media-source')
    assert isinstance(source, webrtc.RTCAudioSourceStats)


@pytest.mark.asyncio
async def test_a_sender_reports_what_it_sends(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """A report of a sender has the stats of what it sends, and is the one of its track."""
    await send_audio(caller, callee, audio_stream)
    sender = caller.get_senders()[0]

    async def has_remote_inbound() -> bool:
        return len(stats_of_type(await sender.get_stats(), 'remote-inbound-rtp')) > 0

    await wait_until(has_remote_inbound, 'the first RTCP receiver report')

    sender_report = await sender.get_stats()
    track_report = await caller.get_stats(audio_stream.get_tracks()[0])

    assert len(stats_of_type(sender_report, 'outbound-rtp')) > 0
    assert len(stats_of_type(sender_report, 'inbound-rtp')) == 0
    # race: ICE may switch the selected pair between the two reports
    assert ice_free_ids(track_report) == ice_free_ids(sender_report)
    assert len(stats_of_type(track_report, 'candidate-pair')) == 1
    assert len(stats_of_type(sender_report, 'candidate-pair')) == 1


@pytest.mark.asyncio
async def test_a_receiver_reports_what_it_receives(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """A report of a receiver has the stats of what it receives."""
    await send_audio(caller, callee, audio_stream)
    receiver = callee.get_receivers()[0]

    async def receives() -> list[webrtc.RTCStats]:
        return stats_of_type(await receiver.get_stats(), 'inbound-rtp')

    await wait_until(receives, 'inbound-rtp stats')

    [inbound] = await receives()
    assert isinstance(inbound, webrtc.RTCInboundRtpStreamStats)
    assert inbound.track_identifier == receiver.track.id


@pytest.mark.asyncio
async def test_stopped_receiver_keeps_its_stats(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """A stopped receiver still reports inbound-rtp before the next negotiation."""
    await send_audio(caller, callee, audio_stream)
    [transceiver] = callee.get_transceivers()

    async def receives() -> list[webrtc.RTCStats]:
        return stats_of_type(await transceiver.receiver.get_stats(), 'inbound-rtp')

    await wait_until(receives, 'inbound-rtp stats')

    transceiver.stop()

    for report in (await transceiver.receiver.get_stats(), await callee.get_stats()):
        [inbound] = stats_of_type(report, 'inbound-rtp')
        assert isinstance(inbound, webrtc.RTCInboundRtpStreamStats)
        assert inbound.track_identifier == transceiver.receiver.track.id


@pytest.mark.asyncio
async def test_stats_of_a_track_the_connection_does_not_send(
    pc: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream, audio_stream2: webrtc.MediaStream
) -> None:
    """Only the track of a sender of the connection selects stats."""
    pc.add_track(audio_stream.get_tracks()[0])

    with pytest.raises(webrtc.InvalidAccessError):
        await pc.get_stats(audio_stream2.get_tracks()[0])


@pytest.mark.asyncio
async def test_closed_connection_has_stats(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """A closed connection still has stats."""
    await send_audio(caller, callee, audio_stream)

    caller.close()

    assert len(stats_of_type(await caller.get_stats(), 'peer-connection')) > 0


@pytest.mark.asyncio
async def test_a_report_maps_its_stats_ids(pc: webrtc.RTCPeerConnection) -> None:
    """A report maps its stats ids."""
    report = await pc.get_stats()

    assert len(report) > 0
    assert len(report) == len(list(report)) == len(report.values())
    assert repr(report) == f'RTCStatsReport({len(report)} stats)'


@pytest.mark.asyncio
async def test_remote_audio_is_played_out(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """The audio device pulls playout, so received audio is decoded like in a browser playing it."""
    await send_audio(caller, callee, audio_stream)
    receiver = callee.get_receivers()[0]

    async def decoded() -> bool:
        inbound = stats_of_type(await receiver.get_stats(), 'inbound-rtp')
        if len(inbound) == 0:
            return False
        first = inbound[0]
        assert isinstance(first, webrtc.RTCInboundRtpStreamStats)
        received = first.total_samples_received
        return received is not None and received > 0

    await wait_until(decoded, 'decoded remote audio')


@pytest.mark.asyncio
async def test_call_stats_are_the_dictionaries_of_their_types(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, audio_stream: webrtc.MediaStream
) -> None:
    """Every stats of a call with audio, video and data has its dictionary."""
    video = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(video=True))
    audio_stream.add_track(video.get_tracks()[0])
    for track in audio_stream.get_tracks():
        caller.add_track(track, audio_stream)
    channel = caller.create_data_channel('stats')
    opened = wait_for_event(channel, 'open')

    async def reported() -> bool:
        return len(stats_of_type(await caller.get_stats(), 'remote-inbound-rtp')) > 0

    await connect(caller, callee)
    await opened
    await wait_until(reported, 'RTCP reports', timeout=seconds(20))

    for pc in (caller, callee):
        for stats in (await pc.get_stats()).values():
            assert isinstance(stats, rtc_stats_report._stats_class_of(stats.to_json())), stats


def report_of(*entries: dict[str, object]) -> webrtc.RTCStatsReport:
    """A report from the JSON of libwebrtc, with timestamps in microseconds."""
    return webrtc.RTCStatsReport._from_native(json.dumps(list(entries)))


CODEC = {
    'type': 'codec',
    'id': 'C',
    'timestamp': 1_000_000,
    'payloadType': 111,
    'transportId': 'T',
    'mimeType': 'audio/opus',
}


@pytest.mark.parametrize(
    ('entry', 'dictionary'),
    [
        (CODEC, webrtc.RTCCodecStats),
        ({'type': 'inbound-rtp', 'ssrc': 1, 'kind': 'audio', 'trackIdentifier': 't'}, webrtc.RTCInboundRtpStreamStats),
        ({'type': 'outbound-rtp', 'ssrc': 1, 'kind': 'video'}, webrtc.RTCOutboundRtpStreamStats),
        ({'type': 'remote-inbound-rtp', 'ssrc': 1, 'kind': 'audio'}, webrtc.RTCRemoteInboundRtpStreamStats),
        ({'type': 'remote-outbound-rtp', 'ssrc': 1, 'kind': 'audio'}, webrtc.RTCRemoteOutboundRtpStreamStats),
        ({'type': 'media-source', 'trackIdentifier': 't', 'kind': 'audio'}, webrtc.RTCAudioSourceStats),
        ({'type': 'media-source', 'trackIdentifier': 't', 'kind': 'video'}, webrtc.RTCVideoSourceStats),
        ({'type': 'media-playout', 'kind': 'audio'}, webrtc.RTCAudioPlayoutStats),
        ({'type': 'peer-connection'}, webrtc.RTCPeerConnectionStats),
        ({'type': 'data-channel', 'state': 'open'}, webrtc.RTCDataChannelStats),
        ({'type': 'transport', 'dtlsState': 'new'}, webrtc.RTCTransportStats),
        (
            {
                'type': 'candidate-pair',
                'transportId': 'T',
                'localCandidateId': 'L',
                'remoteCandidateId': 'R',
                'state': 'frozen',
            },
            webrtc.RTCIceCandidatePairStats,
        ),
        ({'type': 'local-candidate', 'transportId': 'T', 'candidateType': 'host'}, webrtc.RTCIceCandidateStats),
        ({'type': 'remote-candidate', 'transportId': 'T', 'candidateType': 'prflx'}, webrtc.RTCIceCandidateStats),
        (
            {'type': 'certificate', 'fingerprint': 'AB', 'fingerprintAlgorithm': 'sha-256', 'base64Certificate': 'MII'},
            webrtc.RTCCertificateStats,
        ),
    ],
)
def test_stats_are_the_dictionary_of_their_type(entry: dict[str, object], dictionary: type[webrtc.RTCStats]) -> None:
    """Each type of stats is the dictionary the specification defines for it."""
    report = report_of({**entry, 'id': 'S', 'timestamp': 1_500_000})

    stats = report['S']

    assert type(stats) is dictionary
    assert stats.id == 'S'
    assert stats.timestamp == 1500
    assert stats_of_type(report, str(entry['type'])) == [stats]


def test_members_have_both_names_and_converted_enums() -> None:
    """Members have snake_case names and camelCase aliases, enums are converted, and unknown members are dropped."""
    report = report_of(
        {
            'type': 'outbound-rtp',
            'id': 'O',
            'timestamp': 0,
            'ssrc': 1,
            'kind': 'video',
            'bytesSent': 10,
            'qualityLimitationReason': 'cpu',
            'qualityLimitationDurations': {'cpu': 1.5, 'none': 0},
            'googSomething': 'x',
        },
        {
            'type': 'local-candidate',
            'id': 'L',
            'timestamp': 0,
            'transportId': 'T',
            'candidateType': 'host',
            'address': '',
        },
    )

    outbound = report['O']
    assert isinstance(outbound, webrtc.RTCOutboundRtpStreamStats)
    assert outbound.bytes_sent == outbound.bytesSent == 10
    assert outbound.packets_sent is None
    assert outbound.quality_limitation_reason is webrtc.RTCQualityLimitationReason.cpu
    assert outbound.quality_limitation_durations == {'cpu': 1.5, 'none': 0}
    assert not hasattr(outbound, 'goog_something')
    assert outbound.to_json() == {
        'timestamp': 0,
        'type': 'outbound-rtp',
        'id': 'O',
        'ssrc': 1,
        'kind': 'video',
        'bytesSent': 10,
        'qualityLimitationReason': 'cpu',
        'qualityLimitationDurations': {'cpu': 1.5, 'none': 0},
    }

    candidate = report['L']
    assert isinstance(candidate, webrtc.RTCIceCandidateStats)
    # libwebrtc: an address it doesn't expose is empty
    assert candidate.address is None
    assert candidate.candidate_type is webrtc.RTCIceCandidateType.host


def test_unknown_values_are_kept() -> None:
    """An enum value or a type of stats the specification lacks stays a str, and the type has the common members."""
    report = report_of(
        {'type': 'data-channel', 'id': 'D', 'timestamp': 0, 'state': 'opening'},
        {'type': 'csrc', 'id': 'X', 'timestamp': 0, 'contributorSsrc': 1},
    )

    channel = report['D']
    assert isinstance(channel, webrtc.RTCDataChannelStats)
    assert channel.state == 'opening'
    assert not isinstance(channel.state, webrtc.RTCDataChannelState)

    unknown = report['X']
    assert type(unknown) is webrtc.RTCStats
    assert unknown.type == 'csrc'
    assert unknown.to_json() == {'timestamp': 0, 'type': 'csrc', 'id': 'X'}


def test_stats_lacking_a_required_member(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stats libwebrtc reports without a required member of their dictionary have the common members only."""
    monkeypatch.setattr(rtc_stats_report, '_TYPES_WARNED_ABOUT', set())

    with pytest.warns(RuntimeWarning, match="'codec' stats lack a required member"):
        report = report_of({'type': 'codec', 'id': 'C', 'timestamp': 0, 'payloadType': 111})

    assert type(report['C']) is webrtc.RTCStats


def test_stats_lacking_a_required_member_warn_once_per_type(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fallback warns once per type of stats."""
    monkeypatch.setattr(rtc_stats_report, '_TYPES_WARNED_ABOUT', set())
    entry = {'type': 'certificate', 'timestamp': 0, 'fingerprint': 'AB'}

    with warnings.catch_warnings(record=True) as warned:
        warnings.simplefilter('always')
        report_of({**entry, 'id': 'A'}, {**entry, 'id': 'B'})
        report_of({**entry, 'id': 'C'})

    assert [warning.category for warning in warned] == [RuntimeWarning]


def test_stats_dictionaries_take_keywords_and_require_the_required() -> None:
    """Stats dictionaries take keyword members, require the required ones, and convert from and to JSON."""
    codec = webrtc.RTCCodecStats.from_json({**CODEC, 'clockRate': 48000})

    assert codec == webrtc.RTCCodecStats(
        id='C',
        type='codec',
        timestamp=1_000_000,
        payload_type=111,
        transport_id='T',
        mime_type='audio/opus',
        clock_rate=48000,
    )
    assert codec.type is webrtc.RTCStatsType.codec
    assert codec.channels is None
    assert webrtc.RTCCodecStats.from_json(codec.to_json()) == codec

    with pytest.raises(TypeError, match='missing the required member'):
        webrtc.RTCCodecStats(id='C', type='codec', timestamp=0, payload_type=111, transport_id='T')
    with pytest.raises(TypeError, match='has no member'):
        webrtc.RTCStats(id='C', type='codec', timestamp=0, bytes_sent=1)
