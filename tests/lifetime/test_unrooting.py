#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Closing, stopping or replacing an object drops its root, whatever another loop or thread does meanwhile."""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING

import pytest
from typing_extensions import override

import webrtc
import wrtc
from tests.helpers.dispatcher import undelivered
from tests.helpers.parking import parked
from tests.helpers.timing import seconds
from tests.helpers.waiting import called, delivered
from webrtc.interfaces import transform_attachment
from webrtc.runtime.event_target import EventTarget
from webrtc.runtime.handlers import AnyHandler, Handlers
from webrtc.runtime.kept import Kept
from webrtc.runtime.loops import LoopState

if TYPE_CHECKING:
    from collections.abc import Callable

    from typing_extensions import Never


pytestmark = pytest.mark.usefixtures('collected')

TIME_FOR_A_THREAD_NOT_HELD_BACK = 0.2


def test_connection_bound_by_its_child_is_unrooted_by_a_close_from_another_thread() -> None:
    """Close from another thread unroots on the bound loop."""
    pc = webrtc.RTCPeerConnection()
    assert pc._native_obj._mailbox is None

    async def root_a_child() -> None:
        state = LoopState.of(asyncio.get_running_loop())
        channel = pc.create_data_channel('rooted')
        channel.on('open', lambda _event: channel)
        assert pc._native_obj._mailbox == state.mailbox.id
        assert state.kept.objects() == [pc]
        assert pc._kept.objects() == [channel]

        await asyncio.get_running_loop().run_in_executor(None, pc.close)

        assert state.kept.objects() == []
        assert pc._kept.objects() == []

    asyncio.run(root_a_child())


@pytest.mark.parametrize('target', ['connection', 'channel'])
def test_a_handler_added_while_another_thread_closes_keeps_nothing(target: str) -> None:
    """The close is over natively, but not in Python yet."""
    pc = webrtc.RTCPeerConnection()
    channel = pc.create_data_channel('closing')

    async def handle_while_closing() -> None:
        state = LoopState.of(asyncio.get_running_loop())
        channel.on('close', print)
        assert state.kept.objects() == [pc]
        assert pc._kept.objects() == [channel]

        closer = threading.Thread(target=pc.close)
        with parked('connection.close') as point:
            closer.start()
            await point.thread_arrives()
            _ = pc.on('negotiationneeded', print) if target == 'connection' else channel.on('open', print)
        await asyncio.to_thread(closer.join, seconds(10))

        assert state.kept.objects() == []
        assert pc._kept.objects() == []

    asyncio.run(handle_while_closing())


