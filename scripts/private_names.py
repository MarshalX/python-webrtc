#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Keeps private names private: a name with a leading underscore is used only in the file that defines it.

python3 scripts/private_names.py    # part of make lint

A module that others may not import has a private name itself, and exports plain names. A test may look into a module
as ``module._name``, which shows that it does; the package may not. Attributes of objects are another matter.
"""

from __future__ import annotations

import ast
import sys
from typing import TYPE_CHECKING, NamedTuple

from sources import LIBRARY, ROOT, source_paths

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

IMPORT_ROOTS = (LIBRARY.parent, ROOT)
NAMES_IN_PUBLIC_SIGNATURES = frozenset({
    'webrtc.aiortc.rtcrtpreceiver._RtpEndpoint',
    'webrtc.models.native_descriptions._Description',
    'webrtc.pipecat._client._Client',
    'webrtc.streams.queuing._Strategy',
})


class Use(NamedTuple):
    """A name of another module, where a file uses it."""

    line: int
    name: str


def _is_private(name: str) -> bool:
    return name.startswith('_') and not name.endswith('__')


def _is_module(name: str) -> bool:
    paths = [root.joinpath(*name.split('.')) for root in IMPORT_ROOTS]
    return any(path.with_suffix('.py').is_file() or (path / '__init__.py').is_file() for path in paths)


def _package_of(path: Path) -> list[str]:
    root = LIBRARY.parent if LIBRARY in path.parents else ROOT
    return list(path.relative_to(root).parts[:-1])


def _imported_names(tree: ast.Module, package: list[str]) -> Iterator[tuple[ast.alias, Use]]:
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        parents = package[: len(package) - node.level + 1] if node.level > 0 else package[:0]
        module = '.'.join([*parents, node.module] if node.module is not None else parents)
        for alias in node.names:
            yield alias, Use(node.lineno, f'{module}.{alias.name}')


def _name_in_the_file(alias: ast.alias) -> str:
    return alias.name if alias.asname is None else alias.asname


def _modules_by_local_name(tree: ast.Module, package: list[str]) -> dict[str, str]:
    modules = {_name_in_the_file(alias): use.name for alias, use in _imported_names(tree, package)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update({_name_in_the_file(alias): alias.name for alias in node.names})
    return {local_name: module for local_name, module in modules.items() if _is_module(module)}


def _names_read_from_modules(tree: ast.Module, package: list[str]) -> Iterator[Use]:
    modules = _modules_by_local_name(tree, package)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            module = modules.get(ast.unparse(node.value))
            if module is not None:
                yield Use(node.lineno, f'{module}.{node.attr}')


def _private_names_of_other_modules(path: Path) -> Iterator[Use]:
    tree = ast.parse(path.read_text(encoding='utf-8'))
    package = _package_of(path)
    uses = [use for _alias, use in _imported_names(tree, package)]
    if LIBRARY in path.parents:
        uses.extend(_names_read_from_modules(tree, package))

    for use in uses:
        module, _, name = use.name.rpartition('.')
        if _is_private(name) and _is_module(module) and not _is_module(use.name):
            yield use


def main() -> int:
    """Prints the private names used outside their files."""
    unused_exceptions = set(NAMES_IN_PUBLIC_SIGNATURES)
    problems: list[str] = []
    for path in source_paths():
        if path.suffix != '.py':
            continue
        for use in _private_names_of_other_modules(path):
            if use.name in NAMES_IN_PUBLIC_SIGNATURES:
                unused_exceptions.discard(use.name)
            else:
                problems.append(f'{path.relative_to(ROOT).as_posix()}:{use.line}: {use.name} is private to its file')

    problems.extend(f'{name}: an exception for nothing' for name in sorted(unused_exceptions))
    for problem in problems:
        print(problem)
    return 0 if len(problems) == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
