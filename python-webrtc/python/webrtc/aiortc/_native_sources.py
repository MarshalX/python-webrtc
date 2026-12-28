#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""What a sender sends on the native side, instead of a track of aiortc."""

from __future__ import annotations

import asyncio
import weakref
from typing import TYPE_CHECKING, NamedTuple

import webrtc
from webrtc.aiortc._sent_media import send_until_ended
from webrtc.aiortc.rtcrtpreceiver import RemoteStreamTrack
from webrtc.utils.tasks import cancel_or_drop, outlived_its_loop

if TYPE_CHECKING:
    from webrtc.aiortc._utils import NativeMedia
    from webrtc.aiortc.contrib.media import MediaRelay
    from webrtc.aiortc.mediastreams import MediaStreamTrack
    from webrtc.aiortc.rtcrtpsender import RTCRtpSender


_RELAY_PUMPS_BY_SOURCE: weakref.WeakValueDictionary[MediaStreamTrack, RelayPump] = weakref.WeakValueDictionary()


def cancel_pump(pump: asyncio.Task[None] | None) -> asyncio.Task[None] | None:
    can_be_awaited = pump is not None and cancel_or_drop(pump)
    return pump if can_be_awaited else None


class NativeSource(NamedTuple):
    track: webrtc.MediaStreamTrack
    generator: webrtc.MediaStreamTrackGenerator | None
    relay_pump: RelayPump | None = None


def native_source(track: MediaStreamTrack, generator: webrtc.MediaStreamTrackGenerator | None = None) -> NativeSource:
    if isinstance(track, RemoteStreamTrack):
        return NativeSource(track._native, generator)

    relay_pump = _relay_pump_of(track)
    if relay_pump is not None:
        return NativeSource(relay_pump.clone_output(), generator, relay_pump)

    if generator is None:
        generator = webrtc.MediaStreamTrackGenerator(webrtc.MediaType(track.kind))
    return NativeSource(generator, generator)


class _Subscription(NamedTuple):
    relay: MediaRelay
    source: MediaStreamTrack
    buffered: bool


def _subscription_of(track: MediaStreamTrack | None) -> _Subscription | None:
    from webrtc.aiortc.contrib.media import RelayStreamTrack  # ruff: ignore[import-outside-top-level] - it imports us

    if not isinstance(track, RelayStreamTrack) or track._relay is None or track._source is None:
        return None
    return _Subscription(track._relay, track._source, track._buffered)


def _relay_pump_of(track: MediaStreamTrack | None) -> RelayPump | None:
    subscription = _subscription_of(track)
    if subscription is None:
        return None

    pump = _RELAY_PUMPS_BY_SOURCE.get(subscription.source)
    if pump is None or pump.was_stopped_with_its_loop():
        pump = RelayPump(subscription)
        _RELAY_PUMPS_BY_SOURCE[subscription.source] = pump
    return pump


class RelayPump:
    def __init__(self, subscription: _Subscription) -> None:
        self._source = subscription.source
        self._input = subscription.relay.subscribe(subscription.source, subscription.buffered)
        self._output = webrtc.MediaStreamTrackGenerator(webrtc.MediaType(self._source.kind))
        self._senders: weakref.WeakSet[RTCRtpSender] = weakref.WeakSet()
        self._task: asyncio.Task[None] | None = None

    def was_stopped_with_its_loop(self) -> bool:
        return self._task is not None and (self._task.done() or outlived_its_loop(self._task))

    def clone_output(self) -> webrtc.MediaStreamTrack:
        return self._output.clone()

    def attach(self, sender: RTCRtpSender) -> None:
        self._senders.add(sender)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.ensure_future(self._run(self._output.writable.get_writer()))

    def detach(self, sender: RTCRtpSender) -> asyncio.Task[None] | None:
        self._senders.discard(sender)
        if len(self._senders) > 0:
            return None

        task = cancel_pump(self._task)
        self._task = None
        self._end()
        return task

    def _end(self) -> None:
        if _RELAY_PUMPS_BY_SOURCE.get(self._source) is self:
            del _RELAY_PUMPS_BY_SOURCE[self._source]
        self._input.stop()
        self._output.stop()

    async def _run(self, writer: webrtc.WritableStreamDefaultWriter[NativeMedia]) -> None:
        failure = f'MediaRelay stopped relaying a {self._source.kind} track to its senders'
        await send_until_ended(self._input, writer, failure)
        self._task = None
        self._end()
        for sender in list(self._senders):
            sender._finish_track()
