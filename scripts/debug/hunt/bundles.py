#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The evidence of one failed run, kept in a directory of its own."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from typing import TYPE_CHECKING

from scripts.debug.hunt.clock import format_time
from scripts.debug.hunt.jobs import ROOT, job_env
from scripts.debug.triage import BundleInfo, Evidence

if TYPE_CHECKING:
    import pathlib

    from scripts.debug.hunt.run import Run
    from scripts.debug.hunt.state import Found

OUTPUT_LINES = 500


def _git(*args: str) -> bytes | None:
    try:
        return subprocess.run(['git', *args], cwd=ROOT, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None


def _worktree_sha1() -> str | None:
    diff = _git('diff', 'HEAD', '--binary')
    untracked = _git('ls-files', '--others', '--exclude-standard', '-z')
    if diff is None or untracked is None:
        return None

    digest = hashlib.sha1(diff, usedforsecurity=False)
    for name in sorted(name for name in untracked.split(b'\0') if name != b''):
        digest.update(name)
        with contextlib.suppress(OSError):
            digest.update((ROOT / os.fsdecode(name)).read_bytes())
    return digest.hexdigest()


def bundle_info(run: Run, found: Found, cores: list[pathlib.Path]) -> BundleInfo:
    head = _git('rev-parse', 'HEAD')
    git_head = head.decode().strip() if head is not None else None
    return BundleInfo(
        job=run.job.name,
        seed=run.seed,
        outcome=found['outcome'],
        signature=found['signature'],
        reason=run.stop_reason,
        argv=run.command,
        repro=found['repro'],
        env_added=job_env(run.job),
        cwd=str(ROOT),
        git_head=git_head,
        worktree_sha1=_worktree_sha1(),
        started=format_time(run.started),
        duration_s=round(run.duration, 1),
        pid=run.pid,
        returncode=run.returncode,
        peak_rss_mb=run.peak_rss_kb // 1024,
        cores=[core.name for core in cores],
        platform=sys.platform,
    )


def bundle_name(run: Run) -> str:
    parts = [time.strftime('%Y%m%d-%H%M%S', time.localtime(run.started)), run.job.name]
    if run.seed is not None:
        parts.append(str(run.seed))
    return '-'.join(parts)


def write_bundle(bundle: pathlib.Path, evidence: Evidence, info: BundleInfo, *, cores: list[pathlib.Path]) -> None:
    bundle.mkdir(parents=True)
    tail = evidence.output.splitlines()[-OUTPUT_LINES:]
    (bundle / 'output.txt').write_text('\n'.join(tail) + '\n', encoding='utf-8')

    if evidence.stacks_directory is not None and evidence.stacks_directory.exists():
        shutil.move(str(evidence.stacks_directory), str(bundle / 'stacks'))
    if evidence.crash_report is not None:
        shutil.copy(evidence.crash_report, bundle / 'crash.ips')
    for core in cores:
        shutil.move(str(core), str(bundle / core.name))
    (bundle / 'info.json').write_text(json.dumps(info, indent=2) + '\n', encoding='utf-8')
