#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""scripts/ratchet.py on a small repository with planted violations."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING, NamedTuple

import pytest

from tests.helpers.process import ROOT

if TYPE_CHECKING:
    from pathlib import Path

LIBRARY = 'python-webrtc/python/webrtc'
MODULE = f'{LIBRARY}/module.py'
CPP_SOURCE = 'python-webrtc/cpp/src/source.cpp'
SECTIONS = ('file', 'class', 'tagged', 'reasons')

FILE_LIMIT = 400
CLASS_LIMIT = 250


class Result(NamedTuple):
    passed: bool
    output: str


class Repository:
    """A copy of the script with sources of its own."""

    def __init__(self, root: Path) -> None:
        self.root = root
        ignored = shutil.ignore_patterns('__pycache__', 'debug', 'ratchet.json')
        shutil.copytree(ROOT / 'scripts', root / 'scripts', ignore=ignored)
        own_sources = [path.relative_to(root).as_posix() for path in (root / 'scripts').rglob('*.py')]
        excluded = json.dumps(['*.pyi', f'{LIBRARY}/copied.py', *own_sources], indent=4)
        self.write('pyproject.toml', f'extend-exclude = {excluded}\n')
        self.write('docs/source/api/documented.rst', '.. automodule:: webrtc.utils.documented\n')
        self.write_baseline()

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')

    def write_baseline(self, **sections: dict[str, int] | dict[str, str]) -> None:
        content = {section: sections.get(section, {}) for section in SECTIONS}
        self.write('scripts/ratchet.json', json.dumps(content))

    def baseline(self, section: str) -> dict[str, object]:
        content = json.loads((self.root / 'scripts' / 'ratchet.json').read_text(encoding='utf-8'))
        entries: dict[str, object] = content[section]
        return entries

    def ratchet(self, *arguments: str) -> Result:
        completed = subprocess.run(
            [sys.executable, 'scripts/ratchet.py', *arguments],
            cwd=self.root,
            capture_output=True,
            text=True,
            encoding='utf-8',
            check=False,
        )
        assert 'Traceback' not in completed.stderr, completed.stderr
        return Result(completed.returncode == 0, completed.stdout + completed.stderr)

    def refused_comments(self, path: str) -> list[str]:
        """The refused comments of a source as ``line: text``."""
        advice = ': say it with a name, a type or a test'
        lines = self.ratchet().output.splitlines()
        return [line[len(path) + 1 : -len(advice)] for line in lines if line.startswith(path) and line.endswith(advice)]


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    return Repository(tmp_path)


def _statements(count: int) -> str:
    return 'value = 1\n' * count


def _class_of(line_count: int) -> str:
    return 'class Large:\n' + '    value = 1\n' * (line_count - 1)


def test_a_new_file_and_class_up_to_the_limit_pass(repository: Repository) -> None:
    repository.write(MODULE, _class_of(CLASS_LIMIT) + _statements(FILE_LIMIT - CLASS_LIMIT))
    assert repository.ratchet().passed


def test_a_new_file_over_the_limit_fails(repository: Repository) -> None:
    repository.write(MODULE, _statements(FILE_LIMIT + 1))

    result = repository.ratchet()

    assert not result.passed
    assert f'{MODULE}: 401 lines of code, the limit is 400' in result.output


def test_a_new_class_over_the_limit_fails(repository: Repository) -> None:
    repository.write(MODULE, _class_of(CLASS_LIMIT + 1))

    result = repository.ratchet()

    assert not result.passed
    assert f'{MODULE}::Large: 251 lines of code, the limit is 250' in result.output


def test_a_new_cpp_file_over_the_limit_fails(repository: Repository) -> None:
    repository.write(CPP_SOURCE, 'int value = 1;\n' * (FILE_LIMIT + 1))
    assert f'{CPP_SOURCE}: 401 lines of code' in repository.ratchet().output


def test_documentation_comments_and_blank_lines_are_not_code(repository: Repository) -> None:
    docstring = '"""A module.\n' + '\n' * FILE_LIMIT + '"""\n'
    repository.write(MODULE, docstring + '\n' * FILE_LIMIT + '# fmt: off\n' + _statements(1))
    repository.write(CPP_SOURCE, '/* NOLINT */\n' + '\n' * FILE_LIMIT + 'int value = 1;\n')
    assert repository.ratchet().passed


def test_a_known_file_cannot_grow(repository: Repository) -> None:
    repository.write_baseline(file={MODULE: 500})
    repository.write(MODULE, _statements(500))
    assert repository.ratchet().passed

    repository.write(MODULE, _statements(501))
    assert f'{MODULE}: 501 lines of code, the limit is 500' in repository.ratchet().output

    assert not repository.ratchet('--update').passed
    assert repository.baseline('file') == {MODULE: 500}


