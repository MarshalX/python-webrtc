#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The rules of the comparison, on small IDL and classes."""

from __future__ import annotations

import enum
from collections import UserDict
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from tests.idl.compare import compare, python_name, snake_case
from tests.idl.spec import AVAILABLE, parse

if TYPE_CHECKING:
    import asyncio

pytestmark = pytest.mark.skipif(not AVAILABLE, reason='needs Python 3.10+, the WPT checkout and PythonMonkey')

IDL = """
enum Color { "red", "green" };
dictionary Options { boolean loud = false; required DOMString name; };
dictionary Point { double x; double y; };
interface Base : EventTarget { readonly attribute Color color; };
interface Thing : Base {
  constructor(DOMString label, optional Options options = {});
  attribute unsigned long size;
  readonly attribute DOMString sharedName;
  attribute EventHandler onping;
  Promise<undefined> start(optional Options options = {});
  undefined move(Point point);
  undefined add(DOMString... items);
  undefined sendDTMF(DOMString tones);
  static Thing create();
  undefined stopAll();
};
interface Report { readonly maplike<DOMString, object>; };
interface Stream {
  constructor();
  constructor(Stream other);
  constructor(sequence<DOMString> items);
  async_iterable<DOMString>;
  Options toJSON();
};
interface Unused {};
interface Source {
  static Source from(sequence<DOMString> items);
  undefined import(DOMString async);
};
"""


def differences(**classes: type) -> dict[str, list[str]]:
    return compare(parse({'test.idl': IDL}, {'test.idl': None}), SimpleNamespace(**classes))


class Color(str, enum.Enum):
    red = 'red'
    blue = 'blue'


@dataclass
class Options:
    name: str = ''
    loud: bool = False


class Thing:
    _events = ('ping', 'pong')
    color: Color

    def __init__(self, label: str, *, loud: bool = False) -> None:
        self._label = label
        self._loud = loud
        self.size = 0
        self.extra = 1

    @property
    def shared_name(self) -> str:
        return ''

    @shared_name.setter
    def shared_name(self, value: str) -> None: ...

    async def start(self, *, name: str, loud: bool = False) -> None: ...

    def stop_all(self) -> None: ...

    def move(self, point: dict[str, float], z: float = 0) -> None: ...

    def add(self, items: list[str]) -> None: ...

    def send_dtmf(self, tones: str) -> None: ...

    def create(self) -> Thing:
        raise NotImplementedError


Thing.sharedName = Thing.shared_name
Thing.sendDTMF = Thing.send_dtmf


class Report(UserDict[str, object]):
    pass


def test_snake_case_splits_acronyms_and_words() -> None:
    assert snake_case('insertDTMF') == 'insert_dtmf'
    assert snake_case('toJSON') == 'to_json'
    assert snake_case('sdpMLineIndex') == 'sdp_m_line_index'


def test_a_python_keyword_gets_an_underscore() -> None:
    assert python_name('from') == 'from_'
    assert python_name('frame') == 'frame'


def test_a_definition_python_lacks_is_missing() -> None:
    found = differences()
    assert found['Unused'] == ['missing interface']
    assert found['Color'] == ['missing enum']
    assert found['Point'] == ['missing dictionary']


def test_extra_and_missing_enum_values_are_found() -> None:
    assert differences(Color=Color)['Color'] == ["extra value 'blue'", "missing value 'green'"]


def test_a_member_that_should_be_required_is_found() -> None:
    assert differences(Options=Options)['Options'] == ['name: should be required']


def test_each_kind_of_difference_of_an_interface_is_found() -> None:
    assert differences(Thing=Thing, Color=Color)['Thing'] == [
        'add(items): should be optional',
        'add(items): should be variadic',
        'constructor(options.name): missing member',
        'create: should be static',
        'extra: extra member',
        'move(point): type lacks Point',
        'move(z): extra argument',
        'onpong: extra event',
        'sharedName: should be read-only',
        'stopAll: missing camelCase alias',
    ]


def test_wrong_types_and_renamed_arguments_are_found() -> None:
    class Other:
        color: str

        def move(self, where: Options) -> None: ...

        async def create(self) -> None: ...

    found = differences(Base=Other, Thing=type('Thing', (Other,), {}))
    assert 'color: type lacks Color' in found['Base']
    assert 'move(point): named where' in found['Thing']
    assert 'create: should not be async' in found['Thing']
    assert 'create: should be static' in found['Thing']


def test_a_partial_maplike_lacks_its_keys() -> None:
    class Partial:
        def __getitem__(self, key: str) -> object: ...

    assert 'Report' not in differences(Report=Report, Color=Color)
    assert 'maplike: missing keys' in differences(Report=Partial)['Report']


def test_future_counts_as_async() -> None:
    class Thing:
        def start(self) -> asyncio.Future[None]:
            raise NotImplementedError

    assert 'start: should be async' not in differences(Thing=Thing)['Thing']


class Stream:
    def __init__(self, items: list[str] | Stream | None = None) -> None: ...

    def __aiter__(self) -> Stream:
        return self

    def values(self) -> Stream:
        return self

    def to_json(self) -> dict[str, object]:
        return dict(vars(self))


Stream.toJSON = Stream.to_json


def test_overloads_merge_into_optional_parameters() -> None:
    assert 'Stream' not in differences(Stream=Stream)


def test_positional_only_parameters_match_by_position() -> None:
    class Renamed:
        def __init__(self, source: list[str] | None = None, /) -> None: ...

        def __aiter__(self) -> Renamed:
            return self

        def values(self) -> Renamed:
            return self

        def to_json(self) -> Options:
            return Options(**vars(self))

    Renamed.toJSON = Renamed.to_json
    assert differences(Stream=Renamed)['Stream'] == ['toJSON(): should return a dict']


def test_a_class_without_aiter_is_not_async_iterable() -> None:
    class Plain:
        def to_json(self) -> dict[str, object]:
            return dict(vars(self))

    Plain.toJSON = Plain.to_json
    assert differences(Stream=Plain)['Stream'] == [
        'async_iterable: missing __aiter__',
        'async_iterable: missing values',
    ]


def test_extras_of_a_base_are_reported_once() -> None:
    class Loud(Thing):
        pass

    found = differences(Base=Thing, Thing=Loud, Color=Color)
    assert 'extra: extra member' in found['Base']
    assert 'extra: extra member' not in found['Thing']


def test_keywords_take_a_trailing_underscore() -> None:
    class Source:
        @staticmethod
        def from_(items: list[str]) -> Source:
            raise NotImplementedError

        def import_(self, async_: str) -> None: ...

    assert 'Source' not in differences(Source=Source)
    assert differences(Source=type('Source', (), {}))['Source'] == ['from: missing method', 'import: missing method']
