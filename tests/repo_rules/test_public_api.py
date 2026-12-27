#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The public API matches tests/repo_rules/public_api.txt, and scripts/public_api.py notices a change of it."""

from __future__ import annotations

import shutil
import subprocess
import sys
from typing import TYPE_CHECKING, NamedTuple

import pytest

from tests.helpers.process import ROOT

if TYPE_CHECKING:
    from pathlib import Path

LIBRARY = 'python-webrtc/python/webrtc'
SNAPSHOT = 'tests/repo_rules/public_api.txt'


def _public_api(root: Path, action: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, 'scripts/public_api.py', action],
        cwd=root,
        capture_output=True,
        text=True,
        encoding='utf-8',
        check=False,
    )


def test_the_snapshot_is_current() -> None:
    """Change the API on purpose with ``python3 scripts/public_api.py --update``."""
    checked = _public_api(ROOT, '--check')
    assert checked.returncode == 0, checked.stdout + checked.stderr


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A copy of the script, the library and the snapshot."""
    ignored = shutil.ignore_patterns('__pycache__', 'debug')
    for directory in ('scripts', LIBRARY):
        shutil.copytree(ROOT / directory, tmp_path / directory, ignore=ignored)

    (tmp_path / SNAPSHOT).parent.mkdir(parents=True)
    shutil.copy(ROOT / SNAPSHOT, tmp_path / SNAPSHOT)
    return tmp_path


class Change(NamedTuple):
    """An edit of a module, and the line of the snapshot it adds."""

    title: str
    module: str
    old: str
    new: str
    line: str


def _title(change: Change) -> str:
    return change.title


CHANGES = [
    Change(
        'a parameter',
        'interfaces/rtc_dtmf_sender.py',
        'def insert_dtmf(self, ',
        'def insert_dtmf(self, volume: int, ',
        '+webrtc.RTCDTMFSender.insert_dtmf: def(self, volume: ',
    ),
    Change(
        'the value of an enum',
        'enums.py',
        "'have-local-offer'",
        "'local-offer'",
        "+webrtc.RTCSignalingState.have_local_offer = 'local-offer'",
    ),
    Change(
        'a constant of an adapter',
        'aiortc/codecs/vpx.py',
        'MAX_BITRATE = 1500000',
        'MAX_BITRATE = 1',
        '+webrtc.aiortc.codecs.vpx.MAX_BITRATE: int = 1',
    ),
    Change(
        'a method of an adapter',
        'pipecat/connection.py',
        'def is_connected(self) -> bool',
        'def is_connected(self) -> int',
        "+webrtc.pipecat.SmallWebRTCConnection.is_connected: def(self) -> 'int'",
    ),
]


@pytest.mark.parametrize('change', CHANGES, ids=_title)
def test_a_change_fails_until_accepted(repository: Path, change: Change) -> None:
    module = repository / LIBRARY / change.module
    source = module.read_text(encoding='utf-8')
    assert change.old in source
    module.write_text(source.replace(change.old, change.new), encoding='utf-8')

    checked = _public_api(repository, '--check')
    assert checked.returncode == 1
    assert change.line in checked.stdout

    assert _public_api(repository, '--update').returncode == 0
    assert _public_api(repository, '--check').returncode == 0


def test_a_move_to_a_private_module_changes_nothing(repository: Path) -> None:
    package = repository / LIBRARY / 'pipecat'
    (package / 'request_handler.py').rename(package / '_request_handler.py')
    names = (
        'ConnectionMode',
        'IceCandidate',
        'SmallWebRTCPatchRequest',
        'SmallWebRTCRequest',
        'SmallWebRTCRequestHandler',
    )
    exports = [f'from webrtc.pipecat._request_handler import {name} as {name}\n' for name in names]
    (package / 'request_handler.py').write_text(''.join(exports), encoding='utf-8')

    checked = _public_api(repository, '--check')

    assert checked.returncode == 0, checked.stdout + checked.stderr
