#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The interpreter exits while objects are alive and busy: no hang, no crash."""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import functools
import gc
import itertools
import os
import sys
import threading
import time
import types
import warnings
from typing import TYPE_CHECKING, Callable

import pytest

import webrtc
import webrtc.exceptions
import wrtc
from tests.helpers import connect, exit_code_within, mistyped, wait_for_event, wait_until
from tests.isolation import isolated
from tests.timing import seconds
from webrtc import streams
from webrtc.interfaces import rtc_peer_connection
from webrtc.utils import events, lifetime, loops

if TYPE_CHECKING:
    from collections.abc import Awaitable, Iterator

# kept alive until the interpreter finalizes
_kept: list[object] = []


def _start(target: Callable[[], None]) -> None:
    threading.Thread(target=target, daemon=True).start()


async def _keep_busy_objects() -> None:
    stream = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(audio=True, video=True))
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    for track in stream.get_tracks():
        caller.add_track(track, stream)
    channel = caller.create_data_channel('exit')
    await connect(caller, callee)

    def spin() -> None:
        while True:
            _ = caller.connection_state, caller.get_transceivers(), callee.get_receivers()
            with contextlib.suppress(Exception):
                channel.send('busy')

    _start(spin)
    await asyncio.sleep(0.3)
    _kept.extend((caller, callee, channel))


@pytest.mark.parametrize('_attempt', range(5))
@isolated(timeout=seconds(30))
def test_exit_while_objects_are_busy(_attempt: int) -> None:
    """Wrappers released by the last collection must not block on threads hung in the GIL."""
    asyncio.run(_keep_busy_objects())


@pytest.mark.parametrize('_attempt', range(5))
@isolated(timeout=seconds(30))
def test_exit_while_operations_are_pending(_attempt: int) -> None:
    """Completions at exit never run on libwebrtc threads."""
    pc = webrtc.RTCPeerConnection()
    pc.add_transceiver('audio')
    mailbox = wrtc.Mailbox()

    def spin(tokens: Iterator[int]) -> None:
        while True:
            pc._native_obj.getStats(mailbox, next(tokens))
            time.sleep(0)

    for thread in range(4):
        _start(functools.partial(spin, itertools.count(thread, 4)))
    time.sleep(0.3)
    _kept.append(pc)


async def _use() -> None:
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    track = (await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(video=True))).get_tracks()[0]
    caller.add_track(track)
    await asyncio.wait_for(connect(caller, callee), seconds(10))

    reader = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track)).readable.get_reader()
    frame = (await asyncio.wait_for(reader.read(), seconds(5))).value
    assert frame is not None
    frame.close()

    track.stop()
    caller.close()
    callee.close()


class _Finalization:
    """Destroyed as the interpreter finalizes: wakes a thread and gives it time to come back to Python."""

    def __init__(self, writable: int) -> None:
        self._writable = writable

    def __del__(
        self, write: Callable[[int, bytes], int] = os.write, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        write(self._writable, b'x')
        sleep(0.5)


class _Index:
    def __init__(self, wait: Callable[[], None]) -> None:
        self._wait = wait

    def __index__(self) -> int:
        self._wait()
        return 1


class _Wake:
    def __init__(self, wait: Callable[[], None]) -> None:
        self._wait = wait

    def __call__(self, _mailbox: int) -> None:
        pass

    def __del__(self) -> None:
        self._wait()


def _wait_in_an_argument(wait: Callable[[], None]) -> None:
    wrtc._testing.post(wrtc.Mailbox(), 'event', mistyped(_Index(wait)))


def _wait_in_an_error(wait: Callable[[], None]) -> None:
    def from_native(*_args: object, **_kwargs: object) -> None:
        wait()

    webrtc.exceptions._from_native = mistyped(from_native)
    mailbox = wrtc.Mailbox()
    wrtc._testing.fail(mailbox, 1)
    mailbox.take()


def _wait_in_a_destructor(wait: Callable[[], None]) -> None:
    wrtc._set_wake(_Wake(wait))
    wrtc._set_wake(print)


@pytest.mark.skipif(
    sys.platform != 'linux' or sys.version_info >= (3, 14), reason='Python ends no thread by unwinding it at exit'
)
@pytest.mark.parametrize('call', [_wait_in_an_argument, _wait_in_an_error, _wait_in_a_destructor])
@isolated(timeout=seconds(30))
def test_exit_while_native_code_waits_for_python(call: Callable[[Callable[[], None]], None]) -> None:
    """Python unwinds the thread that comes back to it, which must not run the native frames."""
    readable, writable = os.pipe()
    waiting = threading.Event()

    def wait() -> None:
        waiting.set()
        os.read(readable, 1)

    _start(functools.partial(call, wait))
    assert waiting.wait(seconds(10))

    # in a module of its own: the thread keeps this one alive
    finalized = types.ModuleType('finalized')
    vars(finalized)['last'] = _Finalization(writable)
    sys.modules['finalized'] = finalized


def _forked_child_works() -> bool:
    if sys.platform == 'darwin':
        try:
            webrtc.RTCPeerConnection()
        except RuntimeError:
            return True
        return False
    asyncio.run(_use())
    return True


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='no fork')
@isolated(timeout=seconds(60))
def test_forked_child_leaves_the_objects_of_its_parent_alone() -> None:
    """The child of a fork doesn't block on its parent's threads; new objects work (raise on macOS)."""
    warnings.simplefilter('ignore', DeprecationWarning)  # fork with threads
    constraints = webrtc.MediaStreamConstraints(audio=True, video=True)
    parent = [webrtc.RTCPeerConnection(), asyncio.run(webrtc.media_devices.get_user_media(constraints))]
    asyncio.run(_use())

    pid = os.fork()
    if pid == 0:
        parent.clear()
        gc.collect()
        sys.exit(0 if _forked_child_works() else 1)

    assert exit_code_within(pid, 30) == 0


