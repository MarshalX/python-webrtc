#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Encoded video and audio frames an :obj:`webrtc.RTCRtpScriptTransformer` reads and writes, with their metadata."""

from __future__ import annotations

import copy
import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Generic, TypeVar

from typing_extensions import override

from webrtc.enums import EncodedVideoChunkType
from webrtc.exceptions import DataCloneError
from webrtc.utils.dictionary import Dictionary
from webrtc.utils.names import Alias, alias

if TYPE_CHECKING:
    from typing_extensions import Buffer, Self

    import wrtc


@dataclass
class RTCEncodedFrameMetadata(Dictionary):
    """The metadata shared by encoded video and audio frames. A member the frame lacks is :obj:`None`.

    Args:
        synchronization_source (:obj:`int`, optional): The SSRC of the RTP stream the frame belongs to.
        payload_type (:obj:`int`, optional): The RTP payload type of the frame.
        contributing_sources (:obj:`list` of :obj:`int`, optional): The CSRCs of the frame.
        rtp_timestamp (:obj:`int`, optional): The RTP timestamp of the frame.
        receive_time (:obj:`float`, optional): For a received frame, when its first packet arrived, in
            milliseconds since the Unix epoch.
        capture_time (:obj:`float`, optional): When the frame was captured, in milliseconds since the Unix epoch.
            A received frame uses the clock of the remote peer.
        sender_capture_time_offset (:obj:`float`, optional): For a received frame, the offset between the clock of
            the capturing system and that of the sender, in milliseconds.
        mime_type (:obj:`str`, optional): The codec of the frame, such as ``'video/VP8'``.
    """

    synchronization_source: int | None = None
    payload_type: int | None = None
    contributing_sources: list[int] | None = None
    rtp_timestamp: int | None = None
    receive_time: float | None = None
    capture_time: float | None = None
    sender_capture_time_offset: float | None = None
    mime_type: str | None = None

    #: Alias for :attr:`synchronization_source`
    synchronizationSource: ClassVar[Alias[int | None]] = alias('synchronization_source')
    #: Alias for :attr:`payload_type`
    payloadType: ClassVar[Alias[int | None]] = alias('payload_type')
    #: Alias for :attr:`contributing_sources`
    contributingSources: ClassVar[Alias[list[int] | None]] = alias('contributing_sources')
    #: Alias for :attr:`rtp_timestamp`
    rtpTimestamp: ClassVar[Alias[int | None]] = alias('rtp_timestamp')
    #: Alias for :attr:`receive_time`
    receiveTime: ClassVar[Alias[float | None]] = alias('receive_time')
    #: Alias for :attr:`capture_time`
    captureTime: ClassVar[Alias[float | None]] = alias('capture_time')
    #: Alias for :attr:`sender_capture_time_offset`
    senderCaptureTimeOffset: ClassVar[Alias[float | None]] = alias('sender_capture_time_offset')
    #: Alias for :attr:`mime_type`
    mimeType: ClassVar[Alias[str | None]] = alias('mime_type')


@dataclass
class RTCEncodedVideoFrameMetadata(RTCEncodedFrameMetadata):
    """The metadata of an :obj:`RTCEncodedVideoFrame`. It adds to the members of :obj:`RTCEncodedFrameMetadata`.

    See :mdn:`RTCEncodedVideoFrame/getMetadata`.

    Args:
        frame_id (:obj:`int`, optional): The identifier of the frame, which ``dependencies`` of later frames
            refer to.
        dependencies (:obj:`list` of :obj:`int`, optional): The ``frame_id`` values of the frames this one
            depends on.
        width (:obj:`int`, optional): The width of the frame, in pixels.
        height (:obj:`int`, optional): The height of the frame, in pixels.
        spatial_index (:obj:`int`, optional): The spatial layer of the frame.
        temporal_index (:obj:`int`, optional): The temporal layer of the frame.
        timestamp (:obj:`int`, optional): The presentation timestamp of the frame, in microseconds.
    """

    frame_id: int | None = None
    dependencies: list[int] | None = None
    width: int | None = None
    height: int | None = None
    spatial_index: int | None = None
    temporal_index: int | None = None
    timestamp: int | None = None

    #: Alias for :attr:`frame_id`
    frameId: ClassVar[Alias[int | None]] = alias('frame_id')
    #: Alias for :attr:`spatial_index`
    spatialIndex: ClassVar[Alias[int | None]] = alias('spatial_index')
    #: Alias for :attr:`temporal_index`
    temporalIndex: ClassVar[Alias[int | None]] = alias('temporal_index')


@dataclass
class RTCEncodedAudioFrameMetadata(RTCEncodedFrameMetadata):
    """The metadata of an :obj:`RTCEncodedAudioFrame`. It adds to the members of :obj:`RTCEncodedFrameMetadata`.

    See :mdn:`RTCEncodedAudioFrame/getMetadata`.

    Args:
        sequence_number (:obj:`int`, optional): The RTP sequence number of a received frame.
        audio_level (:obj:`float`, optional): The audio level of the frame, from 0 (silence) to 1 (0 dBov).
    """

    sequence_number: int | None = None
    audio_level: float | None = None

    #: Alias for :attr:`sequence_number`
    sequenceNumber: ClassVar[Alias[int | None]] = alias('sequence_number')
    #: Alias for :attr:`audio_level`
    audioLevel: ClassVar[Alias[float | None]] = alias('audio_level')


