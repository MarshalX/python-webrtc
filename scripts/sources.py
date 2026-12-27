#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Measures the sources of the repository for scripts/ratchet.py: code lines, classes and lines of comments."""

from __future__ import annotations

import ast
import functools
import io
import itertools
import re
import sys
import tokenize
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Iterator

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = ROOT / 'python-webrtc' / 'python' / 'webrtc'
CPP_SOURCES = ROOT / 'python-webrtc' / 'cpp' / 'src'
PYTHON_SOURCES = (LIBRARY, *(ROOT / name for name in ('tests', 'examples', 'benchmarks', 'scripts', 'docs', 'cmake')))
LESSONS_FOR_USERS = ROOT / 'examples'
REFERENCE_PAGES = ROOT / 'docs' / 'source' / 'api'
PACKAGES_WITH_INTERNAL_MODULES = frozenset({'interfaces', 'models', 'runtime', 'utils'})
UNTRACKED_DIRECTORIES = frozenset({'build', 'results', 'target', 'vendor'})

SOURCE_TAG = re.compile(r'(libwebrtc|spec|cpython|os|race): \S')
DIRECTIVE = re.compile(r'(ruff|pyrefly|fmt|type): ?[a-z]+\b|pragma: |noqa\b|NOLINT|clang-format (on|off)\b')
DOCUMENTED_MODULE = re.compile(r'^\.\. auto\w+:: webrtc\.([a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*)', re.MULTILINE)
PUBLIC_ASSIGNMENT = re.compile(r'\s*[A-Za-z]\w*\s*[:=]')
LAYOUT_TOKENS = frozenset({
    tokenize.NL,
    tokenize.NEWLINE,
    tokenize.INDENT,
    tokenize.DEDENT,
    tokenize.ENDMARKER,
})
CPP_LITERAL_OR_COMMENT = re.compile(
    r"""
      R"(?P<delimiter>[^\s()\\]{0,16})\(.*?\)(?P=delimiter)"
    | "(?:\\.|[^"\\\n])*"
    | '(?:\\'|\\[^'\n]+|[^'\\\n])'
    | (?P<comment>//[^\n]*|/\*.*?\*/)
    """,
    re.DOTALL | re.VERBOSE,
)
CPP_FORMATTING = re.compile(
    r"""
      //\ namespace(\ [\w:]+)?  # closes a namespace
    | //\ \w+_H_                # closes an include guard
    | /\*\w+=?\*/               # names an argument, or a parameter that isn't used
    """,
    re.VERBOSE,
)


class Measures(NamedTuple):
    """What the ratchet limits in a file; the comments are lines by number."""

    code_line_count: int
    class_sizes: dict[str, int]
    comments: dict[int, str]
    tagged_comment_count: int


def _string_list(path: Path, name: str) -> list[str]:
    match = re.search(rf'^{re.escape(name)} = (\[.*?^\])', path.read_text(encoding='utf-8'), re.MULTILINE | re.DOTALL)
    if match is None:
        sys.exit(f'{path} has no list named {name}')
    return [str(item) for item in ast.literal_eval(match[1])]


def source_paths() -> Iterator[Path]:
    """The Python and C++ sources, without the files copied verbatim from other projects."""
    copies = {ROOT / name for name in _string_list(ROOT / 'pyproject.toml', 'extend-exclude')}
    paths = [path for directory in PYTHON_SOURCES for path in directory.rglob('*.py')]
    paths.extend(path for suffix in ('cpp', 'h', 'mm') for path in CPP_SOURCES.rglob(f'*.{suffix}'))
    for path in sorted(paths):
        directories = path.relative_to(ROOT).parts[:-1]
        is_untracked = any(name.startswith('.') or name in UNTRACKED_DIRECTORIES for name in directories)
        if path not in copies and not is_untracked:
            yield path


@functools.cache
def _modules_with_reference_pages() -> frozenset[str]:
    pages = [page.read_text(encoding='utf-8') for page in REFERENCE_PAGES.rglob('*.rst')]
    return frozenset(module for page in pages for module in DOCUMENTED_MODULE.findall(page))


