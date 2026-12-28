#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Limits the size of files and classes, whose numbers only go down, and refuses comments that explain code.

python3 scripts/ratchet.py                    # check, part of make lint
python3 scripts/ratchet.py --update           # lower the baseline after an improvement
python3 scripts/ratchet.py --accept-growth    # take larger numbers too, as after a split; review the diff

``scripts/ratchet.json`` lists what is over a limit; ``reasons`` says why a file or a class stays there. A comment is
refused, unless it names the source of a fact that code can't express, like ``# libwebrtc: ...``: this one takes one
line and has a budget. The docstring of a private name is a comment. Comments in ``examples`` are free: the
documentation shows these files whole, to people who learn from them.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import NamedTuple

from sources import ROOT, Measures, measure, source_paths

BASELINE = Path(__file__).with_name('ratchet.json')

Sizes = dict[str, dict[str, int]]


class Rule(NamedTuple):
    """A limit, and how to stay under it."""

    limit: int
    unit: str
    advice: str


RULES = {
    'file': Rule(400, 'lines of code', 'split it by responsibility'),
    'class': Rule(250, 'lines of code', 'split it by responsibility'),
    'tagged': Rule(0, 'tagged comments', 'a tag needs a fact of the kind CONTRIBUTING.md describes'),
}


def _sizes_of(measures: dict[str, Measures]) -> Sizes:
    sizes: Sizes = {section: {} for section in RULES}
    for path, measured in measures.items():
        sizes['file'][path] = measured.code_line_count
        sizes['tagged'][path] = measured.tagged_comment_count
        for name, size in measured.class_sizes.items():
            sizes['class'][f'{path}::{name}'] = size
    return sizes


def _refused_comments(measures: dict[str, Measures]) -> list[str]:
    return [
        f'{path}:{number}: {text}: say it with a name, a type or a test'
        for path, measured in measures.items()
        for number, text in measured.comments.items()
    ]


def _growth(baseline: Sizes, sizes: Sizes) -> list[str]:
    return [
        f'{name}: {size} {rule.unit}, the limit is {baseline[section].get(name, rule.limit)}: {rule.advice}'
        for section, rule in RULES.items()
        for name, size in sizes[section].items()
        if size > baseline[section].get(name, rule.limit)
    ]


def _over_limits(sizes: Sizes) -> Sizes:
    return {
        section: {name: size for name, size in sorted(sizes[section].items()) if size > rule.limit}
        for section, rule in RULES.items()
    }


def _stale(baseline: Sizes, over_limits: Sizes, reasons: dict[str, str]) -> list[str]:
    problems = [
        f'{name}: fewer {rule.unit} than the {allowance} of ratchet.json: run --update'
        for section, rule in RULES.items()
        for name, allowance in baseline[section].items()
        if over_limits[section].get(name, 0) < allowance
    ]
    large_names = over_limits['file'].keys() | over_limits['class'].keys()
    for name, reason in reasons.items():
        if name not in large_names or reason.strip() == '':
            problems.append(f'{name}: an empty reason, or one for nothing over a limit')
    return problems


def _write(over_limits: Sizes, reasons: dict[str, str]) -> None:
    large_names = over_limits['file'].keys() | over_limits['class'].keys()
    kept_reasons = {name: reason for name, reason in reasons.items() if name in large_names}
    content = json.dumps({**over_limits, 'reasons': kept_reasons}, indent=2, ensure_ascii=False)
    BASELINE.write_text(content + '\n', encoding='utf-8')


def _print_summary(measures: dict[str, Measures], over_limits: Sizes, reasons: dict[str, str]) -> None:
    large_count = len(over_limits['file']) + len(over_limits['class'])
    comment_count = sum(len(measured.comments) for measured in measures.values())
    tagged_count = sum(measured.tagged_comment_count for measured in measures.values())
    print(f'{large_count} files and classes over the limit, {len(reasons)} of them for a reason')
    print(f'{comment_count} lines of comments without a source tag, {tagged_count} with one')


def _parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--update', action='store_true')
    action.add_argument('--accept-growth', action='store_true')
    return parser.parse_args()


def main() -> int:
    """Checks the sources, or changes the baseline."""
    arguments = _parse_arguments()
    baseline = json.loads(BASELINE.read_text(encoding='utf-8'))
    reasons: dict[str, str] = baseline.pop('reasons')
    measures = {path.relative_to(ROOT).as_posix(): measure(path) for path in source_paths()}
    sizes = _sizes_of(measures)
    over_limits = _over_limits(sizes)

    problems = _growth(baseline, sizes)
    if arguments.accept_growth or (arguments.update and len(problems) == 0):
        _write(over_limits, reasons)
    else:
        problems += _stale(baseline, over_limits, reasons)

    _print_summary(measures, over_limits, reasons)
    refused_comments = _refused_comments(measures)
    for problem in [*refused_comments, *problems]:
        print(problem)
    sizes_pass = len(problems) == 0 or arguments.accept_growth
    return 0 if sizes_pass and len(refused_comments) == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
