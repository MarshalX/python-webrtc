#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""What is alive: native objects, factories, and the referents of weak references."""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeVar

from tests.helpers.native_objects import collect, settled_alive

if TYPE_CHECKING:
    import weakref

_T = TypeVar('_T')


def released(*refs: weakref.ref[_T]) -> bool:
    """Whether the referents are collected, after a collection."""
    collect()
    return all(ref() is None for ref in refs)


def alive_factories() -> int:
    """Factories constructed and not destroyed yet, once the count settles."""
    return settled_alive()[1]


def alive_objects() -> dict[str, int]:
    """The native objects alive by type, once releases on helper threads are done."""
    return settled_alive()[0]
