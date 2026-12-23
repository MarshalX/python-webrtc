#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Script transforms of WebRTC Encoded Transform, which process the encoded frames of a sender or receiver in Python.

There are no Workers. The worker of a transform is a Python callable run on the event loop that created the transform.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Literal, NamedTuple, Union

from typing_extensions import override

import webrtc
import wrtc
from webrtc.base import WebRTCObject
from webrtc.enums import EncodedVideoChunkType, RTCRtpScriptTransformType
from webrtc.exceptions import DataCloneError, InvalidStateError, NotSupportedError
from webrtc.models.dictionary import Dictionary
from webrtc.models.events import KeyFrameRequestEvent, RTCTransformEvent
from webrtc.models.rtc_encoded_frame import RTCEncodedAudioFrame, RTCEncodedVideoFrame
from webrtc.streams import QueuingStrategy, ReadableStream, WritableStream, _handled
from webrtc.utils import lifetime
from webrtc.utils.events import UniformEventTarget, call_handler

if TYPE_CHECKING:
    from webrtc.enums import RTCRtpScriptTransformTypeValue
    from webrtc.streams import ReadableStreamDefaultController, WritableStreamDefaultController

#: The callable a transform runs with its ``rtctransform`` event, either a plain or a coroutine function
Worker = Callable[[RTCTransformEvent], object]
#: An encoded video or audio frame
EncodedFrame = Union[RTCEncodedVideoFrame, RTCEncodedAudioFrame]

# a rid of RFC 8851: alphanumeric, at most 255 characters
_RID = re.compile(r'[A-Za-z0-9]{1,255}')

# native association states, shared with SFrame transforms
_ASSOCIATED = 1
_DISASSOCIATED = 2
_KEY_FRAME_INVALID_STATE = 1
_KEY_FRAME_NOT_FOUND = 2

_REMOVED_MESSAGE = 'The transform was removed from its sender or receiver'
_NOT_VIDEO_SENDER_MESSAGE = 'generate_key_frame() is for the transform of a video sender'


@dataclass
class WorkerAndParameters(Dictionary):
    """The worker of an :obj:`RTCRtpScriptTransform` and the kind of frames it outputs.

    Args:
        worker (:obj:`callable`): Called with the ``rtctransform`` event. A coroutine function runs as a task.
        type (:obj:`webrtc.RTCRtpScriptTransformType`, optional): ``'sframe'`` if the worker outputs
            SFrame-encrypted frames. :obj:`RTCRtpScriptTransform` doesn't support it, because the native engine
            has no SFrame packetization of RTP.

    Raises:
        TypeError: If the worker isn't callable.
        ValueError: If the type isn't a member of :obj:`webrtc.RTCRtpScriptTransformType`.
    """

    worker: Worker
    type: RTCRtpScriptTransformType | RTCRtpScriptTransformTypeValue | None = None

    def __post_init__(self) -> None:
        if not callable(self.worker):
            msg = f'worker must be callable, not {type(self.worker).__name__}'
            raise TypeError(msg)
        if self.type is not None:
            self.type = RTCRtpScriptTransformType(self.type)


class _KeyFrameRequest(NamedTuple):
    rid: str | None
    future: asyncio.Future[None]


class _FrameSource:
    """Takes frames from the native queue only for pending reads, so that queue drops the oldest when full."""

    def __init__(self, transformer: RTCRtpScriptTransformer) -> None:
        self._transformer = transformer
        self._controller: ReadableStreamDefaultController[EncodedFrame] | None = None

    def start(self, controller: ReadableStreamDefaultController[EncodedFrame]) -> None:
        self._controller = controller

    def pull(self, _controller: ReadableStreamDefaultController[EncodedFrame]) -> None:
        # a wakeup sent while unbound was dropped
        if self._transformer._attach():
            self._transformer._native_obj._ackWakeup()
        self._transformer._read()


class _FrameSink:
    def __init__(self, transformer: RTCRtpScriptTransformer) -> None:
        self._transformer = transformer

    def write(self, chunk: object, _controller: WritableStreamDefaultController[EncodedFrame]) -> None:
        self._transformer._write(chunk)


