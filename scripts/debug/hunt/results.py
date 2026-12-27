#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Files the finished runs of a hunt: the log, the bundles, the report."""

from __future__ import annotations

import subprocess
import sys
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from scripts.debug import cover, stacks
from scripts.debug.hunt.bundles import bundle_info, bundle_name, write_bundle
from scripts.debug.hunt.clock import format_time, now
from scripts.debug.hunt.cores import keep_cores_of_the_job, remove
from scripts.debug.hunt.crash_reports import wait_for_crash_report
from scripts.debug.hunt.jobs import repro
from scripts.debug.hunt.report import job_table, most_severe_then_most_hits, signature_table
from scripts.debug.hunt.state import Found
from scripts.debug.triage import Evidence, Outcome, classify, signature, slug

if TYPE_CHECKING:
    import pathlib

    from scripts.debug.hunt.jobs import Job
    from scripts.debug.hunt.run import Run
    from scripts.debug.hunt.state import Paths, State

BUNDLES_PER_SIGNATURE = 3
SAME_FAILURE_LIMIT = 5


def _notify(message: str) -> None:
    if sys.platform == 'darwin':
        script = 'on run argv\ndisplay notification (item 1 of argv) with title "hunt"\nend run'
        subprocess.run(['osascript', '-e', script, message], capture_output=True, check=False)


@dataclass(frozen=True)
class _Filed:
    name: str
    is_new: bool


def _log_line(run: Run, outcome: Outcome, filed: _Filed | None) -> str:
    line = f'{run.job.name} seed {run.seed}: {outcome} in {run.duration:.0f} s'
    if run.hung and not run.aborted:
        line += ', no core: low on disk'
    if filed is not None:
        line += f', {filed.name}'
        if filed.is_new:
            line += ' NEW'
    return line


def _found_first_by(run: Run, outcome: Outcome, text: str) -> Found:
    return Found(
        signature=text,
        outcome=outcome,
        job=run.job.name,
        repro=repro(run.job, run.seed),
        first_seen=now(),
        last_seen='',
        hits=0,
        bundles=[],
    )


class Results:
    """The state of a hunt and the files it writes: the log, the bundles, the report."""

    def __init__(self, paths: Paths, state: State, *, self_test: bool) -> None:
        self.paths = paths
        self.state = state
        self.self_test = self_test
        self.started = time.time()
        self.runs = 0
        self.failures = 0
        self.same_signatures_in_a_row: dict[str, list[str | None]] = {}
        self.benched: set[str] = set()

    def log(self, message: str) -> None:
        line = f'{now()}  {message}'
        print(line, flush=True)
        with self.paths.log.open('a', encoding='utf-8') as log:
            log.write(line + '\n')

    def record(self, run: Run) -> None:
        """Files a finished run: its outcome, and for a failure its signature, a bundle and its cores."""
        output = self.paths.output.read_text(encoding='utf-8', errors='replace')
        evidence = Evidence(run.job.name, run.pid, output, run.returncode, run.stop_reason, self.paths.stacks)
        outcome = classify(evidence)
        cores = keep_cores_of_the_job(run)
        if outcome is Outcome.CRASH and run.returncode < 0:
            evidence = self._crash_evidence(run, evidence, cores)
        self._count(run, outcome)

        filed = None
        if outcome is Outcome.PASSED:
            remove(cores)
        else:
            filed = self._file_failure(run, outcome, evidence, cores=cores)

        seconds_with_triage = time.time() - run.started
        self.state.stats(run.job)['seconds'] += seconds_with_triage
        self.state.save(self.paths.state)
        self.log(_log_line(run, outcome, filed))
        self._track_streak(run.job, filed.name if filed is not None else None)

    def _count(self, run: Run, outcome: Outcome) -> None:
        stats = self.state.stats(run.job)
        stats['runs'] += 1
        self.runs += 1
        if run.job.seeded:
            stats['next_seed'] += 1
        if outcome is not Outcome.PASSED:
            stats['failures'] += 1
            self.failures += 1

    def _crash_evidence(self, run: Run, evidence: Evidence, cores: list[pathlib.Path]) -> Evidence:
        if sys.platform == 'darwin':
            return replace(evidence, crash_report=wait_for_crash_report(run))
        if cores != []:
            self.paths.stacks.mkdir(parents=True, exist_ok=True)
            stacks.core_backtrace(sys.executable, cores[0], self.paths.stacks / f'{run.pid}-core.txt')
        return evidence

    def _file_failure(self, run: Run, outcome: Outcome, evidence: Evidence, *, cores: list[pathlib.Path]) -> _Filed:
        text = signature(outcome, evidence)
        name = slug(text)
        is_new = name not in self.state.signatures
        if is_new:
            self.state.signatures[name] = _found_first_by(run, outcome, text)
        found = self.state.signatures[name]
        found['hits'] += 1
        found['last_seen'] = now()

        if len(found['bundles']) < BUNDLES_PER_SIGNATURE:
            bundle = bundle_name(run)
            found['bundles'].append(bundle)
            write_bundle(self.paths.root / name / bundle, evidence, bundle_info(run, found, cores), cores=cores)
        else:
            remove(cores)

        self.write_report()
        if is_new and not self.self_test:
            _notify(f'{run.job.name}: {text}')
        return _Filed(name, is_new)

    def _track_streak(self, job: Job, name: str | None) -> None:
        streak = self.same_signatures_in_a_row.setdefault(job.name, [])
        if name not in streak:
            streak.clear()
        streak.append(name)

        if name is not None and len(streak) == SAME_FAILURE_LIMIT:
            self.benched.add(job.name)
            self.log(f'{job.name}: {name} {SAME_FAILURE_LIMIT} times in a row, not run again in this session')

    def write_report(self) -> None:
        """The signatures found, the most severe and most frequent first, and the time each job got."""
        found = sorted(self.state.signatures.items(), key=most_severe_then_most_hits)
        started = format_time(self.started)
        new = [name for name, entry in found if entry['first_seen'] >= started]
        hours = (time.time() - self.started) / 3600
        session = (
            f'Session {started} to {now()}: {hours:.1f} h, {self.runs} runs, {self.failures} failures, '
            f'{len(found)} signatures ({len(new)} new)'
        )

        lines = ['# Hunt report', '', session, '']
        lines += signature_table(found, new)
        lines += ['']
        lines += job_table(self.state.jobs)
        summary = None if self.self_test else cover.summary_line()
        if summary is not None:
            lines += ['', summary]
        self.paths.report.write_text('\n'.join(lines) + '\n', encoding='utf-8')
