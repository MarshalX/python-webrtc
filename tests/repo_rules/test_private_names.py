#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""scripts/private_names.py on the repository, and on a copy of the library with planted violations."""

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


def _private_names(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, 'scripts/private_names.py'],
        cwd=root,
        capture_output=True,
        text=True,
        encoding='utf-8',
        check=False,
    )


def test_every_private_name_stays_in_its_file() -> None:
    """Give the name no underscore if its module is internal, or move it to one that is."""
    checked = _private_names(ROOT)
    assert checked.returncode == 0, checked.stdout + checked.stderr


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    ignored = shutil.ignore_patterns('__pycache__', 'debug')
    for directory in ('scripts', LIBRARY):
        shutil.copytree(ROOT / directory, tmp_path / directory, ignore=ignored)
    shutil.copy(ROOT / 'pyproject.toml', tmp_path)
    (tmp_path / 'tests').mkdir()
    return tmp_path


class Source(NamedTuple):
    title: str
    path: str
    text: str


@pytest.mark.parametrize(
    'source',
    [
        Source('import', f'{LIBRARY}/models/planted.py', 'from webrtc.runtime.loops import _planted\n'),
        Source('relative import', f'{LIBRARY}/runtime/planted.py', 'from .loops import _planted\n'),
        Source('module', f'{LIBRARY}/planted.py', 'from webrtc.runtime import loops\n\nloops._planted()\n'),
        Source(
            'dotted module', f'{LIBRARY}/planted.py', 'import webrtc.runtime.loops\nwebrtc.runtime.loops._planted\n'
        ),
        Source('import in a test', 'tests/test_planted.py', 'from webrtc.runtime.loops import _planted\n'),
    ],
    ids=lambda source: source.title,
)
def test_a_private_name_of_another_module_is_refused(repository: Path, source: Source) -> None:
    (repository / source.path).write_text(source.text, encoding='utf-8')

    checked = _private_names(repository)

    assert checked.returncode == 1, checked.stderr
    assert checked.stdout.startswith(f'{source.path}:')
    assert 'webrtc.runtime.loops._planted is private to its file' in checked.stdout


@pytest.mark.parametrize(
    'source',
    [
        Source('module of a test', 'tests/test_planted.py', 'from webrtc.runtime import loops\n\nloops._planted()\n'),
        Source('private module', f'{LIBRARY}/aiortc/planted.py', 'from webrtc.aiortc import _utils\n\n_utils.KINDS\n'),
        Source('native module', f'{LIBRARY}/planted.py', 'from wrtc import _planted\n'),
        Source('object', f'{LIBRARY}/planted.py', 'import webrtc\n\nwebrtc.RTCPeerConnection._planted\n'),
        Source('dunder', f'{LIBRARY}/planted.py', 'from webrtc.aiortc import __version__\n'),
    ],
    ids=lambda source: source.title,
)
def test_what_is_not_a_private_name_of_a_module_passes(repository: Path, source: Source) -> None:
    (repository / source.path).write_text(source.text, encoding='utf-8')

    checked = _private_names(repository)

    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_an_exception_for_nothing_is_reported(repository: Path) -> None:
    (repository / LIBRARY / 'streams' / 'readable.py').write_text('', encoding='utf-8')
    (repository / LIBRARY / 'streams' / 'writable.py').write_text('', encoding='utf-8')

    assert 'webrtc.streams.queuing._Strategy: an exception for nothing' in _private_names(repository).stdout
