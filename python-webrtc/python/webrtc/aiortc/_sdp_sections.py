#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

import re
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    import webrtc


def attribute_pattern(attribute: str) -> re.Pattern[str]:
    # cpython: re finds a literal newline much faster than a MULTILINE ^, and no attribute is on a first line
    return re.compile(rf'\na={attribute}')


_MID = attribute_pattern(r'mid:(\S+)')
MSID = attribute_pattern(r'msid:\S+ (\S+)')


class _MediaLine(NamedTuple):
    kind: str
    mid: str | None


def sdp_of(description: webrtc.RTCSessionDescription | None) -> str:
    return description.sdp if description is not None else ''


def session_and_media_sections(sdp: str) -> tuple[str, list[str]]:
    parts: list[str] = []
    start = 0
    index = sdp.find('\nm=')
    while index >= 0:
        parts.append(sdp[start : index + 1])
        start = index + 1
        index = sdp.find('\nm=', start)
    parts.append(sdp[start:])
    return parts[0], parts[1:]


def media_section(sdp: str, mid: str | None) -> str:
    _, sections = session_and_media_sections(sdp)
    for section in sections:
        found = _MID.search(section)
        if found is not None and found.group(1) == mid:
            return section
    return ''


def first_group(pattern: re.Pattern[str], text: str) -> str | None:
    found = pattern.search(text)
    return found.group(1) if found is not None else None


def media_kind(section: str) -> str:
    return section.removeprefix('m=').split(' ', 1)[0]


def media_lines(sdp: str) -> list[_MediaLine]:
    _, sections = session_and_media_sections(sdp)
    return [_MediaLine(media_kind(section), first_group(_MID, section)) for section in sections]


def media_formats(section: str) -> list[str]:
    m_line = section.partition('\n')[0]
    media_port_and_protocol = 3
    return m_line.split()[media_port_and_protocol:]
