#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The sender that encodes and sends the media of a track."""

from __future__ import annotations

import asyncio
import functools
from typing import TYPE_CHECKING, cast

import wrtc
from webrtc.enums import MediaType
from webrtc.exceptions import InvalidModificationError, InvalidRangeError, InvalidStateError
from webrtc.interfaces.media_stream_track import MediaStreamTrack
from webrtc.interfaces.rtc_dtls_transport import RTCDtlsTransport
from webrtc.interfaces.rtc_dtmf_sender import RTCDTMFSender
from webrtc.interfaces.sframe_transform import RTCRtpSFrameEncryptor
from webrtc.interfaces.transform_attachment import set_transform, wrapped_transform
from webrtc.models.rtc_stats_report import RTCStatsReport
from webrtc.models.rtp_parameters import RTCRtpCapabilities, RTCRtpSendParameters
from webrtc.runtime import lifetime
from webrtc.runtime.loops import LoopState
from webrtc.runtime.native_calls import call_native, call_native_batched
from webrtc.runtime.native_object import WebRTCObject
from webrtc.runtime.operations import later

if TYPE_CHECKING:
    from collections.abc import Sequence

    import webrtc


class RTCRtpSender(WebRTCObject[wrtc.RTCRtpSender]):
    """Encodes the media of a track and sends it to the remote peer, and controls how it's sent.

    Each :obj:`webrtc.RTCRtpTransceiver` of an :obj:`webrtc.RTCPeerConnection` has one.

    See :mdn:`RTCRtpSender`.
    """

    __slots__ = ()

    _class = wrtc.RTCRtpSender

    @property
    def track(self) -> webrtc.MediaStreamTrack | None:
        """:obj:`webrtc.MediaStreamTrack`, optional: The track being sent, or :obj:`None` if nothing is.

        Change it with :meth:`replace_track`.

        See :mdn:`RTCRtpSender/track`.
        """
        return MediaStreamTrack._wrap_optional(self._native_obj.track)

    @property
    def transport(self) -> webrtc.RTCDtlsTransport | None:
        """:obj:`webrtc.RTCDtlsTransport`, optional: The transport the packets go over.

        It's :obj:`None` until there's one.
        See :mdn:`RTCRtpSender/transport`.
        """
        return RTCDtlsTransport._wrap_optional(self._native_obj.transport, connection=self._connection)

    @property
    def dtmf(self) -> webrtc.RTCDTMFSender | None:
        """:obj:`webrtc.RTCDTMFSender`, optional: Sends DTMF tones, or is :obj:`None` for a video sender.

        See :mdn:`RTCRtpSender/dtmf`.
        """
        return RTCDTMFSender._wrap_optional(self._native_obj.dtmf, connection=self._connection)

    @property
    def transform(self) -> webrtc.RTCRtpScriptTransform | webrtc.RTCRtpSFrameEncryptor | None:
        """:obj:`webrtc.RTCRtpScriptTransform` or :obj:`webrtc.RTCRtpSFrameEncryptor`, optional: The frame transform.

        It changes the encoded frames before they're sent. With :obj:`None`, frames are sent as encoded.
        A transform serves one sender or receiver for its lifetime, so once attached it can't be set elsewhere.
        Setting the first transform on a video sender that is already sending restarts its encoder (a short glitch and
        a key frame); set it before negotiation to avoid that.

        See :mdn:`RTCRtpSender/transform`.

        Raises:
            TypeError: If the value set isn't a transform of a sender.
            webrtc.InvalidStateError: If the transform set had a sender or receiver.
        """
        return wrapped_transform(self._native_obj, sframe=RTCRtpSFrameEncryptor, connection=self._connection)

    @transform.setter
    def transform(self, transform: webrtc.RTCRtpScriptTransform | webrtc.RTCRtpSFrameEncryptor | None) -> None:
        set_transform(self._native_obj, transform, sframe=RTCRtpSFrameEncryptor, connection=self._connection)

    @property
    def _kind(self) -> webrtc.MediaType:
        return self._native_obj.kind

    def get_parameters(self) -> webrtc.RTCRtpSendParameters:
        """Returns the parameters the sender sends with.

        To change them, modify the result and pass it to :meth:`set_parameters`, which takes the last ones returned
        until it succeeds. A later task of the event loop gets new ones. Video encodings without
        ``scale_resolution_down_by`` get the effective value filled in.

        See :mdn:`RTCRtpSender/getParameters`.

        Returns:
            :obj:`webrtc.RTCRtpSendParameters`: The parameters, with a new ``transaction_id``.
        """
        parameters = RTCRtpSendParameters._from_native(self._native_obj.getParameters())
        if self._kind == MediaType.video:
            _default_scale_resolution_down_by(parameters.encodings)
        self._expire_parameters_after_this_task(parameters.transaction_id)
        return parameters

    def _expire_parameters_after_this_task(self, transaction_id: str) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        expire = functools.partial(self._native_obj._expireParameters, transaction_id)
        LoopState.of(loop).post(expire, after_ready=True)

    async def set_parameters(
        self,
        parameters: webrtc.RTCRtpSendParameters,
        set_parameter_options: webrtc.RTCSetParameterOptions | None = None,
    ) -> None:
        """Changes the encodings and the degradation preference the sender sends with.

        See :mdn:`RTCRtpSender/setParameters`.

        Args:
            parameters (:obj:`webrtc.RTCRtpSendParameters`): The parameters :meth:`get_parameters` returned last,
                with the changes made.
            set_parameter_options (:obj:`webrtc.RTCSetParameterOptions`, optional): How to change the encodings,
                like sending a key frame right away.

        Raises:
            webrtc.InvalidStateError: If :meth:`get_parameters` wasn't called since parameters were last set, or the
                transceiver of the sender is stopped.
            webrtc.InvalidModificationError: If the ``transaction_id``, the codecs, the header extensions,
                the RTCP parameters, the number of encodings or their ``rid`` changed, the codec of an encoding
                isn't negotiated, or ``encoding_options`` isn't empty or one per encoding.
            webrtc.InvalidRangeError: If a value is out of range, like ``scale_resolution_down_by`` below 1.
            TypeError: If ``max_bitrate`` isn't an unsigned 32-bit integer, or a video value isn't a finite number.
        """
        kind = self._kind
        last = self._last_parameters()
        encoding_options = _encoding_options(set_parameter_options)

        _check_unchanged(parameters, RTCRtpSendParameters._from_native(last))
        _check_one_per_encoding(encoding_options, parameters.encodings)
        if kind == MediaType.video:
            _check_video_ranges(parameters.encodings)
        _check_codec_mime_types(parameters.encodings)

        _apply_parameters(parameters, last, kind)
        _apply_encoding_options(encoding_options, last)
        await call_native(self._native_obj.setParameters, last)
        self._native_obj._clearParameters()

    def _last_parameters(self) -> wrtc.RtpParameters:
        if self._native_obj._transceiverStopped():
            msg = 'The transceiver of the sender is stopped'
            raise InvalidStateError(msg)

        last = self._native_obj._lastParameters()
        if last is None:
            msg = 'get_parameters() must be called before set_parameters()'
            raise InvalidStateError(msg)
        return last

    async def replace_track(self, with_track: webrtc.MediaStreamTrack | None) -> None:
        """Replaces the track the sender sends, without renegotiating.

        It runs in the operations chain of the connection, after the operations queued before it (like setting a
        description), and never before the calling code continues.

        See :mdn:`RTCRtpSender/replaceTrack`.

        Args:
            with_track (:obj:`webrtc.MediaStreamTrack`, optional): The new track of the same kind, or :obj:`None`
                to stop sending.

        Raises:
            TypeError: If the track is of another kind.
            webrtc.InvalidStateError: If the transceiver of the sender is stopped, or the connection is closed.
        """
        if with_track is not None and with_track.kind != self._kind:
            msg = f'a {with_track.kind} track can not replace the track of a {self._kind} sender'
            raise TypeError(msg)

        connection = self._owning_connection()
        if connection is None:
            self._replace_track_now(with_track)
            return

        async with connection._operation():
            connection._check_state('replace the track')
            await later()
            self._replace_track_now(with_track)

    def _owning_connection(self) -> webrtc.RTCPeerConnection | None:
        native_connection = wrtc.RTCPeerConnection._connectionOf(self._native_obj)
        if native_connection is None:
            return None
        return cast('webrtc.RTCPeerConnection', lifetime.wrapper_of(native_connection))

    def _replace_track_now(self, track: webrtc.MediaStreamTrack | None) -> None:
        native_track = track._native_obj if track is not None else None
        if self._native_obj._transceiverStopped() or not self._native_obj.replaceTrack(native_track):
            msg = 'The track of a stopped sender can not be replaced'
            raise InvalidStateError(msg)

    def set_streams(self, *streams: webrtc.MediaStream) -> None:
        """Sets the streams the remote peer puts the track of the sender in, from the next negotiation.

        Repeated streams count once.

        See :mdn:`RTCRtpSender/setStreams`.

        Args:
            *streams (:obj:`webrtc.MediaStream`): The streams. Pass none to put the track in no stream.
        """
        ids: list[str] = []
        for stream in streams:
            if stream.id not in ids:
                ids.append(stream.id)
        self._native_obj.setStreams(ids)

    @staticmethod
    def get_capabilities(kind: webrtc.MediaType | webrtc.MediaTypeValue) -> webrtc.RTCRtpCapabilities | None:
        """Returns the codecs and header extensions senders of a kind support.

        See :mdn:`RTCRtpSender/getCapabilities_static`.

        Args:
            kind (:obj:`webrtc.MediaType`): Audio or video.

        Returns:
            :obj:`webrtc.RTCRtpCapabilities`, optional: The capabilities, or :obj:`None` for another kind.
        """
        return RTCRtpCapabilities._supported(wrtc.RTCRtpSender, kind)

    async def get_stats(self) -> webrtc.RTCStatsReport:
        """Collects the stats of the sender and of the objects they refer to.

        Calls in the same loop iteration, like those one :func:`asyncio.gather` starts, share one collection.

        See :mdn:`RTCRtpSender/getStats`.

        Returns:
            :obj:`webrtc.RTCStatsReport`: The stats.

        Raises:
            webrtc.InvalidStateError: If the connection is closed.
        """
        report = await call_native_batched(
            self, self._native_obj.getStats, lambda json: RTCStatsReport._from_native(cast('str', json))
        )
        return report._copy()

    #: Alias for :attr:`get_stats`
    getStats = get_stats
    #: Alias for :attr:`get_parameters`
    getParameters = get_parameters
    #: Alias for :attr:`set_parameters`
    setParameters = set_parameters
    #: Alias for :attr:`replace_track`
    replaceTrack = replace_track
    #: Alias for :attr:`set_streams`
    setStreams = set_streams
    #: Alias for :attr:`get_capabilities`
    getCapabilities = get_capabilities


