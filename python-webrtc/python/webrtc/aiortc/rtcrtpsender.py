#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

import asyncio
import functools
from typing import TYPE_CHECKING

import webrtc
from webrtc.aiortc._native_sources import NativeSource, RelayPump, cancel_pump, native_source
from webrtc.aiortc._sent_media import send_until_ended
from webrtc.aiortc._utils import ORTC_UNSUPPORTED, log_failure
from webrtc.aiortc.rtcrtpreceiver import RemoteStreamTrack, _RtpEndpoint

if TYPE_CHECKING:
    from typing_extensions import Self

    from webrtc.aiortc._utils import NativeMedia
    from webrtc.aiortc.mediastreams import MediaStreamTrack
    from webrtc.aiortc.rtcdtlstransport import RTCDtlsTransport
    from webrtc.aiortc.rtcrtptransceiver import RTCRtpTransceiver


class RTCRtpSender(_RtpEndpoint[webrtc.RTCRtpSender]):
    _native_class = webrtc.RTCRtpSender
    _track: MediaStreamTrack | None
    _native_track: webrtc.MediaStreamTrack | None
    _generator: webrtc.MediaStreamTrackGenerator | None
    _writer: webrtc.WritableStreamDefaultWriter[NativeMedia] | None
    _own_pump: asyncio.Task[None] | None
    _relay_pump: RelayPump | None
    _ever_sent: bool

    def __init__(self, trackOrKind: str | MediaStreamTrack, transport: RTCDtlsTransport) -> None:
        raise NotImplementedError(ORTC_UNSUPPORTED)

    @classmethod
    def _of(cls, native: webrtc.RTCRtpSender, transceiver: RTCRtpTransceiver) -> Self:
        sender = cls.__new__(cls)
        sender._native = native
        sender._transceiver = transceiver

        sender._track = None
        sender._native_track = None
        sender._generator = None
        sender._writer = None

        sender._own_pump = None
        sender._relay_pump = None
        sender._ever_sent = False
        return sender

    @property
    def kind(self) -> str:
        return self._transceiver.kind

    @property
    def track(self) -> MediaStreamTrack | None:
        return self._track

    def replaceTrack(self, track: MediaStreamTrack | None) -> None:
        self._transceiver._pc._join_running_loop()
        self._stop_pump()
        source = native_source(track, self._generator) if track is not None else None
        native_track = source.track if source is not None else None

        if native_track != self._native_track:
            task = asyncio.ensure_future(self._native.replace_track(native_track))
            task.add_done_callback(functools.partial(log_failure, 'RTCRtpSender.replaceTrack'))
        self._use(track, source)

    async def stop(self) -> None:
        self._transceiver._pc._join_running_loop()
        pump = self._stop_pump()
        try:
            if pump is not None:
                await asyncio.gather(pump, return_exceptions=True)
        finally:
            if self._ever_sent:
                self._finish_track()

    def _send_keyframe(self) -> None:
        parameters = self._native.get_parameters()
        options = webrtc.RTCSetParameterOptions([
            webrtc.RTCEncodingOptions(key_frame=True) for _ in parameters.encodings
        ])
        task = asyncio.ensure_future(self._native.set_parameters(parameters, options))
        task.add_done_callback(functools.partial(log_failure, 'RTCRtpSender._send_keyframe'))

    def _use(self, track: MediaStreamTrack | None, source: NativeSource | None) -> None:
        self._track = track
        self._native_track = source.track if source is not None else None
        self._relay_pump = source.relay_pump if source is not None else None

        generator = source.generator if source is not None else None
        if generator is not None and generator is not self._generator:
            self._generator = generator
            self._writer = None

        if self._relay_pump is not None and track is not None:
            self._relay_pump.attach(self)
            track.on('ended', functools.partial(self._on_relayed_track_stopped, track))
        self._start()

    def _start(self) -> None:
        track = self._track
        generator = self._generator
        if track is None or self._own_pump is not None or not self._transceiver._sending():
            return

        self._ever_sent = True
        if self._relay_pump is not None:
            self._relay_pump.start()
        elif generator is not None and not isinstance(track, RemoteStreamTrack):
            if self._writer is None:
                self._writer = generator.writable.get_writer()
            self._own_pump = asyncio.ensure_future(self._run(track, self._writer))

    def _stop_pump(self) -> asyncio.Task[None] | None:
        relay_pump, self._relay_pump = self._relay_pump, None
        if relay_pump is not None:
            if self._native_track is not None:
                self._native_track.stop()
            return relay_pump.detach(self)

        pump = cancel_pump(self._own_pump)
        self._own_pump = None
        return pump

    async def _run(self, track: MediaStreamTrack, writer: webrtc.WritableStreamDefaultWriter[NativeMedia]) -> None:
        await send_until_ended(track, writer, f'RTCRtpSender({self.kind}) stopped sending its track')
        self._own_pump = None
        self._finish_track()

    def _finish_track(self) -> None:
        self._relay_pump = None
        track, self._track = self._track, None
        if track is not None:
            track.stop()

    def _on_relayed_track_stopped(self, track: MediaStreamTrack) -> None:
        if self._track is track:
            _ = self._stop_pump()
            self._track = None


__all__ = ['RTCRtpSender']