@dataclass
class RTCEncodedVideoFrameOptions(Dictionary):
    """The options for copying an :obj:`RTCEncodedVideoFrame`.

    See :mdn:`RTCEncodedVideoFrame/RTCEncodedVideoFrame`.

    Args:
        metadata (:obj:`RTCEncodedVideoFrameMetadata`, optional): Metadata for the copy. Each member that isn't
            :obj:`None` replaces that of the original frame.
    """

    metadata: RTCEncodedVideoFrameMetadata | None = None

    _nested_types: ClassVar[dict[str, type[Dictionary]]] = {'metadata': RTCEncodedVideoFrameMetadata}


@dataclass
class RTCEncodedAudioFrameOptions(Dictionary):
    """The options for copying an :obj:`RTCEncodedAudioFrame`.

    See :mdn:`RTCEncodedAudioFrame/RTCEncodedAudioFrame`.

    Args:
        metadata (:obj:`RTCEncodedAudioFrameMetadata`, optional): Metadata for the copy. Each member that isn't
            :obj:`None` replaces that of the original frame.
    """

    metadata: RTCEncodedAudioFrameMetadata | None = None

    _nested_types: ClassVar[dict[str, type[Dictionary]]] = {'metadata': RTCEncodedAudioFrameMetadata}


_T = TypeVar('_T')
_MetadataT = TypeVar('_MetadataT', bound=RTCEncodedFrameMetadata)


def _merged_metadata(original: _MetadataT, overrides: _MetadataT | None) -> _MetadataT:
    merged = copy.deepcopy(original)
    if overrides is None:
        return merged

    for field in dataclasses.fields(overrides):
        value: object = getattr(overrides, field.name)
        if value is not None:
            setattr(merged, field.name, copy.deepcopy(value))
    return merged


def _set_once(owner: object, name: str, value: _T) -> _T:
    # cpython: dict.setdefault() is atomic, so threads setting it at the same time all get the first value
    first_value: _T = vars(owner).setdefault(name, value)
    return first_value


class _Payload:
    loaded_data: bytearray | None = None

    def __init__(self, native: wrtc.RTCEncodedFrame) -> None:
        self._native = native

    @classmethod
    def of(cls, data: bytearray) -> Self:
        payload = cls.__new__(cls)
        payload.loaded_data = data
        return payload

    def load(self) -> bytearray:
        loaded_data = self.loaded_data
        if loaded_data is not None:
            return loaded_data
        return _set_once(self, 'loaded_data', self._native.getData())


class _RTCEncodedFrame(Generic[_MetadataT]):
    _metadata_class: type[_MetadataT]

    _native: wrtc.RTCEncodedFrame | None
    _payload: _Payload | None = None
    _metadata: _MetadataT
    _source_id: int | None
    _read_order: int
    _detached: bool

    def _init_copy(self, original_frame: _RTCEncodedFrame[_MetadataT], metadata: _MetadataT | None) -> None:
        if not isinstance(original_frame, type(self)):
            msg = f'original_frame must be an {type(self).__name__}, not {type(original_frame).__name__}'
            raise TypeError(msg)

        payload = bytearray(original_frame.data)
        written_before_or_during_the_copy = original_frame._detached
        if written_before_or_during_the_copy:
            msg = 'The data of the original frame was written to its sender or receiver'
            raise DataCloneError(msg)

        merged = _merged_metadata(original_frame._metadata, metadata)
        self._native = None
        self._payload = _Payload.of(payload)
        self._metadata = merged
        self._source_id = None
        self._read_order = 0
        self._detached = False

    @classmethod
    def _from_native(cls, native: wrtc.RTCEncodedFrame, source_id: int | None = None, read_order: int = 0) -> Self:
        frame = cls.__new__(cls)
        native_metadata = native.getMetadata()
        frame._native = native
        frame._payload = _Payload(native)
        frame._metadata = cls._metadata_class.from_json(native_metadata)
        frame._source_id = source_id
        frame._read_order = read_order
        frame._detached = False
        frame._read_type_specific(native_metadata)
        return frame

    def _read_type_specific(self, native_metadata: dict[str, object]) -> None:
        pass

    def _write_to(self, transformer: wrtc.RTCRtpScriptTransform) -> None:
        self._detached = True
        native = self._native
        self._native = None
        # cpython: dict.pop() is atomic, so a payload assigned at the same time is either taken or stays
        payload: _Payload | None = vars(self).pop('_payload', None)
        if native is None:
            return
        data_if_read = payload.loaded_data if payload is not None else None
        _ = transformer.write(native, data_if_read)

    @property
    def data(self) -> bytearray:
        """:obj:`bytearray`: The encoded payload, which can be changed in place or replaced.

        An assigned :obj:`bytearray` is kept as is, and any other buffer is copied. It's empty once the frame was
        written.

        See :mdn:`RTCEncodedVideoFrame/data` and :mdn:`RTCEncodedAudioFrame/data`.

        Raises:
            TypeError: If the value set isn't a contiguous buffer.
        """
        payload = self._payload
        if payload is None:
            payload = _set_once(self, '_payload', _Payload.of(bytearray()))
        return payload.load()

    @data.setter
    def data(self, value: Buffer) -> None:
        if isinstance(value, bytearray):
            self._payload = _Payload.of(value)
            return
        try:
            view = memoryview(value)
        except TypeError:
            msg = f'data must be a buffer, not {type(value).__name__}'
            raise TypeError(msg) from None
        if not view.contiguous:
            msg = 'data must be a contiguous buffer'
            raise TypeError(msg)

        contents = view.cast('B') if view.ndim == 1 else view.tobytes()
        self._payload = _Payload.of(bytearray(contents))

    def _copied_metadata(self) -> _MetadataT:
        return copy.deepcopy(self._metadata)

    def __repr__(self) -> str:
        return f'<webrtc.{type(self).__name__} object at {hex(id(self))}>'


