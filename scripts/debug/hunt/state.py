#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""What a hunt remembers between sessions, and where it keeps its files."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    import pathlib

    from scripts.debug.hunt.jobs import Job


class Paths:
    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self.state = root / 'state.json'
        self.log = root / 'hunt.log'
        self.report = root / 'REPORT.md'
        self.build_log = root / 'build.log'
        self.output = root / 'current' / 'output.log'
        self.stacks = root / 'current' / 'stacks'


class JobStats(TypedDict):
    next_seed: int
    runs: int
    failures: int
    seconds: float


class Found(TypedDict):
    """The runs that hit the same bug."""

    signature: str
    outcome: str
    job: str
    repro: str
    first_seen: str
    last_seen: str
    hits: int
    bundles: list[str]


class _Saved(TypedDict):
    version: int
    jobs: dict[str, JobStats]
    signatures: dict[str, Found]


@dataclass
class State:
    jobs: dict[str, JobStats] = field(default_factory=dict)
    signatures: dict[str, Found] = field(default_factory=dict)

    @classmethod
    def load(cls, path: pathlib.Path) -> State:
        if not path.exists():
            return cls()
        saved: _Saved = json.loads(path.read_text(encoding='utf-8'))
        return cls(saved['jobs'], saved['signatures'])

    def save(self, path: pathlib.Path) -> None:
        """Replaces the saved state at once: stopping at any moment leaves a whole file."""
        temporary = path.with_suffix('.tmp')
        temporary.write_text(
            json.dumps(_Saved(version=1, jobs=self.jobs, signatures=self.signatures), indent=2), encoding='utf-8'
        )
        temporary.replace(path)

    def stats(self, job: Job) -> JobStats:
        return self.jobs.setdefault(job.name, JobStats(next_seed=1, runs=0, failures=0, seconds=0))
