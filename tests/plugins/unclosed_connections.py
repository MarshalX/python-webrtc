#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Fails a passed test that forgets to close a connection, as applications get a warning for it.

A test that needs such a connection is marked ``unclosed``.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pytest

import webrtc

if TYPE_CHECKING:
    from collections.abc import Generator

_unclosed: list[str] = []


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line('markers', 'unclosed: the test drops a connection without closing it')
    _record_unclosed()


def _record_unclosed() -> None:
    warn = webrtc.RTCPeerConnection.__del__

    def record_and_warn(self: webrtc.RTCPeerConnection) -> None:
        if sys.is_finalizing():
            return

        if getattr(self, '_native_obj', None) is not None and not self._is_closed():
            _unclosed.append(repr(self))
        warn(self)

    webrtc.RTCPeerConnection.__del__ = record_and_warn


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None, object, object]:
    try:
        result = yield
    finally:
        unclosed = _unclosed.copy()
        _unclosed.clear()

    if len(unclosed) > 0 and item.get_closest_marker('unclosed') is None:
        pytest.fail(f'garbage collected without being closed: {", ".join(unclosed)}', pytrace=False)
    return result
