#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Mailbox, completions, NativeObjects and the Dispatcher."""

from __future__ import annotations

import subprocess
import sys
import threading
import time

import pytest

import webrtc
import wrtc
from tests.helpers.dispatcher import nothing_written_since_the_last_read, records_of, undelivered
from tests.helpers.parking import parked
from tests.helpers.process import ROOT, start_threads
from tests.helpers.timing import seconds

THREADS = 8
PER_THREAD = 100


def _run_python(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, '-c', code],
        capture_output=True,
        text=True,
        timeout=seconds(60),
        cwd=ROOT,
        check=False,
    )


def test_records_of_many_threads_all_arrive_in_the_order_of_each_thread() -> None:
    mailbox = wrtc.Mailbox()

    wrtc._testing.post_from_threads(mailbox, THREADS, PER_THREAD)

    assert len(mailbox) == THREADS * PER_THREAD
    records = records_of(mailbox)
    by_thread: dict[object, list[object]] = {}
    for name, token, failed, args in records:
        assert (name, token, failed) == ('posted', 0, False)
        assert args is not None
        thread, index = args[0], args[1]
        by_thread.setdefault(thread, []).append(index)
    assert by_thread == {thread: list(range(PER_THREAD)) for thread in range(THREADS)}
    assert len(mailbox) == 0


def test_markers_and_completions_keep_their_order_with_events() -> None:
    mailbox = wrtc.Mailbox()
    mailbox.postMarker(1)
    wrtc._testing.post(mailbox, 'event', 5)
    wrtc._testing.complete(mailbox, 2, 42)
    wrtc._testing.fail(mailbox, 3)
    mailbox.postMarker(4)

    records = records_of(mailbox)
    assert records[:3] == [(None, 1, False, None), ('event', 0, False, (5,)), (None, 2, False, (42,))]
    name, token, failed, args = records[3]
    assert (name, token, failed) == (None, 3, True)
    assert args is not None
    assert isinstance(args[0], webrtc.RTCException)
    assert args[0].message == 'The operation failed'
    assert records[4] == (None, 4, False, None)


def test_close_while_posting_drops_the_later_records() -> None:
    mailbox = wrtc.Mailbox()
    stop = threading.Event()

    def post() -> None:
        while not stop.is_set():
            wrtc._testing.post(mailbox, 'event', 1)

    threads = start_threads(post, post, post, post)
    time.sleep(0.05)
    mailbox.close()
    stop.set()
    for thread in threads:
        thread.join(seconds(5))
        assert not thread.is_alive()

    assert mailbox.closed
    assert len(mailbox) == 0
    assert mailbox.take() is None

    dropped = mailbox.dropped
    wrtc._testing.post(mailbox, 'event', 2)
    assert mailbox.dropped == dropped + 1

    mailbox.close()
    assert mailbox.take() is None


def test_record_that_does_not_convert_is_reported_and_the_next_one_arrives(monkeypatch: pytest.MonkeyPatch) -> None:
    reported: list[tuple[str, object]] = []

    def hook(unraisable: sys.UnraisableHookArgs) -> None:
        reported.append((type(unraisable.exc_value).__name__, unraisable.object))

    monkeypatch.setattr(sys, 'unraisablehook', hook)
    mailbox = wrtc.Mailbox()

    wrtc._testing.post_unconvertible(mailbox)
    wrtc._testing.post(mailbox, 'event', 2)

    assert mailbox.take() == ('event', 0, False, (2,))
    assert reported == [('RuntimeError', 'Mailbox.take')]


def test_abandoned_completion_fails_with_invalid_state_error() -> None:
    mailbox = wrtc.Mailbox()
    wrtc._testing.abandon(mailbox, 7)

    record = mailbox.take()
    assert record is not None
    name, token, failed, args = record
    assert (name, token, failed) == (None, 7, True)
    assert args is not None
    assert isinstance(args[0], webrtc.InvalidStateError)
    assert args[0].message == 'The operation was abandoned'


def test_dispatcher_is_one_thread_that_idles() -> None:
    mailbox = wrtc.Mailbox()

    wrtc._testing.post(mailbox, 'event', 1)
    wrtc._testing.dispatcher_idle()

    assert wrtc._testing.dispatcher_threads() <= 1
    assert mailbox.take() == ('event', 0, False, (1,))


