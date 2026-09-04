"""Generate the paper-ready main Experiment 1 figure from existing CSV results."""

from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import dataclass
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.experiments.experiment1 import (
    SOFT_LOAD_RANGES,
    _compute_summary_stats,
    _iter_points,
    _point_dir,
)
from src.experiments.tightness import HardTightnessLevel


REQUIRED_FIELDS = (
    "static_window_drop_ratio",
    "proposed_drop_ratio",
    "static_window_mean_response_time",
    "proposed_mean_response_time",
)

TIGHTNESS_ORDER = (
    HardTightnessLevel.TIGHT,
    HardTightnessLevel.MEDIUM,
    HardTightnessLevel.LOOSE,
)

LOAD_LABELS = tuple(f"L{index}" for index in range(1, len(SOFT_LOAD_RANGES) + 1))
STATIC_WINDOW_COLOR = (223 / 255.0, 122 / 255.0, 94 / 255.0)
PROPOSED_COLOR = (60 / 255.0, 64 / 255.0, 91 / 255.0)


@dataclass(slots=True, frozen=True)
class PointSummary:
    """Store one Experiment 1 point summary rebuilt from valid_results.csv."""

    valid_path: Path
    sample_count: int
    metric_stats: dict[str, dict[str, float | int]]


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate the paper-ready Experiment 1 main figure from existing results."
    )
    parser.add_argument(
        "--results-dir",
        type=Path,
        default=PROJECT_ROOT / "results" / "experiment1" / "test3",
        help="Experiment 1 results directory containing soft_load*/{tight,medium,loose}/valid_results.csv.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "plots" / "experiment",
        help="Directory for the generated paper figure files.",
    )
    parser.add_argument(
        "--dpi",
        type=int,
        default=300,
        help="PNG output DPI.",
    )
    parser.add_argument(
        "--no-annotations",
        action="store_true",
        help="Disable the L4 Proposed-vs-Static-Window improvement annotations.",
    )
    return parser.parse_args()


def _load_point_summary(results_dir: Path, point) -> PointSummary:
    point_dir = _point_dir(results_dir, point)
    valid_path = point_dir / "valid_results.csv"
    if not valid_path.exists():
        raise FileNotFoundError(
            "Missing Experiment 1 valid_results.csv: "
            f"path={valid_path}, soft_load_index={point.soft_load_index}, "
            f"tightness={point.tightness_level.value}"
        )

    with valid_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        missing_fields = [field for field in REQUIRED_FIELDS if field not in fieldnames]
        if missing_fields:
            raise ValueError(
                "Experiment 1 valid_results.csv is missing required fields: "
                f"path={valid_path}, soft_load_index={point.soft_load_index}, "
                f"tightness={point.tightness_level.value}, missing={missing_fields}"
            )
        rows = list(reader)

    if not rows:
        raise ValueError(
            "Experiment 1 valid_results.csv is empty: "
            f"path={valid_path}, soft_load_index={point.soft_load_index}, "
            f"tightness={point.tightness_level.value}"
        )

    metric_values: dict[str, list[float]] = {field: [] for field in REQUIRED_FIELDS}
    for row_index, row in enumerate(rows, start=2):
        for field in REQUIRED_FIELDS:
            raw_value = row.get(field, "")
            try:
                value = float(raw_value)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "Experiment 1 valid_results.csv contains a non-float field value: "
                    f"path={valid_path}, soft_load_index={point.soft_load_index}, "
                    f"tightness={point.tightness_level.value}, row={row_index}, "
                    f"field={field}, value={raw_value!r}"
                ) from exc
            metric_values[field].append(value)

    metric_stats = {
        field: _compute_summary_stats(values)
        for field, values in metric_values.items()
    }
    return PointSummary(
        valid_path=valid_path,
        sample_count=len(rows),
        metric_stats=metric_stats,
    )


def _load_all_point_summaries(results_dir: Path) -> dict[tuple[int, str], PointSummary]:
    summaries: dict[tuple[int, str], PointSummary] = {}
    for point in _iter_points():
        summaries[(point.soft_load_index, point.tightness_level.value)] = _load_point_summary(
            results_dir,
            point,
        )
    if len(summaries) != len(_iter_points()):
        raise RuntimeError(
            "Experiment 1 paper plotting requires all 12 points. "
            f"Loaded {len(summaries)} points."
        )
    return summaries


