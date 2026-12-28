#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""What stops the events an object still has queued once it ends."""

from __future__ import annotations

from typing_extensions import Never

from webrtc.runtime.event_target import EventTarget, UniformEventTarget

WHAT_STOPS_THE_QUEUED_EVENTS: dict[str, str] = {
    'MediaDevices': 'never ends',
    'MediaStream': 'never ends: its track events follow add_track and remove_track',
    'MediaStreamTrack': 'stop() and its connection closing',
    'MediaStreamTrackGenerator': 'stop() and its connection closing',
    'MediaStreamTrackProcessor': 'fires no events',
    'RTCDTMFSender': 'its connection closing',
    'RTCDataChannel': 'its connection closing; its own close fires close',
    'RTCDtlsTransport': 'its connection closing',
    'RTCIceTransport': 'stop() and its connection closing',
    'RTCPeerConnection': 'close()',
    'RTCRtpSFrameDecryptor': 'leaving its sender or receiver',
    'RTCRtpScriptTransformer': 'leaving its sender or receiver',
    'RTCSctpTransport': 'its connection closing',
    'SFrameDecryptorStream': 'never ends: errors of chunks written before',
}
STOPPED_BY_MORE_THAN_THEIR_CONNECTION = {
    'MediaStreamTrack',
    'MediaStreamTrackGenerator',
    'RTCIceTransport',
    'RTCPeerConnection',
    'RTCRtpSFrameDecryptor',
    'RTCRtpScriptTransformer',
}


def _event_targets() -> set[type[EventTarget[Never]]]:
    found: set[type[EventTarget[Never]]] = set()
    pending: list[type[EventTarget[Never]]] = [EventTarget]
    while len(pending) > 0:
        for sub in pending.pop().__subclasses__():
            if sub not in found and sub.__module__.startswith('webrtc.'):
                found.add(sub)
                pending.append(sub)
    return {cls for cls in found if cls is not UniformEventTarget}


def _class_defining_open(cls: type) -> str:
    return next(k for k in cls.__mro__ if '_open' in vars(k)).__name__


def test_every_event_target_declares_its_delivery_gate() -> None:
    """Every event target has a reviewed gate: without one, queued events fire after its end."""
    gates = {cls.__name__: _class_defining_open(cls) for cls in _event_targets()}
    overriding = {name for name, owner in gates.items() if owner != 'EventTarget'}

    assert set(gates) == set(WHAT_STOPS_THE_QUEUED_EVENTS), (
        'add the class to WHAT_STOPS_THE_QUEUED_EVENTS with what stops its queued events'
    )
    assert overriding == STOPPED_BY_MORE_THAN_THEIR_CONNECTION, (
        'a class ending other than with its connection overrides _open()'
    )
