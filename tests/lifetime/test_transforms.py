#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Lifetime of script and SFrame transforms: dropped, replaced, or referenced by their handlers."""

from __future__ import annotations

import asyncio
import weakref

import pytest

import webrtc
from tests.helpers.native_objects import collect
from tests.helpers.negotiation import connect
from tests.helpers.waiting import delivered, wait_progressing
from tests.lifetime.alive_objects import alive_factories, alive_objects
from tests.lifetime.transform_calls import (
    KEY,
    OTHER_KEY,
    SUITE,
    TIMEOUT,
    Piped,
    Worker,
    all_done,
    all_ended,
    frames,
    media,
    script_call,
    sframe_call,
)
from tests.lifetime.transform_release import released_with_the_loop, settled, survivors

pytestmark = pytest.mark.usefixtures('collected')


@pytest.mark.unclosed
def test_transforms_of_unclosed_connections_are_released_with_the_loop() -> None:
    """Dropped connections live until the loop closes."""
    baseline, factories = alive_objects(), alive_factories()

    async def session() -> list[weakref.ref[object]]:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        workers = await script_call(caller, callee)
        transforms = [part.transform for part in (*caller.get_senders(), *callee.get_receivers())]
        refs: list[weakref.ref[object]] = [weakref.ref(item) for item in (caller, callee, *transforms)]

        del caller, callee, transforms
        collect()
        await delivered()

        kept_by_the_handlers_of_both_connections = all(ref() is not None for ref in refs)
        assert kept_by_the_handlers_of_both_connections
        assert all(not w.ended.done() for w in workers)
        return refs

    refs = asyncio.run(session())

    assert released_with_the_loop(refs, baseline, factories)


def handle_errors(decryptors: list[webrtc.RTCRtpSFrameDecryptor]) -> list[webrtc.SFrameTransformErrorEvent]:
    errors: list[webrtc.SFrameTransformErrorEvent] = []
    for decryptor in decryptors:
        decryptor.on('error', errors.append)
    return errors


async def stop_errors(refs: list[weakref.ref[object]]) -> None:
    """Stops per-frame errors, each a collection under --gc-on-emit."""
    for ref in refs:
        decryptor = ref()
        if isinstance(decryptor, webrtc.RTCRtpSFrameDecryptor):
            await decryptor.add_decryption_key(KEY, 1)


@pytest.mark.unclosed
def test_sframe_transforms_of_unclosed_connections_are_released_with_the_loop() -> None:
    """Dropped connections keep decryptors until the loop closes."""
    baseline, factories = alive_objects(), alive_factories()

    async def session() -> list[weakref.ref[object]]:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        decryptors = await sframe_call(caller, callee, decryption_key=OTHER_KEY)
        errors = handle_errors(decryptors)
        refs: list[weakref.ref[object]] = [weakref.ref(item) for item in (caller, callee, *decryptors)]

        del caller, callee, decryptors
        collect()
        errors.clear()
        await wait_progressing(lambda: len(errors), lambda: len(errors) > 5, 'errors after the drop', stall=TIMEOUT)

        assert all(ref() is not None for ref in refs)
        await stop_errors(refs)
        return refs

    refs = asyncio.run(session())

    assert released_with_the_loop(refs, baseline, factories)


@pytest.mark.unclosed
@pytest.mark.parametrize('dropped', [False, True])
def test_a_waiting_worker_ends_with_its_connection_or_loop(*, dropped: bool) -> None:
    """Waiting worker ends on close() or loop close."""
    baseline, factories = alive_objects(), alive_factories()

    async def session() -> list[weakref.ref[object]]:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        workers = await script_call(caller, callee, owner=None if dropped else (caller, callee))
        refs: list[weakref.ref[object]] = [weakref.ref(worker) for worker in workers]
        if dropped:
            del caller, callee
            collect()
            await delivered()
            assert all(not w.ended.done() for w in workers)
            return refs

        caller.close()
        callee.close()
        await all_ended(workers)
        return refs

    async def scenario() -> list[weakref.ref[object]]:
        refs = await session()
        if not dropped:
            assert await settled(baseline) == baseline
            assert survivors(refs) == []
        return refs

    refs = asyncio.run(scenario())

    assert released_with_the_loop(refs, baseline, factories)


