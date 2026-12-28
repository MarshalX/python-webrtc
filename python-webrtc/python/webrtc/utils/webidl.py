#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Conversions of Python values to the types of WebIDL, which fail with :obj:`TypeError`."""

from __future__ import annotations

import math
from enum import Enum
from typing import TYPE_CHECKING, TypeVar, cast

if TYPE_CHECKING:
    from typing_extensions import Buffer, TypeGuard

_T = TypeVar('_T')
_EnumT = TypeVar('_EnumT', bound=Enum)

MAX_UNSIGNED_LONG = 2**32 - 1


def enum_member(cls: type[_EnumT], value: object) -> _EnumT:
    """An enumeration."""
    try:
        return cls(value)
    except ValueError:
        msg = f'{value!r} is not a {cls.__name__}'
        raise TypeError(msg) from None


def optional_enum_member(cls: type[_EnumT], value: object) -> _EnumT | None:
    """A nullable enumeration."""
    return None if value is None else enum_member(cls, value)


def enum_member_or(cls: type[_EnumT], value: object, default: _T) -> _EnumT | _T:
    """An enumeration that may get members this library doesn't know."""
    try:
        return cls(value)
    except ValueError:
        return default


def is_integer(value: object) -> TypeGuard[int]:
    """Whether a value is an integer. A boolean isn't one."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value: object) -> TypeGuard[float]:
    """Whether a value is an integer or a float. A boolean isn't one."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def non_negative_integer(value: object, name: str) -> int:
    """An unsigned integer whose upper limit depends on something else."""
    if not is_integer(value) or value < 0:
        msg = f'{name} must be a non-negative integer, not {value!r}'
        raise TypeError(msg)
    return value


def timestamp_in_microseconds(value: object) -> int:
    """The timestamp of media, a ``long long``."""
    if not is_integer(value):
        msg = 'The timestamp is an integer of microseconds'
        raise TypeError(msg)
    return value


def unsigned_long(value: object, name: str) -> int:
    """``[EnforceRange] unsigned long``."""
    if not is_integer(value) or not 0 <= value <= MAX_UNSIGNED_LONG:
        msg = f'{name} must be an unsigned 32-bit integer, not {value!r}'
        raise TypeError(msg)
    return value


def clamped_unsigned_long(value: object, name: str) -> int:
    """``[Clamp] unsigned long``."""
    if not is_number(value):
        msg = f'{name} must be a number, not {value!r}'
        raise TypeError(msg)

    if math.isnan(value):
        return 0
    if math.isinf(value):
        return 0 if value < 0 else MAX_UNSIGNED_LONG
    return min(max(round(value), 0), MAX_UNSIGNED_LONG)


def restricted_double(value: object, name: str) -> float:
    """``double``, which excludes NaN and the infinities."""
    if isinstance(value, bool):
        msg = f'{name} must be a finite number, not {value!r}'
        raise TypeError(msg)
    return restricted_double_or_boolean(value, name)


def restricted_double_or_boolean(value: object, name: str) -> float:
    """``double`` that takes a boolean as 0 or 1, like WebIDL does."""
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        msg = f'{name} must be a finite number, not {value!r}'
        raise TypeError(msg)
    return value


def is_buffer(value: object) -> TypeGuard[Buffer]:
    """Whether a value is a ``BufferSource``."""
    try:
        # cpython: before 3.12, only memoryview() can tell whether an object has the buffer protocol
        _ = memoryview(cast('Buffer', value))
    except TypeError:
        return False
    return True
