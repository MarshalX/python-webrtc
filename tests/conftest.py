#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

import asyncio
import os
import sys
import sysconfig
from typing import TYPE_CHECKING

import pytest

import webrtc
from tests.helpers.process import register_stack_dump
from tests.helpers.timing import seconds
from webrtc.runtime import loops

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from tests.helpers.typed import CreatePC

pytest_plugins = ('tests.plugins.leak_check', 'tests.plugins.unclosed_connections', 'tests.plugins.gc_on_emit')


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption('--stress', action='store_true', help='run the long stress tests too')
    parser.addoption(
        '--dispatcher-wake',
        action='store_true',
        help='wake every loop through the Dispatcher, as on Windows (isolated tests keep the default)',
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption('--stress'):
        return
    skip = pytest.mark.skip(reason='a long stress test, run with --stress')
    for item in items:
        if 'stress' in item.keywords:
            item.add_marker(skip)


def _stretch_the_limit_of_a_test(config: pytest.Config) -> None:
    is_set_otherwise = config.getvalue('timeout') is not None or 'PYTEST_TIMEOUT' in os.environ
    if not is_set_otherwise:
        config.option.timeout = seconds(float(config.getini('timeout')))


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    register_stack_dump()
    if sysconfig.get_config_var('Py_GIL_DISABLED') == 1:
        # cpython: importing an extension not marked GIL-free enables the GIL again, silently
        gil_enabled = getattr(sys, '_is_gil_enabled', lambda: True)
        assert not gil_enabled(), 'the GIL was enabled by an import on a free-threaded build'

    _stretch_the_limit_of_a_test(config)
    config.addinivalue_line('markers', 'stress: a long stress test, run with --stress')

    # os: macOS blocks the local network for a process without the permission
    os.environ['WRTC_ALLOW_LOOPBACK'] = '1'
    webrtc.allow_loopback()
    if config.getoption('--dispatcher-wake'):
        loops.LoopState.watches_pipe = False


def _connection_fixture() -> Callable[[], Iterator[webrtc.RTCPeerConnection]]:
    @pytest.fixture
    def connection() -> Iterator[webrtc.RTCPeerConnection]:
        pc = webrtc.RTCPeerConnection()
        yield pc
        pc.close()

    return connection


pc = _connection_fixture()
caller = _connection_fixture()
callee = _connection_fixture()
callee2 = _connection_fixture()


@pytest.fixture
def create_pc(request: pytest.FixtureRequest) -> CreatePC:
    """Creates connections with a configuration, closed after the test."""

    def create(configuration: webrtc.RTCConfiguration | None = None) -> webrtc.RTCPeerConnection:
        pc = webrtc.RTCPeerConnection(configuration)
        request.addfinalizer(pc.close)
        return pc

    return create


def get_stream(constraints: dict[str, bool], request: pytest.FixtureRequest) -> webrtc.MediaStream:
    stream = asyncio.run(webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(**constraints)))

    def stop_tracks() -> None:
        for track in stream.get_tracks():
            track.stop()

    request.addfinalizer(stop_tracks)

    return stream


@pytest.fixture
def audio_stream(request: pytest.FixtureRequest) -> webrtc.MediaStream:
    return get_stream({'audio': True}, request)


audio_stream2 = audio_stream


@pytest.fixture
def video_stream(request: pytest.FixtureRequest) -> webrtc.MediaStream:
    return get_stream({'audio': False, 'video': True}, request)
