#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Runs one web-platform-tests case in this process and prints its result, for tests.wpt.runner."""

from __future__ import annotations

import asyncio
import json
import logging
import sys

import pythonmonkey as pm
from typing_extensions import TypedDict

from tests.helpers import root_checks
from tests.wpt import bridge
from tests.wpt.loader import build_scripts, load, split_case
from tests.wpt.runner import (
    HARNESS_STATUSES,
    LONG_TIMEOUT,
    RESULT_PREFIX,
    TEST_STATUSES,
    TIMEOUT,
    CaseResult,
    TestResult,
    harness_result,
)

logger = logging.getLogger(__name__)


class _JsHarness(TypedDict):
    status: float
    message: object


class _JsTest(TypedDict):
    name: str
    status: float
    message: object


class _JsResult(TypedDict):
    harness: _JsHarness
    tests: list[_JsTest]


def _text_unless_null_or_undefined(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _log_unhandled_rejections_keeping_the_timers(loop: asyncio.AbstractEventLoop, context: dict[str, object]) -> None:
    if isinstance(context.get('exception'), pm.SpiderMonkeyError):
        logger.warning('unhandled rejection: %s', context['exception'])
    else:
        loop.default_exception_handler(context)


def _set_location(case: str, variant: str) -> None:
    pathname = '/' + case.partition('?')[0]
    pm.eval('(search, pathname) => { globalThis.location = {search, pathname, href: pathname + search}; }')(
        variant, pathname
    )


def _result_with_names_of_statuses(result: _JsResult, unsupported: set[str]) -> CaseResult:
    harness = result['harness']
    tests: list[TestResult] = [
        {
            'name': test['name'],
            'status': TEST_STATUSES[int(test['status'])],
            'message': _text_unless_null_or_undefined(test['message']),
        }
        for test in result['tests']
    ]
    return {
        'harness': {
            'status': HARNESS_STATUSES[int(harness['status'])],
            'message': _text_unless_null_or_undefined(harness['message']),
        },
        'tests': tests,
        'unsupported': sorted(unsupported),
    }


def _evaluate_without_running_the_loop(scripts: list[str]) -> None:
    for script in scripts:
        pm.eval(script)


async def run_in_process(case: str) -> CaseResult:
    path, variant = split_case(case)
    test_file = load(path)

    loop = asyncio.get_running_loop()
    completed: asyncio.Future[_JsResult] = loop.create_future()
    unsupported: set[str] = set()

    def complete(result: _JsResult) -> None:
        if not completed.done():
            completed.set_result(result)

    bridge.LOOP_OF_THE_TEST = loop
    loop.set_exception_handler(_log_unhandled_rejections_keeping_the_timers)
    pm.eval('(env) => { globalThis.__wpt = env; }')({
        'bridge': bridge.EXPORTS,
        'unsupported': unsupported.add,
        'complete': complete,
    })
    _set_location(case, variant)

    try:
        _evaluate_without_running_the_loop(build_scripts(test_file))
    except pm.SpiderMonkeyError as e:
        return harness_result('ERROR', str(e))

    timeout = LONG_TIMEOUT if test_file.long_timeout else TIMEOUT
    try:
        result = await asyncio.wait_for(asyncio.shield(completed), timeout)
    except asyncio.TimeoutError:
        time_out_unfinished_tests = pm.eval('timeout')
        time_out_unfinished_tests()
        try:
            result = await asyncio.wait_for(completed, 5)
        except asyncio.TimeoutError:
            return harness_result('TIMEOUT', 'the harness did not complete after timing out')

    return _result_with_names_of_statuses(result, unsupported)


def main() -> None:
    root_checks.install()
    result = asyncio.run(run_in_process(sys.argv[1]))
    sys.stdout.write(RESULT_PREFIX + json.dumps(result) + '\n')
    sys.stdout.flush()


if __name__ == '__main__':
    main()
