#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Compares the public API with its snapshot, tests/repo_rules/public_api.txt: names, signatures, enum values, bases.

python3 scripts/public_api.py --check     # part of make lint
python3 scripts/public_api.py --update    # after a change made on purpose; review the diff

The extension and the frameworks of the adapters are replaced by stubs, so this needs only typing_extensions.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import enum
import importlib
import inspect
import re
import sys
from importlib.abc import Loader, MetaPathFinder
from importlib.machinery import BuiltinImporter, FrozenImporter, PathFinder
from importlib.util import spec_from_loader
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, get_origin
from unittest.mock import MagicMock

from typing_extensions import override

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from importlib.machinery import ModuleSpec

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / 'tests' / 'repo_rules' / 'public_api.txt'
SOURCES = ROOT / 'python-webrtc' / 'python'

CORE_MODULES = ('webrtc', 'webrtc.openh264', 'webrtc.loopback')
ADAPTERS = ('aiortc', 'pipecat')
FRAMEWORKS = frozenset({'av', 'fastapi', 'loguru', 'numpy', 'pipecat', 'pydantic', 'pyee'})
CALLED_BY_SYNTAX = frozenset({
    '__init__',
    '__enter__',
    '__exit__',
    '__aenter__',
    '__aexit__',
    '__aiter__',
    '__iter__',
    '__eq__',
    '__hash__',
    '__len__',
    '__getitem__',
    '__bytes__',
    '__buffer__',
})


class PythonWebRTCExceptionBase(Exception):  # ruff: ignore[error-suffix-on-exception-name]
    """Stands in for the error of the extension with this name."""


class PythonWebRTCException(PythonWebRTCExceptionBase):
    """Stands in for the error of the extension with this name."""


class FrameworkClass:
    """Whatever an adapter takes from a framework: a base class, or a decorator with arguments."""

    def __init__(self, *_arguments: object) -> None:
        """Takes the arguments of any decorator."""

    def __call__(self, decorated: Callable[..., object]) -> Callable[..., object]:
        return decorated


class FrameworkModule(ModuleType):
    """A module with a class for any name."""

    @override
    def __getattr__(self, name: str) -> type:
        if name.startswith('__'):
            raise AttributeError(name)
        return type(name, (FrameworkClass,), {})


class FrameworkImporter(MetaPathFinder, Loader):
    """Makes the frameworks importable."""

    @override
    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        framework, _, _ = fullname.partition('.')
        return spec_from_loader(fullname, self, is_package=True) if framework in FRAMEWORKS else None

    @override
    def create_module(self, spec: ModuleSpec) -> ModuleType:
        return FrameworkModule(spec.name)

    @override
    def exec_module(self, module: ModuleType) -> None:
        """Has nothing to run."""


def _import_sources_without_building_the_extension() -> None:
    sys.modules['wrtc'] = MagicMock(
        PythonWebRTCExceptionBase=PythonWebRTCExceptionBase, PythonWebRTCException=PythonWebRTCException
    )
    sys.meta_path[:] = [FrameworkImporter(), BuiltinImporter, FrozenImporter, PathFinder]
    sys.path.insert(0, str(SOURCES))


def _if_postponed(annotation: object) -> object:
    # cpython: an evaluated annotation is printed differently from version to version
    return annotation if annotation is None or isinstance(annotation, str) else inspect.Signature.empty


def _signature_of(function: Callable[..., object]) -> str:
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        return '(?)'

    parameters = [
        parameter.replace(annotation=_if_postponed(parameter.annotation)) for parameter in signature.parameters.values()
    ]
    text = str(signature.replace(parameters=parameters, return_annotation=_if_postponed(signature.return_annotation)))
    return re.sub(r' at 0x[0-9a-fA-F]+', '', text)


def _describe_property(value: property) -> str:
    settable = '' if value.fset is None else ' (set)'
    annotations = getattr(value.fget, '__annotations__', {})
    returned = annotations.get('return')
    return f'property{settable} -> {returned}' if isinstance(returned, str) else f'property{settable}'


def _describe_value(value: object) -> str:
    if isinstance(value, property):
        return _describe_property(value)
    if isinstance(value, (staticmethod, classmethod)):
        return f'{type(value).__name__}{_signature_of(value.__func__)}'
    if inspect.isfunction(value):
        prefix = 'async ' if inspect.iscoroutinefunction(value) else ''
        return f'{prefix}def{_signature_of(value)}'
    return f'{type(value).__name__} = {value}' if isinstance(value, (int, float)) else type(value).__name__


def _describe_class(path: str, cls: type) -> Iterator[str]:
    is_enum = issubclass(cls, enum.Enum)
    bases = cls.__bases__ if is_enum else cls.__mro__[1:-1]
    yield f'{path}: class({", ".join(base.__name__ for base in bases)})'

    if is_enum:
        for item in cls:
            yield f'{path}.{item.name} = {item.value!r}'
        return

    members = {name: _describe_value(member) for name, member in vars(cls).items()}
    annotations: dict[str, object] = vars(cls).get('__annotations__', {})
    members.update({name: annotation for name, annotation in annotations.items() if isinstance(annotation, str)})
    for name, description in sorted(members.items()):
        if not name.startswith('_') or name in CALLED_BY_SYNTAX:
            yield f'{path}.{name}: {description}'

    events = getattr(cls, '_events', ())
    if len(events) > 0:
        yield f'{path} events: {", ".join(events)}'


def _names_defined_or_exported(module: ModuleType) -> list[str]:
    names = set(getattr(module, '__all__', ()))
    for node in ast.parse(inspect.getsource(module)).body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(target.id for target in targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.ImportFrom):
            names.update(alias.name for alias in node.names if alias.name == alias.asname)
    return sorted(name for name in names if not name.startswith('_'))


def _adapter_modules() -> Iterator[str]:
    for adapter in ADAPTERS:
        for path in sorted((SOURCES / 'webrtc' / adapter).rglob('*.py')):
            parts = path.relative_to(SOURCES).with_suffix('').parts
            name = '.'.join(parts[:-1] if parts[-1] == '__init__' else parts)
            if '._' not in name:
                yield name


def _current_api() -> Iterator[str]:
    first_paths: dict[type, str] = {}
    for module_name in (*CORE_MODULES, *_adapter_modules()):
        module = importlib.import_module(module_name)
        for name in _names_defined_or_exported(module):
            path = f'{module_name}.{name}'
            value = getattr(module, name)
            if get_origin(value) is not None:
                yield f'{path}: type alias'
            elif isinstance(value, type) and value in first_paths:
                yield f'{path} = {first_paths[value]}'
            elif isinstance(value, type):
                first_paths[value] = path
                yield from _describe_class(path, value)
            else:
                yield f'{path}: {_describe_value(value)}'


def main() -> int:
    """Checks or writes the snapshot."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--check', action='store_true')
    action.add_argument('--update', action='store_true')
    arguments = parser.parse_args()

    _import_sources_without_building_the_extension()
    current = list(_current_api())
    if arguments.update:
        SNAPSHOT.write_text('\n'.join(current) + '\n', encoding='utf-8')
        return 0

    accepted = SNAPSHOT.read_text(encoding='utf-8').splitlines()
    difference = list(difflib.unified_diff(accepted, current, SNAPSHOT.name, 'the sources', n=0, lineterm=''))
    if len(difference) == 0:
        return 0

    print('\n'.join(difference))
    print('The public API changed. If on purpose, run python3 scripts/public_api.py --update', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
