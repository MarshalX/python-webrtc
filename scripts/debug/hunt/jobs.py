#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The jobs of a hunt, and how to start each."""

from __future__ import annotations

import pathlib
import shlex
import sys
from dataclasses import dataclass

ROOT = pathlib.Path(__file__).resolve().parents[3]
SANITIZERS = '.github/scripts/sanitizers-macos.sh'


@dataclass(frozen=True)
class Build:
    """A sanitizers-macos.sh build to run a job in."""

    sanitize: str
    build_directory: str | None = None
    uv_python: str | None = None

    @property
    def env(self) -> dict[str, str]:
        variables = {'SANITIZE': self.sanitize}
        if self.build_directory is not None:
            variables['WRTC_SANITIZERS_BUILD_DIR'] = self.build_directory
        return variables


ASAN = Build('address,undefined')
TSAN = Build('thread')
FREE_THREADED = Build('none', 'build/ft', '3.15t')

CHAOS = ('python', '-m', 'tests.chaos', '--steps', '1000', '--wait-when-stuck')
CHAOS_TRANSFORMS = (*CHAOS, '--transforms')
CHAOS_FOUR_LOOPS = (*CHAOS, '--workers', '4')
WATCHDOG_INSTEAD_OF_PYTEST_TIMEOUTS = ('-o', 'timeout=0', '-o', 'faulthandler_timeout=0')
PYTEST = (
    'python', '-m', 'pytest', 'tests', '--ignore=tests/wpt', '-p', 'no:cacheprovider', '-s', '-v', '-x',
    *WATCHDOG_INSTEAD_OF_PYTEST_TIMEOUTS,
)  # fmt: skip
PYTEST_GC = (*PYTEST, '--gc-on-emit')
STRESS_TEST_TIMEOUT_S = 900
PYTEST_STRESS = (*PYTEST, '--stress', '-m', 'stress')

JOB_ENV = {
    'CMAKE_BUILD_PARALLEL_LEVEL': '4',
    'PYTHONUNBUFFERED': '1',
    'PYTHONFAULTHANDLER': '1',
    'WRTC_ALLOW_LOOPBACK': '1',
    'WRTC_HUNT': '1',
}


@dataclass(frozen=True)
class Job:
    """A kind of run, and its share of the time."""

    name: str
    weight: int
    argv: tuple[str, ...]
    seeded: bool = False
    build: Build | None = None
    ecores: bool = False
    silence_s: int = 60
    wall_s: int = 900
    rss_gb: float = 3

    @property
    def runs_here(self) -> bool:
        """Whether the job can run here; sanitizer builds and taskpolicy are macOS only."""
        return sys.platform == 'darwin' or (self.build is None and not self.ecores)


JOBS = (
    Job('chaos', 3, CHAOS, seeded=True),
    Job('chaos-transforms', 3, CHAOS_TRANSFORMS, seeded=True),
    Job('chaos-transforms-ecores', 2, CHAOS_TRANSFORMS, seeded=True, ecores=True, silence_s=90, wall_s=1200),
    Job('chaos-asan', 3, CHAOS, seeded=True, build=ASAN, silence_s=120, wall_s=1800, rss_gb=5),
    Job('chaos-tsan', 2, CHAOS_TRANSFORMS, seeded=True, build=TSAN, silence_s=300, wall_s=3600, rss_gb=5),
    Job('chaos-ft', 2, CHAOS_FOUR_LOOPS, seeded=True, build=FREE_THREADED, silence_s=120, wall_s=1800, rss_gb=4),
    Job('suite-asan-gc-ecores', 2, PYTEST_GC, build=ASAN, ecores=True, silence_s=300, wall_s=3600, rss_gb=5),
    Job('stress', 1, PYTEST_STRESS, silence_s=STRESS_TEST_TIMEOUT_S - 60, wall_s=5400, rss_gb=4),
    Job('suite', 1, PYTEST, silence_s=300, wall_s=1800),
)


def _argv(job: Job, seed: int | None) -> list[str]:
    if seed is None:
        return list(job.argv)
    return [*job.argv, '--seed', str(seed)]


def _wrapped(job: Job, argv: list[str], python: list[str]) -> list[str]:
    run = [SANITIZERS, '--exec', *argv] if job.build is not None else [*python, *argv[1:]]
    if job.ecores:
        return ['taskpolicy', '-b', *run]
    return run


def command(job: Job, seed: int | None) -> list[str]:
    return _wrapped(job, _argv(job, seed), [sys.executable])


def repro(job: Job, seed: int | None) -> str:
    run = shlex.join(_wrapped(job, _argv(job, seed), ['uv', 'run', '--no-sync', 'python']))
    if job.build is None:
        return run
    variables = ' '.join(f'{name}={shlex.quote(value)}' for name, value in job.build.env.items())
    return f'{variables} {run}'


def job_env(job: Job) -> dict[str, str]:
    env = dict(JOB_ENV)
    if job.build is not None:
        env.update(job.build.env)
    return env
