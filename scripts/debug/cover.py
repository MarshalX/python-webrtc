#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Coverage of the extension's C++ and of the webrtc package, by the suite and by the hunt.

python -m scripts.debug.cover run [pytest arguments]   # the suite once, then the report; make coverage
python -m scripts.debug.cover report                  # make coverage-report
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple, TypedDict

if sys.platform != 'win32':
    import fcntl

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Sequence

ROOT = pathlib.Path(__file__).resolve().parents[2]
DIR = ROOT / 'build' / 'coverage'
NATIVE = DIR / 'native'
PYTHON = DIR / 'python'
HTML = DIR / 'html'
NEVER = DIR / 'NEVER.md'
STAMP = DIR / 'stamp'
LOCK_SURVIVING_A_RESET = ROOT / 'build' / 'coverage.lock'
SOURCES = ROOT / 'python-webrtc' / 'cpp' / 'src'
PACKAGE = ROOT / 'python-webrtc' / 'python' / 'webrtc'
EXTENSION_DIR = ROOT / 'build' / 'asan' / 'python-webrtc' / 'cpp'
CONFIG = ROOT / 'pyproject.toml'
SANITIZERS = ROOT / '.github' / 'scripts' / 'sanitizers-macos.sh'

LINE_BEFORE_ANY_FUNCTION = 0

SUITE = 'suite'
CHAOS = 'chaos'
GROUPS = (SUITE, CHAOS)
ALL = 'all'
NATIVE_HERE = sys.platform == 'darwin'

_NO_PROFILE = 'no profile can be merged'
_STATIC_PREFIX = re.compile(r'^[^\[\]:]+\.(?:cpp|mm|h):')
_REGION_LINE_START = 0
_REGION_FILE_ID = 5


class _Function(NamedTuple):
    name: str
    ran: bool


FunctionsByLine = dict[tuple[str, int], _Function]


class _Count(TypedDict):
    count: int
    covered: int
    percent: float


class _NativeTotals(TypedDict):
    lines: _Count
    functions: _Count


class _NativeFunction(TypedDict):
    name: str
    count: int
    filenames: list[str]
    regions: list[list[int]]


class _NativeExport(TypedDict):
    functions: list[_NativeFunction]
    totals: _NativeTotals


class _Summary(TypedDict):
    covered_lines: int
    num_statements: int
    percent_covered: float


class _PythonFunction(TypedDict):
    summary: _Summary
    start_line: int


class _PythonFile(TypedDict):
    functions: dict[str, _PythonFunction]


class _PythonReport(TypedDict):
    files: dict[str, _PythonFile]
    totals: _Summary


def env(group: str, *, python: bool) -> dict[str, str]:
    variables = {'LLVM_PROFILE_FILE': str(NATIVE / f'{group}-%4m.profraw')}
    if python:
        PYTHON.mkdir(parents=True, exist_ok=True)
        variables |= {'COVERAGE_PROCESS_START': str(CONFIG), 'COVERAGE_FILE': str(PYTHON / group)}
    return variables


def count_run(name: str) -> int:
    counter = DIR / f'{name}.runs'
    runs = int(counter.read_text(encoding='utf-8')) + 1 if counter.exists() else 1
    DIR.mkdir(parents=True, exist_ok=True)
    counter.write_text(str(runs), encoding='utf-8')
    return runs


@contextlib.contextmanager
def _locked() -> Generator[None]:
    LOCK_SURVIVING_A_RESET.parent.mkdir(parents=True, exist_ok=True)
    with LOCK_SURVIVING_A_RESET.open('w', encoding='utf-8') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _extension() -> pathlib.Path | None:
    return next(EXTENSION_DIR.glob('wrtc*.so'), None)


