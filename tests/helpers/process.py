#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The process of the tests: its threads, forks, memory and descriptors."""

from __future__ import annotations

import ctypes
import faulthandler
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time
from typing import Callable

import pytest

import wrtc

STDERR_DESCRIPTOR = 2


def exit_code_within(pid: int, timeout: float) -> int | None:
    """A forked child's exit code, or None if killed on timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done != 0:
            return os.waitstatus_to_exitcode(status)
        time.sleep(0.05)
    os.kill(pid, 9)
    return None


def start_threads(*targets: Callable[[], object]) -> list[threading.Thread]:
    """Daemon threads running the targets, started."""
    threads = [threading.Thread(target=target, daemon=True) for target in targets]
    for thread in threads:
        thread.start()
    return threads


def register_stack_dump() -> None:
    """Python stacks of all threads on SIGUSR1, for debugging hangs (make stacks, make hunt)."""
    if sys.platform != 'win32':
        faulthandler.register(signal.SIGUSR1, file=STDERR_DESCRIPTOR, all_threads=True)


needs_threads_in_the_child = pytest.mark.skipif(
    wrtc._thread_sanitized, reason='a thread started after a fork ends the child under ThreadSanitizer'
)

SANITIZED: bool = wrtc._sanitized
skip_if_sanitized = pytest.mark.skipif(SANITIZED, reason='resident memory says nothing under sanitizers')


def open_descriptors() -> int:
    """The number of file descriptors the process has open (POSIX only)."""
    return sum(1 for _ in pathlib.Path('/dev/fd').iterdir())


def rss_bytes() -> int:
    """The resident memory of the process, in bytes."""
    if sys.platform.startswith('linux'):
        statm = pathlib.Path('/proc/self/statm').read_text(encoding='utf-8')
        return int(statm.split()[1]) * os.sysconf('SC_PAGE_SIZE')
    if sys.platform == 'win32':

        class Counters(ctypes.Structure):
            """PROCESS_MEMORY_COUNTERS."""

            _fields_ = [
                ('cb', ctypes.c_ulong),
                ('PageFaultCount', ctypes.c_ulong),
                ('PeakWorkingSetSize', ctypes.c_size_t),
                ('WorkingSetSize', ctypes.c_size_t),
                ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
                ('QuotaPagedPoolUsage', ctypes.c_size_t),
                ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
                ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                ('PagefileUsage', ctypes.c_size_t),
                ('PeakPagefileUsage', ctypes.c_size_t),
            ]

        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        process = ctypes.windll.kernel32.GetCurrentProcess()
        ctypes.windll.psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb)
        return int(counters.WorkingSetSize)
    return int(subprocess.check_output(['/bin/ps', '-o', 'rss=', '-p', str(os.getpid())])) * 1024


ROOT = pathlib.Path(__file__).resolve().parents[2]
