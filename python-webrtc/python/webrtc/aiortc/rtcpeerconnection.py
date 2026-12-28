#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
from typing import TYPE_CHECKING, Callable

from pyee.asyncio import AsyncIOEventEmitter
from typing_extensions import override

import webrtc
from webrtc.aiortc._closing import close_everything
from webrtc.aiortc._descriptions import (
    END_OF_CANDIDATES,
    invalid_media,
    kind_without_common_codec,
    native_description,
    public_description,
    with_bitrates_the_application_changed,
    with_rewritten_parameters,
)
from webrtc.aiortc._native_handlers import NativeHandlers
from webrtc.aiortc._native_sources import native_source
from webrtc.aiortc._sdp_sections import MSID, first_group, media_lines, media_section, sdp_of
from webrtc.aiortc._sent_media import stop_orientation_extension
from webrtc.aiortc._stats import converted_report
from webrtc.aiortc._utils import (
    KINDS,
    ice_state,
    log_failure,
    logger,
)
from webrtc.aiortc.exceptions import InternalError, InvalidAccessError, InvalidStateError, OperationError
from webrtc.aiortc.mediastreams import MediaStreamTrack
from webrtc.aiortc.rtcconfiguration import RTCConfiguration
from webrtc.aiortc.rtcdatachannel import RTCDataChannel, RTCDataChannelParameters
from webrtc.aiortc.rtcdtlstransport import RTCDtlsTransport
from webrtc.aiortc.rtcicetransport import RTCIceGatherer
from webrtc.aiortc.rtcrtpreceiver import RemoteStreamTrack, RTCRtpReceiver
from webrtc.aiortc.rtcrtptransceiver import RTCRtpTransceiver
from webrtc.aiortc.rtcsctptransport import RTCSctpTransport
from webrtc.aiortc.rtcsessiondescription import RTCSessionDescription  # ruff: ignore[typing-only-first-party-import]
from webrtc.aiortc.sdp import candidate_to_sdp
from webrtc.utils.tasks import outlived_its_loop, settle

if TYPE_CHECKING:
    from webrtc.aiortc.rtcicetransport import RTCIceCandidate
    from webrtc.aiortc.rtcrtpparameters import ParametersDict
    from webrtc.aiortc.rtcrtpsender import RTCRtpSender
    from webrtc.aiortc.stats import RTCStatsReport

_ICE_SERVERS_TIMEOUT_SECS = 5
_DIRECTIONS = ('sendrecv', 'sendonly', 'recvonly', 'inactive')
_STATES_TAKING_LOCAL = {
    'offer': ('stable', 'have-local-offer'),
    'answer': ('have-remote-offer', 'have-local-pranswer'),
}
_STATES_TAKING_REMOTE = {
    'offer': ('stable', 'have-remote-offer'),
    'answer': ('have-local-offer', 'have-remote-pranswer'),
}


def _native_configuration(configuration: RTCConfiguration) -> webrtc.RTCConfiguration:
    servers = configuration.iceServers
    if servers is None:
        servers = RTCIceGatherer.getDefaultIceServers()
    return webrtc.RTCConfiguration(
        ice_servers=[webrtc.RTCIceServer(s.urls, s.username, s.credential) for s in servers],
        bundle_policy=webrtc.RTCBundlePolicy(configuration.bundlePolicy.value),
        always_negotiate_data_channels=configuration.alwaysNegotiateDataChannels,
    )


def _track_kind(kind: str) -> webrtc.MediaType:
    if kind not in KINDS:
        msg = f'Invalid track kind "{kind}"'
        raise InternalError(msg)
    return webrtc.MediaType(kind)


def _a_loop_is_running() -> bool:
    try:
        _ = asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _run_after_queued_events(callback: Callable[[], None]) -> None:
    asyncio.get_running_loop().call_soon(callback)


def _make_senders_rotate_frames(pc: webrtc.RTCPeerConnection) -> None:
    # libwebrtc: senders rotate frames before encoding them once the orientation extension isn't negotiated
    for transceiver in pc.get_transceivers():
        stop_orientation_extension(transceiver)