def test_native_objects_are_counted_and_destroyed_on_the_dispatcher() -> None:
    wrtc._testing.dispatcher_idle()
    assert wrtc._testing.alive_counts()['Counted'] == 0

    counted = wrtc._testing.Counted()
    other = wrtc._testing.Counted()
    assert wrtc._testing.alive_counts()['Counted'] == 2
    assert other.id > counted.id

    guarded_task = counted.guarded()
    guarded_task()
    assert guarded_task.ran == 1

    del counted, other
    wrtc._testing.dispatcher_idle()
    assert wrtc._testing.alive_counts()['Counted'] == 0
    guarded_task()
    assert guarded_task.ran == 1


def test_ids_are_never_reused() -> None:
    """NativeObject ids are process-unique."""
    ids = [cls().id for _ in range(50) for cls in (wrtc._testing.Counted, wrtc._testing.Emitting)]

    assert ids == sorted(set(ids))
    wrtc._testing.dispatcher_idle()


def test_registry_makes_one_wrapper_per_object_on_the_signaling_thread() -> None:
    identity = wrtc._testing.Identity()

    wrapper = wrtc._testing.registered(identity)

    assert wrtc._testing.registered(identity) is wrapper
    assert wrtc._testing.find_registered(identity) is wrapper
    assert wrapper.createdOnSignalingThread
    assert wrtc._testing.alive_counts()['Registered'] == 1

    del wrapper
    wrtc._testing.dispatcher_idle()
    assert wrtc._testing.find_registered(identity) is None
    assert wrtc._testing.alive_counts()['Registered'] == 0
    assert wrtc._testing.registered(identity).createdOnSignalingThread
    wrtc._testing.dispatcher_idle()


def test_emitter_posts_events_with_their_target_while_bound() -> None:
    mailbox = wrtc.Mailbox()
    emitting = wrtc._testing.Emitting()
    assert not emitting.bound
    emitting.emit(1)
    assert len(mailbox) == 0

    emitting.bind(mailbox)
    assert emitting.bound

    emitting.emit(2)
    record = mailbox.take()
    assert record is not None
    name, token, failed, args = record
    assert (name, token, failed) == ('value', 0, False)
    assert args is not None
    assert args[0] is emitting
    assert args[1] == 2

    del emitting, record, args
    wrtc._testing.dispatcher_idle()
    assert wrtc._testing.alive_counts()['Emitting'] == 0


def test_binding_is_kept_until_its_mailbox_closes() -> None:
    mailbox, other = wrtc.Mailbox(), wrtc.Mailbox()
    emitting = wrtc._testing.Emitting()
    emitting.bind(mailbox)
    emitting.bind(other)
    emitting.emit(1)
    assert len(mailbox) == 1
    assert len(other) == 0

    child = wrtc._testing.Emitting()
    child.inherit(emitting)
    child.emit(2)
    assert len(mailbox) == 2

    mailbox.close()
    assert not emitting.bound
    emitting.emit(3)
    assert mailbox.dropped == 2

    emitting.bind(other)
    emitting.emit(4)
    assert len(other) == 1

    emitting.unbind()
    assert not emitting.bound
    emitting.emit(5)
    assert len(other) == 1

    del emitting, child
    wrtc._testing.dispatcher_idle()
    kept_by_a_queued_record = wrtc._testing.alive_counts()['Emitting']
    assert kept_by_a_queued_record == 1

    other.close()
    wrtc._testing.dispatcher_idle()
    assert wrtc._testing.alive_counts()['Emitting'] == 0


def test_constructor_that_throws_leaves_no_object_behind() -> None:
    """A throwing constructor's cleanup isn't an escape."""
    wrtc._testing.dispatcher_idle()
    with pytest.raises(ValueError, match='The constructor failed'):
        wrtc._testing.Throwing(fail=True)
    assert wrtc._testing.alive_counts()['Throwing'] == 0

    made = wrtc._testing.Throwing(fail=False)
    assert wrtc._testing.alive_counts()['Throwing'] == 1
    del made
    wrtc._testing.dispatcher_idle()
    assert wrtc._testing.alive_counts()['Throwing'] == 0


@pytest.mark.skipif(not wrtc._sanitized, reason='checked in sanitizer builds only')
def test_destroyed_off_the_dispatcher_aborts() -> None:
    """Destroying off the Dispatcher aborts."""
    result = _run_python('import wrtc; wrtc._testing.check_destroyed_off_dispatcher()')

    assert result.returncode != 0
    assert 'destroyed off the Dispatcher' in result.stderr, result.stderr