def _metric_display_stats(
    summary: PointSummary,
    metric_name: str,
    *,
    scale: float,
    clamp_low_to_zero: bool = False,
) -> tuple[float, float, float]:
    stats = summary.metric_stats[metric_name]
    mean_value = float(stats["mean"]) * scale
    low_value = float(stats["ci95_low"]) * scale
    high_value = float(stats["ci95_high"]) * scale
    if clamp_low_to_zero:
        low_value = max(0.0, low_value)
    return mean_value, low_value, high_value


def _compute_drop_ylim(summaries: dict[tuple[int, str], PointSummary]) -> tuple[float, float]:
    upper_values: list[float] = []
    for tightness_level in TIGHTNESS_ORDER:
        for soft_index in range(1, len(SOFT_LOAD_RANGES) + 1):
            summary = summaries[(soft_index, tightness_level.value)]
            for metric_name in ("static_window_drop_ratio", "proposed_drop_ratio"):
                _, _, high_value = _metric_display_stats(
                    summary,
                    metric_name,
                    scale=100.0,
                    clamp_low_to_zero=True,
                )
                upper_values.append(high_value)
    upper = max(upper_values, default=0.0)
    margin = 0.08 * upper if upper > 0.0 else 1.0
    return 0.0, upper + margin


def _compute_response_ylim(summaries: dict[tuple[int, str], PointSummary]) -> tuple[float, float]:
    lower_values: list[float] = []
    upper_values: list[float] = []
    for tightness_level in TIGHTNESS_ORDER:
        for soft_index in range(1, len(SOFT_LOAD_RANGES) + 1):
            summary = summaries[(soft_index, tightness_level.value)]
            for metric_name in (
                "static_window_mean_response_time",
                "proposed_mean_response_time",
            ):
                _, low_value, high_value = _metric_display_stats(
                    summary,
                    metric_name,
                    scale=1.0 / 1000.0,
                )
                lower_values.append(low_value)
                upper_values.append(high_value)
    lower = min(lower_values)
    upper = max(upper_values)
    span = upper - lower
    margin = 0.08 * span if span > 0.0 else max(0.05 * upper, 0.1)
    return max(0.0, lower - margin), upper + margin


def _compute_improvement_percent(static_mean: float, proposed_mean: float) -> float | None:
    if static_mean == 0.0:
        return None
    return (static_mean - proposed_mean) / static_mean * 100.0


def _annotate_l4_improvement(
    axis,
    *,
    x_value: float,
    static_y: float,
    proposed_y: float,
    improvement_percent: float | None,
    row_y_min: float,
    row_y_max: float,
    prefer_midpoint: bool = False,
    force_downward_offset_on_overlap: bool = False,
    static_error_bar: tuple[float, float] | None = None,
    proposed_error_bar: tuple[float, float] | None = None,
) -> None:
    if improvement_percent is None:
        return

    label = f"−{improvement_percent:.1f}%"
    y_span = row_y_max - row_y_min
    gap = abs(static_y - proposed_y)
    annotation_y = (static_y + proposed_y) / 2.0

    if y_span <= 0.0:
        text_y = annotation_y
    else:
        if prefer_midpoint or gap >= 0.10 * y_span:
            text_y = annotation_y
        else:
            text_y = min(static_y, proposed_y) - 0.06 * y_span
            if text_y < row_y_min:
                text_y = max(static_y, proposed_y) + 0.06 * y_span
        if force_downward_offset_on_overlap and static_error_bar and proposed_error_bar:
            overlaps_static = static_error_bar[0] <= text_y <= static_error_bar[1]
            overlaps_proposed = proposed_error_bar[0] <= text_y <= proposed_error_bar[1]
            if overlaps_static or overlaps_proposed:
                text_y -= 0.05 * y_span
        text_y = min(
            max(text_y, row_y_min + 0.05 * y_span),
            row_y_max - 0.05 * y_span,
        )

    axis.text(
        x_value,
        text_y,
        label,
        ha="right",
        va="center",
        fontsize=24,
        clip_on=True,
        bbox={
            "boxstyle": "round,pad=0.18",
            "facecolor": "white",
            "edgecolor": "none",
            "alpha": 0.85,
        },
        zorder=10,
    )


