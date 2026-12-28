#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Tells when a running job must be stopped."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from scripts.debug import stacks
from scripts.debug.triage import StopReason

if TYPE_CHECKING:
    import pathlib

    from scripts.debug.hunt.jobs import Job

KB_PER_GB = 1 << 20

_STUCK = re.compile(rb' is stuck$', re.MULTILINE)


class Watchdog:
    """Tells when a running job hangs or holds too much memory."""

    def __init__(self, job: Job, output: pathlib.Path) -> None:
        self.job = job
        self.output = output
        self.started = self.quiet_since = time.monotonic()
        self.size = 0
        self.searched_to = 0
        self.peak_rss_kb = 0

    def check(self, pid: int) -> StopReason | None:
        """Why the job must be stopped, None if it mustn't."""
        rss_kb = sum(process.rss_kb for process in stacks.tree(pid))
        self.peak_rss_kb = max(self.peak_rss_kb, rss_kb)
        if rss_kb > self.job.rss_gb * KB_PER_GB:
            return StopReason.MEMORY
        if self._says_it_is_stuck():
            return StopReason.STUCK
        return self._overdue()

    def _says_it_is_stuck(self) -> bool:
        size = self.output.stat().st_size
        if size == self.size:
            return False
        self.size = size
        self.quiet_since = time.monotonic()

        with self.output.open('rb') as output:
            output.seek(self.searched_to)
            text = output.read(size - self.searched_to)
        complete = text.rfind(b'\n') + 1
        self.searched_to += complete
        return _STUCK.search(text[:complete]) is not None

    def _overdue(self) -> StopReason | None:
        now = time.monotonic()
        if now - self.quiet_since > self.job.silence_s:
            return StopReason.SILENT
        if now - self.started > self.job.wall_s:
            return StopReason.WALL
        return None
