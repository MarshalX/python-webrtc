#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The tables of REPORT.md."""

from __future__ import annotations

from typing import TYPE_CHECKING

from scripts.debug.triage import FAILURES_BY_SEVERITY

if TYPE_CHECKING:
    from collections.abc import Mapping

    from scripts.debug.hunt.state import Found, JobStats

MONTH_TO_MINUTE = slice(5, 16)


def _cell(text: str) -> str:
    return text.replace('|', '\\|')


def most_severe_then_most_hits(item: tuple[str, Found]) -> tuple[int, int]:
    _name, found = item
    return FAILURES_BY_SEVERITY.index(found['outcome']), -found['hits']


def signature_table(found: list[tuple[str, Found]], new: list[str]) -> list[str]:
    lines = ['| Signature | Outcome | Hits | First seen | Repro |', '|---|---|---|---|---|']
    for name, entry in found:
        mark = '**new** ' if name in new else ''
        lines.append(
            f'| {mark}[{name}]({name}/) `{_cell(entry["signature"])}` | {entry["outcome"]} | {entry["hits"]} '
            f'| {entry["first_seen"][MONTH_TO_MINUTE]} | `{_cell(entry["repro"])}` |'
        )
    return lines


def job_table(jobs: Mapping[str, JobStats]) -> list[str]:
    lines = ['| Job | Runs | Hours | Pass | Fail |', '|---|---|---|---|---|']
    for name, stats in jobs.items():
        passed = stats['runs'] - stats['failures']
        hours = stats['seconds'] / 3600
        lines.append(f'| {name} | {stats["runs"]} | {hours:.1f} | {passed} | {stats["failures"]} |')
    return lines
