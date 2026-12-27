#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Random sequences of API calls (tests/chaos) in processes of their own: no crash, no deadlock.

A failure prints the seed and the steps, replayed with ``python -m tests.chaos --seed <seed> --steps <steps>``.
"""

from __future__ import annotations

import contextlib
import subprocess
import sys

import pytest

import webrtc
from tests.chaos.sequence import ERRORS_OF_MISUSE, Chaos
from tests.helpers.isolation import HUNTING
from tests.helpers.process import ROOT
from tests.helpers.timing import seconds


def run_chaos(seed: int, steps: int, timeout: float, *, transforms: bool = False) -> None:
    command = [sys.executable, '-m', 'tests.chaos', '--seed', str(seed), '--steps', str(steps)]
    if transforms:
        command.append('--transforms')
    if HUNTING:
        command.append('--wait-when-stuck')

    shown_by_make_hunt = None
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=shown_by_make_hunt if HUNTING else subprocess.PIPE,
            text=True,
            timeout=None if HUNTING else timeout,
            cwd=ROOT,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        printed = e.stdout if e.stdout is not None else b''
        pytest.fail(f'seed {seed} is stuck after:\n{printed[-3000:]}')

    errors = result.stderr if result.stderr is not None else ''
    output = result.stdout + errors
    assert result.returncode == 0, f'seed {seed}, exit code {result.returncode}:\n{output[-5000:]}'
    assert 'done' in result.stdout, output[-3000:]


@pytest.mark.asyncio
@pytest.mark.parametrize('step', ['remove_track', 'replace_track', 'set_parameters'])
async def test_sender_steps_survive_a_close_from_another_worker(step: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A sender step reads the senders once: another worker's close() between two reads would empty them."""
    get_senders = webrtc.RTCPeerConnection.get_senders

    def closing_get_senders(self: webrtc.RTCPeerConnection) -> list[webrtc.RTCRtpSender]:
        senders = get_senders(self)
        self.close()
        return senders

    state = Chaos(0)
    pc = webrtc.RTCPeerConnection()
    _ = pc.add_transceiver(webrtc.MediaType.audio)
    state.connections.append(pc)
    monkeypatch.setattr(webrtc.RTCPeerConnection, 'get_senders', closing_get_senders)

    with contextlib.suppress(*ERRORS_OF_MISUSE):
        await getattr(state, step)()

    assert pc.connection_state == webrtc.RTCPeerConnectionState.closed


@pytest.mark.parametrize('seed', range(2))
def test_random_calls_do_not_crash_or_hang(seed: int) -> None:
    run_chaos(seed, steps=150, timeout=seconds(120))


@pytest.mark.parametrize('seed', range(2))
def test_random_calls_with_transforms_do_not_crash_or_hang(seed: int) -> None:
    """Transforms, SFrame keys and encoded frames, on connections sending media."""
    run_chaos(seed, steps=150, timeout=seconds(120), transforms=True)


@pytest.mark.stress
@pytest.mark.timeout(900)
@pytest.mark.parametrize('seed', range(100, 120))
def test_many_random_calls_do_not_crash_or_hang(seed: int) -> None:
    run_chaos(seed, steps=1000, timeout=seconds(600))


@pytest.mark.stress
@pytest.mark.timeout(900)
@pytest.mark.parametrize('seed', range(200, 210))
def test_many_random_calls_with_transforms_do_not_crash_or_hang(seed: int) -> None:
    run_chaos(seed, steps=1000, timeout=seconds(600), transforms=True)