def _write_metadata_note(
    output_dir: Path,
    *,
    results_dir: Path,
    summaries: dict[tuple[int, str], PointSummary],
) -> Path:
    lines = [
        "L1=[0.40,0.55]",
        "L2=[0.55,0.70]",
        "L3=[0.70,0.85]",
        "L4=[0.85,1.00]",
        f"input_results_dir={results_dir.resolve()}",
    ]
    for tightness_level in TIGHTNESS_ORDER:
        for soft_index in range(1, len(SOFT_LOAD_RANGES) + 1):
            summary = summaries[(soft_index, tightness_level.value)]
            lines.append(
                f"soft_load{soft_index}/{tightness_level.value}: sample_count={summary.sample_count}"
            )
    lines.append("")
    lines.append("[point_values]")
    for tightness_level in TIGHTNESS_ORDER:
        for soft_index in range(1, len(SOFT_LOAD_RANGES) + 1):
            summary = summaries[(soft_index, tightness_level.value)]
            static_drop = summary.metric_stats["static_window_drop_ratio"]
            proposed_drop = summary.metric_stats["proposed_drop_ratio"]
            static_response = summary.metric_stats["static_window_mean_response_time"]
            proposed_response = summary.metric_stats["proposed_mean_response_time"]
            lines.extend(
                [
                    f"point=soft_load{soft_index}/{tightness_level.value}",
                    (
                        "  static_window_drop_ratio_percent="
                        f"{float(static_drop['mean']) * 100.0:.6f} "
                        f"[{max(0.0, float(static_drop['ci95_low']) * 100.0):.6f}, "
                        f"{float(static_drop['ci95_high']) * 100.0:.6f}]"
                    ),
                    (
                        "  proposed_drop_ratio_percent="
                        f"{float(proposed_drop['mean']) * 100.0:.6f} "
                        f"[{max(0.0, float(proposed_drop['ci95_low']) * 100.0):.6f}, "
                        f"{float(proposed_drop['ci95_high']) * 100.0:.6f}]"
                    ),
                    (
                        "  static_window_mean_response_time_s="
                        f"{float(static_response['mean']) / 1000.0:.6f} "
                        f"[{float(static_response['ci95_low']) / 1000.0:.6f}, "
                        f"{float(static_response['ci95_high']) / 1000.0:.6f}]"
                    ),
                    (
                        "  proposed_mean_response_time_s="
                        f"{float(proposed_response['mean']) / 1000.0:.6f} "
                        f"[{float(proposed_response['ci95_low']) / 1000.0:.6f}, "
                        f"{float(proposed_response['ci95_high']) / 1000.0:.6f}]"
                    ),
                ]
            )
    note_path = output_dir / "experiment1_soft_performance_main.txt"
    note_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return note_path


