#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The synthetic camera and microphone: their IDs, their capabilities and the settings of their tracks."""

from __future__ import annotations

from typing import Literal

from webrtc.models.media_track_constraints import DoubleRange, MediaTrackCapabilities, MediaTrackSettings, ULongRange

SyntheticDevice = Literal['camera', 'microphone']

CAMERA_DEVICE_ID = 'synthetic-camera'
MICROPHONE_DEVICE_ID = 'synthetic-microphone'
GROUP_ID = 'synthetic'

CAMERA_CAPABILITIES = MediaTrackCapabilities(
    width=ULongRange(1, 4096),
    height=ULongRange(1, 4096),
    aspect_ratio=DoubleRange(1 / 4096, 4096),
    frame_rate=DoubleRange(1, 120),
    resize_mode=['none'],
    facing_mode=[],
    device_id=CAMERA_DEVICE_ID,
    group_id=GROUP_ID,
)

_SAMPLE_RATE = 48000
_SAMPLE_SIZE = 16
_CHANNEL_COUNT = 1
_AUDIO_FRAME_SECONDS = 0.01

MICROPHONE_CAPABILITIES = MediaTrackCapabilities(
    sample_rate=ULongRange(_SAMPLE_RATE, _SAMPLE_RATE),
    sample_size=ULongRange(_SAMPLE_SIZE, _SAMPLE_SIZE),
    channel_count=ULongRange(_CHANNEL_COUNT, _CHANNEL_COUNT),
    echo_cancellation=[False],
    auto_gain_control=[False],
    noise_suppression=[False],
    latency=DoubleRange(_AUDIO_FRAME_SECONDS, _AUDIO_FRAME_SECONDS),
    voice_isolation=[False],
    device_id=MICROPHONE_DEVICE_ID,
    group_id=GROUP_ID,
)


def capabilities_of(device: SyntheticDevice | None) -> MediaTrackCapabilities:
    """The capabilities of the source of a track, empty without a device."""
    if device == 'camera':
        return CAMERA_CAPABILITIES
    if device == 'microphone':
        return MICROPHONE_CAPABILITIES
    return MediaTrackCapabilities()


def add_device_settings(settings: MediaTrackSettings, device: SyntheticDevice | None) -> None:
    """Completes the settings of a track with the ones its device fixes."""
    if device == 'camera':
        _add_camera_settings(settings)
    elif device == 'microphone':
        _add_microphone_settings(settings)


def _add_camera_settings(settings: MediaTrackSettings) -> None:
    settings.resize_mode = 'none'
    settings.device_id = CAMERA_DEVICE_ID
    settings.group_id = GROUP_ID


def _add_microphone_settings(settings: MediaTrackSettings) -> None:
    settings.device_id = MICROPHONE_DEVICE_ID
    settings.group_id = GROUP_ID
    settings.echo_cancellation = False
    settings.auto_gain_control = False
    settings.noise_suppression = False
    settings.voice_isolation = False
    settings.latency = _AUDIO_FRAME_SECONDS

    media_has_flowed = settings.sample_rate is not None
    if not media_has_flowed:
        settings.sample_rate = _SAMPLE_RATE
        settings.sample_size = _SAMPLE_SIZE
        settings.channel_count = _CHANNEL_COUNT