def _encoding_options(options: webrtc.RTCSetParameterOptions | None) -> Sequence[webrtc.RTCEncodingOptions]:
    if options is None or options.encoding_options is None:
        return ()
    return options.encoding_options


def _check_unchanged(parameters: webrtc.RTCRtpSendParameters, returned: webrtc.RTCRtpSendParameters) -> None:
    if parameters.transaction_id != returned.transaction_id:
        msg = "The transaction_id doesn't match the one of the last get_parameters()"
        raise InvalidModificationError(msg)
    for name in ('codecs', 'header_extensions', 'rtcp'):
        if getattr(parameters, name) != getattr(returned, name):
            msg = f'{name} of the parameters can not be changed'
            raise InvalidModificationError(msg)
    if [e.rid for e in parameters.encodings] != [e.rid for e in returned.encodings]:
        msg = 'The number of encodings and their rid can not be changed'
        raise InvalidModificationError(msg)


def _check_one_per_encoding(
    encoding_options: Sequence[webrtc.RTCEncodingOptions], encodings: list[webrtc.RTCRtpEncodingParameters]
) -> None:
    if len(encoding_options) not in {0, len(encodings)}:
        msg = 'encoding_options must have one value per encoding'
        raise InvalidModificationError(msg)


def _check_video_ranges(encodings: list[webrtc.RTCRtpEncodingParameters]) -> None:
    for encoding in encodings:
        if encoding.scale_resolution_down_by is not None and encoding.scale_resolution_down_by < 1:
            msg = 'scale_resolution_down_by must be at least 1'
            raise InvalidRangeError(msg)
        if encoding.max_framerate is not None and encoding.max_framerate < 0:
            msg = 'max_framerate must not be negative'
            raise InvalidRangeError(msg)