def _plot_main_figure(
    output_dir: Path,
    *,
    summaries: dict[tuple[int, str], PointSummary],
    dpi: int,
    show_annotations: bool,
) -> tuple[Path, Path]:
    figure, axes = plt.subplots(
        2,
        3,
        figsize=(12.0, 6.4),
        sharex=True,
        sharey="row",
    )
    x_positions = list(range(1, len(SOFT_LOAD_RANGES) + 1))
    drop_ylim = _compute_drop_ylim(summaries)
    response_ylim = _compute_response_ylim(summaries)

    legend_handles = None
    legend_labels = None

    for column_index, tightness_level in enumerate(TIGHTNESS_ORDER):
        drop_axis = axes[0][column_index]
        response_axis = axes[1][column_index]

        drop_axis.set_title(tightness_level.value.capitalize(), fontsize=20)
        for axis in (drop_axis, response_axis):
            axis.set_axisbelow(True)
            axis.grid(axis="y", linestyle=":", linewidth=0.6, alpha=0.45)
            axis.spines["top"].set_visible(False)
            axis.spines["right"].set_visible(False)
            axis.set_xticks(x_positions)
            axis.set_xlim(0.85, 4.15)
            axis.tick_params(axis="both", labelsize=20)

        drop_axis.tick_params(labelbottom=False)
        response_axis.set_xticklabels(LOAD_LABELS)

        static_drop_means: list[float] = []
        static_drop_lower: list[float] = []
        static_drop_upper: list[float] = []
        proposed_drop_means: list[float] = []
        proposed_drop_lower: list[float] = []
        proposed_drop_upper: list[float] = []

        static_resp_means: list[float] = []
        static_resp_lower: list[float] = []
        static_resp_upper: list[float] = []
        proposed_resp_means: list[float] = []
        proposed_resp_lower: list[float] = []
        proposed_resp_upper: list[float] = []

        for soft_index in range(1, len(SOFT_LOAD_RANGES) + 1):
            summary = summaries[(soft_index, tightness_level.value)]

            drop_mean, drop_low, drop_high = _metric_display_stats(
                summary,
                "static_window_drop_ratio",
                scale=100.0,
                clamp_low_to_zero=True,
            )
            static_drop_means.append(drop_mean)
            static_drop_lower.append(drop_mean - drop_low)
            static_drop_upper.append(drop_high - drop_mean)

            drop_mean, drop_low, drop_high = _metric_display_stats(
                summary,
                "proposed_drop_ratio",
                scale=100.0,
                clamp_low_to_zero=True,
            )
            proposed_drop_means.append(drop_mean)
            proposed_drop_lower.append(drop_mean - drop_low)
            proposed_drop_upper.append(drop_high - drop_mean)

            resp_mean, resp_low, resp_high = _metric_display_stats(
                summary,
                "static_window_mean_response_time",
                scale=1.0 / 1000.0,
            )
            static_resp_means.append(resp_mean)
            static_resp_lower.append(resp_mean - resp_low)
            static_resp_upper.append(resp_high - resp_mean)

            resp_mean, resp_low, resp_high = _metric_display_stats(
                summary,
                "proposed_mean_response_time",
                scale=1.0 / 1000.0,
            )
            proposed_resp_means.append(resp_mean)
            proposed_resp_lower.append(resp_mean - resp_low)
            proposed_resp_upper.append(resp_high - resp_mean)

        static_drop = drop_axis.errorbar(
            x_positions,
            static_drop_means,
            yerr=[static_drop_lower, static_drop_upper],
            marker="o",
            linestyle="-",
            label="Static-Window",
            color=STATIC_WINDOW_COLOR,
            linewidth=1.4,
            markersize=4.5,
            elinewidth=0.8,
            capsize=2.5,
            capthick=0.8,
        )
        proposed_drop = drop_axis.errorbar(
            x_positions,
            proposed_drop_means,
            yerr=[proposed_drop_lower, proposed_drop_upper],
            marker="s",
            linestyle="-",
            label="Proposed",
            color=PROPOSED_COLOR,
            linewidth=1.4,
            markersize=4.5,
            elinewidth=0.8,
            capsize=2.5,
            capthick=0.8,
        )
        response_axis.errorbar(
            x_positions,
            static_resp_means,
            yerr=[static_resp_lower, static_resp_upper],
            marker="o",
            linestyle="-",
            label="Static-Window",
            color=STATIC_WINDOW_COLOR,
            linewidth=1.4,
            markersize=4.5,
            elinewidth=0.8,
            capsize=2.5,
            capthick=0.8,
        )
        response_axis.errorbar(
            x_positions,
            proposed_resp_means,
            yerr=[proposed_resp_lower, proposed_resp_upper],
            marker="s",
            linestyle="-",
            label="Proposed",
            color=PROPOSED_COLOR,
            linewidth=1.4,
            markersize=4.5,
            elinewidth=0.8,
            capsize=2.5,
            capthick=0.8,
        )

        if legend_handles is None or legend_labels is None:
            legend_handles = [static_drop.lines[0], proposed_drop.lines[0]]
            legend_labels = ["Static-Window", "Proposed"]

        drop_axis.set_ylim(*drop_ylim)
        response_axis.set_ylim(*response_ylim)
        drop_axis.set_yticks([tick for tick in (0.0, 2.5, 5.0, 7.5, 10.0) if drop_ylim[0] <= tick <= drop_ylim[1]])
        response_axis.set_yticks(
            [
                tick
                for tick in range(int(response_ylim[0]), int(response_ylim[1]) + 2)
                if response_ylim[0] <= tick <= response_ylim[1]
            ]
        )

        if column_index == 0:
            drop_axis.set_ylabel("")
            response_axis.set_ylabel("")

        if show_annotations:
            _annotate_l4_improvement(
                drop_axis,
                x_value=3.93,
                static_y=static_drop_means[-1],
                proposed_y=proposed_drop_means[-1],
                improvement_percent=_compute_improvement_percent(
                    static_drop_means[-1],
                    proposed_drop_means[-1],
                ),
                row_y_min=drop_ylim[0],
                row_y_max=drop_ylim[1],
                prefer_midpoint=True,
                static_error_bar=(
                    static_drop_means[-1] - static_drop_lower[-1],
                    static_drop_means[-1] + static_drop_upper[-1],
                ),
                proposed_error_bar=(
                    proposed_drop_means[-1] - proposed_drop_lower[-1],
                    proposed_drop_means[-1] + proposed_drop_upper[-1],
                ),
            )
            _annotate_l4_improvement(
                response_axis,
                x_value=3.92,
                static_y=static_resp_means[-1],
                proposed_y=proposed_resp_means[-1],
                improvement_percent=_compute_improvement_percent(
                    static_resp_means[-1],
                    proposed_resp_means[-1],
                ),
                row_y_min=response_ylim[0],
                row_y_max=response_ylim[1],
                force_downward_offset_on_overlap=True,
                static_error_bar=(
                    static_resp_means[-1] - static_resp_lower[-1],
                    static_resp_means[-1] + static_resp_upper[-1],
                ),
                proposed_error_bar=(
                    proposed_resp_means[-1] - proposed_resp_lower[-1],
                    proposed_resp_means[-1] + proposed_resp_upper[-1],
                ),
            )

    figure.legend(
        legend_handles,
        legend_labels,
        loc="upper center",
        ncol=2,
        frameon=False,
        bbox_to_anchor=(0.5, 1.03),
        fontsize=20,
    )
    figure.text(
        0.038,
        0.66,
        "Soft job drop\nratio (%)",
        rotation=90,
        va="center",
        ha="center",
        fontsize=20,
    )
    figure.text(
        0.028,
        0.24,
        "Mean soft job\nresponse time (s)",
        rotation=90,
        va="center",
        ha="center",
        fontsize=20,
    )
    figure.supxlabel("Per-task offered load", y=0.04, fontsize=20)
    figure.subplots_adjust(
        left=0.12,
        right=0.99,
        bottom=0.17,
        top=0.84,
        wspace=0.08,
        hspace=0.12,
    )

    png_path = output_dir / "experiment1_soft_performance_main.png"
    pdf_path = output_dir / "experiment1_soft_performance_main.pdf"
    figure.savefig(png_path, dpi=dpi, bbox_inches="tight")
    figure.savefig(pdf_path, bbox_inches="tight")
    plt.close(figure)
    return png_path, pdf_path


def main() -> None:
    args = _parse_args()
    results_dir = args.results_dir.resolve()
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    summaries = _load_all_point_summaries(results_dir)
    png_path, pdf_path = _plot_main_figure(
        output_dir,
        summaries=summaries,
        dpi=args.dpi,
        show_annotations=not args.no_annotations,
    )
    note_path = _write_metadata_note(
        output_dir,
        results_dir=results_dir,
        summaries=summaries,
    )

    print(f"Loaded Experiment 1 results from: {results_dir}")
    for tightness_level in TIGHTNESS_ORDER:
        for soft_index in range(1, len(SOFT_LOAD_RANGES) + 1):
            summary = summaries[(soft_index, tightness_level.value)]
            print(
                "  "
                f"soft_load{soft_index}/{tightness_level.value}: "
                f"sample_count={summary.sample_count}"
            )
    print("Generated:")
    print(f"  {png_path}")
    print(f"  {pdf_path}")
    print(f"  {note_path}")


if __name__ == "__main__":
    main()