class RTCPeerConnection(AsyncIOEventEmitter):  # ruff: ignore[too-many-public-methods]
    def __init__(self, configuration: RTCConfiguration | None = None) -> None:
        super().__init__()
        native_configuration = _native_configuration(configuration if configuration is not None else RTCConfiguration())
        self._native = webrtc.RTCPeerConnection(native_configuration)
        self._closing: asyncio.Future[None] | None = None

        self._native_handlers = NativeHandlers(
            self._native,
            {
                'signalingstatechange': lambda _event: self.emit('signalingstatechange'),
                'icegatheringstatechange': self._ice_gathering_state_changed,
                'iceconnectionstatechange': lambda _event: self._emit_ice_state(),
                'connectionstatechange': self._connection_state_changed,
                'datachannel': self._datachannel,
                'track': self._track_added,
            },
            always={'icegatheringstatechange', 'connectionstatechange', 'datachannel', 'track'},
        )
        self._last_emitted = dict.fromkeys(
            ('icegatheringstatechange', 'iceconnectionstatechange', 'connectionstatechange'), 'new'
        )

        self._transceivers: dict[webrtc.RTCRtpTransceiver, RTCRtpTransceiver] = {}
        self._stream: webrtc.MediaStream | None = None
        self._added_parameters: dict[str, set[str]] = {}

        self._early_candidates: list[RTCIceCandidate | None] = []
        self._remote_candidates_ended = False
        self._gathering_waits: list[asyncio.Future[None]] = []
        self._gave_up_on_ice_servers = False

        self._dtls: dict[webrtc.RTCDtlsTransport, RTCDtlsTransport] = {}
        self._sctp: RTCSctpTransport | None = None
        self._watching_transports = False

        self._channels: list[RTCDataChannel] = []
        self._channels_to_bind: list[RTCDataChannel] = []
        self._bind_handlers()

    @property
    def signalingState(self) -> str:
        return self._native.signaling_state.value

    @property
    def connectionState(self) -> str:
        state = self._native.connection_state
        if state == webrtc.RTCPeerConnectionState.new and self._ice_checks_started():
            return 'connecting'
        if state == webrtc.RTCPeerConnectionState.disconnected:
            return 'connected'
        # libwebrtc: the connection state fails one event after the ICE state
        if state == webrtc.RTCPeerConnectionState.connecting and self._native.ice_connection_state == 'failed':
            return 'failed'
        return state.value

    @property
    def iceConnectionState(self) -> str:
        state = self._native.ice_connection_state
        if state == webrtc.RTCIceConnectionState.new and self._ice_checks_started():
            return 'checking'
        return ice_state(state)

    @property
    def iceGatheringState(self) -> str:
        state = self._native.ice_gathering_state
        if self._gave_up_on_ice_servers and state == webrtc.RTCIceGatheringState.gathering:
            return 'complete'
        return state.value

    @property
    def localDescription(self) -> RTCSessionDescription | None:
        native = self._native.local_description
        if native is None:
            return None
        return public_description(native, candidates_ended=self._gave_up_on_ice_servers)

    @property
    def remoteDescription(self) -> RTCSessionDescription | None:
        native = self._native.remote_description
        if native is None:
            return None
        # libwebrtc: a parsed description loses its a=end-of-candidates
        description = public_description(native, candidates_ended=self._remote_candidates_ended)
        description.sdp = with_rewritten_parameters(description.sdp, self._without_added_parameters).sdp
        return description

    @property
    def sctp(self) -> RTCSctpTransport | None:
        if self._sctp is None and self._native.sctp is not None:
            self._sctp = RTCSctpTransport._of(self)
        return self._sctp

    async def addIceCandidate(self, candidate: RTCIceCandidate | None) -> None:
        if candidate is not None and candidate.sdpMid is None and candidate.sdpMLineIndex is None:
            msg = 'Candidate must have either sdpMid or sdpMLineIndex'
            raise ValueError(msg)

        self._bind_handlers()
        if self._native.remote_description is None:
            logger.warning('RTCPeerConnection addIceCandidate called without remote description')
            self._early_candidates.append(candidate)
            return
        await self._add_candidate(candidate)

    def addTrack(self, track: MediaStreamTrack) -> RTCRtpSender:
        self._check_open()
        _ = _track_kind(track.kind)
        self._check_no_sender(track)

        self._join_running_loop()
        source = native_source(track)
        native_sender = self._native.add_track(source.track, self._stream_of_every_track())
        native_transceiver = next(t for t in self._native.get_transceivers() if t.sender == native_sender)
        sender = self._transceiver(native_transceiver).sender
        sender._use(track, source)
        return sender

    def addTransceiver(self, trackOrKind: str | MediaStreamTrack, direction: str = 'sendrecv') -> RTCRtpTransceiver:
        self._check_open()
        track = trackOrKind if isinstance(trackOrKind, MediaStreamTrack) else None
        kind = _track_kind(track.kind if track is not None else str(trackOrKind))
        if direction not in _DIRECTIONS:
            msg = f'Invalid direction "{direction}"'
            raise InternalError(msg)

        init = webrtc.RTCRtpTransceiverInit(
            webrtc.RTCRtpTransceiverDirection(direction), [self._stream_of_every_track()]
        )
        if track is None:
            return self._transceiver(self._native.add_transceiver(kind, init))

        self._check_no_sender(track)
        self._join_running_loop()
        source = native_source(track)
        transceiver = self._transceiver(self._native.add_transceiver(source.track, init))
        transceiver.sender._use(track, source)
        return transceiver

    def removeTrack(self, sender: RTCRtpSender) -> None:
        self._check_open()
        self._native.remove_track(sender._native)
        sender._stop_pump()
        sender._use(None, None)

    def getReceivers(self) -> list[RTCRtpReceiver]:
        return [t.receiver for t in self.getTransceivers()]

    def getSenders(self) -> list[RTCRtpSender]:
        return [t.sender for t in self.getTransceivers()]

    def getTransceivers(self) -> list[RTCRtpTransceiver]:
        return [self._transceiver(t) for t in self._native.get_transceivers()]

    async def getStats(self) -> RTCStatsReport:
        return self._stats(await self._native.get_stats())

    def createDataChannel(
        self,
        label: str,
        maxPacketLifeTime: int | None = None,
        maxRetransmits: int | None = None,
        ordered: bool = True,
        protocol: str = '',
        negotiated: bool = False,
        id: int | None = None,
    ) -> RTCDataChannel:
        if maxPacketLifeTime is not None and maxRetransmits is not None:
            msg = 'Cannot specify both maxPacketLifeTime and maxRetransmits'
            raise ValueError(msg)

        transport = self._sctp if self._sctp is not None else RTCSctpTransport._of(self)
        parameters = RTCDataChannelParameters(
            label, maxPacketLifeTime, maxRetransmits, ordered, protocol, negotiated, id
        )
        channel = RTCDataChannel(transport, parameters)
        self._sctp = transport
        return channel

    async def createOffer(self) -> RTCSessionDescription:
        self._check_open()
        self._bind_handlers()
        _make_senders_rotate_frames(self._native)
        return self._local_description(await self._native.create_offer())

    async def createAnswer(self) -> RTCSessionDescription:
        self._check_open()
        if self.signalingState not in {'have-remote-offer', 'have-local-pranswer'}:
            msg = f'Cannot create answer in signaling state "{self.signalingState}"'
            raise InvalidStateError(msg)

        self._bind_handlers()
        _make_senders_rotate_frames(self._native)
        return self._local_description(await self._native.create_answer())

    async def setLocalDescription(self, sessionDescription: RTCSessionDescription | None = None) -> None:
        self._check_open()
        description = sessionDescription
        if description is None:
            if self.signalingState == 'have-remote-offer':
                description = await self.createAnswer()
            else:
                description = await self.createOffer()
        self._check_description(description, local=True)

        self._bind_handlers()
        await self._native.set_local_description(native_description(description))
        if description.type in {'answer', 'pranswer'}:
            await self._send_first_answered_codecs(description.sdp)
        self._follow_applied_description()
        await self._wait_for_gathering()
        self._emit_ice_state()

    async def setRemoteDescription(self, sessionDescription: RTCSessionDescription) -> None:
        self._check_description(sessionDescription, local=False)
        self._bind_handlers()

        rewritten = with_rewritten_parameters(sessionDescription.sdp, with_bitrates_the_application_changed)
        applied = dataclasses.replace(sessionDescription, sdp=rewritten.sdp)
        await self._native.set_remote_description(native_description(applied))
        self._added_parameters = rewritten.added_parameters
        self._remote_candidates_ended = END_OF_CANDIDATES in sessionDescription.sdp
        self._follow_applied_description()

        candidates = self._early_candidates.copy()
        self._early_candidates.clear()
        for candidate in candidates:
            await self._add_candidate(candidate)
        self._emit_ice_state()

    async def close(self) -> None:
        if self._closing is not None and not outlived_its_loop(self._closing):
            await asyncio.shield(self._closing)
            return

        self._join_running_loop()
        self._closing = asyncio.get_running_loop().create_future()
        await close_everything(self, self._closing)

    @property
    def _closed(self) -> bool:
        return self._closing is not None

    def _check_open(self) -> None:
        if self._closed:
            msg = 'RTCPeerConnection is closed'
            raise InvalidStateError(msg)

    def _check_no_sender(self, track: MediaStreamTrack) -> None:
        if any(sender.track is track for sender in self.getSenders()):
            msg = 'Track already has a sender'
            raise InvalidAccessError(msg)

    def _check_description(self, description: RTCSessionDescription, *, local: bool) -> None:
        states = (_STATES_TAKING_LOCAL if local else _STATES_TAKING_REMOTE).get(description.type)
        if states is not None and self.signalingState not in states:
            msg = f'Cannot handle {description.type} in signaling state "{self.signalingState}"'
            raise InvalidStateError(msg)

        answer = description.type in {'answer', 'pranswer'}
        error = invalid_media(description.sdp, answer=answer)
        if error is None and answer:
            offer = self._native.remote_description if local else self._native.local_description
            if media_lines(description.sdp) != media_lines(sdp_of(offer)):
                error = 'Media sections in answer do not match offer'
        if error is not None:
            raise ValueError(error)

        if local:
            return
        kind = kind_without_common_codec(description.sdp)
        if kind is not None:
            msg = f'Failed to set remote {kind} description send parameters'
            raise OperationError(msg)

    @override
    def _add_event_handler(self, event: str, k: Callable[..., object], v: Callable[..., object]) -> None:
        self._native_handlers.listen(event, self._bind_handlers)
        super()._add_event_handler(event, k, v)

    def _join_running_loop(self) -> None:
        if _a_loop_is_running() and not self._closed:
            self._native._claim_for_running_loop()

    def _bind_handlers(self) -> None:
        if not _a_loop_is_running() or self._closed:
            return

        self._join_running_loop()
        if self._native_handlers.is_waiting('iceconnectionstatechange'):
            state_before_listening = self.iceConnectionState
            self._last_emitted['iceconnectionstatechange'] = state_before_listening
        self._native_handlers.bind()

        for channel in self._channels_to_bind.copy():
            channel._native_handlers.bind()
            self._channels_to_bind.remove(channel)

    def _bind_channel(self, channel: RTCDataChannel) -> None:
        if channel not in self._channels_to_bind:
            self._channels_to_bind.append(channel)
        self._bind_handlers()

    def _ice_gathering_state_changed(self, _event: webrtc.Event) -> None:
        state = self._native.ice_gathering_state
        if state == webrtc.RTCIceGatheringState.complete:
            self._end_gathering_waits()
        elif state == webrtc.RTCIceGatheringState.gathering:
            self._gave_up_on_ice_servers = False
        self._emit_changed('icegatheringstatechange', self.iceGatheringState)

    def _connection_state_changed(self, _event: webrtc.Event) -> None:
        self._start_senders()
        if self._native.connection_state == webrtc.RTCPeerConnectionState.connected and not self._watching_transports:
            self._watching_transports = True
            _run_after_queued_events(self._watch_transports)
        self._emit_changed('connectionstatechange', self.connectionState)

    def _emit_ice_state(self) -> None:
        self._emit_changed('iceconnectionstatechange', self.iceConnectionState)
        self._emit_changed('connectionstatechange', self.connectionState)

    def _emit_changed(self, name: str, state: str) -> None:
        if self._last_emitted[name] != state:
            self._last_emitted[name] = state
            self.emit(name)

    def _datachannel(self, event: webrtc.RTCDataChannelEvent) -> None:
        channel = RTCDataChannel._of_remote_peer(event.channel, self)
        if self._sctp is not None:
            self._sctp.emit('datachannel', channel)
        self.emit('datachannel', channel)

    def _track_added(self, event: webrtc.RTCTrackEvent) -> None:
        receiver = self._transceiver(event.transceiver).receiver
        if receiver._track is None:
            remote_sdp = sdp_of(self._native.remote_description)
            track_id = first_group(MSID, media_section(remote_sdp, event.transceiver.mid))
            receiver._track = RemoteStreamTrack._of(event.track, receiver, track_id)
            self.emit('track', receiver._track)

    def _ice_checks_started(self) -> bool:
        return self._native.remote_description is not None and self._has_local_media()

    def _has_local_media(self) -> bool:
        return '\nm=' in sdp_of(self._native.local_description)

    def _local_description(self, native: webrtc.RTCSessionDescriptionInit) -> RTCSessionDescription:
        description = public_description(native)
        for transceiver in self._transceivers.values():
            application_track = transceiver.sender._track
            native_id = transceiver._announced_track_id(description.sdp)
            if application_track is not None and native_id is not None:
                description.sdp = description.sdp.replace(native_id, application_track.id)
        return description

    def _without_added_parameters(self, codec: str, parameters: ParametersDict) -> ParametersDict:
        added = self._added_parameters.get(codec, set())
        return {k: v for k, v in parameters.items() if k not in added}

    def _follow_applied_description(self) -> None:
        current = set(self._native.get_transceivers())
        self._transceivers = {native: t for native, t in self._transceivers.items() if native in current}
        if self._watching_transports:
            self._watch_transports()
        self._start_senders()

    async def _send_first_answered_codecs(self, answer: str) -> None:
        for transceiver in list(self._transceivers.values()):
            if transceiver._has_codec_preferences and transceiver.direction in {'sendrecv', 'sendonly'}:
                await transceiver._send_first_answered_codec(answer)

    def _start_senders(self) -> None:
        for transceiver in self._transceivers.values():
            transceiver.sender._start()

    def _transceiver(self, native: webrtc.RTCRtpTransceiver) -> RTCRtpTransceiver:
        transceiver = self._transceivers.get(native)
        if transceiver is None:
            transceiver = RTCRtpTransceiver._of(native, self)
            self._transceivers[native] = transceiver
        return transceiver

    def _stream_of_every_track(self) -> webrtc.MediaStream:
        if self._stream is None:
            self._stream = webrtc.MediaStream()
        return self._stream

    def _stats(self, report: webrtc.RTCStatsReport) -> RTCStatsReport:
        track_ids = {t.mid: str(id(t.sender.track)) for t in self._transceivers.values()}
        return converted_report(report, track_ids)

    async def _add_candidate(self, candidate: RTCIceCandidate | None) -> None:
        if candidate is None:
            self._remote_candidates_ended = True
            native = None
        else:
            sdp = 'candidate:' + candidate_to_sdp(candidate)
            native = webrtc.RTCIceCandidateInit(sdp, candidate.sdpMid, candidate.sdpMLineIndex)

        try:
            await self._native.add_ice_candidate(native)
        except webrtc.OperationError:
            logger.warning('RTCPeerConnection addIceCandidate ignored a candidate of no media section: %s', candidate)

    async def _wait_for_gathering(self) -> None:
        if self._native.ice_gathering_state == webrtc.RTCIceGatheringState.complete or not self._has_local_media():
            return

        wait = asyncio.get_running_loop().create_future()
        self._gathering_waits.append(wait)
        try:
            await asyncio.wait_for(wait, _ICE_SERVERS_TIMEOUT_SECS)
        except asyncio.TimeoutError:
            self._gave_up_on_ice_servers = True
            self._emit_changed('icegatheringstatechange', self.iceGatheringState)
        finally:
            with contextlib.suppress(ValueError):
                self._gathering_waits.remove(wait)

    def _end_gathering_waits(self) -> None:
        waits = self._gathering_waits.copy()
        self._gathering_waits.clear()
        for wait in waits:
            settle(wait, None)

    def _dtls_transport(self, native: webrtc.RTCDtlsTransport) -> RTCDtlsTransport:
        transport = self._dtls.get(native)
        if transport is None:
            transport = RTCDtlsTransport._of(native, self)
            self._dtls[native] = transport
            if _a_loop_is_running():
                transport._watch()
        return transport

    def _watch_transports(self) -> None:
        if self._closed:
            return
        natives = [t.sender.transport for t in self._native.get_transceivers()]
        sctp = self._native.sctp
        if sctp is not None:
            natives.append(sctp.transport)
        self._dtls = {native: self._dtls_transport(native) for native in natives if native is not None}
        for transport in self._dtls.values():
            transport._watch()

    def _dtls_state_changed(self) -> None:
        if self._closed or not self._watching_transports:
            return
        # libwebrtc: a remote close is otherwise noticed only once ICE consent expires
        remote_closed = all(transport.state == 'closed' for transport in self._dtls.values())
        if remote_closed:
            task = asyncio.ensure_future(self.close())
            task.add_done_callback(functools.partial(log_failure, 'RTCPeerConnection.close'))


__all__ = ['RTCPeerConnection']
