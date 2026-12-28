#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""A child forked while objects are alive and busy leaves them to its parent, and works and exits on its own."""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import functools
import gc
import os
import sys
import threading
import time
from typing import TYPE_CHECKING, Callable

import pytest

import webrtc
import wrtc
from tests.helpers.forking import allow_fork_with_threads, forks
from tests.helpers.isolation import isolated
from tests.helpers.negotiation import connect
from tests.helpers.process import exit_code_within, needs_threads_in_the_child
from tests.helpers.timing import seconds, spin
from tests.helpers.waiting import wait_for_event, wait_until
from webrtc import openh264
from webrtc.interfaces import rtc_peer_connection
from webrtc.runtime import event_target, lifetime, loops
from webrtc.streams import home_loop

if TYPE_CHECKING:
    from collections.abc import Awaitable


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


def _forked_child_works() -> bool:
    if sys.platform == 'darwin':
        try:
            webrtc.RTCPeerConnection()
        except RuntimeError:
            return True
        return False
    asyncio.run(_use())
    return True


@forks
@isolated(timeout=seconds(60))
def test_forked_child_leaves_the_objects_of_its_parent_alone() -> None:
    """The child of a fork doesn't block on its parent's threads; new objects work (raise on macOS)."""
    allow_fork_with_threads()
    constraints = webrtc.MediaStreamConstraints(audio=True, video=True)
    parent = [webrtc.RTCPeerConnection(), asyncio.run(webrtc.media_devices.get_user_media(constraints))]
    asyncio.run(_use())

    pid = os.fork()
    if pid == 0:
        parent.clear()
        gc.collect()
        sys.exit(0 if _forked_child_works() else 1)

    assert exit_code_within(pid, 30) == 0


LIMIT_OF_WAITING_FOR_A_THREAD = 5


def _exits_without_waiting() -> bool:
    started = time.monotonic()
    atexit._run_exitfuncs()
    return time.monotonic() - started < LIMIT_OF_WAITING_FOR_A_THREAD - 1


@pytest.mark.skipif(sys.version_info >= (3, 14), reason='from 3.14 on, the exit waits for no thread')
@forks
@isolated
def test_forked_child_exits_without_waiting_for_a_thread_of_its_parent() -> None:
    allow_fork_with_threads()
    called = threading.Event()

    def call() -> None:
        called.set()
        wrtc._testing.parked('never', 0.05)

    sys.setswitchinterval(60)
    thread = threading.Thread(target=call)
    thread.start()
    called.wait()
    # race: the call ends meanwhile, and its thread waits for the GIL to return from it
    spin(0.5)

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


async def _fork_while_media_and_messages_flow(
    child: Callable[[webrtc.RTCPeerConnection, webrtc.RTCDataChannel], bool],
) -> None:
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
    assert transform._transformer_unless_recreated is not None
    options = webrtc.RTCRtpSFrameEncryptorOptions('AES_128_GCM_SHA256_128')
    encryptor = webrtc.RTCRtpSFrameEncryptor(options)

    transformer = transform._transformer_unless_recreated
    await _check_in_a_child(lambda: _uses_inherited_transforms(transformer, encryptor))


def _next_state(pc: webrtc.RTCPeerConnection) -> asyncio.Future[None]:
    changed: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    pc.on('connectionstatechange', lambda _: changed.set_result(None))
    return changed


async def _fork_while_only_the_library_refers_to_coroutines() -> None:
    pc = webrtc.RTCPeerConnection()
    entered: list[str] = []
    ended: list[str] = []

    async def wait(name: str, awaitable: Awaitable[object]) -> None:
        entered.append(name)
        try:
            _ = await awaitable
        finally:
            ended.append(name)

    def start_unreferenced(name: str, awaitable: Awaitable[object]) -> None:
        _ = asyncio.get_running_loop().create_task(wait(name, awaitable))

    async def on_negotiation(_event: webrtc.Event) -> None:
        await wait('handler', asyncio.get_running_loop().create_future())

    pc.on('negotiationneeded', on_negotiation)
    sender = pc.add_transceiver('audio').sender
    await wait_until(lambda: entered == ['handler'], 'the handler to start')
    start_unreferenced('call', sender.set_parameters(sender.get_parameters()))
    await asyncio.sleep(0)
    start_unreferenced('waiter', _next_state(pc))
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
    works_on_new_threads = _forked_child_works()
    works_on_idle_threads = _forked_child_works()
    return works_on_new_threads and works_on_idle_threads


