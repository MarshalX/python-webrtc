#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The names and arguments of the native events that change an object. Handlers never see those starting with ``_``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, NamedTuple, cast

import wrtc
from webrtc.exceptions import RTCError

if TYPE_CHECKING:
    from webrtc.enums import (
        RTCDtlsTransportState,
        RTCIceConnectionState,
        RTCIceGatheringState,
        RTCIceTransportState,
        RTCPeerConnectionState,
    )

BYTES_SENT: Final = '_sent'
ITEM_READY: Final = '_ready'
GATHERING_COMPLETE: Final = '_gatheringcomplete'
TRANSPORT_STATE_CHANGE: Final = '_transportstatechange'


class ToneChange(NamedTuple):
    """The arguments of the native ``tonechange`` event.

    Attributes:
        tone (:obj:`str`): The tone that starts playing, or an empty string after the last one.
        tones_left (:obj:`str`): The tones to play after it.
        insertion (:obj:`int`): The number of the ``insert_dtmf()`` call it comes from.
    """

    tone: str
    tones_left: str
    insertion: int


class GatheringComplete(NamedTuple):
    """The arguments of the native ``_gatheringcomplete`` event.

    Attributes:
        transports (:obj:`list`): The ICE transports that gathered.
        state (:obj:`webrtc.RTCIceGatheringState`): The new state of them and of the connection.
    """

    transports: list[wrtc.RTCIceTransport]
    state: RTCIceGatheringState


class TransportStateChange(NamedTuple):
    """The arguments of the native ``_transportstatechange`` event.

    Attributes:
        transport (:obj:`wrtc.RTCIceTransport` | :obj:`wrtc.RTCDtlsTransport`, optional): The transport.
        state (:obj:`webrtc.RTCIceTransportState` | :obj:`webrtc.RTCDtlsTransportState`, optional): Its new state.
        dispatches_statechange (:obj:`bool`): Whether the transport emits an event for it.
        ice_connection_state (:obj:`webrtc.RTCIceConnectionState`, optional): That of the connection, if it changed.
        connection_state (:obj:`webrtc.RTCPeerConnectionState`, optional): That of the connection, if it changed.
    """

    transport: wrtc.RTCIceTransport | wrtc.RTCDtlsTransport | None
    state: RTCIceTransportState | RTCDtlsTransportState | None
    dispatches_statechange: bool
    ice_connection_state: RTCIceConnectionState | None
    connection_state: RTCPeerConnectionState | None

    def surface(self, connection: wrtc.RTCPeerConnection) -> None:
        """Has the attributes of the transport and the connection show the new states, before any of their events."""
        if isinstance(self.transport, wrtc.RTCIceTransport):
            self.transport._surfaceState(cast('RTCIceTransportState', self.state))
        elif self.transport is not None:
            self.transport._surfaceState(cast('RTCDtlsTransportState', self.state))

        if self.ice_connection_state is not None:
            connection._surfaceIceConnectionState(self.ice_connection_state)
        if self.connection_state is not None:
            connection._surfaceConnectionState(self.connection_state)


def event_error(native: wrtc.RTCCallbackException) -> RTCError:
    """The error an ``error`` event carries."""
    error = native.toPython()
    if not isinstance(error, RTCError):
        msg = f'an error event carries an RTCError, not {type(error).__name__}'
        raise TypeError(msg)
    return error
