#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The constraint algorithms of Media Capture and Streams, shared by the tracks and the media devices."""

from __future__ import annotations

import copy
import json
import math
from typing import TYPE_CHECKING, Callable, NamedTuple, TypeVar, Union, cast

from typing_extensions import TypeGuard

from webrtc.exceptions import OverconstrainedError
from webrtc.models.media_track_constraints import (
    ConstrainBooleanOrDOMStringParameters,
    ConstrainBooleanParameters,
    ConstrainDOMStringParameters,
    ConstrainDoubleRange,
    ConstrainULongRange,
    DoubleRange,
    MediaTrackCapabilities,
    MediaTrackConstraints,
    MediaTrackConstraintSet,
    MediaTrackSettings,
    ULongRange,
)
from webrtc.utils.names import camel_case
from webrtc.utils.webidl import clamped_unsigned_long, restricted_double

if TYPE_CHECKING:
    import wrtc

_ConstraintSetT = TypeVar('_ConstraintSetT', bound=MediaTrackConstraintSet)
_ConstrainRange = Union[ConstrainULongRange, ConstrainDoubleRange]
_ConstraintObject = Union[
    ConstrainULongRange,
    ConstrainDoubleRange,
    ConstrainBooleanParameters,
    ConstrainDOMStringParameters,
    ConstrainBooleanOrDOMStringParameters,
]

_CONSTRAIN_RANGES = (ConstrainULongRange, ConstrainDoubleRange)
_CONSTRAINT_OBJECTS = (
    *_CONSTRAIN_RANGES,
    ConstrainBooleanParameters,
    ConstrainDOMStringParameters,
    ConstrainBooleanOrDOMStringParameters,
)

_CONSTRAINT_TYPES = cast('dict[str, type[_ConstraintObject]]', MediaTrackConstraintSet._nested_types)
_UNSIGNED_LONG_CONSTRAINTS = [name for name, kind in _CONSTRAINT_TYPES.items() if kind is ConstrainULongRange]
_DOUBLE_CONSTRAINTS = [name for name, kind in _CONSTRAINT_TYPES.items() if kind is ConstrainDoubleRange]
_VIDEO_ONLY_CONSTRAINTS = frozenset({
    'width',
    'height',
    'aspect_ratio',
    'frame_rate',
    'resize_mode',
    'facing_mode',
    'background_blur',
})
_AUDIO_ONLY_CONSTRAINTS = frozenset({
    'sample_rate',
    'sample_size',
    'channel_count',
    'echo_cancellation',
    'auto_gain_control',
    'noise_suppression',
    'latency',
    'voice_isolation',
})


class CameraMode(NamedTuple):
    """What the synthetic camera captures.

    Args:
        width: The width of its frames.
        height: The height of its frames.
        frame_rate: Its frames per second.
    """

    width: float
    height: float
    frame_rate: float


class _Bounds(NamedTuple):
    low: float
    high: float


def with_webidl_numbers(constraints: MediaTrackConstraints) -> MediaTrackConstraints:
    """A copy of the constraints whose numbers have their WebIDL types, in the advanced sets too."""
    converted = _set_with_webidl_numbers(constraints)
    if constraints.advanced is not None:
        converted.advanced = [_set_with_webidl_numbers(advanced) for advanced in constraints.advanced]
    return converted


def check_satisfiable(
    constraints: MediaTrackConstraints,
    capabilities: MediaTrackCapabilities,
    settings: MediaTrackSettings,
    *,
    kind: str,
) -> None:
    """Raises :obj:`webrtc.OverconstrainedError` for the first required constraint the source can't satisfy."""
    unsatisfiable = _first_unsatisfiable(constraints, capabilities, settings, kind=kind)
    if unsatisfiable is not None:
        name = camel_case(unsatisfiable)
        raise OverconstrainedError(name, f"The constraint {name} can't be satisfied")


def select_camera_mode(
    constraints: MediaTrackConstraints,
    capabilities: MediaTrackCapabilities,
    settings: MediaTrackSettings,
    *,
    current: CameraMode,
) -> CameraMode:
    """The camera mode nearest to the basic constraints, then to each satisfiable advanced set in order."""
    selecting: list[MediaTrackConstraintSet] = [constraints]
    advanced_sets: list[MediaTrackConstraintSet] = constraints.advanced if constraints.advanced is not None else []
    for advanced in advanced_sets:
        required = _with_exact_bare_values(advanced)
        if _first_unsatisfiable(required, capabilities, settings, kind='video') is None:
            selecting.append(required)

    width, height, frame_rate = current
    for constraint_set in selecting:
        width = _select(constraint_set.width, width, capabilities.width)
        height = _select(constraint_set.height, height, capabilities.height)
        frame_rate = _select(constraint_set.frame_rate, frame_rate, capabilities.frame_rate)
    return CameraMode(width, height, frame_rate)


