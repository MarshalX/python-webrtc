#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The futures of readers and writers that nobody has to await."""

from __future__ import annotations

import asyncio
import gc
from typing import Callable

import pytest

import webrtc
from tests.helpers.waiting import run_one_iteration


def abort_a_stream_with_a_writer() -> None:
    webrtc.WritableStream().get_writer().abort(ValueError('aborted'))


def release_a_writer() -> None:
    webrtc.WritableStream().get_writer().release_lock()


def get_a_writer_of_an_errored_stream() -> None:
    stream: webrtc.WritableStream[object] = webrtc.WritableStream()
    stream.abort(ValueError('aborted'))
    stream.get_writer()


def error_a_stream_with_a_reader() -> None:
    def fail(controller: webrtc.ReadableStreamDefaultController[object]) -> None:
        controller.error(ValueError('failed'))

    webrtc.ReadableStream({'pull': fail}).get_reader()


def release_a_reader() -> None:
    webrtc.ReadableStream().get_reader().release_lock()


@pytest.mark.parametrize(
    'fail',
    [
        abort_a_stream_with_a_writer,
        release_a_writer,
        get_a_writer_of_an_errored_stream,
        error_a_stream_with_a_reader,
        release_a_reader,
    ],
)
def test_failure_as_the_loop_stops_logs_nothing(fail: Callable[[], None]) -> None:
    """The closed and ready futures fail, which isn't an error nobody handled."""
    loop = asyncio.new_event_loop()
    logged: list[dict[str, object]] = []
    loop.set_exception_handler(lambda _loop, context: logged.append(context))

    _ = loop.call_soon(fail)
    run_one_iteration(loop)
    loop.close()
    gc.collect()

    assert logged == []
