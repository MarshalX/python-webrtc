#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The base class of objects that wrap a native WebRTC object."""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable, ClassVar, Generic, TypeVar, cast

from webrtc.runtime import lifetime
from webrtc.runtime.event_target import EventTarget
from webrtc.runtime.loops import leave_states_to_parent

if TYPE_CHECKING:
    from collections.abc import Iterable

    from typing_extensions import Never, Self

    import webrtc
    from webrtc.runtime.handlers import Handlers

_NativeT = TypeVar('_NativeT')


class _LeftToParent:
    __slots__ = ('id_of_native_object',)

    id_of_native_object: int

    def __init__(self, native: object) -> None:
        object.__setattr__(self, 'id_of_native_object', id(native))

    def __getattr__(self, name: str) -> object:
        msg = 'An object created before a fork belongs to the parent process, create a new one in the child'
        raise RuntimeError(msg)

    def __setattr__(self, name: str, value: object) -> None:
        _ = self.__getattr__(name)


def leave_to_parent(native: _NativeT) -> _NativeT:
    """Keeps a native object untouched in the child of a fork; returns one to use instead, which raises."""
    if isinstance(native, _LeftToParent):
        return native
    lifetime.left_to_parent.append(native)
    return cast('_NativeT', _LeftToParent(native))


class WebRTCObject(Generic[_NativeT]):
    """The base class of the objects that wrap a native object.

    A native object has one wrapper at a time, the same object wherever it's returned from.

    Args:
        native_obj (optional): The native object to wrap. If omitted, a new one of the native class is created.

    Raises:
        TypeError: If ``native_obj`` is omitted and the class has no native class.
    """

    __slots__ = ('_WebRTCObject__connection', '_WebRTCObject__obj', '__weakref__', '_handlers')

    _class: Callable[..., _NativeT] | None = None
    _one_wrapper_per_native_object: ClassVar[bool] = True
    __obj: _NativeT
    __connection: webrtc.RTCPeerConnection | None
    _handlers: Handlers | None

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        if cls._one_wrapper_per_native_object and isinstance(cls._class, type):
            lifetime.register(cls._class, cls)

    def __init__(self, native_obj: _NativeT | None = None) -> None:
        self._init_native(native_obj)
        if self._one_wrapper_per_native_object:
            lifetime.adopt(self)

    def _init_native(self, native_obj: _NativeT | None) -> None:
        if native_obj is None:
            if self._class is None:
                msg = f'{type(self).__name__} has no native class'
                raise TypeError(msg)
            native_obj = self._class()

        self.__obj = native_obj
        self.__connection = None
        self._handlers = None

    def _leave_to_parent(self) -> None:
        self.__obj = leave_to_parent(self.__obj)
        lifetime.left_to_parent.append(self._handlers)
        self._handlers = None

    @property
    def _native_obj(self) -> _NativeT:
        return self.__obj

    @property
    def _connection(self) -> webrtc.RTCPeerConnection | None:
        return self.__connection

    @_connection.setter
    def _connection(self, connection: webrtc.RTCPeerConnection | None) -> None:
        self.__connection = connection

    def _event_target(self) -> EventTarget[Never] | None:
        return self if isinstance(self, EventTarget) else None

    @classmethod
    def _default_wrapper_class(cls, _native: _NativeT, /) -> type[WebRTCObject[_NativeT]]:
        return cls

    @classmethod
    def _wrap(cls, item: _NativeT, *, connection: webrtc.RTCPeerConnection | None = None) -> Self:
        if cls._one_wrapper_per_native_object:
            obj = cast('Self', lifetime.wrap(cls, item))
        else:
            obj = cls.__new__(cls)
            obj._init_native(item)

        if connection is not None and obj._connection is None:
            obj._connection = connection

        if isinstance(obj, EventTarget):
            _ = obj._attach()
        elif connection is not None:
            _ = connection._attach()
        return obj

    @classmethod
    def _wrap_optional(
        cls, item: _NativeT | None, *, connection: webrtc.RTCPeerConnection | None = None
    ) -> Self | None:
        return cls._wrap(item, connection=connection) if item is not None else None

    @classmethod
    def _wrap_many(cls, items: Iterable[_NativeT], *, connection: webrtc.RTCPeerConnection | None = None) -> list[Self]:
        return [cls._wrap(item, connection=connection) for item in items]

    def __repr__(self) -> str:
        return f'<webrtc.{self.__class__.__name__} object at {hex(id(self))}>'

    def __eq__(self, other: object) -> bool:
        if isinstance(other, WebRTCObject):
            other_obj: object = other._native_obj
            return self._native_obj is other_obj
        return NotImplemented

    def __hash__(self) -> int:
        native = self._native_obj
        return native.id_of_native_object if isinstance(native, _LeftToParent) else id(native)


def _leave_everything_to_parent() -> None:
    for wrapper in list(lifetime.wrappers_by_native_id.values()):
        wrapper._leave_to_parent()
    leave_states_to_parent()


lifetime.in_forked_child(_leave_everything_to_parent)