class RTCEncodedVideoFrame(_RTCEncodedFrame[RTCEncodedVideoFrameMetadata]):
    """An encoded video frame, read from an :obj:`webrtc.RTCRtpScriptTransformer` and written back to it.

    The constructor copies a frame with its payload and metadata. A copy belongs to no sender or receiver, so writing it
    to a transformer drops it.

    See :mdn:`RTCEncodedVideoFrame`.

    Args:
        original_frame (:obj:`RTCEncodedVideoFrame`): The frame to copy.
        options (:obj:`RTCEncodedVideoFrameOptions`, optional): Metadata overriding that of the original.

    Raises:
        TypeError: If ``original_frame`` isn't an :obj:`RTCEncodedVideoFrame`.
        webrtc.DataCloneError: If ``original_frame`` was written.
    """

    _metadata_class = RTCEncodedVideoFrameMetadata
    _type: EncodedVideoChunkType
    _rid: str | None = None

    def __init__(
        self, original_frame: RTCEncodedVideoFrame, options: RTCEncodedVideoFrameOptions | None = None
    ) -> None:
        self._init_copy(original_frame, options.metadata if options is not None else None)
        self._type = original_frame._type

    @override
    def _read_type_specific(self, native_metadata: dict[str, object]) -> None:
        is_key_frame = native_metadata.get('keyFrame') is True
        self._type = EncodedVideoChunkType.key if is_key_frame else EncodedVideoChunkType.delta
        rid = native_metadata.get('rid')
        self._rid = rid if isinstance(rid, str) else None

    @property
    def type(self) -> EncodedVideoChunkType:
        """:obj:`webrtc.EncodedVideoChunkType`: Whether it's a key frame or a delta frame.

        See :mdn:`RTCEncodedVideoFrame/type`.
        """
        return self._type

    def get_metadata(self) -> RTCEncodedVideoFrameMetadata:
        """Returns the metadata of the frame.

        See :mdn:`RTCEncodedVideoFrame/getMetadata`.

        Returns:
            :obj:`RTCEncodedVideoFrameMetadata`: A copy, so changing it doesn't change the frame.
        """
        return self._copied_metadata()

    #: Alias for :meth:`get_metadata`
    getMetadata = get_metadata


class RTCEncodedAudioFrame(_RTCEncodedFrame[RTCEncodedAudioFrameMetadata]):
    """An encoded audio frame, read from an :obj:`webrtc.RTCRtpScriptTransformer` and written back to it.

    The constructor copies a frame with its payload and metadata. A copy belongs to no sender or receiver, so writing it
    to a transformer drops it.

    See :mdn:`RTCEncodedAudioFrame`.

    Args:
        original_frame (:obj:`RTCEncodedAudioFrame`): The frame to copy.
        options (:obj:`RTCEncodedAudioFrameOptions`, optional): Metadata overriding that of the original.

    Raises:
        TypeError: If ``original_frame`` isn't an :obj:`RTCEncodedAudioFrame`.
        webrtc.DataCloneError: If ``original_frame`` was written.
    """

    _metadata_class = RTCEncodedAudioFrameMetadata

    def __init__(
        self, original_frame: RTCEncodedAudioFrame, options: RTCEncodedAudioFrameOptions | None = None
    ) -> None:
        self._init_copy(original_frame, options.metadata if options is not None else None)

    def get_metadata(self) -> RTCEncodedAudioFrameMetadata:
        """Returns the metadata of the frame.

        See :mdn:`RTCEncodedAudioFrame/getMetadata`.

        Returns:
            :obj:`RTCEncodedAudioFrameMetadata`: A copy, so changing it doesn't change the frame.
        """
        return self._copied_metadata()

    #: Alias for :meth:`get_metadata`
    getMetadata = get_metadata
