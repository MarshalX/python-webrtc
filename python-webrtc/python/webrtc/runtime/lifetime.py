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
    from webrtc.runtime.native_object import WebRTCObject

_N = TypeVar('_N')


class Native(Protocol):
    """A native object with an id that's never reused."""

    @property
    def _id(self) -> int: ...


# cpython: threading resets its own locks after a fork with these methods
class _ResetAfterFork(Protocol):
    def _is_owned(self) -> bool: ...

    def _at_fork_reinit(self) -> None: ...


def in_forked_child(function: Callable[[], object]) -> None:
    """Runs a function in the child of every fork, where only the forking thread exists."""
    if hasattr(os, 'register_at_fork'):
        os.register_at_fork(after_in_child=function)


def fork_safe_lock() -> threading.RLock:
    """A lock that no thread of the parent process holds in the child of a fork.

    It's re-entrant, as the garbage collector may run a finalizer under it that takes it again.

    Returns:
        :obj:`threading.RLock`: The lock.
    """
    lock = threading.RLock()
    inherited_lock = cast('_ResetAfterFork', lock)

    def free_from_other_threads() -> None:
        if not inherited_lock._is_owned():
            inherited_lock._at_fork_reinit()

    in_forked_child(free_from_other_threads)
    return lock


# race: destroying them in the child of a fork may run `finally` blocks, or wait for threads and locks of the parent
left_to_parent: list[object] = []

wrappers_by_native_id: weakref.WeakValueDictionary[int, WebRTCObject[object]] = weakref.WeakValueDictionary()
_lock = fork_safe_lock()
_classes: dict[type, type[WebRTCObject[object]]] = {}


def register(native_cls: type[_N], wrapper_cls: type[WebRTCObject[_N]]) -> None:
    """Registers the wrapper class of a native class; the first registration wins."""
    with _lock:
        _ = _classes.setdefault(native_cls, cast('type[WebRTCObject[object]]', wrapper_cls))


def adopt(wrapper: WebRTCObject[_N]) -> None:
    """Makes a newly constructed wrapper the one of its native object."""
    native = cast('Native', wrapper._native_obj)
    with _lock:
        wrappers_by_native_id[native._id] = cast('WebRTCObject[object]', wrapper)


def find(native: Native) -> WebRTCObject[object] | None:
    """Returns the live wrapper of a native object, or None."""
    with _lock:
        return wrappers_by_native_id.get(native._id)


def wrap(cls: type[WebRTCObject[_N]], native: _N) -> WebRTCObject[_N]:
    """Returns the live wrapper of a native object, or a new ``cls`` one that skips its constructor."""
    key = cast('Native', native)._id
    with _lock:
        wrapper = wrappers_by_native_id.get(key)
        if wrapper is None:
            created = object.__new__(cls)
            created._init_native(native)
            # race: a finalizer run by these allocations, under the same lock, may have made one
            wrapper = wrappers_by_native_id.setdefault(key, cast('WebRTCObject[object]', created))
    return cast('WebRTCObject[_N]', wrapper)


def wrapper_of(native: Native) -> WebRTCObject[object]:
    """Returns the wrapper of a native object, creating one of its registered class."""
    with _lock:
        wrapper = wrappers_by_native_id.get(native._id)
        registered = _classes.get(type(native))

    if wrapper is not None:
        return wrapper
    if registered is None:
        msg = f'no wrapper class is registered for {type(native).__name__}'
        raise TypeError(msg)
    return wrap(registered._default_wrapper_class(native), native)
