#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The connection between the local peer and a remote one."""

from __future__ import annotations

import functools
import sys
import warnings
from typing import TYPE_CHECKING, Callable, ClassVar, Literal, TypeVar, cast, overload

from typing_extensions import override

import wrtc
from webrtc.enums import MediaType, RTCIceGathererState, RTCSdpType, RTCSignalingState
from webrtc.exceptions import InvalidAccessError, InvalidStateError
from webrtc.interfaces import native_events
from webrtc.interfaces.legacy_offer_options import apply_legacy_offer_option
from webrtc.interfaces.media_stream import MediaStream
from webrtc.interfaces.media_stream_track import MediaStreamTrack
from webrtc.interfaces.rtc_data_channel import RTCDataChannel, RTCDataChannelInit, check_utf8_length
from webrtc.interfaces.rtc_dtls_transport import RTCDtlsTransport
from webrtc.interfaces.rtc_ice_transport import RTCIceTransport
from webrtc.interfaces.rtc_rtp_receiver import RTCRtpReceiver
from webrtc.interfaces.rtc_rtp_sender import RTCRtpSender
from webrtc.interfaces.rtc_rtp_transceiver import RTCRtpTransceiver
from webrtc.interfaces.rtc_sctp_transport import RTCSctpTransport
from webrtc.models.events import (
    RTCDataChannelEvent,
    RTCDataChannelEventInit,
    RTCPeerConnectionIceErrorEvent,
    RTCPeerConnectionIceErrorEventInit,
    RTCPeerConnectionIceEvent,
    RTCPeerConnectionIceEventInit,
    RTCTrackEvent,
    RTCTrackEventInit,
)
from webrtc.models.native_descriptions import _Description, description_init, local_init
from webrtc.models.rtc_certificate import RTCCertificate
from webrtc.models.rtc_configuration import RTCConfiguration
from webrtc.models.rtc_ice_candidate import RTCIceCandidate
from webrtc.models.rtc_offer_answer_options import RTCAnswerOptions, RTCOfferOptions
from webrtc.models.rtc_session_description import RTCSessionDescription
from webrtc.models.rtc_session_description_init import RTCLocalSessionDescriptionInit, RTCSessionDescriptionInit
from webrtc.models.rtc_stats_report import RTCStatsReport
from webrtc.runtime import lifetime
from webrtc.runtime.event import Event
from webrtc.runtime.event_target import EventTarget, HandlerDecorator
from webrtc.runtime.handlers import AnyHandler
from webrtc.runtime.kept import Kept
from webrtc.runtime.loops import LoopState, running_loop
from webrtc.runtime.native_calls import call_native, call_native_batched
from webrtc.runtime.native_object import WebRTCObject
from webrtc.runtime.operations import Operation, OperationsChain, later
from webrtc.utils.strings import usv_string

if TYPE_CHECKING:
    from typing_extensions import Self

    import webrtc
    from webrtc.models.rtc_certificate import AlgorithmIdentifier

_operations_lock = lifetime.fork_safe_lock()

_STATES_TO_SET_LOCAL_DESCRIPTION_IN = {
    RTCSdpType.offer: (RTCSignalingState.stable, RTCSignalingState.have_local_offer),
    RTCSdpType.answer: (RTCSignalingState.have_remote_offer, RTCSignalingState.have_local_pranswer),
    RTCSdpType.pranswer: (RTCSignalingState.have_remote_offer, RTCSignalingState.have_local_pranswer),
    RTCSdpType.rollback: (RTCSignalingState.have_local_offer,),
}
# spec: a remote offer can be set in any state, as a local one is rolled back
_STATES_TO_SET_REMOTE_DESCRIPTION_IN = {
    RTCSdpType.answer: (RTCSignalingState.have_local_offer, RTCSignalingState.have_remote_pranswer),
    RTCSdpType.pranswer: (RTCSignalingState.have_local_offer, RTCSignalingState.have_remote_pranswer),
    RTCSdpType.rollback: (RTCSignalingState.have_remote_offer,),
}


_PeerConnectionStateEvent = Literal[
    'negotiationneeded',
    'signalingstatechange',
    'iceconnectionstatechange',
    'icegatheringstatechange',
    'connectionstatechange',
]
_PeerConnectionEvent = Literal[_PeerConnectionStateEvent, 'icecandidate', 'icecandidateerror', 'track', 'datachannel']
_R = TypeVar('_R')


