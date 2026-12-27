#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The report macOS writes about a crashed run."""

from __future__ import annotations

import contextlib
import pathlib
import signal
import time
from typing import TYPE_CHECKING

from scripts.debug.hunt.run import POLL_INTERVAL
from scripts.debug.triage import crash_report_pid, crash_report_signal

if TYPE_CHECKING:
    from scripts.debug.hunt.run import Run

REPORTS = pathlib.Path.home() / 'Library' / 'Logs' / 'DiagnosticReports'
CRASH_REPORT_WAIT = 20


def crash_report_of(run: Run) -> pathlib.Path | None:
    modified: dict[pathlib.Path, float] = {}
    for path in REPORTS.glob('python*.ips'):
        with contextlib.suppress(OSError):
            modified[path] = path.stat().st_mtime
    for path, mtime in modified.items():
        if mtime >= run.started and crash_report_pid(path) == run.pid:
            return path

    # os: macOS doesn't write a repeated crash again, it touches the report of the first one
    touched = [path for path, mtime in modified.items() if mtime >= run.exited - POLL_INTERVAL]
    run_signal = signal.Signals(-run.returncode).name
    of_the_same_signal = [path for path in touched if crash_report_signal(path) == run_signal]
    return max(of_the_same_signal, key=modified.__getitem__, default=None)


def wait_for_crash_report(run: Run) -> pathlib.Path | None:
    deadline = time.monotonic() + CRASH_REPORT_WAIT
    while time.monotonic() < deadline:
        report = crash_report_of(run)
        if report is not None:
            return report
        time.sleep(POLL_INTERVAL)
    return None
