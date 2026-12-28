#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""ICE candidates and parameters."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar, NamedTuple

from webrtc.enums import (
    RTCIceCandidateType,
    RTCIceComponent,
    RTCIceProtocol,
    RTCIceServerTransportProtocol,
    RTCIceTcpCandidateType,
)
from webrtc.utils.dictionary import Dictionary
from webrtc.utils.names import Alias, alias
from webrtc.utils.webidl import enum_member_or

if TYPE_CHECKING:
    import wrtc
    from webrtc.enums import RTCIceServerTransportProtocolValue

_EXTENSION_NAME = r"[!#$%&'*+\-.^_`{|}~A-Za-z0-9]+"
_ANY_VALUE = r'[^ \r\n]+'
_PORT = '[0-9]{1,5}'

# spec: RFC 8839, section 5.1, with the tcptype of RFC 6544, section 4.5
_CANDIDATE_ATTRIBUTE = re.compile(
    rf"""
    (?:a=)?candidate:(?P<foundation>[A-Za-z0-9+/]{{1,32}})
    [ ](?P<component_id>[0-9]{{1,3}})
    [ ](?P<protocol>(?i:udp|tcp))
    [ ](?P<priority>[0-9]{{1,10}})
    [ ](?P<address>{_ANY_VALUE})
    [ ](?P<port>{_PORT})
    [ ]typ[ ](?P<type>(?i:host|srflx|prflx|relay))
    (?:[ ]raddr[ ](?P<related_address>{_ANY_VALUE})[ ]rport[ ](?P<related_port>{_PORT}) | (?![ ]raddr[ ]))
    (?:[ ]tcptype[ ](?P<tcp_type>(?i:active|passive|so)) | (?![ ]tcptype[ ]))
    (?:[ ]{_EXTENSION_NAME}[ ]{_ANY_VALUE})*
    \r?\n?
    """,
    re.VERBOSE | re.ASCII,
)

_COMPONENT_IDS = range(1, 257)
_PRIORITIES = range(1, 2**31)
_PORTS = range(65536)
_COMPONENTS = {1: RTCIceComponent.rtp, 2: RTCIceComponent.rtcp}


class _ParsedCandidate(NamedTuple):
    foundation: str | None = None
    component: RTCIceComponent | None = None
    priority: int | None = None
    address: str | None = None
    protocol: RTCIceProtocol | None = None
    port: int | None = None
    type: RTCIceCandidateType | None = None
    tcp_type: RTCIceTcpCandidateType | None = None
    related_address: str | None = None
    related_port: int | None = None


_UNPARSABLE = _ParsedCandidate()


class _SignaledMembers(NamedTuple):
    candidate: str
    sdp_mid: str | None
    sdp_m_line_index: int | None
    username_fragment: str | None


def _parse_candidate(attribute: str, *, needs_related_address: bool = True) -> _ParsedCandidate:
    match = _CANDIDATE_ATTRIBUTE.fullmatch(attribute)
    if match is None:
        return _UNPARSABLE

    component_id = int(match['component_id'])
    tcp_type: str | None = match['tcp_type']
    related_port: str | None = match['related_port']
    parsed = _ParsedCandidate(
        foundation=match['foundation'],
        component=_COMPONENTS.get(component_id),
        priority=int(match['priority']),
        address=match['address'],
        protocol=RTCIceProtocol(match['protocol'].lower()),
        port=int(match['port']),
        type=RTCIceCandidateType(match['type'].lower()),
        tcp_type=RTCIceTcpCandidateType(tcp_type.lower()) if tcp_type is not None else None,
        related_address=match['related_address'],
        related_port=int(related_port) if related_port is not None else None,
    )

    if component_id not in _COMPONENT_IDS or not _are_numbers_in_range(parsed) or _lacks_tcp_type(parsed):
        return _UNPARSABLE
    if needs_related_address and _lacks_related_address(parsed):
        return _UNPARSABLE
    return parsed


def _are_numbers_in_range(parsed: _ParsedCandidate) -> bool:
    has_valid_related_port = parsed.related_port is None or parsed.related_port in _PORTS
    return parsed.priority in _PRIORITIES and parsed.port in _PORTS and has_valid_related_port