@forks
@isolated(timeout=seconds(60))
def test_forked_child_cant_use_the_objects_of_its_parent() -> None:
    """They raise rather than wait for the parent's threads, and the parent's call goes on."""
    allow_fork_with_threads()
    asyncio.run(_fork_while_media_and_messages_flow(functools.partial(_uses_inherited, webrtc.VideoTrackGenerator())))


@forks
@isolated(timeout=seconds(60))
def test_forked_child_cant_use_the_transforms_of_its_parent() -> None:
    allow_fork_with_threads()
    asyncio.run(_fork_with_transforms())


@forks
@isolated(timeout=seconds(60))
def test_forked_child_leaves_pending_calls_to_its_parent() -> None:
    """A coroutine waiting in the parent doesn't run its cleanup in the child."""
    allow_fork_with_threads()
    asyncio.run(_fork_while_only_the_library_refers_to_coroutines())


@forks
@needs_threads_in_the_child
@pytest.mark.parametrize('_attempt', range(3))
@isolated(timeout=seconds(90))
def test_a_child_forked_during_a_call_starts_over(_attempt: int) -> None:
    allow_fork_with_threads()
    asyncio.run(_fork_while_media_and_messages_flow(_starts_over))


@forks
@needs_threads_in_the_child
@isolated(timeout=seconds(60))
def test_fork_while_another_thread_holds_the_locks() -> None:
    allow_fork_with_threads()
    locks = (
        loops._states_lock,
        lifetime._lock,
        event_target._handler_tables_lock,
        home_loop._home_lock,
        openh264._install_lock,
        rtc_peer_connection._operations_lock,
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
    # race: a collection of the parent would wait for the locks the thread holds
    gc.disable()
    assert held.wait(seconds(10))
    pid = os.fork()
    if pid == 0:
        gc.collect()
        os._exit(0 if _forked_child_works() else 1)

    done.set()
    thread.join()
    assert exit_code_within(pid, 30) == 0


def _is_free_for_another_thread(lock: threading.RLock) -> bool:
    taken: list[bool] = []

    def take() -> None:
        taken.append(lock.acquire(blocking=False))
        if taken == [True]:
            lock.release()

    thread = threading.Thread(target=take)
    thread.start()
    thread.join()
    return taken == [True]


@forks
@needs_threads_in_the_child
@isolated(timeout=seconds(60))
def test_forking_thread_still_holds_its_lock_in_the_child() -> None:
    """The child releases it as many times as the parent took it, and it's free only then."""
    allow_fork_with_threads()
    lock = lifetime.fork_safe_lock()
    with lock:
        with lock:
            pid = os.fork()
            held_twice = not _is_free_for_another_thread(lock)
        held_once = not _is_free_for_another_thread(lock)
    released = _is_free_for_another_thread(lock)

    if pid == 0:
        os._exit(0 if held_twice and held_once and released else 1)

    assert exit_code_within(pid, 30) == 0


@forks
@isolated(timeout=seconds(60))
def test_forked_child_exits_leaving_the_loop_of_its_parent_alone() -> None:
    """The exit of a child doesn't stop the parent's loop from being woken."""
    allow_fork_with_threads()

    async def created() -> webrtc.RTCPeerConnection:
        pc = webrtc.RTCPeerConnection()
        _ = await pc.get_stats()
        return pc

    loop = asyncio.new_event_loop()
    pc = loop.run_until_complete(created())
    pid = os.fork()
    if pid == 0:
        loops._release_every_state_at_exit()
        os._exit(0)

    assert exit_code_within(pid, 30) == 0
    assert len(loop.run_until_complete(asyncio.wait_for(pc.get_stats(), seconds(10)))) > 0
    pc.close()
    loop.close()
