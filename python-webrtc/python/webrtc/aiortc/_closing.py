#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

import asyncio
import functools
import inspect
from typing import TYPE_CHECKING, Callable, NoReturn

from webrtc.aiortc._utils import logger
from webrtc.utils.tasks import settle

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from webrtc.aiortc.rtcpeerconnection import RTCPeerConnection


def _closing_steps(pc: RTCPeerConnection) -> Iterator[Callable[[], object]]:
    yield pc._native.close
    yield functools.partial(pc.emit, 'signalingstatechange')
    yield pc._end_gathering_waits
    for transceiver in list(pc._transceivers.values()):
        yield transceiver.stop
    for channel in list(pc._channels):
        yield channel._emit_close
    yield functools.partial(pc._emit_changed, 'iceconnectionstatechange', 'closed')
    yield functools.partial(pc._emit_changed, 'connectionstatechange', 'closed')
    yield pc.remove_all_listeners


async def close_everything(pc: RTCPeerConnection, closing: asyncio.Future[None]) -> None:
    try:
        await run_every(_closing_steps(pc))
    finally:
        settle(closing, None)


async def run_every(steps: Iterable[Callable[[], object]]) -> None:
    failures: list[BaseException] = []
    for step in steps:
        try:
            result = step()
            if inspect.isawaitable(result):
                await result
        except (Exception, asyncio.CancelledError) as failure:  # ruff: ignore[blind-except, try-except-in-loop]
            failures.append(failure)

    if len(failures) > 0:
        _raise_one_and_log_others(failures)


def _raise_one_and_log_others(failures: list[BaseException]) -> NoReturn:
    cancellations = [failure for failure in failures if isinstance(failure, asyncio.CancelledError)]
    raised = cancellations[0] if len(cancellations) > 0 else failures[0]
    for failure in failures:
        if failure is not raised:
            logger.error('Another step failed too', exc_info=failure)
    raise raised