def _lacks_tcp_type(parsed: _ParsedCandidate) -> bool:
    needs_tcp_type = parsed.protocol == RTCIceProtocol.tcp and parsed.type != RTCIceCandidateType.relay
    return needs_tcp_type and parsed.tcp_type is None


def _lacks_related_address(parsed: _ParsedCandidate) -> bool:
    return parsed.type != RTCIceCandidateType.host and parsed.related_address is None


@dataclass(frozen=True)
class RTCIceParameters(Dictionary):
    """The ICE username fragment and password of one end of an :obj:`webrtc.RTCIceTransport`.

    See :mdn:`RTCIceParameters`.

    Args:
        username_fragment (:obj:`str`, optional): The username fragment, as in ``a=ice-ufrag`` of SDP.
        password (:obj:`str`, optional): The password, as in ``a=ice-pwd`` of SDP.
        ice_lite (:obj:`bool`, optional): Whether the agent implements ICE lite. It's :obj:`None` for a remote
            agent, since that isn't known.
    """

    username_fragment: str | None = None
    password: str | None = None
    ice_lite: bool | None = None

    #: Alias for :attr:`username_fragment`
    usernameFragment: ClassVar[Alias[str | None]] = alias('username_fragment')
    #: Alias for :attr:`ice_lite`
    iceLite: ClassVar[Alias[bool | None]] = alias('ice_lite')


@dataclass
class RTCIceCandidateInit(Dictionary):
    """A candidate as it's signaled, for :meth:`webrtc.RTCPeerConnection.add_ice_candidate`.

    It's the JSON form that :meth:`webrtc.RTCIceCandidate.to_json` returns and :meth:`from_json` reads.

    See :mdn:`RTCIceCandidate/RTCIceCandidate`.

    Args:
        candidate (:obj:`str`, optional): The candidate-attribute from SDP. An empty string marks the end of
            candidates.
        sdp_mid (:obj:`str`, optional): The ``mid`` of the media section the candidate belongs to.
        sdp_m_line_index (:obj:`int`, optional): The index of the media section of the candidate.
        username_fragment (:obj:`str`, optional): The ICE username fragment the candidate belongs to.
    """

    candidate: str = ''
    sdp_mid: str | None = None
    sdp_m_line_index: int | None = None
    username_fragment: str | None = None

    #: Alias for :attr:`sdp_mid`
    sdpMid: ClassVar[Alias[str | None]] = alias('sdp_mid')
    #: Alias for :attr:`sdp_m_line_index`
    sdpMLineIndex: ClassVar[Alias[int | None]] = alias('sdp_m_line_index')
    #: Alias for :attr:`username_fragment`
    usernameFragment: ClassVar[Alias[str | None]] = alias('username_fragment')


@dataclass
class RTCLocalIceCandidateInit(RTCIceCandidateInit):
    """A candidate with the members that are only known locally.

    It takes every argument of :obj:`webrtc.RTCIceCandidate`.

    Args:
        candidate (:obj:`str`, optional): The candidate-attribute from SDP.
        sdp_mid (:obj:`str`, optional): The ``mid`` of the media section the candidate belongs to.
        sdp_m_line_index (:obj:`int`, optional): The index of the media section of the candidate.
        username_fragment (:obj:`str`, optional): The ICE username fragment the candidate belongs to.
        relay_protocol (:obj:`webrtc.RTCIceServerTransportProtocol`, optional): For a local relay candidate,
            the protocol used to reach the TURN server.
        url (:obj:`str`, optional): For a local server-reflexive or relay candidate, the address of the STUN or
            TURN server it came from.
    """

    relay_protocol: RTCIceServerTransportProtocol | RTCIceServerTransportProtocolValue | None = None
    url: str | None = None

    #: Alias for :attr:`relay_protocol`
    relayProtocol: ClassVar[Alias[RTCIceServerTransportProtocol | RTCIceServerTransportProtocolValue | None]] = alias(
        'relay_protocol'
    )