async def replace_transform(
    part: webrtc.RTCRtpSender | webrtc.RTCRtpReceiver, index: int, workers: list[Worker]
) -> None:
    """Sets a script transform, none or SFrame, by the index."""
    choice = index % 4
    if choice == 0:
        worker = Worker(hold=1, write=index % 3 != 0)
        workers.append(worker)
        part.transform = webrtc.RTCRtpScriptTransform(worker)
    elif choice == 1:
        part.transform = None
    elif choice == 2 and isinstance(part, webrtc.RTCRtpSender):
        encryptor = webrtc.RTCRtpSFrameEncryptor(webrtc.RTCRtpSFrameEncryptorOptions(SUITE))
        await encryptor.set_encryption_key(KEY, index)
        part.transform = encryptor
    elif choice == 2 and isinstance(part, webrtc.RTCRtpReceiver):
        decryptor = webrtc.RTCRtpSFrameDecryptor(webrtc.SFrameTransformOptions(SUITE))
        await decryptor.add_decryption_key(KEY, index - 2)
        decryptor.on('error', lambda _event: None)
        part.transform = decryptor


@pytest.mark.asyncio
async def test_transforms_replaced_while_media_flows_are_released() -> None:
    """Transforms set, replaced and removed many times while frames flow are all released."""
    baseline = alive_objects()

    async def session() -> None:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        workers = await script_call(caller, callee, hold=1)
        parts = (*caller.get_senders(), *callee.get_receivers())
        for index in range(30):
            for part in parts:
                await replace_transform(part, index, workers)
            await asyncio.sleep(0.02)

        # race: the decryption errors of the rounds go before the first frames of the final transforms
        await delivered()
        final = [Worker() for _ in parts]
        for part, worker in zip(parts, final):
            part.transform = webrtc.RTCRtpScriptTransform(worker)
        await wait_progressing(
            lambda: frames(final, 5),
            lambda: all_done(w.flowing for w in final),
            'frames',
            stall=TIMEOUT,
        )
        await wait_progressing(
            lambda: sum(w.ended.done() for w in workers),
            lambda: all_done(w.ended for w in workers),
            'the replaced workers to end',
            stall=TIMEOUT,
        )

        caller.close()
        callee.close()
        await all_ended(final)

    await session()

    assert await settled(baseline) == baseline


@pytest.mark.asyncio
async def test_a_handler_referencing_its_decryptor_does_not_keep_it() -> None:
    """An error handler referencing its decryptor (a cycle through C++) doesn't keep it alive."""
    baseline, factories = alive_objects(), alive_factories()

    async def session() -> list[weakref.ref[object]]:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        decryptors = await sframe_call(caller, callee, decryption_key=OTHER_KEY)
        seen: list[object] = []
        for decryptor in decryptors:
            decryptor.on('error', lambda event, decryptor=decryptor: seen.append((decryptor, event.frame)))
        await wait_progressing(lambda: len(seen), lambda: len(seen) > 5, 'errors', stall=TIMEOUT)

        caller.close()
        callee.close()
        return [weakref.ref(decryptor) for decryptor in decryptors]

    refs = await session()

    assert await settled(baseline) == baseline
    assert survivors(refs) == []
    assert alive_factories() == factories


@pytest.mark.asyncio
async def test_sframe_streams_dropped_mid_pipe_are_released() -> None:
    baseline = alive_objects()

    async def session() -> list[weakref.ref[object]]:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        workers: list[Piped] = []
        for track in await media():
            worker = Piped()
            caller.add_track(track).transform = webrtc.RTCRtpScriptTransform(worker)
            workers.append(worker)
        await connect(caller, callee)
        await asyncio.wait_for(asyncio.gather(*(w.started for w in workers)), TIMEOUT)
        await asyncio.sleep(0.5)

        refs: list[weakref.ref[object]] = [weakref.ref(w.encryptor) for w in workers]
        for worker in workers:
            del worker.encryptor, worker.decryptor
        collect()
        await asyncio.sleep(0.2)

        caller.close()
        callee.close()
        await all_ended(workers)
        return refs

    refs = await session()

    assert await settled(baseline) == baseline
    assert survivors(refs) == []


@pytest.mark.asyncio
async def test_a_set_transform_outlives_the_wrappers_of_its_sender_and_receiver() -> None:
    """The transform attribute outlives the wrappers of senders and receivers dropped by Python."""
    baseline = alive_objects()

    async def session() -> None:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        workers = await script_call(caller, callee)
        collect()

        counts = [w.count for w in workers]
        await wait_progressing(
            lambda: sum(min(w.count, c + 6) for w, c in zip(workers, counts)),
            lambda: all(w.count > c + 5 for w, c in zip(workers, counts)),
            'more frames',
            stall=TIMEOUT,
        )

        for pc, parts in ((caller, caller.get_senders), (callee, callee.get_receivers)):
            for part in parts():
                assert isinstance(part.transform, webrtc.RTCRtpScriptTransform)
            assert pc.connection_state == webrtc.RTCPeerConnectionState.connected

        caller.close()
        callee.close()
        await all_ended(workers)

    await session()

    assert await settled(baseline) == baseline


