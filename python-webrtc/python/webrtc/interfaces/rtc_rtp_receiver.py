#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The receiver that receives and decodes remote media."""

from __future__ import annotations

import asyncio
import math
from typing import TYPE_CHECKING, NamedTuple, cast

from typing_extensions import override

import wrtc
from webrtc.exceptions import InvalidRangeError
from webrtc.interfaces.media_stream_track import MediaStreamTrack
from webrtc.interfaces.rtc_dtls_transport import RTCDtlsTransport
from webrtc.interfaces.sframe_transform import RTCRtpSFrameDecryptor
from webrtc.interfaces.transform_attachment import set_transform, wrapped_transform
from webrtc.models.native_rtp_source import NativeRtpSource
from webrtc.models.rtc_stats_report import RTCStatsReport
from webrtc.models.rtp_parameters import RTCRtpCapabilities, RTCRtpReceiveParameters
from webrtc.models.rtp_source import RTCRtpContributingSource, RTCRtpSynchronizationSource
from webrtc.runtime.native_calls import call_native_batched
from webrtc.runtime.native_object import WebRTCObject

if TYPE_CHECKING:
    import webrtc

_MAX_JITTER_BUFFER_TARGET_MS = 4000


class _CachedSources(NamedTuple):
    loop: asyncio.AbstractEventLoop
    sources: list[NativeRtpSource]


