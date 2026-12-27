#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

import asyncio
import collections
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Generic, TypeVar

from typing_extensions import override

import webrtc
from webrtc.aiortc._fmtp import fmtp_parameters
from webrtc.aiortc._received_media import AvAudioConverter, AvVideoConverter, decoder_output
from webrtc.aiortc._utils import KINDS, ORTC_UNSUPPORTED, datetime_of, handed_over, is_running_here
from webrtc.aiortc.mediastreams import MediaStreamError, MediaStreamTrack
from webrtc.aiortc.rtcrtpparameters import (
    RTCRtpCapabilities,
    RTCRtpCodecCapability,
    RTCRtpHeaderExtensionCapability,
)

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Callable

    from av.frame import Frame
    from typing_extensions import Self

    from webrtc.aiortc._utils import NativeMedia
    from webrtc.aiortc.rtcdtlstransport import RTCDtlsTransport
    from webrtc.aiortc.rtcrtptransceiver import RTCRtpTransceiver
    from webrtc.aiortc.stats import RTCStatsReport

_ONE_SECOND_OF_VIDEO = 30
_ONE_SECOND_OF_AUDIO = 100
_ONLY_THE_LATEST = 1
_NativeEndpoint = TypeVar('_NativeEndpoint', webrtc.RTCRtpSender, webrtc.RTCRtpReceiver)


@dataclass
class RTCRtpContributingSource:
    timestamp: dt.datetime
    source: int


@dataclass
class RTCRtpSynchronizationSource:
    timestamp: dt.datetime
    source: int


class RemoteStreamTrack(MediaStreamTrack):
    _native: webrtc.MediaStreamTrack
    _receiver: RTCRtpReceiver | None

    def __init__(self, kind: str, id: str | None = None) -> None:
        super().__init__()
        self.kind = kind
        if id is not None:
            self._id = id
        self._buffered = True

        self._processor: webrtc.MediaStreamTrackProcessor | None = None
        self._reader: webrtc.ReadableStreamDefaultReader[NativeMedia] | None = None
        self._reader_loop: asyncio.AbstractEventLoop | None = None
        self._waiting_reads = 0
        self._times_disabled = 0
        self._discarded = 0

        self._converter: AvVideoConverter | AvAudioConverter | None = None
        self._frames: collections.deque[Frame] = collections.deque()
        self._frame_queue: _DrainableFrameQueue | None = None

    @classmethod
    def _of(cls, native: webrtc.MediaStreamTrack, receiver: RTCRtpReceiver | None, id: str | None = None) -> Self:
        track = cls(str(native.kind), id)
        track._native = native
        track._receiver = receiver
        return track

    def _clone(self, *, buffered: bool) -> RemoteStreamTrack:
        clone = RemoteStreamTrack._of(self._native.clone(), self._receiver)
        clone._buffered = buffered
        return clone

    @override
    async def recv(self) -> Frame:
        if self.readyState != 'live':
            raise MediaStreamError
        while len(self._frames) == 0:
            reader = self._reader if self._reader is not None else self._open_reader()
            times_disabled_before = self._times_disabled
            media = await self._read_media(reader)
            if media is None or self._converter is None:
                disabled_while_reading = self._times_disabled != times_disabled_before
                if disabled_while_reading and self.readyState == 'live':
                    continue
                self.stop()
                raise MediaStreamError
            self._frames.extend(self._convert(self._converter, media))
        return self._frames.popleft()

    @override
    def stop(self) -> None:
        try:
            super().stop()
        finally:
            self._native.stop()
            self._on_reader_loop(self._release_reader)

    @property
    def _queue(self) -> _DrainableFrameQueue:
        if self._frame_queue is None:
            self._frame_queue = _DrainableFrameQueue(self)
        return self._frame_queue

    def _open_reader(self) -> webrtc.ReadableStreamDefaultReader[NativeMedia]:
        init = webrtc.MediaStreamTrackProcessorInit(self._native, self._buffer_size())
        self._processor = webrtc.MediaStreamTrackProcessor(init)
        self._reader = self._processor.readable.get_reader()
        self._reader_loop = asyncio.get_running_loop()
        self._discarded = 0
        if self._converter is None:
            self._converter = self._new_converter()
        return self._reader

    def _buffer_size(self) -> int:
        if not self._buffered:
            return _ONLY_THE_LATEST
        return _ONE_SECOND_OF_VIDEO if self.kind == 'video' else _ONE_SECOND_OF_AUDIO

    def _new_converter(self) -> AvVideoConverter | AvAudioConverter:
        if self.kind == 'video':
            return AvVideoConverter()
        output = decoder_output(self._receiver._native if self._receiver is not None else None)
        return AvAudioConverter(output.layout, output.rate)

    def _disable(self) -> None:
        self._on_reader_loop(self._interrupt_reader)

    def _interrupt_reader(self) -> None:
        self._times_disabled += 1
        self._release_reader()

    def _on_reader_loop(self, callback: Callable[[], None]) -> None:
        loop = self._reader_loop
        if loop is None or is_running_here(loop) or not handed_over(loop, callback):
            callback()

    def _release_reader(self) -> None:
        if self._reader is not None and self._processor is not None and self._reader_loop is not None:
            if self._reader_loop.is_closed():
                self._processor._native_obj.cancel()
            else:
                _ = asyncio.gather(self._reader.cancel(), return_exceptions=True)
            self._reader = None
            self._reader_loop = None
            self._processor = None

        self._frames.clear()
        if isinstance(self._converter, AvAudioConverter):
            self._converter.drop_partial()

    async def _read_media(self, reader: webrtc.ReadableStreamDefaultReader[NativeMedia]) -> NativeMedia | None:
        read = reader.read()
        self._reader_loop = asyncio.get_running_loop()
        self._waiting_reads += 1
        try:
            return (await read).value
        except asyncio.CancelledError:
            self._keep_media_already_read(read)
            raise
        finally:
            self._waiting_reads -= 1

    def _keep_media_already_read(self, read: asyncio.Future[webrtc.ReadableStreamReadResult[NativeMedia]]) -> None:
        if not read.done() or read.cancelled() or read.exception() is not None:
            return

        media = read.result().value
        if media is not None and self._converter is not None:
            self._frames.extend(self._convert(self._converter, media))

    def _convert(self, converter: AvVideoConverter | AvAudioConverter, media: NativeMedia) -> list[Frame]:
        if isinstance(converter, AvAudioConverter) and isinstance(media, webrtc.AudioData):
            discarded = media._discarded_before
            if discarded != self._discarded:
                self._discarded = discarded
                converter.drop_partial()
        return converter.convert(media)

    def _count_of_frames_ready_now(self) -> int:
        processor = self._processor
        converter = self._converter
        next_media_is_awaited = self._waiting_reads > 0
        if processor is not None and converter is not None and not next_media_is_awaited:
            media = processor._take()
            while media is not None:
                self._frames.extend(self._convert(converter, media))
                media = processor._take()
        return len(self._frames)


