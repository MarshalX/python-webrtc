#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The annotations of the public API resolve at run time, which libraries built on them rely on."""

from __future__ import annotations

import inspect
import sys
from pathlib import Path
from typing import TYPE_CHECKING, get_args, get_type_hints

import pytest
from typing_extensions import Never

import webrtc
from webrtc import AnyHandler, Handler

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

ANNOTATED_WITH_TYPING_ONLY_IMPORTS = Path(__file__).with_name('unresolved_type_hints.txt')


def _functions(cls: type) -> Iterator[tuple[str, Callable[..., object]]]:
    for name, member in vars(cls).items():
        is_public = not name.startswith('_') or name == '__init__'
        function: object = member.fget if isinstance(member, property) else inspect.unwrap(getattr(cls, name))
        if is_public and inspect.isroutine(function):
            yield name, function


def _annotated() -> Iterator[tuple[str, type | Callable[..., object]]]:
    for name in webrtc.__all__:
        member: object = getattr(webrtc, name)
        if inspect.isclass(member):
            yield name, member
            for function_name, function in _functions(member):
                yield f'{name}.{function_name}', function
        elif inspect.isfunction(member):
            yield name, member


def _resolves(annotated: type | Callable[..., object]) -> bool:
    try:
        _ = get_type_hints(annotated)
    except NameError:
        return False
    return True


def test_handler_types_resolve_where_only_they_are_imported() -> None:
    def watch(handler: Handler, stored: AnyHandler) -> None: ...

    hints = get_type_hints(watch, globalns={'Handler': Handler, 'AnyHandler': AnyHandler})

    assert get_args(hints['handler']) == ([webrtc.Event], object)
    assert get_args(hints['stored']) == ([Never], object)


@pytest.mark.skipif(sys.version_info < (3, 10), reason='X | Y annotations need 3.10')
def test_annotations_resolve() -> None:
    known = ANNOTATED_WITH_TYPING_ONLY_IMPORTS.read_text(encoding='UTF-8').splitlines()

    assert sorted(name for name, annotated in _annotated() if not _resolves(annotated)) == known


def _annotations(cls: type) -> dict[str, object]:
    annotations: dict[str, object] = getattr(cls, '__annotations__', {})
    return annotations


def test_class_variables_have_a_type() -> None:
    classes = [cls for _, cls in _annotated() if inspect.isclass(cls)]

    assert [cls.__name__ for cls in classes if 'ClassVar' in _annotations(cls).values()] == []