@pytest.mark.parametrize(('size', 'updated'), [(450, {MODULE: 450}), (FILE_LIMIT, {})])
def test_a_smaller_file_asks_for_an_update(repository: Repository, size: int, updated: dict[str, int]) -> None:
    repository.write_baseline(file={MODULE: 500}, reasons={MODULE: 'a table'})
    repository.write(MODULE, _statements(size))

    result = repository.ratchet()
    assert not result.passed
    assert 'run --update' in result.output

    assert repository.ratchet('--update').passed
    assert repository.baseline('file') == updated
    assert repository.baseline('reasons').keys() == updated.keys()
    assert repository.ratchet().passed


def test_an_entry_of_a_deleted_file_is_stale(repository: Repository) -> None:
    repository.write_baseline(tagged={MODULE: 2})
    assert not repository.ratchet().passed
    assert repository.ratchet('--update').passed
    assert repository.baseline('tagged') == {}


@pytest.mark.parametrize('reasons', [{MODULE: ' '}, {MODULE: 'a table', CPP_SOURCE: 'deleted'}])
def test_a_reason_is_not_empty_and_has_an_entry(repository: Repository, reasons: dict[str, str]) -> None:
    repository.write_baseline(file={MODULE: 401}, reasons=reasons)
    repository.write(MODULE, _statements(401))
    assert 'an empty reason' in repository.ratchet().output
    assert not repository.ratchet().passed


def test_growth_is_accepted_only_by_its_own_command(repository: Repository) -> None:
    repository.write_baseline(file={MODULE: 401}, reasons={MODULE: 'a table'})
    repository.write(MODULE, _statements(402))

    assert f'{MODULE}: 402' in repository.ratchet('--accept-growth').output

    assert repository.baseline('file') == {MODULE: 402}
    assert repository.baseline('reasons') == {MODULE: 'a table'}
    assert repository.ratchet().passed


class Counted(NamedTuple):
    """A source and its lines of comments to remove."""

    title: str
    source: str
    lines: list[str]


def _title(case: Counted) -> str:
    return case.title


COUNTED_IN_PYTHON = [
    Counted('an explanation', '# why\nvalue = 1\n', ['1: why']),
    Counted('at the end of a line', 'value = 1  # why\n', ['1: why']),
    Counted('several lines', '# why,\n# because\nvalue = 1\n', ['1: why,', '2: because']),
    Counted('a tag in the middle', '# as os: says\n', ['1: as os: says']),
    Counted('a tag without a fact', '# os:\n', ['1: os']),
    Counted('the second line of a fact', '# os: a fact\n# and more\n', ['2: and more']),
    Counted('after a directive', '# fmt: off\n# why\n', ['2: why']),
    Counted('on a private name', '#: why\n_value = 1\n', ['1: why']),
    Counted('on no name', 'value = 1\n#: why\n', ['2: why']),
    Counted('a private docstring', 'def _private():\n    """Does.\n\n    More.\n    """\n', ['2: Does.', '4: More.']),
]


@pytest.mark.parametrize('case', COUNTED_IN_PYTHON, ids=_title)
def test_comments_count_in_python(repository: Repository, case: Counted) -> None:
    repository.write(MODULE, case.source)
    assert repository.refused_comments(MODULE) == case.lines
    assert not repository.ratchet().passed


FREE_IN_PYTHON = {
    'a string with a hash': "value = 'a # b'\nother = '''\n# c\n'''\n",
    'directives': 'import os  # ruff: ignore[unused-import]\n# fmt: off\n# pyrefly: ignore[x]\n# type: ignore\n',
    'the licence': '#\n#  Copyright 2022-2026 Someone.\n#\n#  A licence.\n#\n',
    'the licence of a script': '#!/usr/bin/env python3\n# /// script\n# dependencies = []\n# ///\n# Copyright 2026\n',
    'the documentation of a constant': '#: A value\n#: of two lines\nvalue = 1\nother = 1  #: Another\n',
    'the documentation of an attribute': 'class Public:\n    #: A value\n    value: int = 1\n',
    'public docstrings': 'def public():\n    """Does.\n\n    More.\n    """\n',
}


@pytest.mark.parametrize('case', FREE_IN_PYTHON)
def test_these_comments_are_free_in_python(repository: Repository, case: str) -> None:
    repository.write(MODULE, FREE_IN_PYTHON[case])
    assert repository.refused_comments(MODULE) == []
    assert repository.ratchet().passed


@pytest.mark.parametrize('path', [f'{LIBRARY}/_module.py', f'{LIBRARY}/utils/internal.py', 'tests/test_module.py'])
def test_documentation_outside_the_api_reference_is_a_comment(repository: Repository, path: str) -> None:
    repository.write(path, '#: A value\nvalue = 1\n')
    assert repository.refused_comments(path) == ['1: A value']


def test_a_module_with_a_reference_page_documents_its_public_names(repository: Repository) -> None:
    path = f'{LIBRARY}/utils/documented.py'
    repository.write(path, '#: A value\nvalue = 1\n')
    assert repository.refused_comments(path) == []


