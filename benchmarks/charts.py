#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Bar charts of each library's newest results, relative to the baseline (1x), higher is better.

python -m benchmarks.charts  # writes benchmarks/charts/*.png
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import matplotlib as mpl
import seaborn as sns  # pyrefly: ignore[untyped-import]
from matplotlib import pyplot as plt
from matplotlib.container import BarContainer
from matplotlib.ticker import FuncFormatter

from benchmarks import report
from benchmarks.markdown import BASELINE
from benchmarks.report import SUITES
from benchmarks.runner import BENCHMARKS, LIBRARIES, RESULTS

if TYPE_CHECKING:
    import pathlib

    from matplotlib.axes import Axes
    from matplotlib.figure import Figure as MplFigure

    from benchmarks.figures import Detail, Figure
    from benchmarks.protocol import Hello
    from benchmarks.report import Newest

CHARTS = BENCHMARKS / 'charts'


def _times_better(value: float, baseline: float, *, lower_is_better: bool) -> float:
    if value == 0 or baseline == 0:
        return math.nan
    return baseline / value if lower_is_better else value / baseline


def _columns_relative_to_baseline(figure: Figure) -> tuple[list[str], list[str], list[float]]:
    categories: list[str] = []
    libraries: list[str] = []
    relative: list[float] = []

    for category, values in figure.values.items():
        baseline = values.get(BASELINE, math.nan)
        for library, value in values.items():
            ratio = _times_better(value, baseline, lower_is_better=figure.lower_is_better)
            if math.isfinite(ratio):
                categories.append(category)
                libraries.append(library)
                relative.append(ratio)

    return categories, libraries, relative


def _label(library: str, versions: dict[str, Hello]) -> str:
    hello = versions.get(library)
    return library if hello is None else f'{library} {hello["version"]}'


def _machine_and_conditions(found: Newest) -> str:
    manifest, _ = found.sources_oldest_first[-1]
    go = f', {manifest["go"]}' if manifest['go'] is not None else ''
    dates = sorted({source['date'][:10] for source, _ in found.sources_oldest_first})

    if any(source['quick'] for source, _ in found.sources_oldest_first):
        runs = 'a quick run, not results'
    elif len(found.sources_oldest_first) > 1:
        runs = f'median of {manifest["repeat"]} runs, newest per library'
    else:
        runs = f'median of {manifest["repeat"]} runs'
    return f'{manifest["machine"]}{go}; {", ".join(dates)}; {runs}; loopback, both peers on one machine'


def _times(value: float, _: int | None) -> str:
    return f'{value:g}x'


def _draw_panel_of_absolute_values(ax: Axes, detail: Detail, *, categories: list[str], legend: dict[str, str]) -> None:
    bar_categories: list[str] = []
    bar_labels: list[str] = []
    bar_values: list[float] = []
    for category in categories:
        for library, value in detail.values.get(category, {}).items():
            if library in legend and math.isfinite(value):
                bar_categories.append(category)
                bar_labels.append(legend[library])
                bar_values.append(value)

    sns.barplot(
        x=bar_categories,
        y=bar_values,
        hue=bar_labels,
        hue_order=list(legend.values()),
        order=categories,
        ax=ax,
        legend=False,
    )
    ax.set_ylabel(detail.y_label)
    if detail.of_target:
        ax.axhline(1.0, color='gray', linestyle='--', linewidth=1)
        ax.yaxis.set_major_formatter(FuncFormatter(_times))
    else:
        for container in ax.containers:
            if isinstance(container, BarContainer):
                ax.bar_label(container, fmt='%.0f', fontsize=8, padding=2)


def _axes_of_chart_and_panels(figure: Figure, columns: list[str]) -> tuple[MplFigure, list[Axes]]:
    sns.set_theme(style='darkgrid')
    heights = [6, *(2.5 for _ in figure.details)]
    fig, axes = plt.subplots(
        len(heights),
        figsize=(max(8, 1.6 * len(columns)), sum(heights)),
        sharex=True,
        squeeze=False,
        gridspec_kw={'height_ratios': heights},
    )
    return fig, list(axes[:, 0])


def plot(figure: Figure, found: Newest, path: pathlib.Path) -> None:
    """Draws a figure and its panels into a PNG file, skipping one without a value."""
    categories, libraries, relative = _columns_relative_to_baseline(figure)
    if len(relative) == 0:
        return

    versions = found.newest_versions
    order = [library for library in LIBRARIES if library in libraries]
    legend = {library: _label(library, versions) for library in order}
    columns = list(dict.fromkeys(categories))

    fig, axes = _axes_of_chart_and_panels(figure, columns)
    ax = axes[0]

    sns.barplot(
        x=categories,
        y=relative,
        hue=[_label(library, versions) for library in libraries],
        hue_order=list(legend.values()),
        order=columns,
        ax=ax,
    )
    ax.axhline(1.0, color='gray', linestyle='--', linewidth=1)
    for detail, panel in zip(figure.details, axes[1:], strict=True):
        _draw_panel_of_absolute_values(panel, detail, categories=columns, legend=legend)

    ax.set_title(figure.title)
    ax.set_ylabel(f'{figure.advantage} relative to {BASELINE}, higher is better')
    ax.yaxis.set_major_formatter(FuncFormatter(_times))
    axes[-1].tick_params(axis='x', labelrotation=20)
    ax.legend(title='library')
    fig.text(0.5, 0.01, _machine_and_conditions(found), ha='center', fontsize=8, color='gray', wrap=True)

    fig.tight_layout(rect=(0, 0.05, 1, 1))
    fig.savefig(path, dpi=150)
    plt.close(fig)


def main() -> None:
    """Draws every figure of each library's newest results into ``benchmarks/charts``."""
    mpl.use('Agg')
    CHARTS.mkdir(exist_ok=True)
    for suite, found in report.newest(RESULTS.glob('*.json')).items():
        for figure in SUITES[suite].figures(found.data):
            plot(figure, found, CHARTS / f'{figure.file_stem}.png')
            print(f'wrote {figure.file_stem}.png')


if __name__ == '__main__':
    main()
