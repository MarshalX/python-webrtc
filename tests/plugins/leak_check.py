#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Fails a passed test that leaves native objects or wrappers alive, or that broke a rule of ``root_checks``."""

from __future__ import annotations

import gc
import types
import weakref
from collections import Counter
from typing import TYPE_CHECKING, TypeVar

import pytest

import webrtc
import wrtc
from tests.helpers import root_checks
from tests.helpers.native_objects import settled_alive
from tests.helpers.negotiation import release_stranded_candidates

if TYPE_CHECKING:
    from collections.abc import Generator

_COUNTS_BEFORE_THE_CALL = pytest.StashKey[tuple[dict[str, int], int]]()
_CALL_PASSED = pytest.StashKey[bool]()

DESCRIBED_SURVIVORS = 3

_NativeT = TypeVar('_NativeT')


class _WrappersOfTheCall:
    def __init__(self) -> None:
        self.refs: set[weakref.ref[object]] = set()
        self.recording = False


_wrappers_of_the_call = _WrappersOfTheCall()


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line('markers', 'leaks(reason): the test leaks, the reason names the leak class')
    config.addinivalue_line('markers', 'roots(reason): the test fails a roots check, the reason names the class')
    root_checks.install()
    _record_wrappers()


def _record_wrappers() -> None:
    init_native = webrtc.WebRTCObject._init_native

    def recording_init_native(self: webrtc.WebRTCObject[_NativeT], native_obj: _NativeT | None) -> None:
        init_native(self, native_obj)
        if _wrappers_of_the_call.recording:
            _wrappers_of_the_call.refs.add(weakref.ref(self))

    webrtc.WebRTCObject._init_native = recording_init_native


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, object, object]:
    _wrappers_of_the_call.refs.clear()
    root_checks.mismatches.clear()
    item.stash[_COUNTS_BEFORE_THE_CALL] = wrtc._alive(), wrtc._alive_factories()
    _wrappers_of_the_call.recording = True
    try:
        return (yield)
    finally:
        _wrappers_of_the_call.recording = False


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    if call.when == 'call':
        item.stash[_CALL_PASSED] = report.passed
    return report


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None, object, object]:
    result = yield
    release_stranded_candidates()

    passed = item.stash.get(_CALL_PASSED, False)
    if passed and item.get_closest_marker('leaks') is None:
        _check_released(item)
    # cpython: an error in a callback of a loop only reaches the loop's exception handler
    if passed and item.get_closest_marker('roots') is None and len(root_checks.mismatches) > 0:
        pytest.fail('the roots checks failed:\n' + '\n'.join(root_checks.mismatches), pytrace=False)
    return result


def _drop_the_values_of_its_fixtures(test: pytest.Function) -> None:
    test.funcargs.clear()


def _check_released(item: pytest.Item) -> None:
    if isinstance(item, pytest.Function):
        _drop_the_values_of_its_fixtures(item)
    baseline, baseline_factories = item.stash[_COUNTS_BEFORE_THE_CALL]
    refs = _wrappers_of_the_call.refs

    def released(alive: dict[str, int], factories: int) -> bool:
        return _within(alive, baseline) and factories <= baseline_factories and all(ref() is None for ref in refs)

    alive, factories = settled_alive(released)
    if not released(alive, factories):
        report = _leak_report(alive, factories, baseline=baseline, baseline_factories=baseline_factories)
        pytest.fail(report, pytrace=False)


def _within(alive: dict[str, int], baseline: dict[str, int]) -> bool:
    return all(count <= baseline.get(name, 0) for name, count in alive.items())


def _leak_report(alive: dict[str, int], factories: int, *, baseline: dict[str, int], baseline_factories: int) -> str:
    over = [
        f'{name} {count} > {baseline.get(name, 0)}' for name, count in alive.items() if count > baseline.get(name, 0)
    ]
    lines = ['alive after the test:']
    if len(over) > 0:
        lines.append(f'  native objects above the baseline: {", ".join(over)}')
    if factories > baseline_factories:
        lines.append(f'  factories: {factories} > {baseline_factories}')

    survivors: list[object] = []
    for ref in _wrappers_of_the_call.refs:
        obj = ref()
        if obj is not None:
            survivors.append(obj)
    if len(survivors) > 0:
        by_type = Counter(type(obj).__name__ for obj in survivors)
        counts = ', '.join(f'{name} x{n}' for name, n in by_type.items())
        lines.append(f'  wrappers of the test: {counts}')
        lines.extend(
            f'    {type(obj).__name__} referred to by {_types_of_referrers(obj, survivors)}'
            for obj in survivors[:DESCRIBED_SURVIVORS]
        )
    return '\n'.join(lines)


def _types_of_referrers(obj: object, survivors: list[object]) -> str:
    names: list[str] = []
    for referrer in gc.get_referrers(obj):
        if referrer is survivors or isinstance(referrer, types.FrameType):
            continue
        name = type(referrer).__name__
        if isinstance(referrer, (dict, types.CellType)):
            owners = sorted({type(owner).__name__ for owner in gc.get_referrers(referrer)} - {'frame', 'list'})
            name += f' of {", ".join(owners)}'
        names.append(name)
    return ', '.join(names) if len(names) > 0 else 'nothing the collector tracks'
