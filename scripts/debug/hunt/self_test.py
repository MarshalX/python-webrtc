#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Checks the hunt itself on the failures of ``scripts/debug/synthetic.py``, without the library."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from scripts.debug.hunt.jobs import Job
from scripts.debug.hunt.run import run_job
from scripts.debug.triage import Outcome

if TYPE_CHECKING:
    import pathlib

    from scripts.debug.hunt.results import Results

SELF_TEST_RUNS = 2
SELF_TEST_OUTCOMES = {
    'deadlock': Outcome.HANG,
    'segfault': Outcome.CRASH,
    'failure': Outcome.FAILURE,
    'leak': Outcome.LEAK,
    'memory': Outcome.MEMORY,
}
SELF_TEST_JOBS = tuple(
    Job(name, 1, ('python', '-m', 'scripts.debug.synthetic', name), seeded=True, silence_s=3, wall_s=60, rss_gb=0.1)
    for name in SELF_TEST_OUTCOMES
)

_BLOCKED_LOCK = re.compile(r'acquire|_PyParkingLot_Park|futex|sem_wait|semaphore_wait|psynch')


@dataclass(frozen=True)
class _Check:
    passed: bool
    what: str


def _deadlock_checks(bundle: pathlib.Path) -> list[_Check]:
    native = [path for path in (bundle / 'stacks').glob('*.txt') if path.stem.endswith(('-lldb', '-gdb'))]
    blocked = any(_BLOCKED_LOCK.search(path.read_text(encoding='utf-8', errors='replace')) for path in native)
    has_python = 'in deadlock' in (bundle / 'output.txt').read_text(encoding='utf-8')
    return [
        _Check(blocked, 'deadlock: native stacks of the blocked lock'),
        _Check(has_python, 'deadlock: Python stacks from SIGUSR1'),
    ]


def _check_self_test_job(job: Job, results: Results, report: str) -> list[_Check]:
    found = [(name, entry) for name, entry in results.state.signatures.items() if entry['job'] == job.name]
    if len(found) != 1:
        return [_Check(passed=False, what=f'{job.name}: one signature, not {len(found)}')]

    name, entry = found[0]
    bundles = [results.paths.root / name / bundle for bundle in entry['bundles']]
    complete = all((bundle / 'info.json').exists() and (bundle / 'output.txt').exists() for bundle in bundles)
    expected = SELF_TEST_OUTCOMES[job.name]
    hit_every_run = entry['hits'] == SELF_TEST_RUNS and len(bundles) == SELF_TEST_RUNS and complete
    in_report = re.search(rf'\[{re.escape(name)}\].*\| {SELF_TEST_RUNS} \|', report) is not None
    checks = [
        _Check(
            entry['outcome'] == expected, f'{job.name}: {entry["outcome"]} (expected {expected}): {entry["signature"]}'
        ),
        _Check(hit_every_run, f'{job.name}: {SELF_TEST_RUNS} hits, bundles complete'),
        _Check(
            results.state.stats(job)['next_seed'] == SELF_TEST_RUNS + 1, f'{job.name}: next seed {SELF_TEST_RUNS + 1}'
        ),
        _Check(in_report, f'{job.name}: in the report'),
    ]

    if job.name == 'segfault':
        checks.append(_Check('SIGSEGV' in entry['signature'], 'segfault: SIGSEGV in the signature'))
        if sys.platform == 'darwin':
            reported = all((bundle / 'crash.ips').exists() for bundle in bundles)
            checks.append(_Check(reported, 'segfault: a crash report in every bundle'))
    if job.name == 'deadlock':
        checks += _deadlock_checks(bundles[0])
    return checks


def self_test(results: Results) -> bool:
    """Runs each synthetic failure twice and checks what the hunt made of them; True if all is right."""
    for job in SELF_TEST_JOBS:
        for _ in range(SELF_TEST_RUNS):
            seed = results.state.stats(job)['next_seed']
            results.record(run_job(job, seed, results.paths, extra_env={}))
    results.write_report()

    report = results.paths.report.read_text(encoding='utf-8')
    checks = [check for job in SELF_TEST_JOBS for check in _check_self_test_job(job, results, report)]
    for check in checks:
        mark = 'ok  ' if check.passed else 'FAIL'
        print(f'{mark} {check.what}')
    return all(check.passed for check in checks)
