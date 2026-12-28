#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""What the machine offers a hunt: memory and debuggers."""

from __future__ import annotations

import contextlib
import os
import pathlib
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

# os: kern.memorystatus_vm_pressure_level is 1 for normal, 2 for a warning and 4 for critical
CRITICAL_PRESSURE = 4
CRITICAL_AVAILABLE_SHARE = 0.1


def output_of(command: list[str]) -> str:
    try:
        return subprocess.run(command, capture_output=True, text=True, check=False).stdout
    except OSError:
        return ''


def memory_critical() -> bool:
    if sys.platform == 'darwin':
        return output_of(['sysctl', '-n', 'kern.memorystatus_vm_pressure_level']).strip() == str(CRITICAL_PRESSURE)
    return _available_memory_share() < CRITICAL_AVAILABLE_SHARE


def _available_memory_share() -> float:
    cgroup = pathlib.Path('/sys/fs/cgroup')
    with contextlib.suppress(OSError, ValueError):
        limit = int((cgroup / 'memory.max').read_text(encoding='utf-8'))
        used = int((cgroup / 'memory.current').read_text(encoding='utf-8'))
        stat = dict(line.split() for line in (cgroup / 'memory.stat').read_text(encoding='utf-8').splitlines())
        # os: the inactive page cache is reclaimed before anything is killed
        return (limit - used + int(stat['inactive_file'])) / limit

    kb: dict[str, int] = {}
    for line in pathlib.Path('/proc/meminfo').read_text(encoding='utf-8').splitlines():
        if line.endswith(' kB'):
            name, _, value = line.partition(':')
            kb[name] = int(value.split()[0])
    return kb['MemAvailable'] / kb['MemTotal']


def _attach_problem() -> str | None:
    if os.geteuid() == 0:
        return None
    return _macos_attach_problem() if sys.platform == 'darwin' else _linux_attach_problem()


def _macos_attach_problem() -> str | None:
    developer = '_developer' in output_of(['id', '-Gn']).split()
    if developer or 'currently enabled' in output_of(['DevToolsSecurity', '-status']):
        return None
    return 'sudo DevToolsSecurity -enable, or add the user to the _developer group'


def _linux_attach_problem() -> str | None:
    scope = pathlib.Path('/proc/sys/kernel/yama/ptrace_scope')
    # os: a debugger may then attach only to its own descendants, and the job isn't one
    if scope.exists() and scope.read_text(encoding='utf-8').strip() != '0':
        return 'sudo sysctl kernel.yama.ptrace_scope=0 (or run as root, with --cap-add SYS_PTRACE in a container)'
    return None


def check_tools(log: Callable[[str], None]) -> None:
    if shutil.which('ps') is None:
        sys.exit('hunt: needs ps (procps)')

    debuggers = ['lldb', 'sample'] if sys.platform == 'darwin' else ['gdb']
    missing = [tool for tool in debuggers if shutil.which(tool) is None]
    if missing != []:
        log(f'{", ".join(missing)} not found: hangs will have no native stacks')
    problem = _attach_problem()
    if problem is not None:
        log(f'debuggers may not attach, hangs would have no native stacks: {problem}')
