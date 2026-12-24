#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""One Python wrapper per native object, keyed by its native id."""

from __future__ import annotations

import os
import threading
import weakref
from typing import TYPE_CHECKING, Callable, Protocol, TypeVar, cast

if TYPE_CHECKING:
    from webrtc.base import WebRTCObject

_N = TypeVar('_N')


class Native(Protocol):
    """A native object with an id that's never reused."""

    @property
    def _id(self) -> int: ...


def in_forked_child(function: Callable[[], object]) -> None:
    """Runs a function in the child of every fork, where only the forking thread exists."""
    if hasattr(os, 'register_at_fork'):
        os.register_at_fork(after_in_child=function)


#: what the wrappers and loop states of the parent process held, kept in the child of a fork: a thread of the parent
#: may have locked a mailbox, and a collected task would run its ``finally`` blocks here
inherited: list[object] = []

#: live wrappers by native id
wrappers: weakref.WeakValueDictionary[int, WebRTCObject[object]] = weakref.WeakValueDictionary()
# reentrant: a collection under it may run a finalizer that wraps an object
_lock = threading.RLock()
_classes: dict[type, type[WebRTCObject[object]]] = {}


def _renew_lock() -> None:
    # a thread of the parent may have held it
    global _lock  # ruff: ignore[global-statement]
    _lock = threading.RLock()


in_forked_child(_renew_lock)


def register(native_cls: type[_N], wrapper_cls: type[WebRTCObject[_N]]) -> None:
    """Registers the wrapper class of a native class; the first registration wins."""
    with _lock:
        _ = _classes.setdefault(native_cls, cast('type[WebRTCObject[object]]', wrapper_cls))


def adopt(wrapper: WebRTCObject[_N]) -> None:
    """Makes a newly constructed wrapper the one of its native object."""
    native = cast('Native', wrapper._native_obj)
    with _lock:
        wrappers[native._id] = cast('WebRTCObject[object]', wrapper)


def find(native: Native) -> WebRTCObject[object] | None:
    """Returns the live wrapper of a native object, or None."""
    with _lock:
        return wrappers.get(native._id)


def wrap(cls: type[WebRTCObject[_N]], native: _N) -> WebRTCObject[_N]:
    """Returns the live wrapper of a native object, or a new ``cls`` one that skips its constructor."""
    key = cast('Native', native)._id
    with _lock:
        wrapper = wrappers.get(key)
        if wrapper is None:
            # nothing native runs here
            created = object.__new__(cls)
            created._init_native(native)
            # a finalizer that ran meanwhile, under the same lock, may have made one
            wrapper = wrappers.setdefault(key, cast('WebRTCObject[object]', created))
    return cast('WebRTCObject[_N]', wrapper)


def wrapper_of(native: Native) -> WebRTCObject[object]:
    """Returns the wrapper of a native object, creating one of its registered class."""
    with _lock:
        wrapper = wrappers.get(native._id)
        registered = _classes.get(type(native))

    if wrapper is not None:
        return wrapper
    if registered is None:
        msg = f'no wrapper class is registered for {type(native).__name__}'
        raise TypeError(msg)
    return wrap(registered._default_wrapper_class(native), native)