forks = pytest.mark.skipif(not hasattr(os, 'fork'), reason='no fork')
needs_threads_in_the_child = pytest.mark.skipif(
    wrtc._thread_sanitized, reason='a thread started after a fork ends the child under ThreadSanitizer'
)


def _exits_without_waiting() -> bool:
    started = time.monotonic()
    atexit._run_exitfuncs()
    # waiting for a thread takes the library's limit of 5 s
    return time.monotonic() - started < 4


@pytest.mark.skipif(sys.version_info >= (3, 14), reason='from 3.14 on, the exit waits for no thread')
@forks
@isolated
def test_forked_child_exits_without_waiting_for_a_thread_of_its_parent() -> None:
    warnings.simplefilter('ignore', DeprecationWarning)  # fork with threads
    called = threading.Event()

    def call() -> None:
        called.set()
        wrtc._testing.parked('never', 0.05)

    # this thread keeps the GIL, so the other one waits for it to return from its call
    sys.setswitchinterval(60)
    thread = threading.Thread(target=call)
    thread.start()
    called.wait()
    until = time.monotonic() + 0.5
    while time.monotonic() < until:
        pass

    pid = os.fork()
    if pid == 0:
        os._exit(0 if _exits_without_waiting() else 1)

    assert exit_code_within(pid, 30) == 0
    thread.join()


def _raises_in_a_child(call: Callable[[], object]) -> bool:
    try:
        call()
    except RuntimeError as error:
        return 'fork' in str(error)
    return False


async def _check_in_a_child(check: Callable[[], bool]) -> None:
    pid = os.fork()
    if pid == 0:
        status = 1
        try:
            status = 0 if check() else 2
        finally:
            os._exit(status)

    assert await asyncio.to_thread(exit_code_within, pid, 30) == 0


async def _fork_during_a_call(child: Callable[[webrtc.RTCPeerConnection, webrtc.RTCDataChannel], bool]) -> None:
    """Forks while media and messages flow, and has the parent go on."""
    stream = await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(audio=True, video=True))
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    for track in stream.get_tracks():
        caller.add_track(track, stream)
    channel = caller.create_data_channel('fork')
    announced = wait_for_event(callee, 'datachannel')
    await connect(caller, callee)
    event = await announced
    assert isinstance(event, webrtc.RTCDataChannelEvent)
    await wait_until(lambda: channel.ready_state == webrtc.RTCDataChannelState.open, 'the channel to open')

    await _check_in_a_child(lambda: child(caller, channel))
    message = wait_for_event(event.channel, 'message')
    channel.send('still here')
    await message
    assert len(await caller.get_stats()) > 0
    for track in stream.get_tracks():
        track.stop()
    caller.close()
    callee.close()


def _uses_inherited(
    generator: webrtc.VideoTrackGenerator, pc: webrtc.RTCPeerConnection, channel: webrtc.RTCDataChannel
) -> bool:
    calls: tuple[Callable[[], object], ...] = (
        pc.close,
        pc.get_senders,
        lambda: pc.create_data_channel('child'),
        lambda: channel.send('child'),
        lambda: setattr(channel, 'binary_type', 'blob'),
        lambda: generator.track,
        lambda: setattr(generator, 'muted', True),
    )
    raised = all(_raises_in_a_child(call) for call in calls)
    gc.collect()
    return raised


def _uses_inherited_transforms(
    transformer: webrtc.RTCRtpScriptTransformer, encryptor: webrtc.RTCRtpSFrameEncryptor
) -> bool:
    calls: tuple[Callable[[], object], ...] = (
        lambda: transformer.generate_key_frame().send(None),
        lambda: encryptor.set_encryption_key(bytes(16), 1).send(None),
    )
    return all(_raises_in_a_child(call) for call in calls)


async def _fork_with_transforms() -> None:
    transform = webrtc.RTCRtpScriptTransform(lambda _event: None)
    assert transform._transformer is not None
    options = webrtc.RTCRtpSFrameEncryptorOptions('AES_128_GCM_SHA256_128')
    encryptor = webrtc.RTCRtpSFrameEncryptor(options)

    transformer = transform._transformer
    await _check_in_a_child(lambda: _uses_inherited_transforms(transformer, encryptor))


