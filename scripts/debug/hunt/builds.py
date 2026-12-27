#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The builds the jobs of a hunt run in."""

from __future__ import annotations

import contextlib
import os
import shlex
import signal
import subprocess
import sys
from typing import TYPE_CHECKING, BinaryIO

from scripts.debug import cover
from scripts.debug.hunt.jobs import JOB_ENV, ROOT, SANITIZERS, Build, Job
from scripts.debug.hunt.machine import output_of

if TYPE_CHECKING:
    from collections.abc import Sequence

    from scripts.debug.hunt.results import Results


def _build_step(argv: list[str], env: dict[str, str], log: BinaryIO) -> int:
    # os: a session of its own lets killpg stop the compilers too
    process = subprocess.Popen(
        argv,
        cwd=ROOT,
        env={**os.environ, **JOB_ENV, **env},
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        return process.wait()
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def _build_env(build: Build) -> dict[str, str]:
    env = dict(build.env)
    if build.uv_python is not None:
        env['PYTHON'] = output_of(['uv', 'python', 'find', build.uv_python]).strip()
        if env['PYTHON'] == '':
            sys.exit(f'hunt: uv finds no Python {build.uv_python}')
    return env


def build(jobs: Sequence[Job], results: Results) -> None:
    """Builds the editable install and the sanitizer builds the jobs need, once."""
    steps: list[tuple[list[str], dict[str, str]]] = [([sys.executable, '-c', 'import webrtc'], {})]
    builds = sorted({job.build for job in jobs if job.build is not None}, key=lambda build: sorted(build.env.items()))
    steps += [([SANITIZERS, '--build-only'], _build_env(build)) for build in builds]

    build_log = results.paths.build_log
    with build_log.open('ab') as log:
        for argv, env in steps:
            assignments = [f'{name}={value}' for name, value in env.items()]
            results.log(f'building: {shlex.join([*assignments, *argv])}')
            if _build_step(argv, env, log) != 0:
                sys.exit(f'hunt: the build failed, see {build_log}')
    cover.collect()