class RTCRtpReceiver(WebRTCObject[wrtc.RTCRtpReceiver]):
    """Receives and decodes remote media into a :obj:`webrtc.MediaStreamTrack`.

    Each :obj:`webrtc.RTCRtpTransceiver` of an :obj:`webrtc.RTCPeerConnection` has one.

    See :mdn:`RTCRtpReceiver`.
    """

    __slots__ = ('_cached_sources',)

    _class = wrtc.RTCRtpReceiver
    _cached_sources: _CachedSources | None

    @override
    def _init_native(self, native_obj: wrtc.RTCRtpReceiver | None) -> None:
        super()._init_native(native_obj)
        self._cached_sources = None

    def _read_sources(self) -> list[NativeRtpSource]:
        return [NativeRtpSource._make(source) for source in self._native_obj._getSources()]

    def _sources_of_this_loop_iteration(self) -> list[NativeRtpSource]:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return self._read_sources()

        cached = self._cached_sources
        if cached is not None and cached.loop is loop:
            return cached.sources

        sources = self._read_sources()
        self._cached_sources = _CachedSources(loop, sources)
        _ = loop.call_soon(self._forget_sources)

        return sources

    def _forget_sources(self) -> None:
        self._cached_sources = None

    def _sources(self, *, synchronization: bool) -> list[NativeRtpSource]:
        sources = self._sources_of_this_loop_iteration()
        return [source for source in sources if source.is_synchronization == synchronization]

    @property
    def track(self) -> webrtc.MediaStreamTrack:
        """:obj:`webrtc.MediaStreamTrack`: The track the received media plays on. It exists from the start.

        See :mdn:`RTCRtpReceiver/track`.
        """
        return MediaStreamTrack._wrap(self._native_obj.track, connection=self._connection)

    @property
    def transport(self) -> webrtc.RTCDtlsTransport | None:
        """:obj:`webrtc.RTCDtlsTransport`, optional: The transport the packets come over.

        It's :obj:`None` until there's one.
        See :mdn:`RTCRtpReceiver/transport`.
        """
        return RTCDtlsTransport._wrap_optional(self._native_obj.transport, connection=self._connection)

    @property
    def transform(self) -> webrtc.RTCRtpScriptTransform | webrtc.RTCRtpSFrameDecryptor | None:
        """:obj:`webrtc.RTCRtpScriptTransform` or :obj:`webrtc.RTCRtpSFrameDecryptor`, optional: The frame transform.

        It changes the encoded frames before they're decoded. With :obj:`None`, frames are decoded as received.
        A transform serves one sender or receiver for its lifetime, so once attached it can't be set elsewhere.

        See :mdn:`RTCRtpReceiver/transform`.

        Raises:
            TypeError: If the value set isn't a transform of a receiver.
            webrtc.InvalidStateError: If the transform set had a sender or receiver.
        """
        return wrapped_transform(self._native_obj, sframe=RTCRtpSFrameDecryptor, connection=self._connection)

    @transform.setter
    def transform(self, transform: webrtc.RTCRtpScriptTransform | webrtc.RTCRtpSFrameDecryptor | None) -> None:
        set_transform(self._native_obj, transform, sframe=RTCRtpSFrameDecryptor, connection=self._connection)

    @property
    def jitter_buffer_target(self) -> float | None:
        """:obj:`float`, optional: The target delay of the jitter buffer in milliseconds, from 0 to 4000.

        A higher value adds latency for smoother playback. :obj:`None` leaves it to the receiver.

        See :mdn:`RTCRtpReceiver/jitterBufferTarget`.

        Raises:
            TypeError: If the value set is NaN or infinite.
            webrtc.InvalidRangeError: If the value set is outside 0 to 4000.
        """
        return self._native_obj.jitterBufferTarget

    @jitter_buffer_target.setter
    def jitter_buffer_target(self, value: float | None) -> None:
        if value is not None and not math.isfinite(value):
            msg = f'jitter_buffer_target must be a finite number, not {value}'
            raise TypeError(msg)
        if value is not None and not 0 <= value <= _MAX_JITTER_BUFFER_TARGET_MS:
            msg = f'jitter_buffer_target must be from 0 to {_MAX_JITTER_BUFFER_TARGET_MS} milliseconds, not {value}'
            raise InvalidRangeError(msg)
        self._native_obj.jitterBufferTarget = value

    def get_parameters(self) -> webrtc.RTCRtpReceiveParameters:
        """Returns the parameters the receiver receives with.

        See :mdn:`RTCRtpReceiver/getParameters`.

        Returns:
            :obj:`webrtc.RTCRtpReceiveParameters`: The parameters.
        """
        return RTCRtpReceiveParameters._from_native(self._native_obj.getParameters())

    @staticmethod
    def get_capabilities(kind: webrtc.MediaType | webrtc.MediaTypeValue) -> webrtc.RTCRtpCapabilities | None:
        """Returns the codecs and header extensions receivers of a kind support.

        See :mdn:`RTCRtpReceiver/getCapabilities_static`.

        Args:
            kind (:obj:`webrtc.MediaType`): Audio or video.

        Returns:
            :obj:`webrtc.RTCRtpCapabilities`, optional: The capabilities, or :obj:`None` for another kind.
        """
        return RTCRtpCapabilities._supported(wrtc.RTCRtpReceiver, kind)

    async def get_stats(self) -> webrtc.RTCStatsReport:
        """Collects the stats of the receiver and of the objects they refer to.

        Calls in the same loop iteration, like those one :func:`asyncio.gather` starts, share one collection.

        See :mdn:`RTCRtpReceiver/getStats`.

        Returns:
            :obj:`webrtc.RTCStatsReport`: The stats.

        Raises:
            webrtc.InvalidStateError: If the connection is closed.
        """
        report = await call_native_batched(
            self, self._native_obj.getStats, lambda json: RTCStatsReport._from_native(cast('str', json), [self])
        )
        return report._copy()

    def get_synchronization_sources(self) -> list[webrtc.RTCRtpSynchronizationSource]:
        """Returns the synchronization sources (SSRCs) of the media received in the last 10 seconds.

        Calls in the same loop iteration, of this method and :meth:`get_contributing_sources`, see the same sources.

        See :mdn:`RTCRtpReceiver/getSynchronizationSources`.

        Returns:
            :obj:`list` of :obj:`webrtc.RTCRtpSynchronizationSource`: The sources, the most recent first.
        """
        return [RTCRtpSynchronizationSource._from_native(source) for source in self._sources(synchronization=True)]

    def get_contributing_sources(self) -> list[webrtc.RTCRtpContributingSource]:
        """Returns the contributing sources (CSRCs) of the media received in the last 10 seconds.

        These are the original streams a mixer, like a conference server, combined into the received one.
        Calls in the same loop iteration, of this method and :meth:`get_synchronization_sources`, see the same sources.

        See :mdn:`RTCRtpReceiver/getContributingSources`.

        Returns:
            :obj:`list` of :obj:`webrtc.RTCRtpContributingSource`: The sources, the most recent first.
        """
        return [RTCRtpContributingSource._from_native(source) for source in self._sources(synchronization=False)]

    #: Alias for :attr:`get_stats`
    getStats = get_stats
    #: Alias for :attr:`get_synchronization_sources`
    getSynchronizationSources = get_synchronization_sources
    #: Alias for :attr:`get_contributing_sources`
    getContributingSources = get_contributing_sources
    #: Alias for :attr:`jitter_buffer_target`
    jitterBufferTarget = jitter_buffer_target
    #: Alias for :attr:`get_parameters`
    getParameters = get_parameters
    #: Alias for :attr:`get_capabilities`
    getCapabilities = get_capabilities
