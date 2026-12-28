#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The results of a run, and the Markdown of each library's newest results in each suite, against the baseline."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Callable, NamedTuple, TypedDict, cast

from benchmarks import markdown
from benchmarks.suites import datachannel, media, memory, setup

if TYPE_CHECKING:
    import pathlib
    from collections.abc import Awaitable, Iterable

    from benchmarks.figures import Figure
    from benchmarks.protocol import Hello


def _libraries(data: dict[str, object]) -> list[str]:
    return list(data)


def _merge(older: dict[str, object], newer: dict[str, object]) -> dict[str, object]:
    return {**older, **newer}


class Suite(NamedTuple):
    """A suite: its section's title, ``run``, ``render``, ``figures`` and ``cases``, the names of its cases."""

    title: str
    run: Callable[..., Awaitable[object]]
    render: Callable[..., list[str]]
    figures: Callable[..., list[Figure]]
    cases: Callable[..., list[str]]
    libraries_with_results: Callable[..., list[str]] = _libraries
    merge_newer: Callable[..., object] = _merge


DATE_TO_COMMIT = slice(2, None)

SUITES = {
    'setup': Suite(
        'Connection setup', setup.run, setup.render, setup.figures, setup.cases, setup.libraries, setup.merge
    ),
    'datachannel': Suite('Data channels', datachannel.run, datachannel.render, datachannel.figures, datachannel.cases),
    'memory': Suite('Memory', memory.run, memory.render, memory.figures, memory.cases),
    'media': Suite('Media', media.run, media.render, media.figures, media.cases, media.libraries, media.merge),
}


class Manifest(TypedDict):
    """Where and how a run ran."""

    date: str
    machine: str
    os: str
    arch: str
    python: str
    go: str | None
    commit: str
    command: str
    quick: bool
    repeat: int
    libraries: dict[str, Hello]


class Run(TypedDict):
    """A results file."""

    manifest: Manifest
    suites: dict[str, object]


class Newest(NamedTuple):
    """Each library's newest results in a suite, and the runs they came from."""

    data: object
    newest_versions: dict[str, Hello]
    sources_oldest_first: list[tuple[Manifest, list[str]]]


def newest(paths: Iterable[pathlib.Path]) -> dict[str, Newest]:
    """Each library's newest results in each suite, from files that sort by date; full runs win over quick ones."""
    runs = [cast('Run', json.loads(path.read_text(encoding='utf-8'))) for path in sorted(paths)]
    found: dict[str, Newest] = {}
    for name, suite in SUITES.items():
        with_suite = [run for run in runs if name in run['suites']]
        full = [run for run in with_suite if not run['manifest']['quick']]
        chosen = full if len(full) != 0 else with_suite
        if len(chosen) != 0:
            found[name] = _merge_newest_of_each_library(name, suite, chosen)
    return found


def _merge_newest_of_each_library(name: str, suite: Suite, runs: list[Run]) -> Newest:
    data: object = None
    versions: dict[str, Hello] = {}
    given: dict[str, int] = {}
    for index, run in enumerate(runs):
        part = run['suites'][name]
        data = part if data is None else suite.merge_newer(data, part)
        versions.update(run['manifest']['libraries'])
        given.update(dict.fromkeys(suite.libraries_with_results(part), index))

    sources: list[tuple[Manifest, list[str]]] = []
    for index, run in enumerate(runs):
        libraries = [library for library, at in given.items() if at == index]
        if len(libraries) != 0:
            sources.append((run['manifest'], libraries))
    return Newest(data, versions, sources)


def _run_rows(name: str, found: Newest) -> list[list[str]]:
    rows: list[list[str]] = []
    for manifest, libraries in found.sources_oldest_first:
        go = f', {manifest["go"]}' if manifest['go'] is not None else ''
        runs = 'quick' if manifest['quick'] else str(manifest['repeat'])
        machine = f'{manifest["machine"]}{go}'
        rows.append([name, ', '.join(libraries), manifest['date'][:10], runs, machine, manifest['commit']])
    return rows


def render(paths: Iterable[pathlib.Path]) -> str:
    """The Markdown of each library's newest results in each suite, in the files of runs."""
    found = newest(paths)
    runs = [row for name, suite in found.items() for row in _run_rows(name, suite)]

    lines = [
        '# Benchmarks',
        '',
        f"Medians; % columns are of {markdown.BASELINE}'s. How: [README](README.md#method).",
        '',
    ]
    one_run_for_everything = len({tuple(row[DATE_TO_COMMIT]) for row in runs}) == 1
    if one_run_for_everything:
        date, repeats, machine, commit = runs[0][DATE_TO_COMMIT]
        lines += [f'{date}, {repeats} runs a case, {machine}, commit {commit}.', '']
    else:
        lines += markdown.table(['Suite', 'Libraries', 'Date', 'Runs', 'Machine', 'Commit'], runs)

    for name, suite in SUITES.items():
        results = found.get(name)
        if results is not None:
            lines += [f'## {suite.title}', '', *suite.render(results.data, results.newest_versions)]

    return '\n'.join(lines)
