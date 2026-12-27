#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Tests in an interpreter of their own."""

from __future__ import annotations

import asyncio
import contextlib
import faulthandler
import os
import sys
import threading
from unittest import mock

import pytest

import webrtc
from tests.helpers import root_checks
from tests.helpers.isolation import HUNTING, isolated
from tests.helpers.waiting import called

needs_timeouts = pytest.mark.skipif(HUNTING, reason='make hunt lifts the timeouts')


@isolated
def _process_and_value() -> tuple[int, bool, str]:
    return os.getpid(), faulthandler.is_enabled(), 'value'


@isolated
def _failing() -> None:
    msg = 'failed in the child'
    raise AssertionError(msg)


@isolated
def _failing_a_roots_check() -> None:
    root_checks.record_mismatch('a root is missing')


@isolated
def _handling_an_event_of_an_object_that_is_not_kept() -> None:
    track = webrtc.VideoTrackGenerator().track
    with mock.patch.object(webrtc.MediaStreamTrack, '_keep'), contextlib.suppress(AssertionError):
        asyncio.run(called(lambda: track.on('ended', print)))


@isolated
def _crashing() -> None:
    os.abort()


@isolated(timeout=5)
def _hanging_at_exit() -> None:
    threading.Thread(target=threading.Event().wait).start()


@isolated
def _exiting() -> None:
    sys.exit(0)


@isolated
def _skipping() -> None:
    pytest.skip('skipped in the child')


@isolated(timeout=5)
def _skipping_then_hanging_at_exit() -> None:
    threading.Thread(target=threading.Event().wait).start()
    pytest.skip('skipped in the child')


def test_returns_from_another_process() -> None:
    process, crashes_dump_stacks, value = _process_and_value()

    assert process != os.getpid()
    assert crashes_dump_stacks
    assert value == 'value'


def test_an_error_in_the_child_fails_the_test() -> None:
    with pytest.raises(pytest.fail.Exception, match='exit code 1'):
        _failing()


def test_failed_roots_check_fails() -> None:
    with pytest.raises(pytest.fail.Exception, match='exit code 1'):
        _failing_a_roots_check()


def test_roots_are_checked_in_the_child() -> None:
    with pytest.raises(pytest.fail.Exception, match='exit code 1'):
        _handling_an_event_of_an_object_that_is_not_kept()


@pytest.mark.skipif(sys.platform == 'win32', reason='Windows Error Reporting may wait on a crash')
def test_a_crash_of_the_child_fails_the_test() -> None:
    with pytest.raises(pytest.fail.Exception, match='exit code'):
        _crashing()


@needs_timeouts
def test_hang_at_exit_fails() -> None:
    with pytest.raises(pytest.fail.Exception, match='still running after 5 s'):
        _hanging_at_exit()


def test_exit_without_returning_passes() -> None:
    _exiting()


def test_a_skip_in_the_child_skips_the_test() -> None:
    with pytest.raises(pytest.skip.Exception, match='skipped in the child'):
        _skipping()


@needs_timeouts
def test_hang_at_exit_after_a_skip_fails() -> None:
    with pytest.raises(pytest.fail.Exception, match='still running after 5 s'):
        _skipping_then_hanging_at_exit()