class _DrainableFrameQueue(asyncio.Queue['Frame']):
    def __init__(self, track: RemoteStreamTrack) -> None:
        super().__init__()
        self._track = track

    @override
    def qsize(self) -> int:
        return self._track._count_of_frames_ready_now()

    @override
    def empty(self) -> bool:
        return self.qsize() == 0

    @override
    def get_nowait(self) -> Frame:
        if self.empty():
            raise asyncio.QueueEmpty
        return self._track._frames.popleft()

    @override
    def task_done(self) -> None:
        pass


class _RtpEndpoint(Generic[_NativeEndpoint]):
    _native: _NativeEndpoint
    _native_class: ClassVar[type[webrtc.RTCRtpSender | webrtc.RTCRtpReceiver]]
    _transceiver: RTCRtpTransceiver

    @property
    def transport(self) -> RTCDtlsTransport | None:
        native = self._native.transport
        return self._transceiver._pc._dtls_transport(native) if native is not None else None

    @classmethod
    def getCapabilities(cls, kind: str) -> RTCRtpCapabilities:
        if kind not in KINDS:
            msg = f'cannot get capabilities for unknown media {kind}'
            raise ValueError(msg)
        native = cls._native_class.get_capabilities(webrtc.MediaType(kind))
        if native is None:
            return RTCRtpCapabilities()

        codecs = [
            RTCRtpCodecCapability(c.mime_type, c.clock_rate, c.channels, fmtp_parameters(c.sdp_fmtp_line))
            for c in native.codecs
        ]
        extensions = [RTCRtpHeaderExtensionCapability(e.uri) for e in native.header_extensions]
        return RTCRtpCapabilities(codecs=codecs, headerExtensions=extensions)

    async def getStats(self) -> RTCStatsReport:
        return self._transceiver._pc._stats(await self._native.get_stats())


class RTCRtpReceiver(_RtpEndpoint[webrtc.RTCRtpReceiver]):
    _native_class = webrtc.RTCRtpReceiver
    _track: RemoteStreamTrack | None
    _receiving: bool

    def __init__(self, kind: str, transport: RTCDtlsTransport) -> None:
        raise NotImplementedError(ORTC_UNSUPPORTED)

    @classmethod
    def _of(cls, native: webrtc.RTCRtpReceiver, transceiver: RTCRtpTransceiver) -> Self:
        receiver = cls.__new__(cls)
        receiver._native = native
        receiver._transceiver = transceiver
        receiver._track = None
        receiver._receiving = True
        return receiver

    @property
    def track(self) -> RemoteStreamTrack | None:
        return self._track

    @property
    def _enabled(self) -> bool:
        return self._receiving

    @_enabled.setter
    def _enabled(self, enabled: bool) -> None:
        if not enabled and self._track is not None:
            self._track._disable()
        self._receiving = enabled

    def getSynchronizationSources(self) -> list[RTCRtpSynchronizationSource]:
        sources = self._native.get_synchronization_sources()
        return [RTCRtpSynchronizationSource(datetime_of(s.timestamp), s.source) for s in sources]

    async def stop(self) -> None:
        self._transceiver._pc._join_running_loop()
        if self._track is not None:
            self._track.stop()


__all__ = ['RTCRtpContributingSource', 'RTCRtpReceiver', 'RTCRtpSynchronizationSource', 'RemoteStreamTrack']