class RTCRtpScriptTransformer(UniformEventTarget[Literal['keyframerequest'], KeyFrameRequestEvent]):
    """A pair of streams with the encoded frames of the sender or receiver of an :obj:`RTCRtpScriptTransform`.

    The worker gets it as the ``transformer`` of the ``rtctransform`` event. Frames read from :attr:`readable` and
    written to :attr:`writable` go on to the packetizer or the decoder, whether they were changed or not. Frames
    that aren't written are dropped. Up to 60 unread frames are queued, and after that the oldest is dropped. Both
    streams end once the transform is removed from its sender or receiver.

    See :mdn:`RTCRtpScriptTransformer`.

    Events:
        keyframerequest (:obj:`webrtc.KeyFrameRequestEvent`): The remote peer asked for a key frame.
    """

    __slots__ = (
        '__weakref__',
        '_ended',
        '_handlers',
        '_key_frame_requests',
        '_last_enqueued',
        '_last_received',
        '_options',
        '_readable',
        '_source',
        '_transform',
        '_writable',
    )

    def __init__(self, transform: RTCRtpScriptTransform, options: object) -> None:
        self._handlers = None
        self._transform = transform
        self._options = options
        self._source = _FrameSource(self)
        self._readable: ReadableStream[EncodedFrame] = ReadableStream(self._source, QueuingStrategy(high_water_mark=0))
        self._writable: WritableStream[EncodedFrame] = WritableStream(
            _FrameSink(self), QueuingStrategy(high_water_mark=float('inf'))
        )
        self._last_enqueued = 0
        self._last_received = 0
        self._key_frame_requests: list[_KeyFrameRequest] = []
        self._ended = False

    @property
    @override
    def _native_obj(self) -> wrtc.RTCRtpScriptTransform:
        return self._transform._native_obj

    @property
    @override
    def _connection(self) -> webrtc.RTCPeerConnection | None:
        return self._transform._connection

    @override
    def _open(self) -> bool:
        # a detached transform fires no more
        return super()._open() and self._native_obj.state == _ASSOCIATED

    @override
    def _activity(self) -> str | None:
        if not self._open() or len(self.event_names()) == 0:
            return None
        return 'associated with handlers'

    @override
    def _on_event(self, name: str, *_args: object) -> None:
        if name == '_ready':
            self._native_obj._ackWakeup()
            self._read()

    def _read(self) -> None:
        """Fulfills pending reads from queued frames; ends the streams once removed."""
        native = self._native_obj
        controller = self._source._controller
        if controller is None:
            return
        owner = native.sourceId
        while controller._has_pending_reads():
            item = native.read()
            if item is None:
                break
            self._last_enqueued += 1
            cls = RTCEncodedVideoFrame if item.video else RTCEncodedAudioFrame
            frame = cls._from_native(item, owner, self._last_enqueued)
            controller.enqueue(frame)
            # after the read it fulfills, so whoever awaits generate_key_frame() finds the frame read
            if isinstance(frame, RTCEncodedVideoFrame) and frame.type == EncodedVideoChunkType.key:
                self._key_frame_produced(frame._rid)
        if native.state == _DISASSOCIATED and not self._ended:
            self._end()

    def _end(self) -> None:
        self._ended = True
        error = InvalidStateError(_REMOVED_MESSAGE)

        requests = self._key_frame_requests
        self._key_frame_requests = []
        for request in requests:
            if not request.future.done() and not request.future.get_loop().is_closed():
                request.future.set_exception(InvalidStateError(_REMOVED_MESSAGE))

        _ = _handled(self._readable._cancel(error))
        _ = _handled(self._writable._abort(error))

    def _write(self, chunk: object) -> None:
        if not isinstance(chunk, (RTCEncodedVideoFrame, RTCEncodedAudioFrame)):
            msg = f'the writable stream takes RTCEncodedVideoFrame and RTCEncodedAudioFrame, not {type(chunk).__name__}'
            raise TypeError(msg)
        # a frame of another sender or receiver, a constructed one, or one out of order is dropped
        if chunk._owner == 0 or chunk._owner != self._native_obj.sourceId:
            return
        if chunk._counter <= self._last_received:
            return
        self._last_received = chunk._counter
        native, payload = chunk._detach()
        if native is not None:
            _ = self._native_obj.write(native, payload)

    def _key_frame_produced(self, rid: str | None) -> None:
        remaining: list[_KeyFrameRequest] = []
        for request in self._key_frame_requests:
            if request.future.done():
                continue
            if request.rid is None or rid is None or request.rid == rid:
                request.future.set_result(None)
            else:
                remaining.append(request)
        self._key_frame_requests = remaining

    @property
    def readable(self) -> ReadableStream[EncodedFrame]:
        """:obj:`webrtc.ReadableStream`: The incoming encoded frames, video or audio.

        See :mdn:`RTCRtpScriptTransformer/readable`.
        """
        return self._readable

    @property
    def writable(self) -> WritableStream[EncodedFrame]:
        """:obj:`webrtc.WritableStream`: Takes the frames that were read, so they can be sent or decoded.

        It drops frames of another transformer, constructed copies, and frames written out of order or twice.
        Writing anything other than an encoded frame errors the stream with :obj:`TypeError`.

        See :mdn:`RTCRtpScriptTransformer/writable`.
        """
        return self._writable

    @property
    def options(self) -> object:
        """The ``options`` given to the transform. This is the same object, so no copy is made.

        See :mdn:`RTCRtpScriptTransformer/options`.
        """
        return self._options

    async def generate_key_frame(self, rid: str | None = None) -> None:
        """Asks the encoder of the sender for a key frame and returns once one is read from :attr:`readable`.

        See :mdn:`RTCRtpScriptTransformer/generateKeyFrame`.

        Args:
            rid (:obj:`str`, optional): The simulcast layer. :obj:`None` asks every layer and returns with the
                first key frame.

        Raises:
            webrtc.InvalidStateError: If the transform isn't of a video sender, or is removed.
            webrtc.NotAllowedError: If the rid isn't alphanumeric or is longer than 255 characters.
            webrtc.NotFoundError: If the sender has no layer of that rid.
        """
        if not self._of_video_sender():
            raise self._invalid_state(_NOT_VIDEO_SENDER_MESSAGE)
        if rid is not None and _RID.fullmatch(rid) is None:
            msg = f'{rid!r} is not a valid rid'
            raise webrtc.NotAllowedError(msg)

        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        result = self._native_obj.generateKeyFrame(rid)
        if result == _KEY_FRAME_INVALID_STATE:
            raise self._invalid_state(_NOT_VIDEO_SENDER_MESSAGE)
        if result == _KEY_FRAME_NOT_FOUND:
            msg = f'The sender has no layer of rid {rid!r}'
            raise webrtc.NotFoundError(msg)
        self._key_frame_requests.append(_KeyFrameRequest(rid, future))
        await future

    async def send_key_frame_request(self) -> None:
        """Asks the remote sender for a key frame by sending a picture loss indication.

        See :mdn:`RTCRtpScriptTransformer/sendKeyFrameRequest`.

        Raises:
            webrtc.InvalidStateError: If the transform isn't of a video receiver.
        """
        if not self._native_obj.sendKeyFrameRequest():
            msg = 'send_key_frame_request() is for the transform of a video receiver'
            raise self._invalid_state(msg)

    def _of_video_sender(self) -> bool:
        source_kind = self._native_obj.sourceKind
        if source_kind is None:
            return False
        sender, video = source_kind
        return sender and video

    def _invalid_state(self, message: str) -> webrtc.InvalidStateError:
        # a removed transform still has its source kind
        if self._native_obj.state == _DISASSOCIATED:
            message = _REMOVED_MESSAGE
        return webrtc.InvalidStateError(message)

    #: Alias for :meth:`generate_key_frame`
    generateKeyFrame = generate_key_frame
    #: Alias for :meth:`send_key_frame_request`
    sendKeyFrameRequest = send_key_frame_request