def test_an_example_may_explain_but_has_a_size(repository: Repository) -> None:
    repository.write('examples/lesson.py', '# why\nvalue = 1\n')
    assert repository.ratchet().passed

    repository.write('examples/lesson.py', _statements(FILE_LIMIT + 1))
    assert not repository.ratchet().passed


def test_files_copied_verbatim_are_free(repository: Repository) -> None:
    repository.write(f'{LIBRARY}/copied.py', '# why\n' + _statements(FILE_LIMIT + 1))
    assert repository.ratchet().passed


COUNTED_IN_CPP = [
    Counted('an explanation', '// why\nint value;\n', ['1: why']),
    Counted('at the end of a line', 'int value;  // why\n', ['1: why']),
    Counted('several lines', '// why,\n// because\n', ['1: why,', '2: because']),
    Counted('a block', '/* why,\n   because */\nint value;\n', ['1: why,', '2: because']),
    Counted('after an escaped quote', "char quote = '\\''; // why\n", ['1: why']),
    Counted('after digit separators', "int value = 1'000'000; // it's why\n", ["1: it's why"]),
    Counted('after a raw string', 'auto text = R"x(a)" // b)x"; // why\n', ['1: why']),
]


@pytest.mark.parametrize('case', COUNTED_IN_CPP, ids=_title)
def test_comments_count_in_cpp(repository: Repository, case: Counted) -> None:
    repository.write(CPP_SOURCE, case.source)
    assert repository.refused_comments(CPP_SOURCE) == case.lines
    assert not repository.ratchet().passed


FREE_IN_CPP = {
    'a string with slashes': 'auto url = "http://example.com"; auto quoted = "\\"// a";\n',
    'a raw string with a comment': 'auto text = R"(\n// a "quoted" /* b */\n)";\n',
    'a raw string with a delimiter': 'auto text = R"json(\n)" // a\n)json";\n',
    'directives': 'int value;  // NOLINT(check): a reason\n// clang-format off\n',
    'the licence': '//\n//  Copyright 2022-2026 Someone.\n//\n//  A licence.\n//\n',
    'the end of a namespace': '}  // namespace python_webrtc::utils\n}  // namespace\n',
    'the end of an include guard': '#endif  // PYTHON_WEBRTC_SOURCE_H_\n',
    'names of arguments': 'call(/*enabled=*/true);\nvoid Call(int /*unused*/);\n',
}


@pytest.mark.parametrize('case', FREE_IN_CPP)
def test_these_comments_are_free_in_cpp(repository: Repository, case: str) -> None:
    repository.write(CPP_SOURCE, FREE_IN_CPP[case])
    assert repository.refused_comments(CPP_SOURCE) == []
    assert repository.ratchet().passed


def test_a_tag_is_no_way_around_the_rule(repository: Repository) -> None:
    repository.write_baseline(tagged={MODULE: 1})
    repository.write(MODULE, '# os: a fact\n')
    assert repository.ratchet().passed

    repository.write(MODULE, '# os: a fact\n# race: why\n')
    assert repository.refused_comments(MODULE) == []
    assert f'{MODULE}: 2 tagged comments, the limit is 1' in repository.ratchet().output
    assert not repository.ratchet('--update').passed

    assert repository.ratchet('--accept-growth').passed
    assert repository.baseline('tagged') == {MODULE: 2}


@pytest.mark.parametrize('command', ['--update', '--accept-growth'])
def test_no_command_accepts_a_comment_without_a_tag(repository: Repository, command: str) -> None:
    repository.write(MODULE, '# why\nvalue = 1\n')

    assert not repository.ratchet(command).passed

    assert repository.refused_comments(MODULE) == ['1: why']


def test_tagged_comments_are_counted_aloud(repository: Repository) -> None:
    repository.write(MODULE, '# os: a fact\nvalue = 1  # race: another\n')
    repository.write(CPP_SOURCE, '// spec: a third\n')
    assert '0 lines of comments without a source tag, 3 with one' in repository.ratchet().output


def test_a_split_is_accepted_growth(repository: Repository) -> None:
    split_off = f'{LIBRARY}/split_off.py'
    repository.write_baseline(file={MODULE: 900}, tagged={MODULE: 2})
    repository.write(MODULE, '# os: a fact\n' + _statements(10))
    repository.write(split_off, '# os: another\n' + _statements(450))
    assert not repository.ratchet('--update').passed

    accepted = repository.ratchet('--accept-growth')

    assert f'{split_off}: 450 lines of code' in accepted.output
    assert f'{split_off}: 1 tagged comments' in accepted.output
    assert repository.baseline('file') == {split_off: 450}
    assert repository.baseline('tagged') == {MODULE: 1, split_off: 1}
    assert repository.ratchet().passed