def test_a_child_kept_after_its_connection_closed_is_let_go(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another thread closes the connection once the handler is registered, before the channel is kept for it."""
    pc = webrtc.RTCPeerConnection()
    keep = Handlers.keep_while_registered

    def close_first(self: Handlers, target: EventTarget[Never], keeper: Kept) -> None:
        monkeypatch.undo()
        closer = threading.Thread(target=pc.close)
        closer.start()
        closer.join(seconds(10))
        keep(self, target, keeper)

    async def handle_while_closed() -> None:  # ruff: ignore[unused-async]
        channel = pc.create_data_channel('kept')
        monkeypatch.setattr(Handlers, 'keep_while_registered', close_first)
        channel.on('open', lambda _event: channel)

        assert pc.signaling_state == webrtc.RTCSignalingState.closed
        assert pc._kept.objects() == []

    asyncio.run(handle_while_closed())


@pytest.mark.asyncio
async def test_a_handler_added_as_another_thread_removes_the_last_one_keeps_the_object(  # ruff: ignore[unused-async]
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """off() decides whether to let go with the handlers registered by then, not with those it left."""
    kept = LoopState.of(asyncio.get_running_loop()).kept
    track = webrtc.VideoTrackGenerator().track
    _ = track.on('mute', print)
    remove = Handlers.remove

    def add_one_once_removed(self: Handlers, name: str | None, handler: AnyHandler | None) -> None:
        remove(self, name, handler)
        _ = track.on('ended', print)

    monkeypatch.setattr(Handlers, 'remove', add_one_once_removed)
    track.off('mute')
    monkeypatch.undo()

    assert track in kept
    track.off()
    assert track not in kept


class _KeptWithAHandlerAddedAsItLetsGo(Kept):
    def __init__(self, handlers: Handlers, loop: asyncio.AbstractEventLoop) -> None:
        super().__init__()
        self._handlers = handlers
        self._loop = loop
        self.other_thread: threading.Thread | None = None

    @override
    def discard(self, target: EventTarget[Never]) -> None:
        def handle() -> None:
            self._handlers.add('mute', print, self._loop, once=False)
            self._handlers.keep_while_registered(target, self)

        self.other_thread = threading.Thread(target=handle)
        self.other_thread.start()
        self.other_thread.join(TIME_FOR_A_THREAD_NOT_HELD_BACK)
        super().discard(target)


def test_off_does_not_let_go_of_an_object_handled_meanwhile() -> None:
    loop = asyncio.new_event_loop()
    track = webrtc.VideoTrackGenerator().track
    handlers = Handlers()
    kept = _KeptWithAHandlerAddedAsItLetsGo(handlers, loop)

    handlers.keep_while_registered(track, kept)

    assert kept.other_thread is not None
    kept.other_thread.join(seconds(10))
    assert handlers.names() == {'mute'}
    assert track in kept
    loop.close()


def _on_before_letting_go(monkeypatch: pytest.MonkeyPatch, handle: Callable[[], object]) -> None:
    let_go = EventTarget._let_go

    def handle_first(self: EventTarget[Never], state: LoopState | None) -> None:
        monkeypatch.undo()
        _ = handle()
        let_go(self, state)

    monkeypatch.setattr(EventTarget, '_let_go', handle_first)


def test_close_lets_go_of_a_connection_bound_while_it_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A loop that binds a connection after its native close doesn't keep it."""
    pc = webrtc.RTCPeerConnection()

    async def scenario() -> None:
        _on_before_letting_go(monkeypatch, lambda: pc.on('negotiationneeded', print))
        pc.close()
        await delivered()

        assert pc not in LoopState.of(asyncio.get_running_loop()).kept

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ('create', 'event'),
    [(lambda: webrtc.MediaStreamTrackGenerator('audio'), 'ended'), (webrtc.RTCIceTransport, 'statechange')],
)
def test_stop_lets_go_of_an_object_bound_while_it_stops(
    create: Callable[[], webrtc.MediaStreamTrack | webrtc.RTCIceTransport], event: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As close() of a connection above, for the objects with a stop()."""
    target = create()

    async def scenario() -> None:
        _on_before_letting_go(monkeypatch, lambda: target._add(event, print, once=False))
        target.stop()
        await delivered()

        assert target not in LoopState.of(asyncio.get_running_loop()).kept

    asyncio.run(scenario())


def _script_transform() -> tuple[webrtc.RTCRtpScriptTransform, webrtc.RTCRtpScriptTransformer]:
    transform = webrtc.RTCRtpScriptTransform(lambda _event: None)
    transformer = transform._transformer_unless_recreated
    assert transformer is not None
    transformer.on('keyframerequest', lambda _: None)
    return transform, transformer


def _decryptor() -> tuple[webrtc.RTCRtpSFrameDecryptor, webrtc.RTCRtpSFrameDecryptor]:
    decryptor = webrtc.RTCRtpSFrameDecryptor(webrtc.SFrameTransformOptions('AES_128_GCM_SHA256_128'))
    decryptor.on('error', lambda _: None)
    return decryptor, decryptor


@pytest.mark.parametrize('create', [_script_transform, _decryptor])
@pytest.mark.asyncio
async def test_a_transform_set_while_another_is_being_set_is_unrooted(
    pc: webrtc.RTCPeerConnection,
    create: Callable[[], tuple[webrtc.RTCRtpScriptTransform | webrtc.RTCRtpSFrameDecryptor, EventTarget[Never]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one another thread set in between is replaced too, so its loop lets go of it."""
    receiver = pc.add_transceiver('video').receiver
    between, between_target = create()
    last, last_target = create()
    native_of = transform_attachment._native_transform

    def set_another_first(
        transform: webrtc.RTCRtpScriptTransform | webrtc.RTCRtpSFrameDecryptor,
        sframe: type[webrtc.RTCRtpSFrameDecryptor],
    ) -> object:
        monkeypatch.undo()
        receiver.transform = between
        return native_of(transform, sframe)

    monkeypatch.setattr(transform_attachment, '_native_transform', set_another_first)
    receiver.transform = last
    await delivered()

    assert receiver.transform is last
    assert last_target in pc._kept
    assert between_target not in pc._kept


@pytest.mark.parametrize('create', [_script_transform, _decryptor])
@pytest.mark.asyncio
async def test_a_handler_added_as_a_transform_is_set_leaves_it_to_the_connection(  # ruff: ignore[unused-async]
    pc: webrtc.RTCPeerConnection,
    create: Callable[[], tuple[webrtc.RTCRtpScriptTransform | webrtc.RTCRtpSFrameDecryptor, EventTarget[Never]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The native part has the transform already, but it doesn't know its connection yet."""
    receiver = pc.add_transceiver('video').receiver
    transform, target = create()
    set_transform = wrtc.RTCRtpReceiver._setTransform

    def set_then_end_an_on_of_another_thread(part: wrtc.RTCRtpReceiver, native: wrtc._RtpTransform | None) -> object:
        previous = set_transform(part, native)
        target._keep()
        return previous

    monkeypatch.setattr(wrtc.RTCRtpReceiver, '_setTransform', set_then_end_an_on_of_another_thread)
    receiver.transform = transform
    monkeypatch.undo()

    assert target in pc._kept
    assert target not in LoopState.of(asyncio.get_running_loop()).kept

    pc.close()
    assert target not in pc._kept


def _connection_of_no_loop() -> tuple[webrtc.RTCPeerConnection, webrtc.RTCRtpReceiver]:
    connection = webrtc.RTCPeerConnection()
    return connection, connection.add_transceiver('video').receiver


@pytest.mark.asyncio
async def test_a_transform_of_an_unbound_connection_is_unrooted_by_its_close() -> None:
    """Closing a connection no loop holds yet drops the roots of its objects."""
    loop = asyncio.get_running_loop()
    connection, receiver = await loop.run_in_executor(None, _connection_of_no_loop)
    decryptor, _ = _decryptor()

    receiver.transform = decryptor
    assert decryptor in connection._kept

    connection.close()
    assert decryptor not in connection._kept


def _channel_with_a_handler() -> tuple[webrtc.RTCPeerConnection, webrtc.RTCDataChannel]:
    connection = webrtc.RTCPeerConnection()
    channel = connection.create_data_channel('chat')
    channel.on('message', print)
    return connection, channel


@pytest.mark.asyncio
async def test_a_channel_outliving_the_loop_of_its_connection_is_unrooted_by_its_close() -> None:
    """A handler of the channel on another loop takes the connection there too."""
    loop = asyncio.get_running_loop()
    first = asyncio.new_event_loop()
    with undelivered():
        connection, channel = await loop.run_in_executor(
            None, first.run_until_complete, called(_channel_with_a_handler)
        )
        first.close()
        channel.on('message', lambda _: None)
        assert channel._loop() is connection._loop() is loop
        assert connection in LoopState.of(loop).kept
        assert channel in connection._kept

    connection.close()
    assert channel not in connection._kept
