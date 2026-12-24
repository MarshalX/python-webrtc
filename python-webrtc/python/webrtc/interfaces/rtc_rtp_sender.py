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
from typing import TYPE_CHECKING, Union, cast

import webrtc
import wrtc
from webrtc.base import WebRTCObject
from webrtc.enums import MediaType, RTCRtpTransceiverDirection
from webrtc.exceptions import InvalidStateError
from webrtc.models.rtc_stats import RTCStatsReport
from webrtc.models.rtp_parameters import RTCRtpCapabilities, RTCRtpSendParameters
from webrtc.utils import lifetime
from webrtc.utils.events import EventTarget, activity_changes
from webrtc.utils.loops import LoopState, call_native, call_native_batched
from webrtc.utils.operations import later

if TYPE_CHECKING:
    from collections.abc import Sequence

    from typing_extensions import Never

    _Transform = Union[webrtc.RTCRtpScriptTransform, webrtc.RTCRtpSFrameEncryptor, webrtc.RTCRtpSFrameDecryptor]

_DEPENDENCY_DESCRIPTOR = 'https://aomediacodec.github.io/av1-rtp-spec/#dependency-descriptor-rtp-header-extension'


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
        return webrtc.MediaStreamTrack._wrap_optional(self._native_obj.track)

    @property
    def transport(self) -> webrtc.RTCDtlsTransport | None:
        """:obj:`webrtc.RTCDtlsTransport`, optional: The transport the packets go over.

        It's :obj:`None` until there's one.
        See :mdn:`RTCRtpSender/transport`.
        """
        return webrtc.RTCDtlsTransport._wrap_optional(self._native_obj.transport, connection=self._connection)

    @property
    def dtmf(self) -> webrtc.RTCDTMFSender | None:
        """:obj:`webrtc.RTCDTMFSender`, optional: Sends DTMF tones, or is :obj:`None` for a video sender.

        See :mdn:`RTCRtpSender/dtmf`.
        """
        return webrtc.RTCDTMFSender._wrap_optional(self._native_obj.dtmf, connection=self._connection)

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
        native = self._native_obj.transform
        if isinstance(native, wrtc.SFrameTransform):
            return webrtc.RTCRtpSFrameEncryptor._wrap(native, connection=self._connection)
        if isinstance(native, wrtc.RTCRtpScriptTransform):
            return webrtc.RTCRtpScriptTransform._wrap(native, connection=self._connection)
        return None

    @transform.setter
    def transform(self, transform: webrtc.RTCRtpScriptTransform | webrtc.RTCRtpSFrameEncryptor | None) -> None:
        _set_transform(self._native_obj, transform, sframe=webrtc.RTCRtpSFrameEncryptor, connection=self._connection)

    @property
    def _kind(self) -> webrtc.MediaType:
        # the kind of the native object, which the receiver's track has too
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
        # the next task gets new ones, never without a loop
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return parameters
        expire = functools.partial(self._native_obj._expireParameters, parameters.transaction_id)
        LoopState.of(loop).post(expire, after_ready=True)
        return parameters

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
        if self._native_obj._transceiverStopped():
            msg = 'The transceiver of the sender is stopped'
            raise webrtc.InvalidStateError(msg)
        last = self._native_obj._lastParameters()
        if last is None:
            msg = 'get_parameters() must be called before set_parameters()'
            raise webrtc.InvalidStateError(msg)
        options = set_parameter_options.encoding_options if set_parameter_options is not None else None
        _check_unchanged(parameters, RTCRtpSendParameters._from_native(last), options)
        if self._kind == MediaType.video:
            _check_video_ranges(parameters.encodings)
        _check_codec_mime_types(parameters.encodings)

        kind = self._kind
        # a copy (pybind returns one): changed, then set back
        encodings = last.encodings
        for native, encoding in zip(encodings, parameters.encodings):
            _ = encoding._for_kind(kind)._apply(native)
        if options is not None:
            for native, option in zip(encodings, options):
                native.requestKeyFrame = bool(option.key_frame)
        last.encodings = encodings
        last.degradationPreference = parameters.degradation_preference
        await call_native(self._native_obj.setParameters, last)
        self._native_obj._clearParameters()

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

        def replace() -> None:
            native_track = with_track._native_obj if with_track is not None else None
            if self._native_obj._transceiverStopped() or not self._native_obj.replaceTrack(native_track):
                msg = 'The track of a stopped sender can not be replaced'
                raise InvalidStateError(msg)

        connection = wrtc.RTCPeerConnection._connectionOf(self._native_obj)
        if connection is None:
            replace()
            return
        pc = webrtc.RTCPeerConnection._wrap(connection)
        async with pc._operation():
            pc._check_state('replace the track')
            await later()
            replace()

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


def _native_transform(
    transform: webrtc.RTCRtpScriptTransform | webrtc.RTCRtpSFrameEncryptor | webrtc.RTCRtpSFrameDecryptor | None,
    sframe: type[webrtc.RTCRtpSFrameEncryptor | webrtc.RTCRtpSFrameDecryptor],
) -> wrtc._RtpTransform | None:
    """The native transform of the transform attribute of a sender or receiver, whose SFrame transform is given."""
    if transform is None:
        return None
    if not isinstance(transform, (webrtc.RTCRtpScriptTransform, sframe)):
        msg = (
            f'transform must be an RTCRtpScriptTransform, an {sframe.__name__} or None, not {type(transform).__name__}'
        )
        raise TypeError(msg)
    return transform._native_obj


