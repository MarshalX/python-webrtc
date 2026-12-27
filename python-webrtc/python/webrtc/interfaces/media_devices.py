#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""MediaDevices of Media Capture and Streams, which provides the synthetic microphone and camera of the library."""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, ClassVar, Literal

from typing_extensions import override

import wrtc
from webrtc.enums import MediaDeviceKind
from webrtc.interfaces.media_stream import MediaStream
from webrtc.interfaces.track_constraints import (
    CameraMode,
    check_satisfiable,
    select_camera_mode,
    store_constraints,
    with_webidl_numbers,
)
from webrtc.models.events import DeviceChangeEvent
from webrtc.models.media_track_constraints import (
    MediaStreamConstraints,
    MediaTrackConstraints,
    MediaTrackSettings,
    MediaTrackSupportedConstraints,
)
from webrtc.models.synthetic_devices import (
    CAMERA_CAPABILITIES,
    CAMERA_DEVICE_ID,
    GROUP_ID,
    MICROPHONE_CAPABILITIES,
    MICROPHONE_DEVICE_ID,
)
from webrtc.runtime.event_target import UniformEventTarget
from webrtc.utils.names import Alias, alias

if TYPE_CHECKING:
    import webrtc
    from webrtc.runtime.loops import LoopState


_DEFAULT_CAMERA_MODE = CameraMode(640, 480, 30.0)


class MediaDeviceInfo:
    """A media device, as listed by :meth:`MediaDevices.enumerate_devices`.

    See :mdn:`MediaDeviceInfo`.

    Args:
        device_id (:obj:`str`): The ID of the device.
        kind (:obj:`webrtc.MediaDeviceKind`): Whether it's a microphone, a speaker or a camera.
        label (:obj:`str`): The human-readable name of the device.
        group_id (:obj:`str`): The ID shared by the devices of one physical device.
    """

    def __init__(self, *, device_id: str, kind: webrtc.MediaDeviceKind, label: str, group_id: str) -> None:
        self._device_id = device_id
        self._kind = MediaDeviceKind(kind)
        self._label = label
        self._group_id = group_id

    @property
    def device_id(self) -> str:
        """:obj:`str`: The ID of the device. It's ``'synthetic-microphone'`` or ``'synthetic-camera'``.

        See :mdn:`MediaDeviceInfo/deviceId`.
        """
        return self._device_id

    @property
    def kind(self) -> webrtc.MediaDeviceKind:
        """:obj:`webrtc.MediaDeviceKind`: Whether it's a microphone, a speaker or a camera.

        See :mdn:`MediaDeviceInfo/kind`.
        """
        return self._kind

    @property
    def label(self) -> str:
        """:obj:`str`: The human-readable name of the device. It's always given, since no permission is needed.

        See :mdn:`MediaDeviceInfo/label`.
        """
        return self._label

    @property
    def group_id(self) -> str:
        """:obj:`str`: The ID shared by the devices of one physical device. Both devices use ``'synthetic'``.

        See :mdn:`MediaDeviceInfo/groupId`.
        """
        return self._group_id

    def to_json(self) -> dict[str, str]:
        """Returns the device as a JSON-serializable dictionary.

        See :mdn:`MediaDeviceInfo/toJSON`.

        Returns:
            :obj:`dict`: ``deviceId``, ``kind``, ``label`` and ``groupId``.
        """
        return {'deviceId': self.device_id, 'kind': self.kind.value, 'label': self.label, 'groupId': self.group_id}

    def __repr__(self) -> str:
        return f'{type(self).__name__}(device_id={self.device_id!r}, kind={self.kind.value!r}, label={self.label!r})'

    #: Alias for :attr:`device_id`
    deviceId: ClassVar[Alias[str]] = alias('device_id')
    #: Alias for :attr:`group_id`
    groupId: ClassVar[Alias[str]] = alias('group_id')
    #: Alias for :meth:`to_json`
    toJSON = to_json


class InputDeviceInfo(MediaDeviceInfo):
    """An input device, which is the synthetic microphone or the synthetic camera.

    See :mdn:`InputDeviceInfo`.

    Args:
        device_id (:obj:`str`): The ID of the device.
        kind (:obj:`webrtc.MediaDeviceKind`): Whether it's a microphone or a camera.
        label (:obj:`str`): The human-readable name of the device.
        group_id (:obj:`str`): The ID shared by the devices of one physical device.
        capabilities (:obj:`webrtc.MediaTrackCapabilities`): What the device can do.
    """

    def __init__(
        self,
        *,
        device_id: str,
        kind: webrtc.MediaDeviceKind,
        label: str,
        group_id: str,
        capabilities: webrtc.MediaTrackCapabilities,
    ) -> None:
        super().__init__(device_id=device_id, kind=kind, label=label, group_id=group_id)
        self._capabilities = capabilities

    def get_capabilities(self) -> webrtc.MediaTrackCapabilities:
        """Returns what the device can do. This matches :meth:`webrtc.MediaStreamTrack.get_capabilities` of its tracks.

        See :mdn:`InputDeviceInfo/getCapabilities`.

        Returns:
            :obj:`webrtc.MediaTrackCapabilities`: A copy of the capabilities.
        """
        return copy.deepcopy(self._capabilities)

    #: Alias for :meth:`get_capabilities`
    getCapabilities = get_capabilities


def _synthetic_microphone() -> InputDeviceInfo:
    return InputDeviceInfo(
        device_id=MICROPHONE_DEVICE_ID,
        kind=MediaDeviceKind.audioinput,
        label='Synthetic microphone',
        group_id=GROUP_ID,
        capabilities=MICROPHONE_CAPABILITIES,
    )