async def referencing_sframe(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    """Decryptors whose error handlers reference the connection and its receivers."""
    decryptors = await sframe_call(caller, callee, decryption_key=OTHER_KEY)
    seen: list[object] = []
    receivers = callee.get_receivers()
    for decryptor in decryptors:
        decryptor.on('error', lambda event: seen.append((callee, receivers, event.frame)))
    await wait_progressing(lambda: len(seen), lambda: len(seen) > 5, 'errors', stall=TIMEOUT)


async def referencing_script(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    """Script transforms whose options and handlers reference the connections, senders and receivers."""
    workers = await script_call(caller, callee)
    for part in (*caller.get_senders(), *callee.get_receivers()):
        transform = part.transform
        assert isinstance(transform, webrtc.RTCRtpScriptTransform)
        transformer = transform._transformer_unless_recreated
        assert transformer is not None
        transformer._options = (caller, callee, part)
        transformer.on('keyframerequest', lambda _event: (caller, callee))

    await wait_progressing(
        lambda: frames(workers, 11), lambda: all(w.count > 10 for w in workers), 'frames', stall=TIMEOUT
    )


@pytest.mark.unclosed
@pytest.mark.parametrize('kind', ['sframe', 'script'])
@pytest.mark.parametrize('closed', [True, False])
def test_handlers_referencing_their_connection_keep_it_until_close(kind: str, *, closed: bool) -> None:
    """Transform references keep the connection until close."""
    baseline, factories = alive_objects(), alive_factories()

    async def session() -> list[weakref.ref[object]]:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        if kind == 'sframe':
            await referencing_sframe(caller, callee)
        else:
            await referencing_script(caller, callee)

        if closed:
            caller.close()
            callee.close()
        return [weakref.ref(caller), weakref.ref(callee)]

    async def scenario() -> list[weakref.ref[object]]:
        refs = await session()
        if closed:
            assert await settled(baseline) == baseline
            assert survivors(refs) == []
        else:
            collect()
            await delivered()
            kept_by_handlers_while_open = all(ref() is not None for ref in refs)
            assert kept_by_handlers_while_open
        return refs

    refs = asyncio.run(scenario())

    try:
        assert released_with_the_loop(refs, baseline, factories)
    finally:
        for ref in refs:
            pc = ref()
            if isinstance(pc, webrtc.RTCPeerConnection):
                pc.close()


class Handler:
    """A handler referencing a connection and its receivers, which the test sees collected."""

    def __init__(self, pc: webrtc.RTCPeerConnection, receivers: list[webrtc.RTCRtpReceiver]) -> None:
        self.pc = pc
        self.receivers = receivers

    def __call__(self, _event: webrtc.Event) -> None:
        _ = self.pc, self.receivers


@pytest.mark.asyncio
async def test_handlers_registered_once_detached_are_not_kept() -> None:
    """A detached transform never dispatches again: handlers registered on it then are dropped, not kept in a cycle."""
    baseline, factories = alive_objects(), alive_factories()

    async def session() -> list[weakref.ref[object]]:
        caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
        decryptors = await sframe_call(caller, callee, decryption_key=OTHER_KEY)
        transform = webrtc.RTCRtpScriptTransform(Worker())
        receivers = callee.get_receivers()
        receivers[0].transform = transform
        caller.close()
        callee.close()
        await delivered()

        handlers = [Handler(callee, receivers) for _ in range(4)]
        decryptors[1].on('error', handlers[0])
        decryptors[1].once('error', handlers[1])
        transformer = transform._transformer_unless_recreated
        assert transformer is not None
        transformer.on('keyframerequest', handlers[2])
        transformer.once('keyframerequest', handlers[3])
        decryptors[1].off('error', handlers[0])

        assert receivers[1].transform is not None
        return [weakref.ref(item) for item in (caller, callee, *handlers)]

    refs = await session()

    try:
        assert await settled(baseline) == baseline
        assert survivors(refs) == []
        assert alive_factories() == factories
    finally:
        for ref in refs:
            pc = ref()
            if isinstance(pc, webrtc.RTCPeerConnection):
                pc.close()