def _stamp() -> str:
    digest = hashlib.sha1(usedforsecurity=False)
    extension = _extension()
    paths: list[pathlib.Path] = [extension] if extension is not None else []
    paths += sorted(PACKAGE.rglob('*.py'))
    for path in paths:
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _reset_if_stale() -> None:
    stamp = _stamp()
    if STAMP.exists() and STAMP.read_text(encoding='utf-8') == stamp:
        return
    shutil.rmtree(DIR, ignore_errors=True)
    DIR.mkdir(parents=True)
    STAMP.write_text(stamp, encoding='utf-8')


def _ok(result: subprocess.CompletedProcess[str]) -> bool:
    if result.returncode != 0:
        print(f'coverage: {shlex.join(result.args)} failed:\n{result.stderr.strip()}', file=sys.stderr)
    return result.returncode == 0


def _llvm(*args: object, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    # os: Homebrew's LLVM reads another profile format than the one Apple's compiler writes
    return subprocess.run(['xcrun', *map(str, args)], input=stdin, capture_output=True, text=True, check=False)


def _coverage(*args: object) -> bool:
    command = [sys.executable, '-m', 'coverage', *map(str, args)]
    return _ok(subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False))


def _unlink(paths: Iterable[pathlib.Path]) -> None:
    for path in paths:
        path.unlink(missing_ok=True)


def _merge_native(group: str) -> None:
    raws = sorted(NATIVE.glob(f'{group}-*.profraw'))
    if raws == []:
        return

    merged = NATIVE / f'{group}.profdata'
    fresh = NATIVE / f'{group}.new'
    result = _llvm('llvm-profdata', 'merge', '-sparse', '--failure-mode=all', *raws, '-o', fresh)
    if not _ok(result):
        if _NO_PROFILE in result.stderr:
            _unlink(raws)
        return

    if merged.exists():
        temporary = NATIVE / f'{group}.tmp'
        if not _ok(_llvm('llvm-profdata', 'merge', '-sparse', merged, fresh, '-o', temporary)):
            return
        temporary.replace(merged)
        fresh.unlink()
    else:
        fresh.replace(merged)
    _unlink(raws)


def _merge_and_delete_python_parts(group: str) -> None:
    has_parts = any(PYTHON.glob(f'{group}.*'))
    if has_parts:
        _coverage('combine', '--append', '--quiet', f'--data-file={PYTHON / group}')


def _collect() -> None:
    _reset_if_stale()
    for group in GROUPS:
        if NATIVE_HERE:
            _merge_native(group)
        _merge_and_delete_python_parts(group)


def collect() -> None:
    with _locked():
        _collect()


def _native_data(groups: Sequence[str]) -> pathlib.Path | None:
    profiles = [NATIVE / f'{group}.profdata' for group in groups]
    profiles = [profile for profile in profiles if profile.exists()]
    if not NATIVE_HERE or profiles == [] or _extension() is None:
        return None
    if len(profiles) == 1:
        return profiles[0]
    merged = NATIVE / f'{ALL}.profdata'
    return merged if _ok(_llvm('llvm-profdata', 'merge', '-sparse', *profiles, '-o', merged)) else None


def _python_data(groups: Sequence[str]) -> pathlib.Path | None:
    files = [PYTHON / group for group in groups if (PYTHON / group).exists()]
    if files == []:
        return None
    if len(files) == 1:
        return files[0]
    combined = PYTHON / ALL
    return combined if _coverage('combine', '--keep', '--quiet', f'--data-file={combined}', *files) else None


def _export(profile: pathlib.Path, *options: str) -> _NativeExport | None:
    result = _llvm('llvm-cov', 'export', _extension(), f'-instr-profile={profile}', *options, SOURCES)
    if not _ok(result):
        return None
    exported: _NativeExport = json.loads(result.stdout)['data'][0]
    return exported


def _python_report(data: pathlib.Path) -> _PythonReport | None:
    output = DIR / f'{data.name}.json'
    if not _coverage('json', '--quiet', f'--data-file={data}', '-o', output):
        return None
    report: _PythonReport = json.loads(output.read_text(encoding='utf-8'))
    return report


