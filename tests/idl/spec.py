#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The interfaces, dictionaries and enums of the specifications the library implements, merged from WPT IDL files.

Partials, used dictionaries and enums follow the definitions taken from :data:`FILES`; typedefs always come.
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass, field
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Union

from typing_extensions import TypedDict, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Callable

WPT_ROOT = Path(__file__).resolve().parents[2] / 'wpt'

_HAS_GET_ANNOTATIONS = sys.version_info >= (3, 10)
_HAS_WPT = WPT_ROOT.is_dir()
_HAS_PARSER = find_spec('pythonmonkey') is not None
AVAILABLE = _HAS_GET_ANNOTATIONS and _HAS_WPT and _HAS_PARSER

ALL_DEFINITIONS = None
FILES: dict[str, set[str] | None] = {
    'webrtc.idl': ALL_DEFINITIONS,
    'webrtc-ice.idl': ALL_DEFINITIONS,
    'webrtc-priority.idl': ALL_DEFINITIONS,
    'webrtc-svc.idl': ALL_DEFINITIONS,
    'webrtc-stats.idl': ALL_DEFINITIONS,
    'webrtc-encoded-transform.idl': ALL_DEFINITIONS,
    'webrtc-extensions.idl': ALL_DEFINITIONS,
    'webrtc-identity.idl': {'RTCError', 'RTCErrorInit'},
    'mediacapture-streams.idl': ALL_DEFINITIONS,
    'mediacapture-transform.idl': ALL_DEFINITIONS,
    'mst-content-hint.idl': ALL_DEFINITIONS,
    'webcodecs.idl': {'VideoFrame', 'AudioData'},
    'streams.idl': {
        'ReadableStream',
        'ReadableStreamDefaultReader',
        'ReadableStreamDefaultController',
        'WritableStream',
        'WritableStreamDefaultWriter',
        'WritableStreamDefaultController',
        'TransformStream',
        'TransformStreamDefaultController',
    },
    'FileAPI.idl': {'Blob'},
    'geometry.idl': {'DOMRectReadOnly'},
    'webcrypto.idl': set(),
}


class IdlType(TypedDict):
    type: str | None
    generic: str
    nullable: bool
    union: bool
    idlType: str | list[IdlType]


class Argument(TypedDict):
    type: Literal['argument']
    name: str
    idlType: IdlType
    optional: bool
    variadic: bool


class Attribute(TypedDict):
    type: Literal['attribute']
    name: str
    idlType: IdlType
    special: str
    readonly: bool


class Operation(TypedDict):
    type: Literal['operation']
    name: str
    idlType: IdlType
    arguments: list[Argument]
    special: str


class Constructor(TypedDict):
    type: Literal['constructor']
    arguments: list[Argument]


class Const(TypedDict):
    type: Literal['const']
    name: str
    idlType: IdlType


class Field(TypedDict):
    type: Literal['field']
    name: str
    idlType: IdlType
    required: bool


class Declaration(TypedDict):
    type: Literal['iterable', 'async_iterable', 'maplike', 'setlike']
    idlType: list[IdlType]
    arguments: list[Argument]
    readonly: bool


Member = Union[Attribute, Operation, Constructor, Const, Field, Declaration]


class Container(TypedDict):
    type: Literal['interface', 'interface mixin', 'dictionary', 'namespace', 'callback interface']
    name: str
    inheritance: str | None
    members: list[Member]
    partial: bool
    file: str


class EnumValue(TypedDict):
    type: Literal['enum-value']
    value: str


class Enum(TypedDict):
    type: Literal['enum']
    name: str
    values: list[EnumValue]
    file: str


class Typedef(TypedDict):
    type: Literal['typedef']
    name: str
    idlType: IdlType
    file: str


class Callback(TypedDict):
    type: Literal['callback']
    name: str
    idlType: IdlType
    arguments: list[Argument]
    file: str


class Includes(TypedDict):
    type: Literal['includes']
    target: str
    includes: str
    file: str


Node = Union[Container, Enum, Typedef, Callback, Includes]


@dataclass
class Definition:
    name: str
    kind: Literal['interface', 'dictionary', 'enum']
    parent: str | None = None
    members: list[Member] = field(default_factory=list)
    values: list[str] = field(default_factory=list)


