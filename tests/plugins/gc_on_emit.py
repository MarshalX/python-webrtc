#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""``--gc-on-emit``: collects garbage before every event, to find objects that only luck kept alive."""

from __future__ import annotations

import gc
import threading
from typing import TYPE_CHECKING

import wrtc
from webrtc.runtime import loops
from webrtc.runtime.drain import Drain

if TYPE_CHECKING:
    import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        '--gc-on-emit',
        action='store_true',
        help='collect garbage before every record a loop drains, and on the Dispatcher thread on every wake',
    )


def pytest_configure(config: pytest.Config) -> None:
    if config.getoption('--gc-on-emit'):
        _collect_on_emit()


def pytest_collection_finish(session: pytest.Session) -> None:
    """Keeps the modules out of forced collections: slower than media arrives, they'd never catch up with it."""
    if session.config.getoption('--gc-on-emit'):
        _ = gc.collect()
        gc.freeze()


def _collect_on_emit() -> None:
    run = Drain._run_held
    collect = gc.collect
    # cpython: gc.collect() returns at once while another thread collects, and gc callbacks may collect again
    collecting = threading.RLock()

    def locked_collect(generation: int = 2) -> int:
        with collecting:
            return collect(generation)

    def collecting_run(self: Drain) -> bool:
        _ = locked_collect()
        return run(self)

    def collecting_wake(mailbox_id: int) -> None:
        _ = locked_collect()
        loops._wake_loop_of(mailbox_id)

    gc.collect = locked_collect
    Drain._run_held = collecting_run
    wrtc._set_wake(collecting_wake)
