#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""One run of a job, from its start until nothing of it is left."""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from scripts.debug import stacks
from scripts.debug.hunt.cores import disk_too_full_for_cores
from scripts.debug.hunt.jobs import ROOT, Job, command, job_env
from scripts.debug.hunt.watchdog import Watchdog
from scripts.debug.triage import StopReason

if TYPE_CHECKING:
    import pathlib
    from collections.abc import Mapping

    from scripts.debug.hunt.state import Paths

POLL_INTERVAL = 1
ABORT_WAIT = 10
GROUP_EXIT_WAIT = 5


@dataclass
class Run:
    job: Job
    seed: int | None
    command: list[str]
    started: float
    pid: int = 0
    pids: list[int] = field(default_factory=list)
    aborted: bool = False
    returncode: int = 0
    stop_reason: StopReason | None = None
    duration: float = 0
    exited: float = 0
    peak_rss_kb: int = 0

    @property
    def hung(self) -> bool:
        return self.stop_reason is not None and self.stop_reason.is_hang


def _wait_group_gone(pgid: int) -> None:
    if sys.platform == 'win32':
        return
    deadline = time.monotonic() + GROUP_EXIT_WAIT
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.1)


def _kill_what_remains(process: subprocess.Popen[bytes], *, abort: bool) -> list[int]:
    pids = [process.pid]
    if sys.platform == 'win32':
        return pids

    # os: until the root is reaped, its pid (and so the tree) can't belong to another process
    if process.returncode is None:
        pids += [member.pid for member in stacks.tree(process.pid) if member.pid != process.pid]
        if abort:
            for pid in pids:
                stacks.send(pid, signal.SIGABRT)
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(ABORT_WAIT)
        for pid in pids[1:]:
            stacks.send(pid, signal.SIGKILL)

    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    _wait_group_gone(process.pid)
    return pids


def _watch(process: subprocess.Popen[bytes], watchdog: Watchdog, stacks_directory: pathlib.Path) -> StopReason | None:
    while process.poll() is None:
        reason = watchdog.check(process.pid)
        if reason is not None:
            debuggers_fit_in_memory = reason is not StopReason.MEMORY
            if debuggers_fit_in_memory:
                stacks.collect(process.pid, stacks_directory, signal_root=True)
            return reason
        time.sleep(POLL_INTERVAL)
    return None


def run_job(job: Job, seed: int | None, paths: Paths, *, extra_env: Mapping[str, str]) -> Run:
    """Runs a job until it exits, hangs or holds too much memory; takes the stacks of a hang, and kills what is left."""
    shutil.rmtree(paths.output.parent, ignore_errors=True)
    paths.output.parent.mkdir(parents=True)

    run = Run(job, seed, command(job, seed), time.time())
    with paths.output.open('wb') as output:
        # os: a session of its own: Ctrl-C reaches only the runner, which then stops the job
        process = subprocess.Popen(
            run.command,
            cwd=ROOT,
            env={**os.environ, **job_env(job), **extra_env},
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    run.pid = process.pid

    watchdog = Watchdog(job, paths.output)
    try:
        run.stop_reason = _watch(process, watchdog, paths.stacks)
        run.peak_rss_kb = watchdog.peak_rss_kb
        run.exited = time.time()
    finally:
        run.aborted = run.hung and not disk_too_full_for_cores()
        run.pids = _kill_what_remains(process, abort=run.aborted)

    run.returncode = process.returncode
    run.duration = time.time() - run.started
    return run
