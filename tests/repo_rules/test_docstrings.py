#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The docstrings ruff can't check: the attributes of public classes and the exceptions named as users see them."""

from __future__ import annotations

import ast
import builtins
import re
import textwrap
from pathlib import Path
from typing import Union

import pytest
from typing_extensions import override

import webrtc

_Function = Union[ast.FunctionDef, ast.AsyncFunctionDef]

PACKAGE = Path(__file__).parents[2] / 'python-webrtc' / 'python' / 'webrtc'


def _modules_in(directory: str) -> list[str]:
    return [f'{directory}/{path.stem}' for path in (PACKAGE / directory).glob('*.py') if path.stem != '__init__']


MODULES = [
    '__init__',
    'enums',
    'exceptions',
    'openh264',
    'utils/dictionary',
    *sorted([*_modules_in('interfaces'), *_modules_in('models'), *_modules_in('runtime'), *_modules_in('streams')]),
]


def _attribute_name(node: ast.stmt) -> str | None:
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return node.target.id
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id
    return None


def _is_docstring(node: ast.stmt | None) -> bool:
    return isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)


def _docstring_follows(cls: ast.ClassDef, i: int) -> bool:
    after = cls.body[i + 1] if i + 1 < len(cls.body) else None
    return _is_docstring(after)


def _has_a_doc_comment(node: ast.stmt, lines: list[str]) -> bool:
    line_above = lines[node.lineno - 2]
    own_line = lines[node.lineno - 1]
    return line_above.strip().startswith('#:') or '#:' in own_line


def _in_a_section_of_the_class(cls: ast.ClassDef, node: ast.stmt) -> bool:
    docstring = ast.get_docstring(cls)
    name = _attribute_name(node)
    if docstring is None or name is None:
        return False
    return re.search(rf'^\s+{re.escape(name)}\b.*:', docstring, re.MULTILINE) is not None


def _documented(cls: ast.ClassDef, i: int, lines: list[str]) -> bool:
    node = cls.body[i]
    return _docstring_follows(cls, i) or _has_a_doc_comment(node, lines) or _in_a_section_of_the_class(cls, node)


def _undocumented(module: str) -> list[str]:
    source = (PACKAGE / f'{module}.py').read_text(encoding='UTF-8')
    lines = source.splitlines()
    missing: list[str] = []
    for cls in ast.parse(source).body:
        if not isinstance(cls, ast.ClassDef) or cls.name.startswith('_'):
            continue
        for i, node in enumerate(cls.body):
            name = _attribute_name(node)
            if name is not None and not name.startswith('_') and not _documented(cls, i, lines):
                missing.append(f'{module}: {cls.name}.{name}')
    return missing


@pytest.mark.parametrize('module', MODULES)
def test_every_public_attribute_is_documented(module: str) -> None:
    assert _undocumented(module) == []


class _RaisedByItself(ast.NodeVisitor):
    def __init__(self, function: _Function) -> None:
        self.names: set[str] = set()
        self._enclosing_handlers: list[ast.ExceptHandler] = []
        for statement in function.body:
            self.visit(statement)

    @override
    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        """Skips a nested function."""

    @override
    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        """Skips a nested function."""

    @override
    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        self._enclosing_handlers.append(node)
        self.generic_visit(node)
        _ = self._enclosing_handlers.pop()

    @override
    def visit_Raise(self, node: ast.Raise) -> None:
        exception = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
        if exception is None:
            self.names |= _caught_names(self._enclosing_handlers[-1])
            return
        if not isinstance(exception, ast.Name):
            return

        handler = next(
            (handler for handler in reversed(self._enclosing_handlers) if handler.name == exception.id), None
        )
        self.names |= {exception.id} if handler is None else _caught_names(handler)


def _caught_names(handler: ast.ExceptHandler) -> set[str]:
    if handler.type is None:
        return {'BaseException'}
    return {node.id for node in ast.walk(handler.type) if isinstance(node, ast.Name)}


def _public_name(exception: str) -> str | None:
    is_builtin = isinstance(getattr(builtins, exception, None), type)
    if is_builtin:
        return exception

    is_variable = not hasattr(webrtc, exception)
    return None if is_variable else f'webrtc.{exception}'


def _documented_exceptions(docstring: str) -> set[str]:
    section = re.search(r'^Raises:\n((?:[ ]+.*\n?|\n)+)', docstring, re.MULTILINE)
    if section is None:
        return set()
    return set(re.findall(r'^ {4}([\w.]+):', section[1], re.MULTILINE))


def _undocumented_exceptions(module: str) -> list[str]:
    source = (PACKAGE / f'{module}.py').read_text(encoding='UTF-8')
    missing: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue

        docstring = ast.get_docstring(node)
        if docstring is None or '\n' not in docstring:
            continue

        raised = {_public_name(name) for name in _RaisedByItself(node).names} - {None}
        undocumented = raised - _documented_exceptions(docstring)
        missing.extend(f'{module}: {node.name} raises {name}' for name in undocumented)
    return missing


@pytest.mark.parametrize('module', sorted([*_modules_in('interfaces'), *_modules_in('models')]))
def test_raised_exceptions_documented_by_their_public_names(module: str) -> None:
    assert _undocumented_exceptions(module) == []


@pytest.mark.parametrize(
    ('body', 'names'),
    [
        ("raise ValueError('text')", {'ValueError'}),
        ('raise ValueError', {'ValueError'}),
        ('try:\n    ...\nexcept (KeyError, OSError):\n    raise', {'KeyError', 'OSError'}),
        ('try:\n    ...\nexcept KeyError as e:\n    raise e', {'KeyError'}),
        ('def nested():\n    raise ValueError', set[str]()),
    ],
)
def test_raises_are_found(body: str, names: set[str]) -> None:
    function = ast.parse(f'def function():\n{textwrap.indent(body, "    ")}').body[0]
    assert isinstance(function, ast.FunctionDef)

    assert _RaisedByItself(function).names == names