@dataclass
class Spec:
    definitions: dict[str, Definition]
    typedefs: dict[str, IdlType]

    def lineage(self, name: str) -> list[Definition]:
        """The definition and its ancestors that are part of the spec, nearest first."""
        chain: list[Definition] = []
        current: str | None = name
        while current is not None and current in self.definitions:
            chain.append(self.definitions[current])
            current = self.definitions[current].parent
        return chain

    def members(self, name: str) -> list[Member]:
        """The members of a definition, inherited ones included."""
        return [member for definition in self.lineage(name) for member in definition.members]

    def fields(self, name: str) -> list[Field]:
        """The members of a dictionary, inherited ones included."""
        return [member for member in self.members(name) if member['type'] == 'field']

    def named_types(
        self, idl_type: IdlType | list[IdlType] | str, known: Callable[[str], bool] | None = None
    ) -> set[str]:
        """The definitions a type refers to through unions, generics and typedefs, but not ``known`` typedefs."""
        if isinstance(idl_type, list):
            none: set[str] = set()
            return none.union(*(self.named_types(item, known) for item in idl_type))
        if isinstance(idl_type, dict):
            return self.named_types(idl_type['idlType'], known)
        if idl_type in self.typedefs:
            skip = known is not None and known(idl_type)
            return set() if skip else self.named_types(self.typedefs[idl_type], known)
        return {idl_type} if idl_type in self.definitions else set()

    def dictionary(self, idl_type: IdlType) -> Definition | None:
        """The dictionary a type is, unless it's a union or a generic."""
        while not idl_type['union'] and idl_type['generic'] == '' and isinstance(idl_type['idlType'], str):
            name = idl_type['idlType']
            if name in self.typedefs:
                idl_type = self.typedefs[name]
                continue
            definition = self.definitions.get(name)
            return definition if definition is not None and definition.kind == 'dictionary' else None
        return None


def load() -> Spec:
    """The spec of :data:`FILES`."""
    return parse({name: _vendored_or_wpt_path(name).read_text() for name in FILES}, FILES)


def _vendored_or_wpt_path(name: str) -> Path:
    vendored = Path(__file__).with_name(name)
    return vendored if vendored.exists() else WPT_ROOT / 'interfaces' / name


def _parse_in_a_child_process(texts: dict[str, str]) -> list[Node]:
    child = subprocess.run(
        [sys.executable, '-m', 'tests.idl.child'],
        input=json.dumps(texts),
        capture_output=True,
        text=True,
        check=True,
    )
    nodes: list[Node] = json.loads(child.stdout)
    return nodes


def parse(texts: dict[str, str], files: dict[str, set[str] | None]) -> Spec:
    """Parses IDL texts by file name and keeps the definitions each file takes, as in :data:`FILES`."""
    nodes = _parse_in_a_child_process(texts)
    typedefs = {node['name']: node['idlType'] for node in nodes if node['type'] == 'typedef'}
    spec = Spec(_definitions_with_partials_and_mixins(nodes, files), typedefs)

    taken: set[str] = set()
    for node in nodes:
        if node['type'] == 'includes' or node['name'] not in spec.definitions or _is_partial(node):
            continue
        wanted = files[node['file']]
        if wanted is ALL_DEFINITIONS or node['name'] in wanted:
            taken.add(node['name'])

    return Spec({name: spec.definitions[name] for name in sorted(_taken_and_used_by_them(spec, taken))}, spec.typedefs)


def _is_partial(node: Node) -> TypeGuard[Container]:
    return (
        node['type'] in {'interface', 'interface mixin', 'dictionary', 'namespace', 'callback interface'}
        and node['partial']
    )


def _definitions_without_partials(nodes: list[Node]) -> dict[str, Definition]:
    definitions: dict[str, Definition] = {}
    for node in nodes:
        if node['type'] in {'interface', 'dictionary'} and not node['partial']:
            members = list(node['members'])
            definitions[node['name']] = Definition(node['name'], node['type'], node['inheritance'], members)
        elif node['type'] == 'enum':
            values = [value['value'] for value in node['values']]
            definitions[node['name']] = Definition(node['name'], node['type'], values=values)
    return definitions


def _definitions_with_partials_and_mixins(
    nodes: list[Node], files: dict[str, set[str] | None]
) -> dict[str, Definition]:
    definitions = _definitions_without_partials(nodes)
    mixins: dict[str, list[Member]] = {}
    for node in nodes:
        if node['type'] == 'interface mixin':
            mixins.setdefault(node['name'], []).extend(node['members'])

    for node in nodes:
        if node['type'] == 'includes':
            if node['target'] in definitions:
                definitions[node['target']].members.extend(mixins.get(node['includes'], []))
        elif node['name'] in definitions and _is_partial(node):
            wanted = files[node['file']]
            if wanted is ALL_DEFINITIONS or node['name'] in wanted:
                definitions[node['name']].members.extend(node['members'])
    return definitions


def _types_of_a_member_and_its_arguments(member: Member) -> list[IdlType | list[IdlType]]:
    types: list[IdlType | list[IdlType]] = [] if member['type'] == 'constructor' else [member['idlType']]
    if member['type'] not in {'attribute', 'const', 'field'}:
        types += [argument['idlType'] for argument in member['arguments']]
    return types


def _taken_and_used_by_them(spec: Spec, taken: set[str]) -> set[str]:
    wanted = set(taken)
    queue = list(taken)
    while len(queue) > 0:
        definition = spec.definitions[queue.pop()]
        used: set[str] = set()
        if definition.parent is not None and definition.parent in spec.definitions:
            used.add(definition.parent)
        for member in definition.members:
            used |= {
                name
                for idl_type in _types_of_a_member_and_its_arguments(member)
                for name in spec.named_types(idl_type)
                if spec.definitions[name].kind != 'interface'
            }
        queue += used - wanted
        wanted |= used
    return wanted
