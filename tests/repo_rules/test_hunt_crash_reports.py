#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The crash report that ``make hunt`` files with a crashed run."""

from __future__ import annotations

import json
import os
import signal
import sys
from typing import TYPE_CHECKING

import pytest

if sys.platform == 'win32':
    pytest.skip('make hunt needs macOS or Linux', allow_module_level=True)

from scripts.debug.hunt import crash_reports
from scripts.debug.hunt.jobs import Job
from scripts.debug.hunt.run import Run

if TYPE_CHECKING:
    import pathlib

STARTED = 1000
EXITED = 1010
LONG_AGO = 10


@pytest.fixture
def reports(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    monkeypatch.setattr(crash_reports, 'REPORTS', tmp_path)
    return tmp_path


def _write_report(directory: pathlib.Path, *, pid: int, signal_name: str, modified: float) -> pathlib.Path:
    path = directory / f'python3-{pid}.ips'
    path.write_text('{}\n' + json.dumps({'pid': pid, 'exception': {'signal': signal_name}}), encoding='utf-8')
    os.utime(path, (modified, modified))
    return path


def _segfault(pid: int) -> Run:
    job = Job('segfault', 1, ('python',))
    return Run(job, None, ['python'], STARTED, pid=pid, returncode=-signal.SIGSEGV, exited=EXITED)


def test_the_report_of_the_run_itself_comes_first(reports: pathlib.Path) -> None:
    own = _write_report(reports, pid=1, signal_name='SIGSEGV', modified=EXITED)
    _write_report(reports, pid=2, signal_name='SIGSEGV', modified=EXITED + 1)

    assert crash_reports.crash_report_of(_segfault(pid=1)) == own


def test_a_repeated_crash_gets_the_report_of_the_first_one(reports: pathlib.Path) -> None:
    _write_report(reports, pid=2, signal_name='SIGSEGV', modified=LONG_AGO)
    touched = _write_report(reports, pid=3, signal_name='SIGSEGV', modified=EXITED)

    assert crash_reports.crash_report_of(_segfault(pid=1)) == touched


def test_a_report_of_another_signal_is_not_of_this_crash(reports: pathlib.Path) -> None:
    """The hang before it was aborted, and macOS touched the report of that abort only now."""
    _write_report(reports, pid=2, signal_name='SIGABRT', modified=EXITED)

    assert crash_reports.crash_report_of(_segfault(pid=1)) is None
