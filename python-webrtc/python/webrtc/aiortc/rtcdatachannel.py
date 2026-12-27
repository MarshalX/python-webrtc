#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

import functools
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from pyee.asyncio import AsyncIOEventEmitter
from typing_extensions import Never, override

import webrtc
from webrtc.aiortc._native_handlers import NativeHandlers
from webrtc.aiortc._utils import ORTC_UNSUPPORTED, new_past_ortc_constructor
from webrtc.aiortc.rtcsctptransport import RTCSctpTransport

if TYPE_CHECKING:
    from typing_extensions import Self

    from webrtc.aiortc.rtcpeerconnection import RTCPeerConnection

_MAX_THRESHOLD = 2**32 - 1
_NO_HANDLERS: dict[Callable[..., object], Callable[..., object]] = {}
_NO_KWARGS: dict[str, object] = {}


@dataclass
class RTCDataChannelParameters:
    label: str = ''
    maxPacketLifeTime: int | None = None
    maxRetransmits: int | None = None
    ordered: bool = True
    protocol: str = ''
    negotiated: bool = False
    id: int | None = None


class RTCDataChannel(AsyncIOEventEmitter):
    _native: webrtc.RTCDataChannel
    _pc: RTCPeerConnection
    _closed: bool
    _native_handlers: NativeHandlers

    def __init__(
        self, transport: RTCSctpTransport, parameters: RTCDataChannelParameters, send_open: bool = True
    ) -> None:
        if not isinstance(transport, RTCSctpTransport):
            raise NotImplementedError(ORTC_UNSUPPORTED)
        super().__init__()
        init = webrtc.RTCDataChannelInit(
            ordered=parameters.ordered,
            max_packet_life_time=parameters.maxPacketLifeTime,
            max_retransmits=parameters.maxRetransmits,
            protocol=parameters.protocol,
            negotiated=parameters.negotiated,
            id=parameters.id,
        )
        transport._pc._join_running_loop()
        try:
            native = transport._pc._native.create_data_channel(parameters.label, init)
        except (TypeError, webrtc.OperationError) as e:
            raise ValueError(str(e)) from e
        self._init(native, transport._pc, emits_open=send_open)

    @classmethod
    def _of_remote_peer(cls, native: webrtc.RTCDataChannel, pc: RTCPeerConnection) -> Self:
        channel = new_past_ortc_constructor(cls)
        channel._init(native, pc, emits_open=False)
        return channel

    def _init(self, native: webrtc.RTCDataChannel, pc: RTCPeerConnection, *, emits_open: bool) -> None:
        self._native = native
        self._pc = pc
        self._closed = False

        handlers: dict[str, Callable[[Never], object]] = {
            'message': self._emit_message_without_lock,
            'bufferedamountlow': lambda _event: self.emit('bufferedamountlow'),
            'close': lambda _event: self._emit_close(),
        }
        if emits_open:
            handlers['open'] = lambda _event: self.emit('open')
        self._native_handlers = NativeHandlers(native, handlers, always={'close'})
        pc._channels.append(self)
        pc._bind_channel(self)

    @property
    def negotiated(self) -> bool:
        return self._native.negotiated

    @property
    def id(self) -> int | None:
        return self._native.id

    @property
    def label(self) -> str:
        return self._native.label

    @property
    def ordered(self) -> bool:
        return self._native.ordered

    @property
    def maxPacketLifeTime(self) -> int | None:
        return self._native.max_packet_life_time

    @property
    def maxRetransmits(self) -> int | None:
        return self._native.max_retransmits

    @property
    def protocol(self) -> str:
        return self._native.protocol

    @override
    def _add_event_handler(self, event: str, k: Callable[..., object], v: Callable[..., object]) -> None:
        self._native_handlers.listen(event, functools.partial(self._pc._bind_channel, self))
        super()._add_event_handler(event, k, v)

    def _emit_message_without_lock(self, event: webrtc.MessageEvent) -> None:
        data = event.data
        for handler in tuple(self._events.get('message', _NO_HANDLERS).values()):
            try:
                result: object = handler(data)
            except Exception as e:  # ruff: ignore[blind-except, try-except-in-loop]
                self.emit('error', e)
            else:
                if result is not None:
                    self._schedule_if_awaitable(result)

    def _schedule_if_awaitable(self, result: object) -> None:
        self._emit_run(lambda: result, (), _NO_KWARGS)

    def _emit_close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._pc._channels.remove(self)
        try:
            self.emit('close')
        finally:
            self.remove_all_listeners()

    @property
    def bufferedAmount(self) -> int:
        return self._native.buffered_amount

    @property
    def bufferedAmountLowThreshold(self) -> int:
        return self._native.buffered_amount_low_threshold

    @bufferedAmountLowThreshold.setter
    def bufferedAmountLowThreshold(self, value: int) -> None:
        if not 0 <= value <= _MAX_THRESHOLD:
            msg = f'bufferedAmountLowThreshold must be in range 0 - {_MAX_THRESHOLD}'
            raise ValueError(msg)
        self._native.buffered_amount_low_threshold = value

    @property
    def readyState(self) -> str:
        return 'closed' if self._closed else self._native.ready_state.value

    @property
    def transport(self) -> RTCSctpTransport | None:
        return self._pc.sctp

    def close(self) -> None:
        self._native.close()
        has_transport = self._pc._native.sctp is not None
        if not has_transport:
            self._emit_close()

    def send(self, data: str | bytes) -> None:
        try:
            self._native.send(data)
        except TypeError:
            if isinstance(data, (str, bytes, bytearray, memoryview)):
                raise
            msg = f'Cannot send unsupported data type: {type(data)}'
            raise ValueError(msg) from None


__all__ = ['RTCDataChannel', 'RTCDataChannelParameters']
