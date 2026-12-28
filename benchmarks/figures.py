#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The data of a chart, as the suites give it: values by category and library, drawn by ``benchmarks.charts``."""

from __future__ import annotations

from dataclasses import dataclass

Category = str
Library = str


@dataclass(frozen=True)
class Detail:
    """A panel under a chart: each library's own value in each category, not relative to the baseline."""

    y_label: str
    values: dict[Category, dict[Library, float]]
    of_target: bool = False


@dataclass(frozen=True)
class Figure:
    """A chart: each library's value in each category, drawn relative to the baseline's so that higher is better."""

    file_stem: str
    title: str
    advantage: str
    lower_is_better: bool
    values: dict[Category, dict[Library, float]]
    details: tuple[Detail, ...] = ()
