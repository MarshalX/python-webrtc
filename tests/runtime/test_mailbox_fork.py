#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The Dispatcher and the pipe of a mailbox in a child forked while they are in use."""

from __future__ import annotations

import os
import sys
import time

import wrtc
from tests.helpers.dispatcher import nothing_written_since_the_last_read, records_of
from tests.helpers.forking import allow_fork_with_threads, forks
from tests.helpers.isolation import isolated
from tests.helpers.process import exit_code_within, needs_threads_in_the_child
from tests.helpers.timing import seconds


def _child_restarts_the_dispatcher_sparing_objects_of(parent: list[object]) -> bool:
    mailbox = wrtc.Mailbox()
    wrtc._testing.post(mailbox, 'child', 1)
    parent.clear()
    wrtc._testing.dispatcher_idle()

    delivered = mailbox.take() == ('child', 0, False, (1,))
    one_dispatcher = wrtc._testing.dispatcher_threads() == 1
    parent_objects_spared = wrtc._testing.alive_counts()['Counted'] == 1
    return delivered and one_dispatcher and parent_objects_spared


def _child_wakes_without_the_pipe_of_its_parent(mailbox: wrtc.Mailbox) -> bool:
    wrtc._testing.post(mailbox, 'child', 1)
    wrtc._testing.dispatcher_idle()
    return mailbox.enableWake() is None and not mailbox.ackWake()


@forks
@needs_threads_in_the_child
@isolated(timeout=seconds(60))
def test_forked_child_doesnt_wake_through_the_pipe_of_its_parent() -> None:
    allow_fork_with_threads()
    mailbox = wrtc.Mailbox()
    fd = mailbox.enableWake()
    assert fd is not None
    pid = os.fork()
    if pid == 0:
        sys.exit(0 if _child_wakes_without_the_pipe_of_its_parent(mailbox) else 1)

    assert exit_code_within(pid, 30) == 0
    assert nothing_written_since_the_last_read(fd)
    wrtc._testing.post(mailbox, 'parent', 2)
    assert not nothing_written_since_the_last_read(fd)


@forks
@needs_threads_in_the_child
@isolated(timeout=seconds(60))
def test_forked_child_restarts_the_dispatcher_and_the_parent_goes_on() -> None:
    """A forked child gets its own Dispatcher."""
    allow_fork_with_threads()
    mailbox = wrtc.Mailbox()
    wrtc._testing.post(mailbox, 'parent', 1)
    wrtc._testing.dispatcher_idle()
    counted: list[object] = [wrtc._testing.Counted()]
    pid = os.fork()
    if pid == 0:
        sys.exit(0 if _child_restarts_the_dispatcher_sparing_objects_of(counted) else 1)

    assert exit_code_within(pid, 30) == 0

    wrtc._testing.post(mailbox, 'parent', 2)
    counted.clear()
    wrtc._testing.dispatcher_idle()

    assert [record[3] for record in records_of(mailbox)] == [(1,), (2,)]
    assert wrtc._testing.alive_counts()['Counted'] == 0


def _let_the_dispatcher_wait_again() -> None:
    time.sleep(0.1)


def _uses_the_dispatcher_repeatedly() -> None:
    # race: destroying a mailbox wakes the Dispatcher too, which would hide a lost wake
    mailboxes = [wrtc.Mailbox() for _ in range(4)]
    for number, mailbox in enumerate(mailboxes):
        wrtc._testing.post(mailbox, 'event', number)
        wrtc._testing.dispatcher_idle()
        _let_the_dispatcher_wait_again()


@forks
@needs_threads_in_the_child
@isolated(timeout=seconds(60))
def test_forked_child_uses_its_dispatcher_repeatedly() -> None:
    """The parent's idle Dispatcher doesn't count as a waiter in the child."""
    allow_fork_with_threads()
    _uses_the_dispatcher_repeatedly()
    pid = os.fork()
    if pid == 0:
        _uses_the_dispatcher_repeatedly()
        os._exit(0)

    assert exit_code_within(pid, 30) == 0
    _uses_the_dispatcher_repeatedly()