def _has_reference_page(path: Path) -> bool:
    if LIBRARY not in path.parents:
        return False
    parts = path.relative_to(LIBRARY).with_suffix('').parts
    module = '.'.join(parts)
    is_private = re.search(r'(^|\.)_(?!_init__)', module) is not None
    if is_private:
        return False
    return parts[0] not in PACKAGES_WITH_INTERNAL_MODULES or module in _modules_with_reference_pages()


def _lines_documenting_public_names(lines: list[str], comments: dict[int, str]) -> set[int]:
    found: set[int] = set()
    for number in sorted(comments, reverse=True):
        line = lines[number - 1]
        is_above = line.lstrip().startswith('#')
        documents_next = number + 1 in found or PUBLIC_ASSIGNMENT.match(lines[number]) is not None
        is_public = documents_next if is_above else PUBLIC_ASSIGNMENT.match(line) is not None
        if comments[number].startswith('#:') and is_public:
            found.add(number)
    return found


def _measures_of_explanations(code_line_count: int, class_sizes: dict[str, int], comments: dict[int, str]) -> Measures:
    top_comments = list(itertools.takewhile(lambda line: line is not None, map(comments.get, itertools.count(1))))
    has_licence = any('Copyright' in comment for comment in top_comments if comment is not None)
    header_end = len(top_comments) if has_licence else 0
    explanations: dict[int, str] = {}
    tagged_comment_count = 0
    for number, comment in sorted(comments.items()):
        text = comment.strip('/*#!:" ')
        if SOURCE_TAG.match(text) is not None:
            tagged_comment_count += 1
        elif text != '' and number > header_end and DIRECTIVE.match(text) is None:
            explanations[number] = text
    return Measures(code_line_count, class_sizes, explanations, tagged_comment_count)


def _measure_cpp(text: str) -> Measures:
    comments: dict[int, str] = {}

    def cut_comment(match: re.Match[str]) -> str:
        comment = match['comment']
        if comment is None:
            return match[0]
        if CPP_FORMATTING.fullmatch(comment) is None:
            first_line = text.count('\n', 0, match.start()) + 1
            comments.update(enumerate(comment.split('\n'), first_line))
        return '\n' * comment.count('\n')

    code_lines = CPP_LITERAL_OR_COMMENT.sub(cut_comment, text).splitlines()
    return _measures_of_explanations(sum(line.strip() != '' for line in code_lines), {}, comments)


def _lines_of(node: ast.stmt) -> range:
    last_line = node.lineno if node.end_lineno is None else node.end_lineno
    return range(node.lineno, last_line + 1)


class Docstring(NamedTuple):
    """The lines of a docstring, and whether its class or function is private."""

    lines: range
    is_private: bool


def _docstrings(module: ast.Module) -> Iterator[Docstring]:
    for node in ast.walk(module):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if ast.get_docstring(node) is not None:
            name = '' if isinstance(node, ast.Module) else node.name
            is_private = name.startswith('_') and not name.endswith('__')
            yield Docstring(_lines_of(node.body[0]), is_private)


def _measure_python(path: Path, text: str) -> Measures:
    lines = [*text.splitlines(), '']
    code_lines: set[int] = set()
    comments: dict[int, str] = {}
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        first_line, _ = token.start
        last_line, _ = token.end
        if token.type == tokenize.COMMENT:
            comments[first_line] = token.string
        elif token.type not in LAYOUT_TOKENS:
            code_lines.update(range(first_line, last_line + 1))

    if _has_reference_page(path):
        for number in _lines_documenting_public_names(lines, comments):
            del comments[number]

    module = ast.parse(text)
    for docstring in _docstrings(module):
        code_lines.difference_update(docstring.lines)
        if docstring.is_private:
            comments.update({number: lines[number - 1] for number in docstring.lines})

    classes = [node for node in ast.walk(module) if isinstance(node, ast.ClassDef)]
    class_sizes = {node.name: len(code_lines.intersection(_lines_of(node))) for node in classes}
    return _measures_of_explanations(len(code_lines), class_sizes, comments)


def measure(path: Path) -> Measures:
    """Measures a source."""
    text = path.read_text(encoding='utf-8')
    measures = _measure_python(path, text) if path.suffix == '.py' else _measure_cpp(text)
    return measures._replace(comments={}, tagged_comment_count=0) if LESSONS_FOR_USERS in path.parents else measures
