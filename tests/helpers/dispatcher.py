#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Control over the Dispatcher, the thread that wakes the loops for what libwebrtc's threads post."""

from __future__ import annotations

import asyncio
import contextlib
import os
from typing import TYPE_CHECKING

import wrtc
from tests.helpers.parking import parked
from tests.helpers.waiting import delivered
from webrtc.runtime import loops

if TYPE_CHECKING:
    from collections.abc import Generator


def wait_for_dispatcher_collections() -> None:
    # cpython: a collection that starts while another thread collects returns at once, collecting nothing
    wrtc._testing.dispatcher_idle()


@contextlib.contextmanager
def undrained_event(mailbox: wrtc.Mailbox) -> Generator[None, None, None]:
    """Posts an event to a mailbox and parks the wake for it, so that no drain is scheduled meanwhile."""
    with parked('dispatcher.wake') as point:
        wrtc._testing.post(mailbox, 'event', 1)
        point.wait_for_thread()
        yield


async def asleep() -> None:
    """Delivers what is queued until no drain is scheduled, so that under :func:`undelivered` later records wait.

    A drain woken before the Dispatcher parked takes the records posted after, as a mailbox stays awake until a take
    finds it empty.
    """
    state = loops.LoopState.of(asyncio.get_running_loop())
    await delivered()
    while state.drain_scheduled:
        await delivered()


@contextlib.contextmanager
def undelivered() -> Generator[None, None, None]:
    """Keeps what libwebrtc's threads post in the mailboxes, by parking the Dispatcher in a wake.

    Later wakes queue behind it. Only loops woken through the Dispatcher wait (``LoopState.watches_pipe = False`` before
    their first drain). Timers still run on them.
    """
    with undrained_event(wrtc.Mailbox()):
        yield


MORE_THAN_THE_WAKES_WRITE = 64


def nothing_written_since_the_last_read(fd: int) -> bool:
    try:
        return os.read(fd, MORE_THAN_THE_WAKES_WRITE) == b''
    except BlockingIOError:
        return True


Record = tuple['str | None', int, bool, 'tuple[object, ...] | None']


def records_of(mailbox: wrtc.Mailbox) -> list[Record]:
    return list(iter(mailbox.take, None))