class RTCRtpScriptTransform(WebRTCObject[wrtc.RTCRtpScriptTransform]):
    """Processes the encoded frames of a sender or receiver in Python, once set as its ``transform``.

    Soon after construction, the worker is called on the current event loop with an :obj:`webrtc.RTCTransformEvent`
    whose ``transformer`` reads and writes the frames. A coroutine function runs as a task of that loop, and an
    exception it raises goes to the exception handler of the loop. A transform serves only one sender or receiver.

    See :mdn:`RTCRtpScriptTransform`.

    Args:
        worker_or_worker_and_parameters (:obj:`callable` or :obj:`WorkerAndParameters`): The worker.
        options (optional): Any value, available as :attr:`RTCRtpScriptTransformer.options`.
        transfer (:obj:`list`, optional): Objects to transfer. Nothing is detached, and the objects are only
            checked to be listed once.

    Raises:
        TypeError: If the worker isn't callable or ``transfer`` isn't a sequence.
        webrtc.NotSupportedError: If the type of the worker is ``'sframe'``.
        webrtc.DataCloneError: If an object is in ``transfer`` more than once.
        RuntimeError: If called outside of a running event loop.

    Example::

        async def worker(event):
            transformer = event.transformer
            writer = transformer.writable.get_writer()
            async for frame in transformer.readable:
                frame.data = encrypt(frame.data)
                await writer.write(frame)


        sender.transform = webrtc.RTCRtpScriptTransform(worker)
    """

    __slots__ = ('_transformer',)

    _class = wrtc.RTCRtpScriptTransform
    #: None in a wrapper recreated after the application's one died
    _transformer: RTCRtpScriptTransformer | None

    def __init__(
        self,
        worker_or_worker_and_parameters: Worker | WorkerAndParameters,
        options: object = None,
        transfer: Iterable[object] | None = None,
    ) -> None:
        worker = _worker_of(worker_or_worker_and_parameters)
        _check_transfer(transfer)
        loop = asyncio.get_running_loop()

        super().__init__()
        transformer = self._transformer = RTCRtpScriptTransformer(self, options)
        _ = transformer._attach()
        _ = loop.call_soon(self._fire, worker, transformer, loop)

    @override
    def _init_native(self, native_obj: wrtc.RTCRtpScriptTransform | None) -> None:
        super()._init_native(native_obj)
        self._transformer = None

    @override
    def _disown(self) -> None:
        super()._disown()
        if self._transformer is not None:
            # a thread of the parent may have held their lock
            lifetime.inherited.append(self._transformer._handlers)
            self._transformer._handlers = None

    @override
    def _target(self) -> RTCRtpScriptTransformer | None:
        return self._transformer

    @staticmethod
    def _fire(worker: Worker, transformer: RTCRtpScriptTransformer, loop: asyncio.AbstractEventLoop) -> None:
        event = RTCTransformEvent('rtctransform', transformer)
        call_handler(loop, worker, event, message='Exception in the worker of an RTCRtpScriptTransform')


def _worker_of(worker_or_worker_and_parameters: Worker | WorkerAndParameters) -> Worker:
    if isinstance(worker_or_worker_and_parameters, WorkerAndParameters):
        worker = worker_or_worker_and_parameters.worker
        if worker_or_worker_and_parameters.type == RTCRtpScriptTransformType.sframe:
            msg = 'SFrame packetization of RTP is not supported'
            raise NotSupportedError(msg)
    else:
        worker = worker_or_worker_and_parameters
    if not callable(worker):
        msg = f'the worker must be callable, not {type(worker).__name__}'
        raise TypeError(msg)
    return worker


def _check_transfer(transfer: Iterable[object] | None) -> None:
    if transfer is None:
        return
    if isinstance(transfer, (str, bytes, bytearray, memoryview)) or not isinstance(transfer, Iterable):
        msg = 'transfer is a sequence of objects'
        raise TypeError(msg)
    seen: list[object] = []
    for item in transfer:
        if any(item is other for other in seen):
            msg = 'An object is in transfer more than once'
            raise DataCloneError(msg)
        seen.append(item)
