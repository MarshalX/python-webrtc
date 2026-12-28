#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Callable, NamedTuple

import webrtc
from webrtc.aiortc._fmtp import fmtp_parameters
from webrtc.aiortc._sdp_sections import attribute_pattern, media_formats, media_kind, session_and_media_sections
from webrtc.aiortc._utils import KINDS
from webrtc.aiortc.codecs import h264, vpx
from webrtc.aiortc.rtcrtpreceiver import RTCRtpReceiver
from webrtc.aiortc.rtcsessiondescription import RTCSessionDescription
from webrtc.aiortc.sdp import parameters_to_sdp

if TYPE_CHECKING:
    from webrtc.aiortc.rtcrtpparameters import ParametersDict

END_OF_CANDIDATES = 'a=end-of-candidates\r\n'

_RTPMAP = attribute_pattern(r'rtpmap:(\d+) ([^/\s]+)/(\d+)')
_FMTP = attribute_pattern(r'fmtp:(\d+) ([^\r\n]*)')
_ICE_UFRAG = attribute_pattern(r'ice-ufrag:\S')
_ICE_PWD = attribute_pattern(r'ice-pwd:\S')
_DTLS_ROLE = attribute_pattern(r'setup:(\w+)')
_DTLS_ROLE_LINE = attribute_pattern(r'setup:[^\r\n]*\r?\n')
_RTCP_MUX = attribute_pattern(r'rtcp-mux[ \t\r]*(?:\n|$)')

_ENCODER_SETTINGS = {'vp8': vpx, 'h264': h264}
_BITRATE_PARAMETERS = {
    'DEFAULT_BITRATE': 'x-google-start-bitrate',
    'MIN_BITRATE': 'x-google-min-bitrate',
    'MAX_BITRATE': 'x-google-max-bitrate',
}
_BITRATES_AT_IMPORT = {
    codec: {name: getattr(module, name) for name in _BITRATE_PARAMETERS} for codec, module in _ENCODER_SETTINGS.items()
}


class _RewrittenSdp(NamedTuple):
    sdp: str
    added_parameters: dict[str, set[str]]


def _section_or_session_attribute(pattern: re.Pattern[str], section: str, session: str) -> re.Match[str] | None:
    found = pattern.search(section)
    return found if found is not None else pattern.search(session)


def invalid_media(sdp: str, *, answer: bool) -> str | None:
    session, sections = session_and_media_sections(sdp)
    for section in sections:
        ufrag = _section_or_session_attribute(_ICE_UFRAG, section, session)
        password = _section_or_session_attribute(_ICE_PWD, section, session)
        if ufrag is None or password is None:
            return 'ICE username fragment or password is missing'

        setup = _section_or_session_attribute(_DTLS_ROLE, section, session)
        role = setup.group(1) if setup is not None else None
        if answer and role not in {'active', 'passive'}:
            return "DTLS setup attribute must be 'active' or 'passive' for an answer"

        if media_kind(section) in KINDS and _RTCP_MUX.search(section) is None:
            return 'RTCP mux is not enabled'
    return None


def kind_without_common_codec(sdp: str) -> str | None:
    _, sections = session_and_media_sections(sdp)
    for section in sections:
        kind = media_kind(section)
        if kind in KINDS and not _has_common_codec(section, kind):
            return kind
    return None


def _has_common_codec(section: str, kind: str) -> bool:
    offered = {payload_type: (name.lower(), int(clock)) for payload_type, name, clock in _RTPMAP.findall(section)}
    has_static_payload_types = any(payload_type not in offered for payload_type in media_formats(section))
    if has_static_payload_types:
        return True

    supported = {(codec.name.lower(), codec.clockRate) for codec in RTCRtpReceiver.getCapabilities(kind).codecs}
    offered_media = [(name, clock) for name, clock in offered.values() if name != 'rtx']
    return not supported.isdisjoint(offered_media)


def with_bitrates_the_application_changed(codec: str, parameters: ParametersDict) -> ParametersDict:
    module = _ENCODER_SETTINGS.get(codec)
    if module is None:
        return parameters

    merged = dict(parameters)
    for name, parameter in _BITRATE_PARAMETERS.items():
        bitrate: int = getattr(module, name)
        if bitrate != _BITRATES_AT_IMPORT[codec][name]:
            merged.setdefault(parameter, bitrate // 1000)
    return merged


def with_rewritten_parameters(sdp: str, rewrite: Callable[[str, ParametersDict], ParametersDict]) -> _RewrittenSdp:
    added: dict[str, set[str]] = {}
    session, sections = session_and_media_sections(sdp)
    for index, section in enumerate(sections):
        fmtps: dict[str, str] = dict(_FMTP.findall(section))
        codecs: list[tuple[str, str, str]] = _RTPMAP.findall(section)
        for payload_type, name, _ in codecs:
            codec = name.lower()
            old_fmtp = fmtps.get(payload_type)
            parameters = fmtp_parameters(old_fmtp)
            rewritten = rewrite(codec, parameters)
            if rewritten == parameters:
                continue

            added.setdefault(codec, set()).update(rewritten.keys() - parameters.keys())
            new_fmtp = parameters_to_sdp(rewritten)
            sections[index] = _with_fmtp(sections[index], payload_type, old_fmtp, new_fmtp)
    return _RewrittenSdp(session + ''.join(sections), added)


def _with_fmtp(section: str, payload_type: str, old: str | None, new: str) -> str:
    if old is None:
        return _with_fmtp_after_rtpmap(section, payload_type, new)
    if new == '':
        return re.sub(rf'\na=fmtp:{payload_type} [^\r\n]*\r?\n', '\n', section, count=1)
    return section.replace(f'\na=fmtp:{payload_type} {old}', f'\na=fmtp:{payload_type} {new}', 1)


def _with_fmtp_after_rtpmap(section: str, payload_type: str, fmtp: str) -> str:
    rtpmap = re.search(rf'\na=rtpmap:{payload_type} [^\r\n]*(\r?\n)', section)
    if rtpmap is None:
        return section
    end = rtpmap.end()
    line_ending = rtpmap.group(1)
    return f'{section[:end]}a=fmtp:{payload_type} {fmtp}{line_ending}{section[end:]}'


def _with_dtls_role_last(section: str) -> str:
    role = _DTLS_ROLE_LINE.search(section)
    if role is None or role.end() == len(section):
        return section
    line = role.group(0).removeprefix('\n')
    return section[: role.start() + 1] + section[role.end() :] + line


def public_description(
    description: webrtc.RTCSessionDescriptionInit | webrtc.RTCSessionDescription, *, candidates_ended: bool = False
) -> RTCSessionDescription:
    session, sections = session_and_media_sections(description.sdp)
    for index, section in enumerate(sections):
        text = section
        if candidates_ended and END_OF_CANDIDATES not in text:
            text += END_OF_CANDIDATES
        sections[index] = _with_dtls_role_last(text)
    return RTCSessionDescription(sdp=session + ''.join(sections), type=str(description.type))


def native_description(description: RTCSessionDescription) -> webrtc.RTCSessionDescriptionInit:
    return webrtc.RTCSessionDescriptionInit(webrtc.RTCSdpType(description.type), description.sdp)
