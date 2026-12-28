#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""MediaStreamTrackProcessor, which reads the media of a track as a readable stream."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Union

from typing_extensions import Never, override

import wrtc
from webrtc.enums import MediaType
from webrtc.interfaces.native_events import ITEM_READY
from webrtc.interfaces.native_queue_source import NativeQueueSource
from webrtc.models.audio_data import AudioData
from webrtc.models.video_frame import VideoFrame
from webrtc.runtime.event_target import EventTarget
from webrtc.runtime.native_object import WebRTCObject
from webrtc.streams import QueuingStrategy, ReadableStream
from webrtc.utils.dictionary import Dictionary
from webrtc.utils.names import Alias, alias
from webrtc.utils.webidl import is_integer

if TYPE_CHECKING:
    from webrtc.interfaces.media_stream_track import MediaStreamTrack

#: How many video frames are queued for reads by default, as set by the specification
DEFAULT_VIDEO_BUFFER_SIZE = 1
#: How many 10 ms chunks of audio are queued for reads by default, which makes 100 ms in all
DEFAULT_AUDIO_BUFFER_SIZE = 10
_MAX_BUFFER_SIZE = 65535


@dataclass
class MediaStreamTrackProcessorInit(Dictionary):
    """The options of a :obj:`MediaStreamTrackProcessor`.

    Args:
        track (:obj:`webrtc.MediaStreamTrack`): The track to read.
        max_buffer_size (:obj:`int`, optional): How many items are queued before the oldest one is dropped. It
            ranges from 0 to 65535, and 0 is treated as 1. If unset, it's :data:`DEFAULT_VIDEO_BUFFER_SIZE` or
            :data:`DEFAULT_AUDIO_BUFFER_SIZE`.
    """

    track: MediaStreamTrack
    max_buffer_size: int | None = None

    #: Alias for :attr:`max_buffer_size`
    maxBufferSize: ClassVar[Alias[int | None]] = alias('max_buffer_size')


def _max_buffer_size(max_buffer_size: int | None, *, video: bool) -> int:
    if max_buffer_size is None:
        return DEFAULT_VIDEO_BUFFER_SIZE if video else DEFAULT_AUDIO_BUFFER_SIZE
    if not is_integer(max_buffer_size):
        msg = f'max_buffer_size must be an integer, not {max_buffer_size!r}'
        raise TypeError(msg)
    if not 0 <= max_buffer_size <= _MAX_BUFFER_SIZE:
        msg = f'max_buffer_size must be from 0 to {_MAX_BUFFER_SIZE}, not {max_buffer_size}'
        raise TypeError(msg)
    return max_buffer_size


class _TrackSource(NativeQueueSource[Union[VideoFrame, AudioData]]):
    def __init__(self, processor: MediaStreamTrackProcessor) -> None:
        super().__init__(processor, processor._take)
        self._processor = processor

    def cancel(self, _reason: object) -> None:
        self._processor._native_obj.cancel()

    @override
    def _end_with_the_queue(self) -> None:
        if self._processor._native_obj.ended and self._controller._can_close_or_enqueue():
            self._controller.close()


class MediaStreamTrackProcessor(WebRTCObject[wrtc.MediaStreamTrackProcessor], EventTarget[Never]):
    """Reads the media of a track as a stream.

    :attr:`readable` gives :obj:`webrtc.VideoFrame` objects for a video track and :obj:`webrtc.AudioData` objects
    of 10 ms each for an audio track. Media is queued as it arrives, up to ``max_buffer_size`` items. When the
    queue is full, the oldest item is dropped and counted in :attr:`discarded_frames`, so a slow reader never makes
    memory grow. The stream closes when the track ends. Close each frame you read once you're done with it.

    See :mdn:`MediaStreamTrackProcessor`.

    Args:
        init (:obj:`MediaStreamTrackProcessorInit`): The track to read and how many items are queued. By
            default that's 1 frame of video or 10 chunks of audio.

    Raises:
        TypeError: If the size isn't an integer from 0 to 65535.

    Example::

        processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track))
        async for frame in processor.readable:
            ...
            frame.close()
    """

    __slots__ = ('_is_video', '_readable', '_source_unless_recreated')

    _class = wrtc.MediaStreamTrackProcessor
    _source_unless_recreated: _TrackSource | None

    def __init__(self, init: MediaStreamTrackProcessorInit) -> None:
        is_video = init.track.kind == MediaType.video
        max_buffer_size = _max_buffer_size(init.max_buffer_size, video=is_video)
        native = wrtc.MediaStreamTrackProcessor(init.track._native_obj, max(1, max_buffer_size))
        super().__init__(native)
        self._is_video = is_video
        self._source_unless_recreated = _TrackSource(self)
        self._readable: ReadableStream[VideoFrame | AudioData] = ReadableStream(
            self._source_unless_recreated, QueuingStrategy(high_water_mark=0)
        )
        self._source_unless_recreated.attach()

    @override
    def _init_native(self, native_obj: wrtc.MediaStreamTrackProcessor | None) -> None:
        super()._init_native(native_obj)
        self._source_unless_recreated = None

    @override
    def _apply_event(self, name: str, *_args: object) -> None:
        if name == ITEM_READY and self._source_unless_recreated is not None:
            self._source_unless_recreated.wake()

    def _take(self) -> VideoFrame | AudioData | None:
        if self._is_video:
            video = self._native_obj.readVideo()
            return VideoFrame._from_native(video) if video is not None else None

        audio = self._native_obj.readAudio()
        return AudioData._from_native(audio) if audio is not None else None

    @property
    def readable(self) -> ReadableStream[VideoFrame | AudioData]:
        """:obj:`webrtc.ReadableStream`: The media of the track. It closes once the track ends.

        Canceling it makes the processor stop reading the track.

        See :mdn:`MediaStreamTrackProcessor/readable`.
        """
        return self._readable

    @property
    def total_frames(self) -> int:
        """:obj:`int`: How many frames or chunks of audio the track delivered to the processor, read or not.

        See :mdn:`MediaStreamTrackProcessor/totalFrames`.
        """
        return self._native_obj.totalFrames

    @property
    def discarded_frames(self) -> int:
        """:obj:`int`: How many of :attr:`total_frames` were dropped unread because the queue was full.

        See :mdn:`MediaStreamTrackProcessor/discardedFrames`.
        """
        return self._native_obj.discardedFrames

    #: Alias for :attr:`total_frames`
    totalFrames = total_frames
    #: Alias for :attr:`discarded_frames`
    discardedFrames = discarded_frames