def _synthetic_camera() -> InputDeviceInfo:
    return InputDeviceInfo(
        device_id=CAMERA_DEVICE_ID,
        kind=MediaDeviceKind.videoinput,
        label='Synthetic camera',
        group_id=GROUP_ID,
        capabilities=CAMERA_CAPABILITIES,
    )


def _requested_constraints(*, requested: bool | MediaTrackConstraints) -> MediaTrackConstraints | None:
    if isinstance(requested, MediaTrackConstraints):
        return with_webidl_numbers(requested)
    return MediaTrackConstraints() if requested else None


def _initial_camera_mode(video: MediaTrackConstraints | None) -> CameraMode:
    constraints = video if video is not None else MediaTrackConstraints()
    return select_camera_mode(constraints, CAMERA_CAPABILITIES, MediaTrackSettings(), current=_DEFAULT_CAMERA_MODE)


class MediaDevices(UniformEventTarget[Literal['devicechange'], DeviceChangeEvent]):
    """The media devices of the library, which are a synthetic microphone and camera. Use :data:`webrtc.media_devices`.

    No hardware is opened. The microphone plays quiet noise and the camera draws a moving pattern. To send real
    media, write it to a :obj:`webrtc.VideoTrackGenerator` or :obj:`webrtc.MediaStreamTrackGenerator`.

    Unlike other objects, it can be used from several event loops at once, but only keeps the handlers of the loop
    that registered one last.

    See :mdn:`MediaDevices`.

    Events:
        devicechange (:obj:`webrtc.DeviceChangeEvent`): The devices changed. It never fires, because the
            devices are fixed.
    """

    __slots__ = ('__weakref__', '_camera', '_handlers', '_microphone', '_supported')

    def __init__(self) -> None:
        self._handlers = None
        self._microphone = _synthetic_microphone()
        self._camera = _synthetic_camera()
        self._supported = MediaTrackSupportedConstraints()

    @override
    def _state(self) -> LoopState | None:
        return None

    @override
    def _state_or_join(self, running: LoopState) -> LoopState:
        return running

    async def enumerate_devices(self) -> list[webrtc.MediaDeviceInfo]:
        """Lists the synthetic microphone and camera. Labels are included and no permission prompt is shown.

        See :mdn:`MediaDevices/enumerateDevices`.

        Returns:
            :obj:`list` of :obj:`webrtc.MediaDeviceInfo`: The devices, all of them :obj:`webrtc.InputDeviceInfo`.
        """
        return [self._microphone, self._camera]

    def get_supported_constraints(self) -> webrtc.MediaTrackSupportedConstraints:
        """Returns the constraints the library recognizes, which are all of them.

        See :mdn:`MediaDevices/getSupportedConstraints`.

        Returns:
            :obj:`webrtc.MediaTrackSupportedConstraints`: The constraints, with every member set to :obj:`True`.
        """
        return copy.copy(self._supported)

    async def get_user_media(self, constraints: webrtc.MediaStreamConstraints | None = None) -> webrtc.MediaStream:
        """Returns a stream with a track of the synthetic microphone, the synthetic camera, or both.

        The camera starts at 640x480 and 30 frames per second, adjusted to fit the constraints. The microphone has a
        fixed format. The constraints become the constraints of the tracks, as
        :meth:`webrtc.MediaStreamTrack.get_constraints` shows.

        See :mdn:`MediaDevices/getUserMedia`.

        Args:
            constraints (:obj:`webrtc.MediaStreamConstraints`, optional): Whether to get an audio and a video track,
                and the constraints of each.

        Returns:
            :obj:`webrtc.MediaStream`: The stream.

        Raises:
            TypeError: If neither audio nor video is requested, or a double isn't finite.
            webrtc.OverconstrainedError: If an ``exact``, ``min`` or ``max`` value is beyond what the device can
                do, like a camera more than 4096 pixels wide or faster than 120 frames per second. Other values
                are clamped to the capabilities.
        """
        constraints = constraints if constraints is not None else MediaStreamConstraints()
        audio = _requested_constraints(requested=constraints.audio)
        video = _requested_constraints(requested=constraints.video)
        if audio is None and video is None:
            msg = 'audio or video must be requested'
            raise TypeError(msg)

        if audio is not None:
            check_satisfiable(audio, MICROPHONE_CAPABILITIES, MediaTrackSettings(), kind='audio')
        if video is not None:
            check_satisfiable(video, CAMERA_CAPABILITIES, MediaTrackSettings(), kind='video')

        mode = _initial_camera_mode(video)
        native_stream = wrtc.getUserMedia(
            audio is not None, video is not None, mode.width, mode.height, mode.frame_rate
        )
        stream = MediaStream._wrap(native_stream)
        for track in stream.get_audio_tracks():
            track._native_obj._setLabel(self._microphone.label)
            store_constraints(track._native_obj, audio)
        for track in stream.get_video_tracks():
            track._native_obj._setLabel(self._camera.label)
            store_constraints(track._native_obj, video)
        return stream

    #: Alias for :meth:`enumerate_devices`
    enumerateDevices = enumerate_devices
    #: Alias for :meth:`get_supported_constraints`
    getSupportedConstraints = get_supported_constraints
    #: Alias for :meth:`get_user_media`
    getUserMedia = get_user_media


#: The media devices of the library, ``navigator.mediaDevices`` in a browser. See :mdn:`Navigator/mediaDevices`.
media_devices = MediaDevices()
#: Alias for :data:`media_devices`
mediaDevices = media_devices