def store_constraints(native: wrtc.MediaStreamTrack, constraints: MediaTrackConstraints | None) -> None:
    """Keeps the constraints on the native track, which every wrapper of it shares."""
    native._constraints = json.dumps(constraints.to_json()) if constraints is not None else None


def stored_constraints(native: wrtc.MediaStreamTrack) -> MediaTrackConstraints | None:
    """The constraints kept by :func:`store_constraints`."""
    text = native._constraints
    return MediaTrackConstraints.from_json(json.loads(text)) if text is not None else None


def _set_with_webidl_numbers(constraint_set: _ConstraintSetT) -> _ConstraintSetT:
    converted = copy.copy(constraint_set)
    for name in (*_UNSIGNED_LONG_CONSTRAINTS, *_DOUBLE_CONSTRAINTS):
        value = getattr(constraint_set, name)
        convert = clamped_unsigned_long if name in _UNSIGNED_LONG_CONSTRAINTS else restricted_double
        if isinstance(value, _CONSTRAIN_RANGES):
            setattr(converted, name, _range_with_webidl_numbers(value, name, convert))
        elif value is not None:
            setattr(converted, name, convert(value, name))
    return converted


def _range_with_webidl_numbers(
    value: _ConstrainRange, name: str, convert: Callable[[object, str], float]
) -> _ConstrainRange:
    converted = copy.copy(value)
    for part in ('exact', 'ideal', 'min', 'max'):
        number = getattr(value, part)
        if number is not None:
            setattr(converted, part, convert(number, name))
    return converted


def _with_exact_bare_values(advanced: MediaTrackConstraintSet) -> MediaTrackConstraintSet:
    required = copy.copy(advanced)
    for name, constraint_type in _CONSTRAINT_TYPES.items():
        value: object = getattr(advanced, name)
        if value is not None and not isinstance(value, _CONSTRAINT_OBJECTS):
            setattr(required, name, constraint_type.from_json({'exact': value}))
    return required


def _first_unsatisfiable(
    constraint_set: MediaTrackConstraintSet,
    capabilities: MediaTrackCapabilities,
    settings: MediaTrackSettings,
    *,
    kind: str,
) -> str | None:
    of_other_kind = _AUDIO_ONLY_CONSTRAINTS if kind == 'video' else _VIDEO_ONLY_CONSTRAINTS
    for name in _CONSTRAINT_TYPES:
        if name in of_other_kind:
            continue

        value = getattr(constraint_set, name)
        if not _is_satisfiable(value, getattr(capabilities, name), getattr(settings, name)):
            return name
    return None


def _is_satisfiable(value: object, capability: object, setting: float | str | None) -> bool:
    if not _is_required(value):
        return True
    if capability is None:
        return _allows_setting(value, setting)
    if isinstance(value, _CONSTRAIN_RANGES) and isinstance(capability, (ULongRange, DoubleRange)):
        return _overlaps(value, capability)
    return _matches(value.exact, capability)


def _is_required(value: object) -> TypeGuard[_ConstraintObject]:
    if not isinstance(value, _CONSTRAINT_OBJECTS):
        return False
    return any(getattr(value, part, None) is not None for part in ('exact', 'min', 'max'))


def _allows_setting(value: _ConstraintObject, setting: float | str | None) -> bool:
    if setting is None or not _matches(value.exact, setting):
        return False
    if isinstance(setting, str) or not isinstance(value, _CONSTRAIN_RANGES):
        return True

    allowed = _bounds(value)
    return allowed.low <= setting <= allowed.high


def _overlaps(value: _ConstrainRange, capability: ULongRange | DoubleRange) -> bool:
    allowed = _bounds(value)
    supported = _bounds(capability)
    if value.exact is not None and not supported.low <= value.exact <= supported.high:
        return False
    return allowed.low <= allowed.high and allowed.low <= supported.high and supported.low <= allowed.high


def _matches(exact: object, available: object) -> bool:
    if exact is None:
        return True
    return any(value in _as_list(available) for value in _as_list(exact))


def _as_list(value: object) -> list[object]:
    return cast('list[object]', value) if isinstance(value, list) else [value]


def _bounds(value: ULongRange | DoubleRange | None) -> _Bounds:
    low = value.min if value is not None else None
    high = value.max if value is not None else None
    return _Bounds(low if low is not None else -math.inf, high if high is not None else math.inf)


def _select(
    value: float | _ConstrainRange | None, current: float, capability: ULongRange | DoubleRange | None
) -> float:
    low, high = _bounds(capability)
    if value is None:
        selected = current
    elif not isinstance(value, _CONSTRAIN_RANGES):
        selected = value
    elif value.exact is not None:
        selected = value.exact
    else:
        allowed = _bounds(value)
        low = max(low, allowed.low)
        high = min(high, allowed.high)
        selected = value.ideal if value.ideal is not None else current
    return min(max(selected, low), high)