class RTCPeerConnection(WebRTCObject[wrtc.RTCPeerConnection], EventTarget[_PeerConnectionEvent]):
    """A connection to a remote peer, which negotiates and carries media tracks and data channels.

    The application exchanges descriptions (:meth:`create_offer`, :meth:`create_answer`) and ICE candidates
    with the remote peer over its own signaling channel. Operations that change the negotiation run one after
    another, in the order they're called. See :mdn:`RTCPeerConnection`.

    Events:
        negotiationneeded (:obj:`webrtc.Event`): Negotiation (an offer/answer exchange) is needed.
        icecandidate (:obj:`webrtc.RTCPeerConnectionIceEvent`): A local ICE candidate was gathered and should be
            sent to the remote peer. Its ``candidate`` is :obj:`None` once gathering is complete.
        icecandidateerror (:obj:`webrtc.RTCPeerConnectionIceErrorEvent`): A STUN or TURN server failed.
        signalingstatechange (:obj:`webrtc.Event`): :attr:`signaling_state` changed.
        iceconnectionstatechange (:obj:`webrtc.Event`): :attr:`ice_connection_state` changed.
        icegatheringstatechange (:obj:`webrtc.Event`): :attr:`ice_gathering_state` changed.
        connectionstatechange (:obj:`webrtc.Event`): :attr:`connection_state` changed.
        track (:obj:`webrtc.RTCTrackEvent`): A remote track was negotiated.
        datachannel (:obj:`webrtc.RTCDataChannelEvent`): The remote peer created a data channel.

    An open connection holds sockets and memory, also after it failed or when nothing references it. Always end it
    with :meth:`close`, or use it with ``async with``. Its event loop keeps it until the loop closes, and then one
    that is garbage collected while open emits a :obj:`ResourceWarning`.

    Args:
        configuration (:obj:`webrtc.RTCConfiguration`, optional): The configuration of the connection.
            The defaults of :obj:`webrtc.RTCConfiguration` are used if it's omitted.

    Raises:
        webrtc.InvalidSyntaxError: If an ICE server URL is invalid.
        webrtc.InvalidAccessError: If a TURN server has no credentials, or a certificate has expired.
        ValueError: If a member of the configuration is out of range.
        TypeError: If a member of the configuration has a wrong type, or a value its enum doesn't have.
    """

    _class = wrtc.RTCPeerConnection

    _METHODS_SURFACING_STATES: ClassVar[dict[str, str]] = {
        'signalingstatechange': '_surfaceSignalingState',
        'icegatheringstatechange': '_surfaceIceGatheringState',
    }
    _METHODS_CREATING_EVENTS: ClassVar[dict[str, str]] = {
        'negotiationneeded': '_negotiation_needed_event',
        'icecandidate': '_ice_candidate_event',
        'icecandidateerror': '_ice_candidate_error_event',
        'datachannel': '_data_channel_event',
        'track': '_track_event',
    }

    __slots__ = ('_chain', '_deferred_negotiation_id', '_kept')

    _chain: OperationsChain | None
    _kept: Kept
    _deferred_negotiation_id: int | None

    @overload
    def on(self, name: _PeerConnectionStateEvent, handler: None = None) -> HandlerDecorator[Event]: ...

    @overload
    def on(self, name: _PeerConnectionStateEvent, handler: Callable[[Event], _R]) -> Callable[[Event], _R]: ...

    @overload
    def on(
        self, name: Literal['icecandidate'], handler: None = None
    ) -> HandlerDecorator[RTCPeerConnectionIceEvent]: ...

    @overload
    def on(
        self, name: Literal['icecandidate'], handler: Callable[[RTCPeerConnectionIceEvent], _R]
    ) -> Callable[[RTCPeerConnectionIceEvent], _R]: ...

    @overload
    def on(
        self, name: Literal['icecandidateerror'], handler: None = None
    ) -> HandlerDecorator[RTCPeerConnectionIceErrorEvent]: ...

    @overload
    def on(
        self, name: Literal['icecandidateerror'], handler: Callable[[RTCPeerConnectionIceErrorEvent], _R]
    ) -> Callable[[RTCPeerConnectionIceErrorEvent], _R]: ...

    @overload
    def on(self, name: Literal['track'], handler: None = None) -> HandlerDecorator[RTCTrackEvent]: ...

    @overload
    def on(self, name: Literal['track'], handler: Callable[[RTCTrackEvent], _R]) -> Callable[[RTCTrackEvent], _R]: ...

    @overload
    def on(self, name: Literal['datachannel'], handler: None = None) -> HandlerDecorator[RTCDataChannelEvent]: ...

    @overload
    def on(
        self, name: Literal['datachannel'], handler: Callable[[RTCDataChannelEvent], _R]
    ) -> Callable[[RTCDataChannelEvent], _R]: ...

    def on(self, name: _PeerConnectionEvent, handler: AnyHandler | None = None) -> object:
        """Registers a handler of an event of the connection, listed above. Can be used as a decorator.

        Args:
            name (:obj:`str`): The name of the event, like ``'icecandidate'``.
            handler (:obj:`callable`, optional): A function or a coroutine function called with the event object.
                If omitted, a decorator is returned.

        Returns:
            :obj:`callable`: The handler, or a decorator registering it.

        Raises:
            ValueError: If the connection has no such event.
            RuntimeError: If called outside of a running event loop.
            webrtc.InvalidStateError: If the connection is used from another event loop, which is still open.
        """
        return self._add(name, handler, once=False)

    @overload
    def once(self, name: _PeerConnectionStateEvent, handler: None = None) -> HandlerDecorator[Event]: ...

    @overload
    def once(self, name: _PeerConnectionStateEvent, handler: Callable[[Event], _R]) -> Callable[[Event], _R]: ...

    @overload
    def once(
        self, name: Literal['icecandidate'], handler: None = None
    ) -> HandlerDecorator[RTCPeerConnectionIceEvent]: ...

    @overload
    def once(
        self, name: Literal['icecandidate'], handler: Callable[[RTCPeerConnectionIceEvent], _R]
    ) -> Callable[[RTCPeerConnectionIceEvent], _R]: ...

    @overload
    def once(
        self, name: Literal['icecandidateerror'], handler: None = None
    ) -> HandlerDecorator[RTCPeerConnectionIceErrorEvent]: ...

    @overload
    def once(
        self, name: Literal['icecandidateerror'], handler: Callable[[RTCPeerConnectionIceErrorEvent], _R]
    ) -> Callable[[RTCPeerConnectionIceErrorEvent], _R]: ...

    @overload
    def once(self, name: Literal['track'], handler: None = None) -> HandlerDecorator[RTCTrackEvent]: ...

    @overload
    def once(self, name: Literal['track'], handler: Callable[[RTCTrackEvent], _R]) -> Callable[[RTCTrackEvent], _R]: ...

    @overload
    def once(self, name: Literal['datachannel'], handler: None = None) -> HandlerDecorator[RTCDataChannelEvent]: ...

    @overload
    def once(
        self, name: Literal['datachannel'], handler: Callable[[RTCDataChannelEvent], _R]
    ) -> Callable[[RTCDataChannelEvent], _R]: ...

    def once(self, name: _PeerConnectionEvent, handler: AnyHandler | None = None) -> object:
        """Registers a handler that is removed after its first call. Can be used as a decorator.

        Args:
            name (:obj:`str`): The name of the event, like ``'track'``.
            handler (:obj:`callable`, optional): A function or a coroutine function called with the event object.
                If omitted, a decorator is returned.

        Returns:
            :obj:`callable`: The handler, or a decorator registering it.

        Raises:
            ValueError: If the connection has no such event.
            RuntimeError: If called outside of a running event loop.
            webrtc.InvalidStateError: If the connection is used from another event loop, which is still open.
        """
        return self._add(name, handler, once=True)

    def __init__(self, configuration: webrtc.RTCConfiguration | None = None) -> None:
        native_configuration = configuration._to_native() if configuration is not None else None
        super().__init__(wrtc.RTCPeerConnection(native_configuration))
        _ = self._attach()

    @override
    def _init_native(self, native_obj: wrtc.RTCPeerConnection | None) -> None:
        super()._init_native(native_obj)
        self._chain = None
        self._kept = Kept()
        self._deferred_negotiation_id = None

    def _operation(self) -> Operation:
        if self._chain is None:
            # race: allocated before the check, as a finalizer that it runs may create the chain too
            created = OperationsChain(self._dispatch_deferred_negotiation, self._is_closed)
            with _operations_lock:
                if self._chain is None:
                    self._chain = created
        self._claim_for_running_loop()
        return self._chain.operation()

    def _is_closed(self) -> bool:
        return self.signaling_state == RTCSignalingState.closed

    def _dispatch_deferred_negotiation(self) -> None:
        state = self._state()
        if state is None:
            return
        event_id = self._take_deferred_negotiation()
        if event_id is None:
            return

        dispatch = functools.partial(self._dispatch, 'negotiationneeded', event_id)
        ended_on_another_thread = state.loop is not running_loop()
        if ended_on_another_thread:
            state.post(dispatch)
        else:
            _ = state.loop.call_soon(dispatch)

    def _take_deferred_negotiation(self) -> int | None:
        with _operations_lock:
            event_id, self._deferred_negotiation_id = self._deferred_negotiation_id, None
        return event_id

    @override
    def _keep(self) -> None:
        state = self._state()
        if state is None:
            return
        state.kept.add(self)
        if self._is_closed():
            state.kept.discard(self)

    def _check_state(self, operation: str, *allowed: RTCSignalingState) -> None:
        state = self.signaling_state
        if state == RTCSignalingState.closed:
            msg = f"Can not {operation}: the RTCPeerConnection's signalingState is 'closed'"
            raise InvalidStateError(msg)
        if len(allowed) > 0 and state not in allowed:
            msg = f'Can not {operation} in the {state} signaling state'
            raise InvalidStateError(msg)

    @override
    def _apply_event(self, name: str, *args: object) -> None:
        if name == native_events.GATHERING_COMPLETE:
            self._complete_gathering(native_events.GatheringComplete._make(args))
            return
        if name == native_events.TRANSPORT_STATE_CHANGE:
            self._change_transport_state(native_events.TransportStateChange._make(args))
            return

        surface = self._METHODS_SURFACING_STATES.get(name)
        if surface is not None:
            getattr(self._native_obj, surface)(args[0])

        if name == 'signalingstatechange':
            _, descriptions_left_by_change = cast('tuple[RTCSignalingState, int]', args)
            self._native_obj._showDescriptionsOf(descriptions_left_by_change)

        candidates_of_local_description_change = name in {'icecandidate', 'icegatheringstatechange'}
        if candidates_of_local_description_change:
            self._native_obj._outdateDescriptions()

    def _complete_gathering(self, complete: native_events.GatheringComplete) -> None:
        state = complete.state
        ice_transports = RTCIceTransport._wrap_many(complete.transports, connection=self)
        for ice_transport in ice_transports:
            ice_transport._native_obj._surfaceGatheringState(RTCIceGathererState(state))
        self._native_obj._surfaceIceGatheringState(state)
        self._native_obj._outdateDescriptions()
        for ice_transport in ice_transports:
            ice_transport._dispatch('gatheringstatechange', state)
        self._dispatch('icegatheringstatechange', state)

        end_of_candidates = None
        self._dispatch('icecandidate', end_of_candidates)

    def _change_transport_state(self, change: native_events.TransportStateChange) -> None:
        if self._native_obj.signalingState == RTCSignalingState.closed:
            return

        change.surface(self._native_obj)
        wrapper = lifetime.find(change.transport) if change.transport is not None else None
        if isinstance(wrapper, (RTCIceTransport, RTCDtlsTransport)):
            if change.dispatches_statechange:
                wrapper._dispatch('statechange', change.state)
            else:
                wrapper._keep()
        if change.ice_connection_state is not None:
            self._dispatch('iceconnectionstatechange', change.ice_connection_state)
        if change.connection_state is not None:
            self._dispatch('connectionstatechange', change.connection_state)

    @override
    def _open(self) -> bool:
        return not self._is_closed()

    @override
    def _create_event(self, name: str, *args: object) -> webrtc.Event | None:
        creator_name = self._METHODS_CREATING_EVENTS.get(name)
        if creator_name is None:
            return super()._create_event(name, *args)
        creator: Callable[..., webrtc.Event | None] = getattr(self, creator_name)
        return creator(*args)

    def _negotiation_needed_event(self, event_id: int) -> webrtc.Event | None:
        if self._defers_negotiation_until_operations_end(event_id):
            return None
        if not self._native_obj._shouldFireNegotiationNeededEvent(event_id):
            return None
        return Event('negotiationneeded')

    def _defers_negotiation_until_operations_end(self, event_id: int) -> bool:
        chain = self._chain
        if chain is None or not chain.busy:
            return False

        with _operations_lock:
            self._deferred_negotiation_id = event_id
        # race: they may have ended meanwhile, on another thread, without seeing it
        ended_without_seeing_it = not chain.busy and self._take_deferred_negotiation() is not None
        return not ended_without_seeing_it

    @staticmethod
    def _ice_candidate_event(candidate: wrtc.IceCandidateInit | None = None) -> webrtc.Event:
        if candidate is None:
            return RTCPeerConnectionIceEvent('icecandidate')
        kwargs = candidate.kwargs()
        init = RTCPeerConnectionIceEventInit(RTCIceCandidate(**kwargs), kwargs['url'])
        return RTCPeerConnectionIceEvent('icecandidate', init)

    @staticmethod
    def _ice_candidate_error_event(*native: object) -> webrtc.Event:
        address, port, url, error_code, error_text = cast('tuple[str, int, str, int, str]', native)
        known_address = address if address != '' else None
        known_port = port if port != 0 else None
        init = RTCPeerConnectionIceErrorEventInit(error_code, known_address, known_port, url, error_text)
        return RTCPeerConnectionIceErrorEvent('icecandidateerror', init)

    def _data_channel_event(self, channel: wrtc.RTCDataChannel) -> webrtc.Event:
        remote = RTCDataChannel._wrap(channel, connection=self)
        return RTCDataChannelEvent('datachannel', RTCDataChannelEventInit(remote))

    def _track_event(
        self, transceiver: wrtc.RTCRtpTransceiver, receiver: wrtc.RTCRtpReceiver, streams: list[wrtc.MediaStream]
    ) -> webrtc.Event:
        wrapped_receiver = RTCRtpReceiver._wrap(receiver, connection=self)
        track = wrapped_receiver.track
        wrapped_transceiver = RTCRtpTransceiver._wrap(transceiver, connection=self)
        wrapped_streams = MediaStream._wrap_many(streams, connection=self)
        init = RTCTrackEventInit(wrapped_receiver, track, wrapped_transceiver, wrapped_streams)
        return RTCTrackEvent('track', init)

    def _apply_descriptions_left_by_operation(self) -> None:
        self._native_obj._showDescriptionsOf()
        self._native_obj._expireParameters()

    async def create_offer(self, options: webrtc.RTCOfferOptions | None = None) -> webrtc.RTCSessionDescriptionInit:
        """Creates an offer that starts a negotiation or renegotiates one.

        The offer describes the transceivers and data channels of the connection, with the codecs it supports and
        the ICE candidates gathered so far. It isn't applied until it's passed to :meth:`set_local_description`.
        See :mdn:`RTCPeerConnection/createOffer`.

        Args:
            options (:obj:`webrtc.RTCOfferOptions`, optional): How to create the offer.

        Returns:
            :obj:`webrtc.RTCSessionDescriptionInit`: The offer, to set with :meth:`set_local_description`.

        Raises:
            webrtc.InvalidStateError: If the signaling state isn't ``stable`` or ``have-local-offer``,
                or the connection is closed.
        """
        async with self._operation():
            self._check_state('create an offer', RTCSignalingState.stable, RTCSignalingState.have_local_offer)
            options = options if options is not None else RTCOfferOptions()
            apply_legacy_offer_option(self, MediaType.audio, receive=options.offer_to_receive_audio)
            apply_legacy_offer_option(self, MediaType.video, receive=options.offer_to_receive_video)
            await later()
            offer = await call_native(self._native_obj.createOffer, options.ice_restart)
            return _init_of(cast('wrtc.RTCSessionDescription', offer))

    async def create_answer(self, options: webrtc.RTCAnswerOptions | None = None) -> webrtc.RTCSessionDescriptionInit:
        """Creates an answer to the offer set as the remote description.

        It isn't applied until it's passed to :meth:`set_local_description`.
        See :mdn:`RTCPeerConnection/createAnswer`.

        Args:
            options (:obj:`webrtc.RTCAnswerOptions`, optional): How to create the answer.

        Returns:
            :obj:`webrtc.RTCSessionDescriptionInit`: The answer, to set with :meth:`set_local_description`.

        Raises:
            TypeError: If the options aren't an :obj:`webrtc.RTCAnswerOptions`.
            webrtc.InvalidStateError: If the connection is closed or has no remote offer.
        """
        if options is not None and not isinstance(options, RTCAnswerOptions):
            msg = f'options must be an RTCAnswerOptions, not {type(options).__name__}'
            raise TypeError(msg)
        async with self._operation():
            self._check_state(
                'create an answer', RTCSignalingState.have_remote_offer, RTCSignalingState.have_local_pranswer
            )
            await later()
            answer = await call_native(self._native_obj.createAnswer)
            return _init_of(cast('wrtc.RTCSessionDescription', answer))

    async def set_local_description(
        self, description: _Description | RTCLocalSessionDescriptionInit | None = None
    ) -> None:
        """Applies a local session description, which starts ICE gathering.

        See :mdn:`RTCPeerConnection/setLocalDescription`.

        Args:
            description (:obj:`webrtc.RTCSessionDescription`, optional): The description, as returned by
                :meth:`create_offer` or :meth:`create_answer`, or a ``rollback`` one. An
                :obj:`webrtc.RTCSessionDescriptionInit` or :obj:`webrtc.RTCLocalSessionDescriptionInit` is accepted
                too, with its SDP modified if needed. Without it, or without a type and an SDP, the
                offer or the answer the signaling state calls for is created and set.

        Raises:
            webrtc.InvalidStateError: If the type doesn't match the signaling state, or the connection is closed.
            webrtc.InvalidModificationError: If the SDP changes the fingerprint :meth:`create_offer` or
                :meth:`create_answer` made.
            webrtc.RTCError: If the SDP can't be parsed (``sdp_syntax_error``).
            TypeError: If the description has an SDP but no type, or is neither of the accepted types.
        """
        init = local_init(description)
        async with self._operation():
            allowed = _STATES_TO_SET_LOCAL_DESCRIPTION_IN[init.type] if init is not None else ()
            self._check_state('set the local description', *allowed)
            await later()
            await call_native(self._native_obj.setLocalDescription, init)
            self._apply_descriptions_left_by_operation()

    async def set_remote_description(
        self, description: webrtc.RTCSessionDescriptionInit | webrtc.RTCSessionDescription
    ) -> None:
        """Applies an offer, an answer or a rollback received from the remote peer.

        An offer set while there's a local offer rolls the local one back first. Remote tracks the description
        adds are announced with ``track`` events. See :mdn:`RTCPeerConnection/setRemoteDescription`.

        Args:
            description (:obj:`webrtc.RTCSessionDescriptionInit`): The description received from the remote peer,
                like one from :meth:`webrtc.RTCSessionDescriptionInit.from_json`. An
                :obj:`webrtc.RTCSessionDescription` is accepted too.

        Raises:
            webrtc.InvalidStateError: If the type doesn't match the signaling state, or the connection is closed.
            webrtc.RTCError: If the SDP can't be parsed (``sdp_syntax_error``).
            webrtc.InvalidAccessError: If the description can't be applied.
            TypeError: If the description is neither of the accepted types.
        """
        init = description_init(description)
        async with self._operation():
            allowed = _STATES_TO_SET_REMOTE_DESCRIPTION_IN.get(init.type, ())
            self._check_state('set the remote description', *allowed)
            await later()
            await call_native(self._native_obj.setRemoteDescription, init)
            self._apply_descriptions_left_by_operation()

    def add_track(self, track: webrtc.MediaStreamTrack, *streams: webrtc.MediaStream) -> webrtc.RTCRtpSender:
        """Starts sending a track to the remote peer, from the next negotiation.

        If there's an unused transceiver of the same kind, it's reused. Otherwise a new one is added.
        See :mdn:`RTCPeerConnection/addTrack`.

        Args:
            track (:obj:`webrtc.MediaStreamTrack`): The track to send.
            *streams (:obj:`webrtc.MediaStream`): The local streams the remote peer receives the track in.

        Returns:
            :obj:`webrtc.RTCRtpSender`: The sender of the track.

        Raises:
            webrtc.InvalidStateError: If the connection is closed.
            webrtc.InvalidAccessError: If a sender of the connection already has the track.
        """
        native_streams = [stream._native_obj for stream in streams] if len(streams) > 0 else None
        sender = self._native_obj.addTrack(track._native_obj, native_streams)
        return RTCRtpSender._wrap(sender, connection=self)

    def add_transceiver(
        self,
        track_or_kind: webrtc.MediaStreamTrack | webrtc.MediaType | webrtc.MediaTypeValue,
        init: webrtc.RTCRtpTransceiverInit | None = None,
    ) -> webrtc.RTCRtpTransceiver:
        """Adds a new transceiver, negotiated with the next offer.

        See :mdn:`RTCPeerConnection/addTransceiver`.

        Args:
            track_or_kind (:obj:`webrtc.MediaStreamTrack` or :obj:`webrtc.MediaType`): The track the sender of the
                transceiver sends, or the kind of media (``'audio'`` or ``'video'``) for a transceiver without one.
            init (:obj:`webrtc.RTCRtpTransceiverInit`, optional): The options of the new transceiver.

        Returns:
            :obj:`webrtc.RTCRtpTransceiver`: The new transceiver.

        Raises:
            TypeError: If the kind is neither audio nor video, or a ``rid`` of the send encodings is invalid, or
                missing or repeated with several encodings.
            webrtc.OperationError: If the codec of a send encoding can't be sent.
            webrtc.InvalidStateError: If the connection is closed.
        """
        kind = track_or_kind.kind if isinstance(track_or_kind, MediaStreamTrack) else track_or_kind
        if kind not in {MediaType.audio, MediaType.video}:
            msg = f'{kind!r} is not a kind of track'
            raise TypeError(msg)
        self._check_state('add a transceiver')

        native_init = None
        if init is not None:
            init._check_send_encodings(kind)
            native_init = init._to_native([encoding._for_kind(kind) for encoding in init.send_encodings])

        if isinstance(track_or_kind, MediaStreamTrack):
            transceiver = self._native_obj.addTransceiver(track_or_kind._native_obj, native_init)
        else:
            transceiver = self._native_obj.addTransceiver(track_or_kind, native_init)

        return RTCRtpTransceiver._wrap(transceiver, connection=self)

    def get_transceivers(self) -> list[webrtc.RTCRtpTransceiver]:
        """Returns the transceivers of the connection, in the order they were added.

        See :mdn:`RTCPeerConnection/getTransceivers`.

        Returns:
            :obj:`list` of :obj:`webrtc.RTCRtpTransceiver`: The transceivers.
        """
        return RTCRtpTransceiver._wrap_many(self._native_obj.getTransceivers(), connection=self)

    def get_senders(self) -> list[webrtc.RTCRtpSender]:
        """Returns the senders of the transceivers of the connection, one per transceiver.

        See :mdn:`RTCPeerConnection/getSenders`.

        Returns:
            :obj:`list` of :obj:`webrtc.RTCRtpSender`: The senders, including the ones without a track.
        """
        return RTCRtpSender._wrap_many(self._native_obj.getSenders(), connection=self)

    def get_receivers(self) -> list[webrtc.RTCRtpReceiver]:
        """Returns the receivers of the transceivers of the connection, one per transceiver.

        See :mdn:`RTCPeerConnection/getReceivers`.

        Returns:
            :obj:`list` of :obj:`webrtc.RTCRtpReceiver`: The receivers.
        """
        return RTCRtpReceiver._wrap_many(self._native_obj.getReceivers(), connection=self)

    def remove_track(self, sender: webrtc.RTCRtpSender) -> None:
        """Stops sending the track of a sender, from the next negotiation. The sender stays in :meth:`get_senders`.

        Does nothing if the sender has no track, or is stopped or rolled back. See :mdn:`RTCPeerConnection/removeTrack`.

        Args:
            sender (:obj:`webrtc.RTCRtpSender`): A sender of this connection.

        Raises:
            webrtc.InvalidStateError: If the connection is closed.
            webrtc.InvalidAccessError: If the sender wasn't created by this connection.
        """
        self._native_obj.removeTrack(sender._native_obj)

    async def add_ice_candidate(
        self, candidate: webrtc.RTCIceCandidateInit | webrtc.RTCIceCandidate | None = None
    ) -> None:
        """Adds a candidate received from the remote peer to the remote description.

        See :mdn:`RTCPeerConnection/addIceCandidate`.

        Args:
            candidate (:obj:`webrtc.RTCIceCandidateInit` or :obj:`webrtc.RTCIceCandidate`, optional): The
                candidate, like one from :meth:`webrtc.RTCIceCandidateInit.from_json`. An empty ``candidate``,
                or :obj:`None`, means the end of candidates.

        Raises:
            TypeError: If a non-empty candidate has neither ``sdp_mid`` nor ``sdp_m_line_index``.
            webrtc.InvalidStateError: If there's no remote description, or the connection is closed.
            webrtc.OperationError: If the candidate can't be parsed or doesn't match a media section.
        """
        if candidate is None:
            candidate_str, sdp_mid, sdp_m_line_index, ufrag = '', None, None, None
        else:
            candidate_str, sdp_mid, sdp_m_line_index, ufrag = RTCIceCandidate._members_of(candidate)
        if candidate_str != '' and sdp_mid is None and sdp_m_line_index is None:
            msg = 'sdp_mid and sdp_m_line_index are both None'
            raise TypeError(msg)

        async with self._operation():
            self._check_state('add an ICE candidate')
            if not self._native_obj._hasRemoteDescription:
                msg = 'A candidate can only be added once there is a remote description'
                raise InvalidStateError(msg)
            await later()
            await call_native(self._native_obj.addIceCandidate, candidate_str, sdp_mid, sdp_m_line_index, ufrag)

    def create_data_channel(
        self, label: str, data_channel_dict: webrtc.RTCDataChannelInit | None = None
    ) -> webrtc.RTCDataChannel:
        """Creates a channel to exchange messages with the remote peer.

        The first channel needs a negotiation, which adds the SCTP transport. A ``negotiated`` channel isn't
        announced to the remote peer, so both peers create it with the same ``id``.
        See :mdn:`RTCPeerConnection/createDataChannel`.

        Args:
            label (:obj:`str`): The name of the channel, up to 65535 bytes in UTF-8.
            data_channel_dict (:obj:`webrtc.RTCDataChannelInit`, optional): How to create the channel.

        Returns:
            :obj:`webrtc.RTCDataChannel`: The channel.

        Raises:
            TypeError: If the label or an option is out of range, or both ``max_packet_life_time`` and
                ``max_retransmits`` are set, or ``negotiated`` is set without ``id``.
            webrtc.InvalidStateError: If the connection is closed.
            webrtc.OperationError: If the ``id`` is in use, or no id is left.
        """
        self._check_state('create a data channel')
        init = data_channel_dict if data_channel_dict is not None else RTCDataChannelInit()
        label = usv_string(label)
        check_utf8_length('label', label)
        init._check()

        native = self._native_obj.createDataChannel(
            label,
            init.ordered,
            init.max_packet_life_time,
            init.max_retransmits,
            usv_string(init.protocol),
            init.negotiated,
            init.id if init.negotiated else None,
            init.priority,
        )
        return RTCDataChannel._wrap(native, connection=self)

    async def get_stats(self, selector: webrtc.MediaStreamTrack | None = None) -> webrtc.RTCStatsReport:
        """Collects the stats of the connection, or of the sender or the receiver of a track.

        Calls in the same loop iteration, like those one :func:`asyncio.gather` starts, share one collection.

        See :mdn:`RTCPeerConnection/getStats`.

        Args:
            selector (:obj:`webrtc.MediaStreamTrack`, optional): A track of exactly one sender or receiver
                of the connection. Only the stats of that sender or receiver are collected.

        Returns:
            :obj:`webrtc.RTCStatsReport`: The stats.

        Raises:
            webrtc.InvalidAccessError: If no sender or receiver, or more than one, has the track.
            webrtc.InvalidStateError: If the connection is closed.
        """
        if selector is not None:
            matches = [s for s in self.get_senders() if s.track == selector]
            matches += [r for r in self.get_receivers() if r.track == selector]
            if len(matches) != 1:
                msg = f'{len(matches)} senders and receivers have the track, not exactly one'
                raise InvalidAccessError(msg)
            return await matches[0].get_stats()

        report = await call_native_batched(
            self,
            self._native_obj.getStats,
            lambda json: RTCStatsReport._from_native(cast('str', json), self.get_receivers()),
        )
        return report._copy()

    @staticmethod
    async def generate_certificate(keygen_algorithm: AlgorithmIdentifier) -> webrtc.RTCCertificate:
        """Generates a key and a self-signed certificate on a worker thread, for ``RTCConfiguration.certificates``.

        See :mdn:`RTCPeerConnection/generateCertificate_static`.

        Args:
            keygen_algorithm (:obj:`str` or :obj:`webrtc.Algorithm`): A WebCrypto algorithm: ``'ECDSA'``
                (with the P-256 curve), an :obj:`webrtc.EcKeyGenParams`, or an :obj:`webrtc.RsaHashedKeyGenParams`
                like ``RsaHashedKeyGenParams('RSASSA-PKCS1-v1_5', modulus_length=2048,
                public_exponent=bytes([1, 0, 1]), hash='SHA-256')``. Its ``expires`` sets for how many milliseconds
                the certificate is valid, up to a year (30 days by default).

        Returns:
            :obj:`webrtc.RTCCertificate`: The certificate.

        Raises:
            webrtc.NotSupportedError: If the algorithm isn't supported.
            TypeError: If ``expires`` isn't an unsigned 64-bit integer.
        """
        return await RTCCertificate._generate(keygen_algorithm)

    def get_configuration(self) -> webrtc.RTCConfiguration:
        """Returns the configuration of the connection, as it was last set.

        The certificates are the ones in use, generated or given. See :mdn:`RTCPeerConnection/getConfiguration`.

        Returns:
            :obj:`webrtc.RTCConfiguration`: A copy of the configuration. Changing it doesn't affect the
            connection.
        """
        return RTCConfiguration._from_native(self._native_obj.getConfiguration())

    def set_configuration(self, configuration: webrtc.RTCConfiguration | None = None) -> None:
        """Replaces the configuration of the connection. Members that aren't set get their default values.

        Changed ICE servers or ICE transport policy apply to the candidates gathered next, like after
        :meth:`restart_ice`. See :mdn:`RTCPeerConnection/setConfiguration`.

        Args:
            configuration (:obj:`webrtc.RTCConfiguration`, optional): The new configuration.

        Raises:
            webrtc.InvalidStateError: If the connection is closed.
            webrtc.InvalidModificationError: If a member that can't be changed differs, like
                ``webrtc.RTCConfiguration.bundle_policy`` or
                ``webrtc.RTCConfiguration.always_negotiate_data_channels``.
            webrtc.InvalidSyntaxError: If an ICE server URL is invalid.
            webrtc.InvalidAccessError: If a TURN server has no credentials, or a certificate has expired.
            ValueError: If a member of the configuration is out of range.
            TypeError: If a member of the configuration has a wrong type, or a value its enum doesn't have.
        """
        if configuration is None:
            configuration = RTCConfiguration()
        self._native_obj.setConfiguration(configuration._to_native())

    def restart_ice(self) -> None:
        """Requests an ICE restart, with new credentials and candidates, from the next negotiation on either side.

        It leads to a ``negotiationneeded`` event. It does nothing before the first local description, since that one
        already has new credentials, or once the connection is closed. See :mdn:`RTCPeerConnection/restartIce`.
        """
        self._native_obj.restartIce()

    def close(self) -> None:
        """Closes the connection for good, stopping its transceivers and data channels.

        No events follow except remote tracks' ``ended``. See :mdn:`RTCPeerConnection/close`.
        """
        self._let_go(LoopState.find(self._native_obj.close()))
        self._kept.end()

    def __del__(self) -> None:
        if sys.is_finalizing():
            return

        native = getattr(self, '_native_obj', None)
        if isinstance(native, wrtc.RTCPeerConnection) and not self._is_closed():
            warnings.warn(f'{self!r} was garbage collected without being closed', ResourceWarning, 2, source=self)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        self.close()

    @property
    def sctp(self) -> webrtc.RTCSctpTransport | None:
        """:obj:`webrtc.RTCSctpTransport`, optional: The transport of the data channels.

        It's :obj:`None` until the data channels are negotiated.
        See :mdn:`RTCPeerConnection/sctp`.
        """
        return RTCSctpTransport._wrap_optional(self._native_obj.sctp, connection=self)

    @property
    def local_description(self) -> webrtc.RTCSessionDescription | None:
        """:obj:`webrtc.RTCSessionDescription`, optional: The pending local description, or else the current one.

        :obj:`None` until one is set. It includes the ICE candidates gathered so far.
        See :mdn:`RTCPeerConnection/localDescription`.
        """
        return RTCSessionDescription._wrap_optional(self._native_obj.localDescription)

    @property
    def remote_description(self) -> webrtc.RTCSessionDescription | None:
        """:obj:`webrtc.RTCSessionDescription`, optional: The pending remote description, or else the current one.

        :obj:`None` until one is set. It includes the candidates added with :meth:`add_ice_candidate`.
        See :mdn:`RTCPeerConnection/remoteDescription`.
        """
        return RTCSessionDescription._wrap_optional(self._native_obj.remoteDescription)

    @property
    def current_local_description(self) -> webrtc.RTCSessionDescription | None:
        """:obj:`webrtc.RTCSessionDescription`, optional: The local description of the last completed negotiation.

        See :mdn:`RTCPeerConnection/currentLocalDescription`.
        """
        return RTCSessionDescription._wrap_optional(self._native_obj.currentLocalDescription)

    @property
    def current_remote_description(self) -> webrtc.RTCSessionDescription | None:
        """:obj:`webrtc.RTCSessionDescription`, optional: The remote description of the last completed negotiation.

        See :mdn:`RTCPeerConnection/currentRemoteDescription`.
        """
        return RTCSessionDescription._wrap_optional(self._native_obj.currentRemoteDescription)

    @property
    def pending_local_description(self) -> webrtc.RTCSessionDescription | None:
        """:obj:`webrtc.RTCSessionDescription`, optional: The local description of a negotiation in progress.

        See :mdn:`RTCPeerConnection/pendingLocalDescription`.
        """
        return RTCSessionDescription._wrap_optional(self._native_obj.pendingLocalDescription)

    @property
    def pending_remote_description(self) -> webrtc.RTCSessionDescription | None:
        """:obj:`webrtc.RTCSessionDescription`, optional: The remote description of a negotiation in progress.

        See :mdn:`RTCPeerConnection/pendingRemoteDescription`.
        """
        return RTCSessionDescription._wrap_optional(self._native_obj.pendingRemoteDescription)

    @property
    def can_trickle_ice_candidates(self) -> bool | None:
        """:obj:`bool`, optional: Whether the remote peer takes candidates one by one (trickle ICE).

        :obj:`None` until there's a remote description. See :mdn:`RTCPeerConnection/canTrickleIceCandidates`.
        """
        return self._native_obj.canTrickleIceCandidates

    @property
    def connection_state(self) -> webrtc.RTCPeerConnectionState:
        """:obj:`webrtc.RTCPeerConnectionState`: The overall state of the ICE and DTLS transports of the connection.

        See :mdn:`RTCPeerConnection/connectionState`.
        """
        return self._native_obj.connectionState

    @property
    def signaling_state(self) -> webrtc.RTCSignalingState:
        """:obj:`webrtc.RTCSignalingState`: Where the connection is in the offer/answer exchange.

        See :mdn:`RTCPeerConnection/signalingState`.
        """
        return self._native_obj.signalingState

    @property
    def ice_connection_state(self) -> webrtc.RTCIceConnectionState:
        """:obj:`webrtc.RTCIceConnectionState`: The overall state of the ICE transports of the connection.

        See :mdn:`RTCPeerConnection/iceConnectionState`.
        """
        return self._native_obj.iceConnectionState

    @property
    def ice_gathering_state(self) -> webrtc.RTCIceGatheringState:
        """:obj:`webrtc.RTCIceGatheringState`: The overall candidate gathering state of the ICE transports.

        See :mdn:`RTCPeerConnection/iceGatheringState`.
        """
        return self._native_obj.iceGatheringState

    #: Alias for :attr:`local_description`
    localDescription = local_description
    #: Alias for :attr:`remote_description`
    remoteDescription = remote_description
    #: Alias for :attr:`current_local_description`
    currentLocalDescription = current_local_description
    #: Alias for :attr:`current_remote_description`
    currentRemoteDescription = current_remote_description
    #: Alias for :attr:`pending_local_description`
    pendingLocalDescription = pending_local_description
    #: Alias for :attr:`pending_remote_description`
    pendingRemoteDescription = pending_remote_description
    #: Alias for :attr:`can_trickle_ice_candidates`
    canTrickleIceCandidates = can_trickle_ice_candidates
    #: Alias for :attr:`connection_state`
    connectionState = connection_state
    #: Alias for :attr:`signaling_state`
    signalingState = signaling_state
    #: Alias for :attr:`ice_connection_state`
    iceConnectionState = ice_connection_state
    #: Alias for :attr:`ice_gathering_state`
    iceGatheringState = ice_gathering_state
    #: Alias for :attr:`create_offer`
    createOffer = create_offer
    #: Alias for :attr:`create_answer`
    createAnswer = create_answer
    #: Alias for :attr:`set_local_description`
    setLocalDescription = set_local_description
    #: Alias for :attr:`set_remote_description`
    setRemoteDescription = set_remote_description
    #: Alias for :attr:`add_track`
    addTrack = add_track
    #: Alias for :attr:`add_transceiver`
    addTransceiver = add_transceiver
    #: Alias for :attr:`get_transceivers`
    getTransceivers = get_transceivers
    #: Alias for :attr:`get_senders`
    getSenders = get_senders
    #: Alias for :attr:`get_receivers`
    getReceivers = get_receivers
    #: Alias for :attr:`remove_track`
    removeTrack = remove_track
    #: Alias for :attr:`restart_ice`
    restartIce = restart_ice
    #: Alias for :attr:`add_ice_candidate`
    addIceCandidate = add_ice_candidate
    #: Alias for :attr:`create_data_channel`
    createDataChannel = create_data_channel
    #: Alias for :attr:`get_stats`
    getStats = get_stats
    #: Alias for :attr:`generate_certificate`
    generateCertificate = generate_certificate
    #: Alias for :attr:`get_configuration`
    getConfiguration = get_configuration
    #: Alias for :attr:`set_configuration`
    setConfiguration = set_configuration


def _init_of(description: wrtc.RTCSessionDescription) -> webrtc.RTCSessionDescriptionInit:
    return RTCSessionDescriptionInit(description.type, description.sdp)
