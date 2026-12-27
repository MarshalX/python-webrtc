#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Objects referenced only by what may keep them alive: the library, and their own handlers."""

from __future__ import annotations

import asyncio
import functools
from typing import TYPE_CHECKING, Callable, Literal, NamedTuple

import webrtc
from tests.helpers.negotiation import connect, exchange_offer_answer
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_for_event, wait_until
from tests.lifetime.survival import Tracked, track

if TYPE_CHECKING:
    from collections.abc import Awaitable, Sequence

TIMEOUT = seconds(10)
SUITE = webrtc.SFrameCipherSuite.AES_128_GCM_SHA256_128
KEY = bytes(range(16))
OTHER_KEY = bytes(range(1, 17))

Pair = tuple[webrtc.RTCPeerConnection, webrtc.RTCPeerConnection]


def _never_ends() -> None: ...


class Scene(NamedTuple):
    """The objects the test dropped, those it still holds, and what ends the use of the dropped ones."""

    dropped: list[Tracked]
    held: Sequence[object] = ()
    end: Callable[[], object] = _never_ends


Builder = Callable[[], 'Scene | Awaitable[Scene]']


def keep_no_handlers_of_connecting(*connections: webrtc.RTCPeerConnection) -> None:
    for pc in connections:
        pc.off()


def close_or_stop(tracked: Tracked) -> None:
    obj = tracked.ref()
    assert obj is not None
    if isinstance(obj, webrtc.MediaStreamTrack):
        obj.stop()
    else:
        assert isinstance(obj, (webrtc.RTCPeerConnection, webrtc.RTCDataChannel))
        obj.close()


def closing(*connections: webrtc.RTCPeerConnection) -> Callable[[], None]:
    def end() -> None:
        for pc in connections:
            pc.close()

    return end


def close_what_is_held(scene: Scene) -> None:
    for obj in scene.held:
        if isinstance(obj, webrtc.RTCPeerConnection):
            obj.close()
        elif isinstance(obj, webrtc.MediaStream):
            for item in obj.get_tracks():
                item.stop()


def pair() -> Pair:
    return webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()


async def audio_stream() -> webrtc.MediaStream:
    return await webrtc.media_devices.get_user_media(webrtc.MediaStreamConstraints(audio=True))


