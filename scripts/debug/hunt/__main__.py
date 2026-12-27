#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Bug hunt: runs the jobs of JOBS one at a time, and keeps the evidence of every new failure.

python -m scripts.debug.hunt --hours 8                 # or make hunt H=8
python -m scripts.debug.hunt --until 07:30 --jobs chaos,chaos-asan
python -m scripts.debug.hunt --self-test               # the runner itself, without the library

The results are in build/hunt/REPORT.md (make hunt-report). A restart continues the seeds where they stopped;
removing build/hunt starts over.
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
from typing import TYPE_CHECKING

from scripts.debug import cover
from scripts.debug.hunt.builds import build
from scripts.debug.hunt.cores import enable_cores
from scripts.debug.hunt.jobs import JOBS, ROOT, Job
from scripts.debug.hunt.machine import check_tools, memory_critical
from scripts.debug.hunt.results import Results
from scripts.debug.hunt.run import run_job
from scripts.debug.hunt.self_test import self_test
from scripts.debug.hunt.state import Paths, State

if TYPE_CHECKING:
    from collections.abc import Sequence

MEMORY_PAUSE = 30
RUNS_PER_SLOW_PYTHON_COVERAGE = 10


def _pause_for_memory(results: Results, deadline: float) -> None:
    results.log('paused: memory pressure')
    while memory_critical() and time.time() < deadline:
        time.sleep(MEMORY_PAUSE)
    results.log('resumed')


def _job_furthest_behind_its_share(jobs: Sequence[Job], state: State) -> Job:
    return min(jobs, key=lambda job: state.stats(job)['seconds'] / job.weight)


def _coverage_env(job: Job) -> dict[str, str]:
    python = cover.count_run(job.name) % RUNS_PER_SLOW_PYTHON_COVERAGE == 1
    return cover.env(cover.CHAOS if job.seeded else cover.SUITE, python=python)


def hunt(jobs: Sequence[Job], deadline: float, results: Results) -> None:
    try:
        while time.time() < deadline:
            if memory_critical():
                _pause_for_memory(results, deadline)
                continue

            runnable = [job for job in jobs if job.name not in results.benched]
            if runnable == []:
                results.log('every job keeps failing the same way, stopping')
                break

            job = _job_furthest_behind_its_share(runnable, results.state)
            seed = results.state.stats(job)['next_seed'] if job.seeded else None
            results.record(run_job(job, seed, results.paths, extra_env=_coverage_env(job)))
            cover.collect()
    finally:
        results.write_report()


def _deadline(hours: float, until: str | None) -> float:
    deadline = time.time() + hours * 3600
    if until is None:
        return deadline

    hour, minute = (int(part) for part in until.split(':'))
    now = time.localtime()
    at = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, hour, minute, 0, 0, 0, -1))
    if at <= time.time():
        at += 24 * 3600
    return min(deadline, at)


def _select(names: str | None) -> list[Job]:
    jobs = [job for job in JOBS if job.runs_here]
    if names is None:
        return jobs

    wanted = names.split(',')
    chosen = [job for job in jobs if job.name in wanted]
    unknown = set(wanted) - {job.name for job in chosen}
    if unknown != set():
        available = ', '.join(job.name for job in jobs)
        sys.exit(f'hunt: no job {", ".join(sorted(unknown))} here; there are {available}')
    return chosen


def _interrupt(_signum: int, _frame: object) -> None:
    raise KeyboardInterrupt


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog='python -m scripts.debug.hunt', description='Bug hunt, results in build/hunt/REPORT.md.'
    )
    parser.add_argument('--hours', type=float, default=8, help='stop starting jobs after this long')
    parser.add_argument('--until', help='or at this local time, HH:MM, whichever comes first')
    parser.add_argument('--jobs', help=f'comma-separated, of: {", ".join(job.name for job in JOBS)}')
    parser.add_argument('--no-build', action='store_true', help='skip the builds before the hunt')
    parser.add_argument('--self-test', action='store_true', help='check the runner on synthetic failures')
    return parser.parse_args()


def main() -> None:
    if sys.platform == 'win32':
        sys.exit('hunt: not supported on Windows')
    args = _parse_args()

    paths = Paths(ROOT / 'build' / ('hunt-self-test' if args.self_test else 'hunt'))
    if args.self_test:
        shutil.rmtree(paths.root, ignore_errors=True)
    paths.root.mkdir(parents=True, exist_ok=True)
    results = Results(paths, State.load(paths.state), self_test=args.self_test)

    signal.signal(signal.SIGTERM, _interrupt)
    # os: closing the terminal sends SIGHUP, and the job would outlive the runner
    signal.signal(signal.SIGHUP, _interrupt)
    if sys.platform == 'darwin':
        # os: caffeinate -w exits with the runner, even a killed one
        subprocess.Popen(['caffeinate', '-i', '-w', str(os.getpid())])

    check_tools(results.log)
    enable_cores(results.log)
    jobs = _select(args.jobs)
    try:
        if args.self_test:
            sys.exit(0 if self_test(results) else 1)
        if not args.no_build:
            build(jobs, results)
        hunt(jobs, _deadline(args.hours, args.until), results)
    except KeyboardInterrupt:
        results.log('stopped; the interrupted run will run again')
        sys.exit(130)


if __name__ == '__main__':
    main()