def _cpp_summary(profile: pathlib.Path | None) -> str:
    if not NATIVE_HERE:
        return 'C++ macOS only'
    exported = _export(profile, '-summary-only') if profile is not None else None
    if exported is None:
        return 'C++ none collected'
    lines = exported['totals']['lines']
    functions = exported['totals']['functions']
    return f'C++ {lines["percent"]:.1f}% of lines, {functions["covered"]}/{functions["count"]} functions'


def _python_summary(data: pathlib.Path | None) -> str:
    report = _python_report(data) if data is not None else None
    if report is None:
        return 'Python none collected'
    return f'Python {report["totals"]["percent_covered"]:.1f}% of statements and branches'


def summary_line() -> str | None:
    with _locked():
        profile = _native_data(GROUPS)
        data = _python_data(GROUPS)
        if profile is None and data is None:
            return None
        return f'Coverage: {_cpp_summary(profile)}; {_python_summary(data)}'


def _demangle(names: list[str]) -> list[str]:
    plain = [_STATIC_PREFIX.sub('', name) for name in names]
    result = _llvm('llvm-cxxfilt', '--no-params', stdin='\n'.join(plain))
    if not _ok(result) or len(result.stdout.splitlines()) != len(plain):
        return plain
    return result.stdout.splitlines()


def _cpp_functions(profile: pathlib.Path | None) -> FunctionsByLine:
    exported = _export(profile, '-skip-expansions') if profile is not None else None
    if exported is None:
        return {}

    found: FunctionsByLine = {}
    for function in exported['functions']:
        region = function['regions'][0]
        path = pathlib.Path(function['filenames'][region[_REGION_FILE_ID]])
        if not path.is_relative_to(SOURCES):
            continue
        key = (path.relative_to(SOURCES).as_posix(), region[_REGION_LINE_START])
        name, ran = found.get(key, _Function(function['name'], ran=False))
        found[key] = _Function(name, ran or function['count'] > 0)

    names = _demangle([function.name for function in found.values()])
    return {key: function._replace(name=name) for (key, function), name in zip(found.items(), names)}


def _python_functions(data: pathlib.Path | None) -> FunctionsByLine:
    report = _python_report(data) if data is not None else None
    if report is None:
        return {}

    found: FunctionsByLine = {}
    for file, entry in report['files'].items():
        relative = pathlib.Path(os.path.relpath(ROOT / file, PACKAGE.parent)).as_posix()
        for name, function in entry['functions'].items():
            summary = function['summary']
            if summary['num_statements'] == 0:
                continue
            ran = summary['covered_lines'] > 0
            if name == '':
                found[relative, LINE_BEFORE_ANY_FUNCTION] = _Function('<module>', ran)
            else:
                found[relative, function['start_line']] = _Function(name, ran)
    return found


@dataclass(frozen=True)
class _Reached:
    language: str
    by_any_run: FunctionsByLine
    by_suite: FunctionsByLine
    by_chaos: FunctionsByLine

    def never_executed(self) -> FunctionsByLine:
        return {key: function for key, function in self.by_any_run.items() if not function.ran}

    def missed_by_chaos(self) -> FunctionsByLine:
        return {
            key: function
            for key, function in self.by_suite.items()
            if function.ran and key in self.by_chaos and not self.by_chaos[key].ran
        }


def _by_file(functions: Iterable[tuple[str, int]]) -> dict[str, list[int]]:
    files: dict[str, list[int]] = {}
    for file, line in sorted(functions):
        files.setdefault(file, []).append(line)
    return files


def _list_of_functions(language: str, listed: FunctionsByLine, *, out_of: FunctionsByLine) -> list[str]:
    if out_of == {}:
        return [f'## {language}: no data', '']

    lines_of_file = _by_file(out_of)
    text = [f'## {language}: {len(listed)} of {len(out_of)} functions', '']
    for file, starts in _by_file(listed).items():
        if len(starts) == len(lines_of_file[file]):
            text.append(f'- `{file}`: all {len(starts)}')
            continue
        text.append(f'- `{file}`: {len(starts)} of {len(lines_of_file[file])}')
        text += [f'  - {line} `{listed[file, line].name}`' for line in starts]
    return [*text, '']


