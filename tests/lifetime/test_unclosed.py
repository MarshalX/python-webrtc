#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The warning for a connection nobody closes, and handlers that end the loop."""

from __future__ import annotations

import asyncio
import gc
import os
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

import webrtc
from tests.helpers.isolation import isolated
from tests.helpers.timing import seconds
from tests.helpers.waiting import called, wait_until

ROOT = Path(__file__).parents[2]
TIMEOUT = seconds(10)


def _forget_connections(count: int) -> None:
    for _ in range(count):
        webrtc.RTCPeerConnection().create_data_channel('forgotten')


def _forget_connections_of_a_closed_loop(count: int) -> None:
    asyncio.run(called(lambda: _forget_connections(count)))
    gc.collect()


@pytest.mark.unclosed
def test_each_forgotten_connection_warns_once_its_loop_closed() -> None:
    with pytest.warns(ResourceWarning, match='RTCPeerConnection .* without being closed') as warned:
        _forget_connections_of_a_closed_loop(3)

    assert len(warned) == 3


def test_no_warning_while_the_loop_keeps_the_connection() -> None:
    loop = asyncio.new_event_loop()
    connections: list[webrtc.RTCPeerConnection] = []
    with warnings.catch_warnings():
        warnings.simplefilter('error')
        loop.run_until_complete(called(lambda: connections.append(webrtc.RTCPeerConnection())))
        gc.collect()
        loop.close()
        gc.collect()

        connections[0].close()
        connections.clear()
        gc.collect()


@pytest.mark.parametrize('arguments', [['close'], []], ids=['closed', 'open'])
def test_a_connection_that_lives_until_the_exit_prints_nothing(arguments: list[str]) -> None:
    program = subprocess.run(
        [sys.executable, '-X', 'dev', '-m', 'tests.lifetime.connection_until_exit', *arguments],
        capture_output=True,
        text=True,
        timeout=seconds(60),
        cwd=ROOT,
        check=False,
    )

    assert (program.returncode, program.stdout, program.stderr) == (0, '', '')


@pytest.mark.skipif(sys.platform == 'win32', reason='no fork')
@isolated
def test_a_forked_child_does_not_warn_about_the_connections_of_its_parent() -> None:
    warnings.simplefilter('always')
    connections = [webrtc.RTCPeerConnection()]
    child = os.fork()
    if child == 0:
        with warnings.catch_warnings(record=True) as warned:
            connections.clear()
            gc.collect()
        os._exit(len(warned))

    _, status = os.waitpid(child, 0)
    connections[0].close()
    assert status == 0


@pytest.mark.parametrize('error', [KeyboardInterrupt, SystemExit])
def test_a_channel_is_let_go_though_its_last_handler_ends_the_loop(error: type[BaseException]) -> None:
    loop = asyncio.new_event_loop()
    pc = webrtc.RTCPeerConnection()
    channel = pc.create_data_channel('interrupted')

    def closed(_event: webrtc.Event) -> None:
        raise error

    async def close_the_channel() -> None:
        channel.on('close', closed)
        assert channel in pc._kept
        channel.close()
        await wait_until(lambda: False, 'the close handler', TIMEOUT)

    with pytest.raises(error):
        loop.run_until_complete(close_the_channel())

    assert channel.ready_state == webrtc.RTCDataChannelState.closed
    assert channel not in pc._kept
    pc.close()
    loop.close()
