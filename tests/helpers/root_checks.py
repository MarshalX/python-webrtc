#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Checks, after every event and change of handlers, that exactly the objects that need it are kept alive.

They wrap methods of the runtime. A failed check is raised and added to ``mismatches``, as one raised while a loop
delivers events only reaches its exception handler. Another thread may be in the middle of a change, so a check only
fails once it stayed wrong for a while.
"""

from __future__ import annotations

import contextlib
import functools
import time
from typing import TYPE_CHECKING, Callable
from unittest import mock

import webrtc
from tests.helpers.timing import seconds
from webrtc.runtime.drain import Drain
from webrtc.runtime.event_target import EventTarget

if TYPE_CHECKING:
    from collections.abc import Generator

    from typing_extensions import Never

    from webrtc.runtime.drain import EventRecord
    from webrtc.runtime.loops import LoopState


LONGEST_CHANGE_ON_ANOTHER_THREAD = seconds(2)

mismatches: list[str] = []


def record_mismatch(msg: str) -> None:
    mismatches.append(msg)


def install() -> None:
    """Checks the runtime from now on, once however often it's called."""
    if not _checks.installed:
        _checks.start()


@contextlib.contextmanager
def removed() -> Generator[None, None, None]:
    """Runs the runtime as applications do, without the checks."""
    _checks.stop()
    try:
        yield
    finally:
        _checks.start()


class _Checks:
    def __init__(self) -> None:
        self.installed = False
        self._patches = [
            mock.patch.object(Drain, '_deliver', _then_check_roots(Drain._deliver)),
            mock.patch.object(EventTarget, '_add_handler', _then_check_kept(EventTarget._add_handler)),
            mock.patch.object(EventTarget, 'off', _then_check_kept(EventTarget.off)),
        ]

    def start(self) -> None:
        for patch in self._patches:
            _ = patch.start()
        self.installed = True

    def stop(self) -> None:
        for patch in self._patches:
            _ = patch.stop()
        self.installed = False


def _then_check_roots(
    deliver: Callable[[Drain, EventRecord], None],
) -> Callable[[Drain, EventRecord], None]:
    @functools.wraps(deliver)
    def deliver_then_check(drain: Drain, record: EventRecord) -> None:
        deliver(drain, record)
        name = record[0]
        if name != 'message':
            check_roots(drain.state)

    return deliver_then_check


def _then_check_kept(method: Callable[..., object]) -> Callable[..., object]:
    @functools.wraps(method)
    def call_then_check(target: EventTarget[Never], *args: object, **kwargs: object) -> object:
        result = method(target, *args, **kwargs)
        check_kept(target)
        return result

    return call_then_check


def check_roots(state: LoopState) -> None:
    """Asserts that each object with handlers on the loop, or kept by it, needs to be kept, and is, by its owner."""
    kept_by_the_loop = state.kept.objects()
    for target in {*kept_by_the_loop, *state.targets}:
        check_kept(target)

    for target in kept_by_the_loop:
        _fail_if_it_lasts(functools.partial(_kept_by_a_loop_for_a_connection, target, state))


def check_kept(target: EventTarget[Never]) -> None:
    """Asserts that an object is kept alive if it needs to be, and only then."""
    _fail_if_it_lasts(functools.partial(_wrongly_kept, target))


def _fail_if_it_lasts(find_mismatch: Callable[[], str | None]) -> None:
    msg = find_mismatch()
    deadline = time.monotonic() + LONGEST_CHANGE_ON_ANOTHER_THREAD
    while msg is not None and time.monotonic() < deadline:
        time.sleep(0.001)
        msg = find_mismatch()

    if msg is not None:
        record_mismatch(msg)
        raise AssertionError(msg)


def _wrongly_kept(target: EventTarget[Never]) -> str | None:
    needed = _needs_to_be_kept(target)
    kept = _is_kept(target)
    if needed == kept:
        return None

    name = type(target).__name__
    return f'{name} is not kept alive, but can fire events' if needed else f'{name} is kept alive needlessly'


def _kept_by_a_loop_for_a_connection(target: EventTarget[Never], state: LoopState) -> str | None:
    if isinstance(target, webrtc.RTCPeerConnection) or target._keeper() is state.kept or target not in state.kept:
        return None
    return f'{type(target).__name__} is kept alive by a loop, but belongs to a connection'


def _needs_to_be_kept(target: EventTarget[Never]) -> bool:
    if isinstance(target, webrtc.RTCPeerConnection):
        return target._state() is not None and not target._is_closed()
    return target._keeper() is not None and len(target.event_names()) > 0 and not target._over()


def _is_kept(target: EventTarget[Never]) -> bool:
    if isinstance(target, webrtc.RTCPeerConnection):
        state = target._state()
        return state is not None and target in state.kept
    keeper = target._keeper()
    return keeper is not None and target in keeper


_checks = _Checks()