def _check_codec_mime_types(encodings: list[webrtc.RTCRtpEncodingParameters]) -> None:
    for encoding in encodings:
        if encoding.codec is None:
            continue
        _, _, subtype = encoding.codec.mime_type.partition('/')
        if subtype == '':
            msg = f'{encoding.codec.mime_type!r} is not a valid MIME type of a codec'
            raise InvalidModificationError(msg)


def _apply_parameters(
    parameters: webrtc.RTCRtpSendParameters, last: wrtc.RtpParameters, kind: webrtc.MediaType
) -> None:
    for native, encoding in zip(last.encodings, parameters.encodings):
        _ = encoding._for_kind(kind)._apply(native)
    last.degradationPreference = parameters.degradation_preference


def _apply_encoding_options(encoding_options: Sequence[webrtc.RTCEncodingOptions], last: wrtc.RtpParameters) -> None:
    for native, option in zip(last.encodings, encoding_options):
        native.requestKeyFrame = bool(option.key_frame)


def _default_scale_resolution_down_by(encodings: list[webrtc.RTCRtpEncodingParameters]) -> None:
    none_is_scaled = all(encoding.scale_resolution_down_by is None for encoding in encodings)
    if none_is_scaled:
        for exponent, encoding in enumerate(reversed(encodings)):
            encoding.scale_resolution_down_by = float(2**exponent)
        return

    for encoding in encodings:
        if encoding.scale_resolution_down_by is None:
            encoding.scale_resolution_down_by = 1.0