def test_a_leaf_is_destroyed_where_released() -> None:
    """A leaf is destroyed on the thread dropping it, Python or native, while the Dispatcher is held."""
    with undelivered():
        leaf = wrtc._testing.Leaf()
        assert wrtc._testing.alive_counts()['Leaf'] == 1
        del leaf
        assert wrtc._testing.alive_counts()['Leaf'] == 0
        wrtc._testing.destroy_leaf_on_native_thread()
        assert wrtc._testing.alive_counts()['Leaf'] == 0


@pytest.mark.skipif(not wrtc._sanitized, reason='checked in sanitizer builds only')
@pytest.mark.parametrize(
    ('check', 'message'),
    [
        ('check_leaf_releasing_a_wrapper', "a leaf's destructor released a wrapper or task queue"),
        ('check_leaf_blocking', "blocking on a libwebrtc thread in a leaf's destructor"),
    ],
)
def test_a_leaf_releasing_a_wrapper_or_blocking_aborts(check: str, message: str) -> None:
    """A leaf's destructor that would need the Dispatcher aborts."""
    result = _run_python(f'import wrtc; wrtc._testing.{check}()')

    assert result.returncode != 0
    assert message in result.stderr, result.stderr


@pytest.mark.skipif(not wrtc._sanitized, reason='checked in sanitizer builds only')
def test_blocking_on_a_libwebrtc_thread_while_attached_aborts() -> None:
    """BlockingCallOn with the GIL attached aborts."""
    result = _run_python('import wrtc; wrtc._testing.check_blocking_while_attached()')

    assert result.returncode != 0
    assert 'while attached to Python' in result.stderr, result.stderr


@pytest.mark.skipif(sys.platform == 'win32', reason='no wake pipe on Windows')
def test_a_post_into_an_empty_mailbox_writes_to_its_pipe_until_it_closes() -> None:
    """A post into a mailbox that isn't empty writes nothing."""
    mailbox = wrtc.Mailbox()
    fd = mailbox.enableWake()
    assert fd is not None
    assert mailbox.enableWake() == fd

    wrtc._testing.post(mailbox, 'event', 1)
    assert not nothing_written_since_the_last_read(fd)
    wrtc._testing.post(mailbox, 'event', 2)
    assert nothing_written_since_the_last_read(fd)
    assert mailbox.ackWake()

    mailbox.close()
    assert not mailbox.ackWake()
    assert mailbox.enableWake() is None


@pytest.mark.skipif(sys.platform != 'win32', reason='a wake pipe on POSIX')
def test_a_mailbox_has_no_pipe_on_windows() -> None:
    mailbox = wrtc.Mailbox()
    assert mailbox.enableWake() is None
    assert not mailbox.ackWake()


@pytest.mark.skipif(sys.platform == 'win32', reason='no wake pipe on Windows')
def test_a_parked_dispatcher_wake_holds_the_pipe_wakes_too() -> None:
    mailbox = wrtc.Mailbox()
    fd = mailbox.enableWake()
    assert fd is not None

    with parked('dispatcher.wake') as point:
        wrtc._testing.post(mailbox, 'event', 1)
        point.wait_for_thread()
        assert nothing_written_since_the_last_read(fd)
    wrtc._testing.dispatcher_idle()


def test_parking_point_holds_a_posting_thread() -> None:
    mailbox = wrtc.Mailbox()
    with parked('mailbox.post') as point:
        (thread,) = start_threads(lambda: wrtc._testing.post(mailbox, 'event', 1))
        point.wait_for_thread()
        assert len(mailbox) == 0

    thread.join(seconds(5))
    assert not thread.is_alive()
    assert len(mailbox) == 1


def test_parking_point_holds_the_dispatcher_before_it_enters_python() -> None:
    mailbox = wrtc.Mailbox()
    with parked('dispatcher.wake') as point:
        wrtc._testing.post(mailbox, 'event', 1)
        point.wait_for_thread()

    wrtc._testing.dispatcher_idle()
    assert not wrtc._testing.parked('dispatcher.wake', 0)


def test_unconvertible_result_fails_its_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """A result Python can't get doesn't leave its caller waiting."""
    unraisable: list[object] = []
    monkeypatch.setattr(sys, 'unraisablehook', unraisable.append)
    mailbox = wrtc.Mailbox()

    wrtc._testing.complete_unconvertible(mailbox, 7)

    record = mailbox.take()
    assert record is not None
    name, token, failed, args = record
    assert (name, token, failed) == (None, 7, True)
    assert args is not None
    assert isinstance(args[0], webrtc.OperationError)