def _write_never(profile: pathlib.Path | None, data: pathlib.Path | None) -> None:
    cpp = _Reached(
        'C++',
        by_any_run=_cpp_functions(profile),
        by_suite=_cpp_functions(_native_data([SUITE])),
        by_chaos=_cpp_functions(_native_data([CHAOS])),
    )
    python = _Reached(
        'Python',
        by_any_run=_python_functions(data),
        by_suite=_python_functions(_python_data([SUITE])),
        by_chaos=_python_functions(_python_data([CHAOS])),
    )

    text = ['# Never executed', '', 'Functions by file and first line, of the suite and the hunt together.', '']
    for reached in (cpp, python):
        text += _list_of_functions(reached.language, reached.never_executed(), out_of=reached.by_any_run)

    text += ['# The suite reaches, chaos never does', '']
    for reached in (cpp, python):
        both_ran = reached.by_suite != {} and reached.by_chaos != {}
        every_function: FunctionsByLine = reached.by_any_run if both_ran else {}
        text += _list_of_functions(reached.language, reached.missed_by_chaos(), out_of=every_function)
    NEVER.write_text('\n'.join(text), encoding='utf-8')


def _render_cpp(profile: pathlib.Path | None) -> str:
    summary = _cpp_summary(profile)
    if profile is None:
        return summary

    shutil.rmtree(HTML / 'cpp', ignore_errors=True)
    show = ['llvm-cov', 'show', _extension(), f'-instr-profile={profile}', '-format=html', '-show-branches=count']
    _ok(_llvm(*show, f'-output-dir={HTML / "cpp"}', SOURCES))
    return f'{summary}: {HTML / "cpp" / "index.html"}'


def _render_python(data: pathlib.Path | None) -> str:
    summary = _python_summary(data)
    if data is None:
        return summary

    _coverage('html', '--quiet', f'--data-file={data}', '-d', HTML / 'python')
    return f'{summary}: {HTML / "python" / "index.html"}'


def report() -> None:
    with _locked():
        _collect()
        profile = _native_data(GROUPS)
        data = _python_data(GROUPS)
        print(_render_cpp(profile))
        print(_render_python(data))
        _write_never(profile, data)
    print(f'Never executed: {NEVER}')


def run(pytest_args: list[str]) -> int:
    if NATIVE_HERE:
        built = subprocess.run([SANITIZERS, '--build-only'], cwd=ROOT, check=False)
        if built.returncode != 0:
            return built.returncode
    else:
        print('coverage: C++ coverage is macOS only, measuring Python')

    collect()
    tests = [SANITIZERS] if NATIVE_HERE else [sys.executable, '-m', 'pytest', '--ignore=tests/wpt']
    variables = {**os.environ, **env(SUITE, python=True)}
    returncode = subprocess.run([*tests, *pytest_args], cwd=ROOT, env=variables, check=False).returncode
    report()
    return returncode


def main() -> None:
    if sys.platform == 'win32':
        sys.exit('coverage: not supported on Windows')

    parser = argparse.ArgumentParser(description='Coverage of the C++ and the Python package, in build/coverage.')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('run', help='the suite once, then the report; other arguments go to pytest')
    commands.add_parser('report', help='HTML and NEVER.md of the suite, make asan and the hunt')
    commands.add_parser('collect', help='merge what the runs left; sanitizers-macos.sh after a build')
    # cpython: argparse.REMAINDER would reject a leading option such as -k
    args, pytest_args = parser.parse_known_args()
    if args.command != 'run' and pytest_args != []:
        parser.error(f'unrecognized arguments: {" ".join(pytest_args)}')

    if args.command == 'run':
        sys.exit(run(pytest_args))
    if args.command == 'collect':
        collect()
    else:
        report()


if __name__ == '__main__':
    main()
