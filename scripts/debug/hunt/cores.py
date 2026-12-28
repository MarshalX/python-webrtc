#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Core dumps: whether the system writes them, and which ones a run left."""

from __future__ import annotations

import fnmatch
import os
import pathlib
import re
import shutil
import sys
from typing import TYPE_CHECKING

from scripts.debug.hunt.jobs import ROOT

if sys.platform != 'win32':
    import resource

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from scripts.debug.hunt.run import Run

CORES_MIN_FREE_GB = 20
GB = 1 << 30


def _core_pattern_unless_piped() -> str | None:
    if sys.platform == 'darwin':
        return '/cores/core.%p'
    pattern = pathlib.Path('/proc/sys/kernel/core_pattern').read_text(encoding='utf-8').strip()
    if pattern.startswith('|'):
        return None
    uses_pid = pathlib.Path('/proc/sys/kernel/core_uses_pid').read_text(encoding='utf-8').strip() == '1'
    if '%p' not in pattern and uses_pid:
        pattern += '.%p'
    # os: a relative pattern is relative to the job's directory
    return pattern if pattern.startswith('/') else str(ROOT / pattern)


def _reason_for_no_cores() -> str | None:
    if sys.platform == 'win32' or resource.getrlimit(resource.RLIMIT_CORE)[0] == 0:
        return 'the core size limit is 0 (ulimit -c)'
    if sys.platform == 'darwin' and not os.access('/cores', os.W_OK):
        return '/cores is not writable (sudo chmod 1777 /cores)'
    if _core_pattern_unless_piped() is None:
        return 'handed to the program in /proc/sys/kernel/core_pattern, not kept in the bundles'
    return None


def _disk_has_room() -> bool:
    cores_dir = '/cores' if sys.platform == 'darwin' else ROOT
    return shutil.disk_usage(cores_dir).free >= CORES_MIN_FREE_GB * GB


def disk_too_full_for_cores() -> bool:
    system_writes_cores = _reason_for_no_cores() is None
    return system_writes_cores and not _disk_has_room()


def enable_cores(log: Callable[[str], None]) -> None:
    if sys.platform == 'win32':
        return

    _soft, hard = resource.getrlimit(resource.RLIMIT_CORE)
    has_room = _disk_has_room()
    resource.setrlimit(resource.RLIMIT_CORE, (hard if has_room else 0, hard))

    off = _reason_for_no_cores() if has_room else f'less than {CORES_MIN_FREE_GB} GB free for them'
    if off is not None:
        log(f'cores: off, {off}')
    else:
        log(f'cores: on, {_core_pattern_unless_piped()}')


def _modified_since(path: pathlib.Path, since: float) -> bool:
    try:
        return path.stat().st_mtime >= since
    except OSError:
        return False


def _core_glob(core_pattern: str) -> str:
    return re.sub(r'%.', '*', core_pattern)


def remove(paths: Sequence[pathlib.Path]) -> None:
    for path in paths:
        path.unlink(missing_ok=True)


def keep_cores_of_the_job(run: Run) -> list[pathlib.Path]:
    pattern = _core_pattern_unless_piped()
    if pattern is None:
        return []

    candidates = pathlib.Path('/').glob(_core_glob(pattern).lstrip('/'))
    written = [path for path in candidates if _modified_since(path, run.started)]
    if '%p' not in pattern:
        return written

    globs = [_core_glob(pattern.replace('%p', str(pid))) for pid in run.pids]
    ours = [path for glob in globs for path in written if fnmatch.fnmatch(str(path), glob)]
    of_tests_crashing_on_purpose = [path for path in written if path not in ours]
    remove(of_tests_crashing_on_purpose)
    return ours
