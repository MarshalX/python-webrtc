#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""MediaStreamTrack of Media Capture and Streams."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Literal, cast

from typing_extensions import override

import wrtc
from webrtc.enums import MediaStreamTrackState
from webrtc.exceptions import OverconstrainedError
from webrtc.interfaces.track_constraints import (
    CameraMode,
    check_satisfiable,
    select_camera_mode,
    store_constraints,
    stored_constraints,
    with_webidl_numbers,
)
from webrtc.models.media_track_constraints import MediaTrackCapabilities, MediaTrackConstraints, MediaTrackSettings
from webrtc.models.synthetic_devices import add_device_settings, capabilities_of
from webrtc.runtime.event import Event
from webrtc.runtime.event_target import UniformEventTarget
from webrtc.runtime.loops import LoopState
from webrtc.runtime.native_object import WebRTCObject

if TYPE_CHECKING:
    import webrtc
    from webrtc.runtime.kept import Kept


class MediaStreamTrack(
    WebRTCObject[wrtc.MediaStreamTrack], UniformEventTarget[Literal['mute', 'unmute', 'ended'], Event]
):
    """A single audio or video track. It comes from a synthetic device or a generator, or from a remote peer.

    See :mdn:`MediaStreamTrack`.

    Events:
        mute and unmute (:obj:`webrtc.Event`): The value of :attr:`muted` changed. A remote track is muted
            until media arrives, and again when it's no longer negotiated.
        ended (:obj:`webrtc.Event`): The track ended for a reason other than :meth:`stop`, for example because
            the remote peer stopped sending it.

    A live track with handlers stays alive until it ends or its event loop closes.
    """

    __slots__ = ()

    _class = wrtc.MediaStreamTrack
    _final_events = frozenset({'ended'})

    @override
    def _apply_event(self, name: str, *args: object) -> None:
        if name in {'mute', 'unmute'}:
            (muted,) = cast('tuple[bool]', args)
            self._native_obj._surfaceMuted(muted)
        elif name == 'ended':
            self._native_obj._surfaceEnded()

    @override
    def _open(self) -> bool:
        # spec: stop() fires no event, not even one already queued, unlike the end of a remote track
        return not self._native_obj._stopped

    @override
    def _over(self) -> bool:
        return self.ready_state != MediaStreamTrackState.live

    @override
    def _keeper(self) -> Kept | None:
        state_outliving_the_connection = self._state()
        return state_outliving_the_connection.kept if state_outliving_the_connection is not None else None

    @property
    def enabled(self) -> bool:
        """:obj:`bool`: Whether the track carries its source. A disabled track carries silence or black frames.

        It can still be set after the track has ended, but that has no effect.

        See :mdn:`MediaStreamTrack/enabled`.
        """
        return self._native_obj.enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._native_obj.enabled = value

    @property
    def id(self) -> str:
        """:obj:`str`: The ID of the track. A remote track gets a random UUID and doesn't use the ID its peer gave.

        See :mdn:`MediaStreamTrack/id`.
        """
        return self._native_obj.id

    @property
    def label(self) -> str:
        """:obj:`str`: The label of the source. It's empty for a generated track.

        A track of :meth:`webrtc.MediaDevices.get_user_media` has the label of its device, and a remote track has
        ``'remote audio'`` or ``'remote video'``. A clone keeps the label.

        See :mdn:`MediaStreamTrack/label`.
        """
        return self._native_obj.label

    @property
    def kind(self) -> webrtc.MediaType:
        """:obj:`webrtc.MediaType`: Whether the track carries audio or video. It stays set after the track ends.

        See :mdn:`MediaStreamTrack/kind`.
        """
        return self._native_obj.kind

    @property
    def ready_state(self) -> webrtc.MediaStreamTrackState:
        """:obj:`webrtc.MediaStreamTrackState`: Whether the track is ``live`` or has ``ended``. Ending is final.

        See :mdn:`MediaStreamTrack/readyState`.
        """
        return self._native_obj.readyState

    @property
    def muted(self) -> bool:
        """:obj:`bool`: Whether the source can't provide media for now. A remote track is muted until media arrives.

        Unlike :attr:`enabled`, the application can't change it.

        See :mdn:`MediaStreamTrack/muted`.
        """
        return self._native_obj.muted

    @property
    def content_hint(self) -> str:
        """:obj:`str`: What the track carries, so encoders can optimize for it. The default is empty, for unknown.

        Audio accepts ``'speech'``, ``'speaking'`` and ``'music'``. Video accepts ``'motion'``, ``'detail'`` and
        ``'text'``. Other values are ignored, as are the values meant for the other kind.

        See :mdn:`MediaStreamTrack/contentHint`.
        """
        return self._native_obj.contentHint

    @content_hint.setter
    def content_hint(self, value: str) -> None:
        self._native_obj.contentHint = str(value)

    def get_settings(self) -> MediaTrackSettings:
        """Returns what the track carries now.

        The settings hold the size and frame rate of the last frames seen and the format of the audio. Tracks of
        :meth:`webrtc.MediaDevices.get_user_media` also report the device, and its format before media flows.
        Members that aren't known yet are :obj:`None`.

        See :mdn:`MediaStreamTrack/getSettings`.

        Returns:
            :obj:`webrtc.MediaTrackSettings`: The settings.
        """
        native = self._native_obj._settings()
        settings = MediaTrackSettings()

        width = native.get('width')
        height = native.get('height')
        if width is not None and height is not None:
            settings.width = width
            settings.height = height
            settings.aspect_ratio = width / height if height != 0 else None
            settings.frame_rate = native.get('frame_rate')
        if 'sample_rate' in native:
            settings.sample_rate = native.get('sample_rate')
            settings.sample_size = native.get('sample_size')
            settings.channel_count = native.get('channel_count')

        add_device_settings(settings, native.get('device'))
        return settings

    def get_capabilities(self) -> MediaTrackCapabilities:
        """Returns what the source of the track can do.

        Only the synthetic camera and microphone of :meth:`webrtc.MediaDevices.get_user_media` have capabilities.
        For remote and generated tracks every member is :obj:`None`.

        See :mdn:`MediaStreamTrack/getCapabilities`.

        Returns:
            :obj:`webrtc.MediaTrackCapabilities`: The capabilities.
        """
        return capabilities_of(self._native_obj._settings().get('device'))

    def get_constraints(self) -> MediaTrackConstraints:
        """Returns the last constraints of :meth:`apply_constraints` or :meth:`~webrtc.MediaDevices.get_user_media`.

        See :mdn:`MediaStreamTrack/getConstraints`.

        Returns:
            :obj:`webrtc.MediaTrackConstraints`: The constraints, none by default.
        """
        constraints = stored_constraints(self._native_obj)
        return constraints if constraints is not None else MediaTrackConstraints()

    def apply_constraints(self, constraints: MediaTrackConstraints | None = None) -> asyncio.Future[None]:
        """Applies constraints to the track, checking them against :meth:`get_capabilities` or the current settings.

        Only the synthetic camera of :meth:`webrtc.MediaDevices.get_user_media` reacts, by changing its size and
        frame rate. The sources of other tracks stay as they are, and the constraints are only checked and kept. On
        an ended track, only the numbers are checked and the constraints aren't kept.

        See :mdn:`MediaStreamTrack/applyConstraints`.

        Args:
            constraints (:obj:`webrtc.MediaTrackConstraints`, optional): The constraints, none to remove them.

        Returns:
            :obj:`asyncio.Future`: Done once applied. It fails with :obj:`webrtc.OverconstrainedError` if a
            required constraint can't be satisfied, or with :obj:`TypeError` if a double isn't finite. A failure
            leaves the track as it was.
        """
        future = asyncio.get_running_loop().create_future()
        try:
            self._apply_constraints(constraints if constraints is not None else MediaTrackConstraints())
            future.set_result(None)
        except (OverconstrainedError, TypeError) as e:
            future.set_exception(e)
        return future

    def _apply_constraints(self, constraints: MediaTrackConstraints) -> None:
        constraints = with_webidl_numbers(constraints)
        if self.ready_state == 'ended':
            return

        capabilities = self.get_capabilities()
        settings = self.get_settings()
        check_satisfiable(constraints, capabilities, settings, kind=self.kind)

        camera = self._native_obj._camera()
        if camera is not None:
            current = CameraMode(*camera)
            mode = select_camera_mode(constraints, capabilities, settings, current=current)
            if mode != current:
                _ = self._native_obj._reconfigureCamera(int(mode.width), int(mode.height), float(mode.frame_rate))
        store_constraints(self._native_obj, constraints)

    def clone(self) -> webrtc.MediaStreamTrack:
        """Returns a new track with a new :attr:`id`, sharing the source of this one.

        The clone keeps :attr:`label`, :attr:`enabled`, :attr:`content_hint`, the constraints and the device, and ends
        if this does.

        See :mdn:`MediaStreamTrack/clone`.

        Returns:
            :obj:`webrtc.MediaStreamTrack`: The clone.
        """
        return self._wrap(self._native_obj.clone())

    def stop(self) -> None:
        """Stops the track and detaches it from its source. :attr:`ready_state` becomes ``ended`` with no event.

        Its sender sends silence or a black frame a second; clones keep their media.
        See :mdn:`MediaStreamTrack/stop`.
        """
        self._let_go(LoopState.find(self._native_obj.stop()))

    #: Alias for :attr:`ready_state`
    readyState = ready_state
    #: Alias for :attr:`content_hint`
    contentHint = content_hint
    #: Alias for :meth:`get_settings`
    getSettings = get_settings
    #: Alias for :meth:`get_capabilities`
    getCapabilities = get_capabilities
    #: Alias for :meth:`get_constraints`
    getConstraints = get_constraints
    #: Alias for :meth:`apply_constraints`
    applyConstraints = apply_constraints