@dataclass(frozen=True)
class RTCIceCandidatePair:
    """The local and the remote candidate an :obj:`webrtc.RTCIceTransport` sends and receives with.

    See :mdn:`RTCIceCandidatePair`.

    Args:
        local (:obj:`webrtc.RTCIceCandidate`): The local candidate.
        remote (:obj:`webrtc.RTCIceCandidate`): The remote candidate.
    """

    local: RTCIceCandidate
    remote: RTCIceCandidate


@dataclass(frozen=True, repr=False)
class RTCIceCandidate:
    """An ICE candidate, which is an address and port where a peer may be reached.

    A :obj:`webrtc.RTCPeerConnection` gathers them (see its ``icecandidate`` event). Each one is sent to the remote
    peer and added there with :meth:`webrtc.RTCPeerConnection.add_ice_candidate`. The constructor doesn't reject an
    unparsable ``candidate``, and the properties parsed from it are :obj:`None` then. Instances are immutable.

    See :mdn:`RTCIceCandidate`.

    Args:
        candidate (:obj:`str`, optional): The candidate-attribute from SDP, like ``'candidate:1 1 udp ...'``,
            optionally prefixed with ``a=``. An empty string marks the end of candidates.
        sdp_mid (:obj:`str`, optional): The ``mid`` of the media section the candidate belongs to.
        sdp_m_line_index (:obj:`int`, optional): The index of the media section of the candidate.
        username_fragment (:obj:`str`, optional): The ICE username fragment the candidate belongs to.
        relay_protocol (:obj:`webrtc.RTCIceServerTransportProtocol`, optional): For a local relay candidate,
            the protocol used to reach the TURN server. It isn't signaled, so it's :obj:`None` for remote
            candidates.
        url (:obj:`str`, optional): For a local server-reflexive or relay candidate, the address of the STUN or
            TURN server it came from. It isn't signaled either.

    Raises:
        TypeError: If both ``sdp_mid`` and ``sdp_m_line_index`` are :obj:`None`.
    """

    candidate: str = ''
    sdp_mid: str | None = None
    sdp_m_line_index: int | None = None
    username_fragment: str | None = None
    relay_protocol: RTCIceServerTransportProtocol | RTCIceServerTransportProtocolValue | None = None
    url: str | None = None
    if TYPE_CHECKING:
        _parsed: _ParsedCandidate = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.sdp_mid is None and self.sdp_m_line_index is None:
            msg = 'sdp_mid and sdp_m_line_index are both None'
            raise TypeError(msg)

        object.__setattr__(self, 'candidate', str(self.candidate))
        relay_protocol = enum_member_or(RTCIceServerTransportProtocol, self.relay_protocol, default=None)
        object.__setattr__(self, 'relay_protocol', relay_protocol)
        object.__setattr__(self, '_parsed', _parse_candidate(self.candidate))

    @staticmethod
    def _members_of(candidate: RTCIceCandidate | RTCIceCandidateInit) -> _SignaledMembers:
        attribute = candidate.candidate if candidate.candidate is not None else ''
        return _SignaledMembers(attribute, candidate.sdp_mid, candidate.sdp_m_line_index, candidate.username_fragment)

    @classmethod
    def _peer_reflexive(cls, kwargs: wrtc._IceCandidateKwargs) -> RTCIceCandidate:
        unsignaled = kwargs.copy()
        unsignaled['candidate'] = ''
        candidate = cls(**unsignaled)

        # libwebrtc: a peer-reflexive candidate is described without a related address, and its port is 0
        parsed = _parse_candidate(kwargs['candidate'], needs_related_address=False)
        exposed = parsed._replace(address=None, related_address=None, related_port=0)
        vars(candidate)['_parsed'] = exposed
        return candidate

    @property
    def foundation(self) -> str | None:
        """:obj:`str`, optional: An id shared by candidates of the same type, base address and server.

        See :mdn:`RTCIceCandidate/foundation`.
        """
        return self._parsed.foundation

    @property
    def component(self) -> RTCIceComponent | None:
        """:obj:`webrtc.RTCIceComponent`, optional: Whether the candidate is for RTP or RTCP.

        See :mdn:`RTCIceCandidate/component`.
        """
        return self._parsed.component

    @property
    def priority(self) -> int | None:
        """:obj:`int`, optional: The priority of the candidate. Higher ones are tried first.

        See :mdn:`RTCIceCandidate/priority`.
        """
        return self._parsed.priority

    @property
    def address(self) -> str | None:
        """:obj:`str`, optional: The IP address or host name (like an mDNS ``.local`` one) of the candidate.

        It's :obj:`None` for a remote peer-reflexive candidate.

        See :mdn:`RTCIceCandidate/address`.
        """
        return self._parsed.address

    @property
    def protocol(self) -> RTCIceProtocol | None:
        """:obj:`webrtc.RTCIceProtocol`, optional: The transport protocol of the candidate, UDP or TCP.

        See :mdn:`RTCIceCandidate/protocol`.
        """
        return self._parsed.protocol

    @property
    def port(self) -> int | None:
        """:obj:`int`, optional: The port of the candidate.

        See :mdn:`RTCIceCandidate/port`.
        """
        return self._parsed.port

    @property
    def type(self) -> RTCIceCandidateType | None:
        """:obj:`webrtc.RTCIceCandidateType`, optional: How the candidate was found, as host, reflexive or relay.

        See :mdn:`RTCIceCandidate/type`.
        """
        return self._parsed.type

    @property
    def tcp_type(self) -> RTCIceTcpCandidateType | None:
        """:obj:`webrtc.RTCIceTcpCandidateType`, optional: For a TCP candidate, how it opens connections.

        See :mdn:`RTCIceCandidate/tcpType`.
        """
        return self._parsed.tcp_type

    @property
    def related_address(self) -> str | None:
        """:obj:`str`, optional: For a candidate other than a host one, the address it was derived from.

        See :mdn:`RTCIceCandidate/relatedAddress`.
        """
        return self._parsed.related_address

    @property
    def related_port(self) -> int | None:
        """:obj:`int`, optional: For a candidate other than a host one, the port it was derived from.

        See :mdn:`RTCIceCandidate/relatedPort`.
        """
        return self._parsed.related_port

    def to_json(self) -> dict[str, str | int | None]:
        """Returns the candidate as a JSON-serializable dictionary, to signal it to the remote peer.

        See :mdn:`RTCIceCandidate/toJSON`.

        Returns:
            :obj:`dict`: ``candidate``, ``sdpMid``, ``sdpMLineIndex`` and ``usernameFragment``.
        """
        return {
            'candidate': self.candidate,
            'sdpMid': self.sdp_mid,
            'sdpMLineIndex': self.sdp_m_line_index,
            'usernameFragment': self.username_fragment,
        }

    def __repr__(self) -> str:
        return (
            f'RTCIceCandidate({self.candidate!r}, sdp_mid={self.sdp_mid!r}, sdp_m_line_index={self.sdp_m_line_index!r})'
        )

    #: Alias for :attr:`sdp_mid`
    sdpMid: ClassVar[Alias[str | None]] = alias('sdp_mid')
    #: Alias for :attr:`sdp_m_line_index`
    sdpMLineIndex: ClassVar[Alias[int | None]] = alias('sdp_m_line_index')
    #: Alias for :attr:`username_fragment`
    usernameFragment: ClassVar[Alias[str | None]] = alias('username_fragment')
    #: Alias for :attr:`relay_protocol`
    relayProtocol: ClassVar[Alias[RTCIceServerTransportProtocol | None]] = alias('relay_protocol')
    #: Alias for :attr:`tcp_type`
    tcpType: ClassVar[Alias[RTCIceTcpCandidateType | None]] = alias('tcp_type')
    #: Alias for :attr:`related_address`
    relatedAddress: ClassVar[Alias[str | None]] = alias('related_address')
    #: Alias for :attr:`related_port`
    relatedPort: ClassVar[Alias[int | None]] = alias('related_port')
    #: Alias for :attr:`to_json`
    toJSON = to_json  # ruff: ignore[implicit-class-var-in-dataclass]