async def negotiated_receiver(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> webrtc.RTCRtpReceiver:
    """A negotiated, unconnected audio receiver."""
    caller.add_transceiver(webrtc.MediaType.audio)
    await exchange_offer_answer(caller, callee)
    return callee.get_receivers()[0]


def connection_with_a_handler() -> Scene:
    """Connection with a handler: kept until close()."""
    pc = webrtc.RTCPeerConnection()
    pc.on('connectionstatechange', lambda _event: pc)
    tracked = track(pc)
    return Scene(dropped=[tracked], end=functools.partial(close_or_stop, tracked))


def connection_with_a_pending_operation() -> Scene:
    """Connection with nothing but a pending operation: kept until close(), as any."""
    pc = webrtc.RTCPeerConnection()
    asyncio.ensure_future(pc.get_stats()).add_done_callback(lambda task: task.cancelled() or task.exception())
    tracked = track(pc)
    return Scene(dropped=[tracked], end=functools.partial(close_or_stop, tracked))


async def connection_with_an_active_child() -> Scene:
    """Connection kept by its handled channel."""
    caller, callee = pair()
    channel = caller.create_data_channel('child')
    channel.on('message', lambda _event: channel)
    opened = wait_for_event(channel, 'open', TIMEOUT)
    await connect(caller, callee)
    await opened
    keep_no_handlers_of_connecting(caller, callee)
    tracked = track(caller)
    return Scene(dropped=[tracked, track(channel)], held=[callee], end=functools.partial(close_or_stop, tracked))


def channel_connecting_with_an_open_handler() -> Scene:
    """Connecting channel with an open handler."""
    caller, callee = pair()
    channel = caller.create_data_channel('connecting')
    channel.on('open', lambda _event: channel)
    return Scene(dropped=[track(channel)], held=[caller, callee], end=closing(caller, callee))


async def channel_open_with_a_message_handler() -> Scene:
    """Open channel with a message handler."""
    caller, callee = pair()
    channel = caller.create_data_channel('open')
    channel.on('message', lambda _event: channel)
    opened = wait_for_event(channel, 'open', TIMEOUT)
    await connect(caller, callee)
    await opened
    return Scene(dropped=[track(channel)], held=[caller, callee], end=closing(caller, callee))


async def channel_closed_after_its_close_handler_ran() -> Scene:
    """Remote channel with a close handler."""
    caller, callee = pair()
    channel = caller.create_data_channel('closing')
    closed = asyncio.get_running_loop().create_future()
    remotes: list[webrtc.RTCDataChannel] = []

    @callee.on('datachannel')
    def on_channel(event: webrtc.RTCDataChannelEvent) -> None:
        remote = event.channel
        remote.on('close', lambda _event: (remote, closed.set_result(None)))
        remotes.append(remote)

    await connect(caller, callee)
    await wait_until(lambda: len(remotes) == 1, 'the remote channel', TIMEOUT)
    tracked = track(remotes.pop())

    async def end() -> None:
        channel.close()
        await asyncio.wait_for(closed, TIMEOUT)

    return Scene(dropped=[tracked], held=[caller, callee, channel], end=end)


async def remote_track_with_an_ended_handler() -> Scene:
    """Remote track with an ended handler."""
    caller, callee = pair()
    received = wait_for_event(callee, 'track', TIMEOUT)
    await negotiated_receiver(caller, callee)
    event = await received
    assert isinstance(event, webrtc.RTCTrackEvent)
    remote = event.track
    ended = asyncio.get_running_loop().create_future()
    remote.on('ended', lambda _event: (remote, ended.set_result(None)))

    async def end() -> None:
        callee.close()
        caller.close()
        await asyncio.wait_for(ended, TIMEOUT)

    return Scene(dropped=[track(remote)], held=[caller, callee], end=end)


def generator_track_with_an_ended_handler(kind: Literal['audio', 'video']) -> Builder:
    def build() -> Scene:
        """Generator track: kept until stop()."""
        generator = webrtc.MediaStreamTrackGenerator(kind) if kind == 'audio' else webrtc.VideoTrackGenerator()
        item = generator if isinstance(generator, webrtc.MediaStreamTrack) else generator.track
        item.on('ended', lambda _event: item)
        tracked = track(item)
        return Scene(dropped=[tracked], end=functools.partial(close_or_stop, tracked))

    build.__name__ = f'{kind}_generator_track_with_an_ended_handler'
    return build


async def local_track_with_an_ended_handler() -> Scene:
    """get_user_media track: kept until stop()."""
    item = (await audio_stream()).get_tracks()[0]
    item.on('ended', lambda _event: item)
    tracked = track(item)
    return Scene(dropped=[tracked], end=functools.partial(close_or_stop, tracked))


async def transports_with_statechange_handlers() -> Scene:
    """Transports with statechange handlers."""
    caller, callee = pair()
    channel = caller.create_data_channel('transports')
    await connect(caller, callee)
    sctp = caller.sctp
    assert sctp is not None
    dtls = sctp.transport
    ice = dtls.ice_transport
    sctp.on('statechange', lambda _event: sctp)
    dtls.on('statechange', lambda _event: dtls)
    ice.on('statechange', lambda _event: ice)
    return Scene(
        dropped=[track(ice), track(dtls), track(sctp)], held=[caller, callee, channel], end=closing(caller, callee)
    )


async def dtmf_sender_whose_tones_played() -> Scene:
    """DTMF sender kept with its handlers, for the next tones too."""
    caller, callee = pair()
    stream = await audio_stream()
    sender = caller.add_track(stream.get_tracks()[0], stream)
    await connect(caller, callee)
    dtmf = sender.dtmf
    assert dtmf is not None
    emptied = asyncio.get_running_loop().create_future()

    def on_tone(event: webrtc.RTCDTMFToneChangeEvent) -> None:
        if event.tone == '' and not emptied.done():
            emptied.set_result(dtmf.tone_buffer)

    dtmf.on('tonechange', on_tone)
    dtmf.insert_dtmf('12', duration=40, inter_tone_gap=30)
    await asyncio.wait_for(emptied, TIMEOUT)
    return Scene(dropped=[track(dtmf)], held=[caller, callee, stream], end=closing(caller, callee))


async def remote_stream_with_an_addtrack_handler() -> Scene:
    """Remote stream with an addtrack handler."""
    caller, callee = pair()
    stream = await audio_stream()
    caller.add_track(stream.get_tracks()[0], stream)
    received = wait_for_event(callee, 'track', TIMEOUT)
    await exchange_offer_answer(caller, callee)
    event = await received
    assert isinstance(event, webrtc.RTCTrackEvent)
    remote = event.streams[0]
    remote.on('addtrack', lambda _event: remote)
    return Scene(dropped=[track(remote)], held=[caller, callee, stream], end=closing(caller, callee))


async def script_transformer_with_a_keyframerequest_handler() -> Scene:
    """Receiver transformer with a handler."""
    caller, callee = pair()
    receiver = await negotiated_receiver(caller, callee)
    transformers: list[webrtc.RTCRtpScriptTransformer] = []

    def worker(event: webrtc.RTCTransformEvent) -> None:
        transformer = event.transformer
        transformer.on('keyframerequest', lambda _event: transformer)
        transformers.append(transformer)

    receiver.transform = webrtc.RTCRtpScriptTransform(worker)
    await wait_until(lambda: len(transformers) == 1, 'the transformer', TIMEOUT)
    return Scene(dropped=[track(transformers.pop())], held=[caller, callee], end=closing(caller, callee))


async def sframe_decryptor_with_an_error_handler() -> Scene:
    """Receiver decryptor with an error handler."""
    caller, callee = pair()
    receiver = await negotiated_receiver(caller, callee)
    decryptor = webrtc.RTCRtpSFrameDecryptor(webrtc.SFrameTransformOptions(SUITE))
    await decryptor.add_decryption_key(KEY, 1)
    decryptor.on('error', lambda _event: decryptor)
    receiver.transform = decryptor
    return Scene(dropped=[track(decryptor)], held=[caller, callee], end=closing(caller, callee))


async def sframe_decryptor_with_errors_coming() -> Scene:
    """Wrong-key decryptor on flowing media."""
    caller, callee = pair()
    stream = await audio_stream()
    encryptor = webrtc.RTCRtpSFrameEncryptor(webrtc.RTCRtpSFrameEncryptorOptions(SUITE))
    await encryptor.set_encryption_key(KEY, 1)
    caller.add_track(stream.get_tracks()[0]).transform = encryptor
    await connect(caller, callee)
    decryptor = webrtc.RTCRtpSFrameDecryptor(webrtc.SFrameTransformOptions(SUITE))
    await decryptor.add_decryption_key(OTHER_KEY, 1)
    errors: list[webrtc.SFrameTransformErrorEvent] = []
    decryptor.on('error', lambda event: (decryptor, errors.append(event)))
    callee.get_receivers()[0].transform = decryptor
    await wait_until(lambda: len(errors) > 5, 'errors', TIMEOUT)
    errors.clear()
    return Scene(dropped=[track(decryptor)], held=[caller, callee, stream], end=closing(caller, callee))


def idle_connection() -> Scene:
    """Connection without handlers: kept until close()."""
    tracked = track(webrtc.RTCPeerConnection())
    return Scene(dropped=[tracked], end=functools.partial(close_or_stop, tracked))


async def idle_open_channel() -> Scene:
    """Idle channel: collected while open."""
    caller, callee = pair()
    channel = caller.create_data_channel('idle')
    opened = wait_for_event(channel, 'open', TIMEOUT)
    await connect(caller, callee)
    await opened
    return Scene(dropped=[track(channel)], held=[caller, callee])


def processor_and_generator_with_pending_operations() -> Scene:
    """Pending stream reads/writes never root."""
    generator = webrtc.VideoTrackGenerator()
    processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(generator.track))
    asyncio.ensure_future(processor.readable.get_reader().read()).add_done_callback(lambda _task: None)
    frame = webrtc.VideoFrame(
        bytes(4 * 4 * 4), webrtc.VideoFrameBufferInit(format='RGBA', coded_width=4, coded_height=4, timestamp=0)
    )
    asyncio.ensure_future(generator.writable.get_writer().write(frame)).add_done_callback(lambda _task: None)
    return Scene(dropped=[track(processor), track(generator.track)])


KEPT_UNTIL_THEIR_END: list[Builder] = [
    idle_connection,
    connection_with_a_handler,
    connection_with_a_pending_operation,
    connection_with_an_active_child,
    channel_connecting_with_an_open_handler,
    channel_open_with_a_message_handler,
    channel_closed_after_its_close_handler_ran,
    remote_track_with_an_ended_handler,
    generator_track_with_an_ended_handler('audio'),
    generator_track_with_an_ended_handler('video'),
    local_track_with_an_ended_handler,
    transports_with_statechange_handlers,
    dtmf_sender_whose_tones_played,
    remote_stream_with_an_addtrack_handler,
    script_transformer_with_a_keyframerequest_handler,
    sframe_decryptor_with_an_error_handler,
    sframe_decryptor_with_errors_coming,
]

NEVER_KEPT: list[Builder] = [idle_open_channel, processor_and_generator_with_pending_operations]