def _next_state(pc: webrtc.RTCPeerConnection) -> asyncio.Future[None]:
    changed: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    pc.on('connectionstatechange', lambda _: changed.set_result(None))
    return changed


async def _fork_with_calls_pending() -> None:
    """Forks while coroutines only the library refers to wait: a handler, a native call and one for an event."""
    pc = webrtc.RTCPeerConnection()
    entered: list[str] = []
    ended: list[str] = []

    async def wait(name: str, awaitable: Awaitable[object]) -> None:
        entered.append(name)
        try:
            _ = await awaitable
        finally:
            ended.append(name)

    async def on_negotiation(_event: webrtc.Event) -> None:
        await wait('handler', asyncio.get_running_loop().create_future())

    pc.on('negotiationneeded', on_negotiation)
    sender = pc.add_transceiver('audio').sender
    await wait_until(lambda: entered == ['handler'], 'the handler to start')
    # not kept, like the task of a handler
    _ = asyncio.get_running_loop().create_task(wait('call', sender.set_parameters(sender.get_parameters())))
    await asyncio.sleep(0)
    # only the handler of another event refers to it
    _ = asyncio.get_running_loop().create_task(wait('waiter', _next_state(pc)))
    # nor does this frame
    del _
    await asyncio.sleep(0)
    assert (entered, ended) == (['handler', 'call', 'waiter'], [])

    def none_ended() -> bool:
        gc.collect()
        return len(ended) == 0

    await _check_in_a_child(none_ended)
    await wait_until(lambda: ended == ['call'], 'the call of the parent to end')
    pc.close()


def _starts_over(_pc: webrtc.RTCPeerConnection, _channel: webrtc.RTCDataChannel) -> bool:
    gc.collect()
    # twice: the second one uses threads that went idle
    return _forked_child_works() and _forked_child_works()


@forks
@isolated(timeout=seconds(60))
def test_forked_child_cant_use_the_objects_of_its_parent() -> None:
    """They raise rather than wait for the parent's threads, and the parent's call goes on."""
    warnings.simplefilter('ignore', DeprecationWarning)  # fork with threads
    asyncio.run(_fork_during_a_call(functools.partial(_uses_inherited, webrtc.VideoTrackGenerator())))


@forks
@isolated(timeout=seconds(60))
def test_forked_child_cant_use_the_transforms_of_its_parent() -> None:
    warnings.simplefilter('ignore', DeprecationWarning)  # fork with threads
    asyncio.run(_fork_with_transforms())


@forks
@isolated(timeout=seconds(60))
def test_forked_child_leaves_pending_calls_to_its_parent() -> None:
    """A coroutine waiting in the parent doesn't run its cleanup in the child."""
    warnings.simplefilter('ignore', DeprecationWarning)  # fork with threads
    asyncio.run(_fork_with_calls_pending())


@forks
@needs_threads_in_the_child
@pytest.mark.parametrize('_attempt', range(3))
@isolated(timeout=seconds(90))
def test_forked_child_of_a_call_starts_over(_attempt: int) -> None:
    warnings.simplefilter('ignore', DeprecationWarning)  # fork with threads
    asyncio.run(_fork_during_a_call(_starts_over))


@forks
@needs_threads_in_the_child
@isolated(timeout=seconds(60))
def test_fork_while_another_thread_holds_the_locks() -> None:
    warnings.simplefilter('ignore', DeprecationWarning)  # fork with threads
    locks = (
        loops._states_lock,
        loops._counts_lock,
        lifetime._lock,
        events._handlers_lock,
        streams._home_lock,
        rtc_peer_connection._chains_lock,
    )
    held, done = threading.Event(), threading.Event()

    def hold() -> None:
        with contextlib.ExitStack() as stack:
            for lock in locks:
                stack.enter_context(lock)
            held.set()
            assert done.wait(seconds(30))

    thread = threading.Thread(target=hold)
    thread.start()
    # a collection of the parent would wait for them
    gc.disable()
    assert held.wait(seconds(10))
    pid = os.fork()
    if pid == 0:
        gc.collect()
        os._exit(0 if _forked_child_works() else 1)

    done.set()
    thread.join()
    assert exit_code_within(pid, 30) == 0


@forks
@isolated(timeout=seconds(60))
def test_forked_child_exits_leaving_the_loop_of_its_parent_alone() -> None:
    """The exit of a child doesn't stop the parent's loop from being woken."""
    warnings.simplefilter('ignore', DeprecationWarning)  # fork with threads

    async def created() -> webrtc.RTCPeerConnection:
        pc = webrtc.RTCPeerConnection()
        _ = await pc.get_stats()
        return pc

    loop = asyncio.new_event_loop()
    pc = loop.run_until_complete(created())
    pid = os.fork()
    if pid == 0:
        loops._exit()
        os._exit(0)

    assert exit_code_within(pid, 30) == 0
    assert len(loop.run_until_complete(asyncio.wait_for(pc.get_stats(), seconds(10)))) > 0
    pc.close()
    loop.close()
