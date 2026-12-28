#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The signatures pybind11 writes for wrtc, which show the order its classes are registered in."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, NamedTuple

import wrtc

if TYPE_CHECKING:
    from collections.abc import Iterator

RAW_CPP_NAME = re.compile(r'\w+::\w+')

TRANSFORM_IS_REGISTERED_AFTER_ITS_USERS = frozenset({
    'RTCRtpReceiver._setTransform',
    'RTCRtpReceiver.transform',
    'RTCRtpSender._setTransform',
    'RTCRtpSender.transform',
})


class Signature(NamedTuple):
    name: str
    text: str


def _doc(member: object) -> str:
    documented = member.fget if isinstance(member, property) else member
    doc: object = getattr(documented, '__doc__', None)
    return doc if isinstance(doc, str) else ''


def _signatures_of(owner: object, prefix: str = '') -> Iterator[Signature]:
    for name, member in vars(owner).items():
        if name.startswith('__') and name != '__init__':
            continue

        yield Signature(f'{prefix}{name}', _doc(member))

        is_submodule = isinstance(member, type(wrtc))
        if isinstance(member, type) or is_submodule:
            yield from _signatures_of(member, f'{prefix}{name}.')


def test_signatures_have_no_raw_cpp_names() -> None:
    """A class registered after a function that uses it leaves its C++ name in the signature."""
    signatures = list(_signatures_of(wrtc))
    assert len(signatures) >= 500, len(signatures)

    raw = {
        signature.name: signature.text for signature in signatures if RAW_CPP_NAME.search(signature.text) is not None
    }
    unexpected = {name: text for name, text in raw.items() if name not in TRANSFORM_IS_REGISTERED_AFTER_ITS_USERS}
    assert unexpected == {}, f'register these classes earlier, see Interfaces::Init: {unexpected}'
    assert set(raw) == TRANSFORM_IS_REGISTERED_AFTER_ITS_USERS, 'no longer raw, drop it from the list'