def _target_of(transform: object) -> EventTarget[Never] | None:
    """The event target of a transform: a script transform's transformer, else itself."""
    if isinstance(transform, webrtc.RTCRtpScriptTransform):
        return transform._transformer
    return transform if isinstance(transform, EventTarget) else None


def _set_transform(
    part: wrtc.RTCRtpSender | wrtc.RTCRtpReceiver,
    transform: _Transform | None,
    *,
    sframe: type[webrtc.RTCRtpSFrameEncryptor | webrtc.RTCRtpSFrameDecryptor],
    connection: webrtc.RTCPeerConnection | None,
) -> None:
    """Sets a sender or receiver transform, updating the roots of the old and new one."""
    native = _native_transform(transform, sframe)
    target = _target_of(transform)
    with activity_changes():
        # not the one read before: another thread may have set one meanwhile
        previous = part._setTransform(native)
        # once it's this one's: another connection may have tried to set it too
        if transform is not None and transform._connection is None:
            transform._connection = connection
        replaced = None
        if isinstance(previous, (wrtc.RTCRtpScriptTransform, wrtc.SFrameTransform)):
            replaced = _target_of(lifetime.find(previous))
        for changed in (replaced, target):
            if changed is not None:
                changed._update()
    if isinstance(transform, sframe) and connection is not None:
        _negotiate_dependency_descriptor(connection, part)


def _negotiate_dependency_descriptor(
    connection: webrtc.RTCPeerConnection, part: wrtc.RTCRtpSender | wrtc.RTCRtpReceiver
) -> None:
    """Offers the dependency descriptor: a receiver can't tell key frames by a payload SFrame encrypts."""
    transceiver = _transceiver_of(connection, part)
    if transceiver is None or transceiver.kind != MediaType.video:
        return
    extensions = transceiver.getHeaderExtensionsToNegotiate()
    for extension in extensions:
        if extension.uri == _DEPENDENCY_DESCRIPTOR and extension.direction == RTCRtpTransceiverDirection.stopped:
            extension.direction = RTCRtpTransceiverDirection.sendrecv
    transceiver.setHeaderExtensionsToNegotiate(extensions)


def _transceiver_of(
    connection: webrtc.RTCPeerConnection, part: wrtc.RTCRtpSender | wrtc.RTCRtpReceiver
) -> wrtc.RTCRtpTransceiver | None:
    for transceiver in connection._native_obj.getTransceivers():
        if part in {transceiver.sender, transceiver.receiver}:
            return transceiver
    return None


def _check_unchanged(
    parameters: webrtc.RTCRtpSendParameters,
    returned: webrtc.RTCRtpSendParameters,
    encoding_options: Sequence[webrtc.RTCEncodingOptions] | None,
) -> None:
    """Checks what set_parameters() can't change against the parameters get_parameters() returned last.

    Raises:
        webrtc.InvalidModificationError: If something changed, or ``encoding_options`` isn't empty or one per encoding.
    """
    if parameters.transaction_id != returned.transaction_id:
        msg = "The transaction_id doesn't match the one of the last get_parameters()"
        raise webrtc.InvalidModificationError(msg)
    for name in ('codecs', 'header_extensions', 'rtcp'):
        if getattr(parameters, name) != getattr(returned, name):
            msg = f'{name} of the parameters can not be changed'
            raise webrtc.InvalidModificationError(msg)
    if [e.rid for e in parameters.encodings] != [e.rid for e in returned.encodings]:
        msg = 'The number of encodings and their rid can not be changed'
        raise webrtc.InvalidModificationError(msg)
    if encoding_options is not None and len(encoding_options) not in {0, len(parameters.encodings)}:
        msg = 'encoding_options must have one value per encoding'
        raise webrtc.InvalidModificationError(msg)


def _check_video_ranges(encodings: list[webrtc.RTCRtpEncodingParameters]) -> None:
    """Checks the values of video encodings, before the native WebRTC engine gets them.

    Raises:
        webrtc.InvalidRangeError: If a value is out of range.
    """
    for encoding in encodings:
        if encoding.scale_resolution_down_by is not None and encoding.scale_resolution_down_by < 1:
            msg = 'scale_resolution_down_by must be at least 1'
            raise webrtc.InvalidRangeError(msg)
        if encoding.max_framerate is not None and encoding.max_framerate < 0:
            msg = 'max_framerate must not be negative'
            raise webrtc.InvalidRangeError(msg)


def _check_codec_mime_types(encodings: list[webrtc.RTCRtpEncodingParameters]) -> None:
    """Checks the codecs of the encodings, since one without a valid MIME type matches no negotiated codec.

    Raises:
        webrtc.InvalidModificationError: If a MIME type has no subtype.
    """
    for encoding in encodings:
        if encoding.codec is None:
            continue
        _, _, subtype = encoding.codec.mime_type.partition('/')
        if subtype == '':
            msg = f'{encoding.codec.mime_type!r} is not a valid MIME type of a codec'
            raise webrtc.InvalidModificationError(msg)


def _default_scale_resolution_down_by(encodings: list[webrtc.RTCRtpEncodingParameters]) -> None:
    """Video encodings without scale_resolution_down_by scale by 1, or by descending powers of 2 if none has one."""
    if all(e.scale_resolution_down_by is None for e in encodings):
        for exponent, encoding in enumerate(reversed(encodings)):
            encoding.scale_resolution_down_by = float(2**exponent)
    for encoding in encodings:
        if encoding.scale_resolution_down_by is None:
            encoding.scale_resolution_down_by = 1.0
