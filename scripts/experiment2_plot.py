"""Generate paper-ready Experiment 2 figures from existing summary.csv results."""

from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import dataclass
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.experiments.experiment2 import SOFT_LOAD_RANGES
from src.experiments.tightness import HardTightnessLevel


plt.rcParams.update(
    {
        "font.size": 10,
        "axes.labelsize": 11,
        "axes.titlesize": 11,
        "legend.fontsize": 9.5,
        "xtick.labelsize": 9.5,
        "ytick.labelsize": 9.5,
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
    }
)

SUMMARY_REQUIRED_FIELDS = (
    "soft_load_id",
    "soft_load_min",
    "soft_load_max",
    "tightness",
    "sensitivity",
    "method",
    "metric",
    "sample_count",
    "mean",
    "ci95_low",
    "ci95_high",
)

FORMAL_TIGHTNESS_LEVELS = (
    HardTightnessLevel.TIGHT,
    HardTightnessLevel.MEDIUM,
    HardTightnessLevel.LOOSE,
)
REQUIRED_METHODS = (
    "no_batch_safe",
    "greedy_max_batch",
    "proposed",
)
METHOD_LABELS = {
    "no_batch_safe": "No-Batching",
    "greedy_max_batch": "Max-Batch",
    "proposed": "Utility-Based",
}
METHOD_COLORS = {
    "no_batch_safe": "#DF7A5E",
    "greedy_max_batch": "#3C405B",
    "proposed": "#82B29A",
}
METHOD_MARKERS = {
    "no_batch_safe": "o",
    "greedy_max_batch": "s",
    "proposed": "^",
}
ERROR_BAR_COLOR = "#303030"
LOAD_LABELS = ("L1", "L2", "L3", "L4")
PLOT1_METRIC = "mean_admitted_batch_size"
PLOT2_METRICS = (
    "mean_soft_fpga_queue_waiting_time",
    "mean_soft_job_response_time",
)


@dataclass(slots=True, frozen=True)
class SummaryRow:
    """Store one parsed Experiment 2 summary row."""

    soft_load_id: int
    soft_load_min: float
    soft_load_max: float
    tightness: str
    sensitivity: bool
    method: str
    metric: str
    sample_count: int
    mean: float
    ci95_low: float
    ci95_high: float


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate paper-ready Experiment 2 figures from summary.csv."
    )
    parser.add_argument(
        "--results-dir",
        type=Path,
        default=PROJECT_ROOT / "results" / "experiment2" / "test3",
        help="Experiment 2 result directory containing root summary.csv.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "plots" / "experiment",
        help="Directory for paper-ready Experiment 2 figure outputs.",
    )
    parser.add_argument(
        "--dpi",
        type=int,
        default=300,
        help="PNG output DPI.",
    )
    parser.add_argument(
        "--require-sample-count",
        type=int,
        default=30,
        help="Expected sample count for each formal Experiment 2 point.",
    )
    parser.add_argument(
        "--allow-incomplete",
        action="store_true",
        help="Allow sample counts below --require-sample-count and continue with warnings.",
    )
    return parser.parse_args()


def _parse_bool(value: str) -> bool:
    return value.strip().lower() == "true"


def _load_summary_rows(results_dir: Path) -> list[SummaryRow]:
    summary_path = results_dir / "summary.csv"
    if not summary_path.exists():
        raise FileNotFoundError(
            "Experiment 2 summary.csv is missing. "
            "Please run:\n"
            f"python scripts/run_experiment2.py --test-dir {results_dir} --plot-only "
            "--tightness-mode separated --main-tightness-level tight medium loose"
        )

    with summary_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        missing_fields = [field for field in SUMMARY_REQUIRED_FIELDS if field not in fieldnames]
        if missing_fields:
            raise ValueError(
                f"Experiment 2 summary.csv is missing required fields: {missing_fields}"
            )
        raw_rows = list(reader)

    if not raw_rows:
        raise ValueError("Experiment 2 summary.csv is empty.")

    rows: list[SummaryRow] = []
    for index, row in enumerate(raw_rows, start=2):
        try:
            rows.append(
                SummaryRow(
                    soft_load_id=int(row["soft_load_id"]),
                    soft_load_min=float(row["soft_load_min"]),
                    soft_load_max=float(row["soft_load_max"]),
                    tightness=str(row["tightness"]),
                    sensitivity=_parse_bool(str(row["sensitivity"])),
                    method=str(row["method"]),
                    metric=str(row["metric"]),
                    sample_count=int(float(row["sample_count"])),
                    mean=float(row["mean"]),
                    ci95_low=float(row["ci95_low"]),
                    ci95_high=float(row["ci95_high"]),
                )
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Failed to parse Experiment 2 summary.csv row {index}: {row}"
            ) from exc
    return rows


def _validate_soft_load_ranges(rows: list[SummaryRow]) -> None:
    actual_ranges = {
        row.soft_load_id: (row.soft_load_min, row.soft_load_max)
        for row in rows
        if 1 <= row.soft_load_id <= len(SOFT_LOAD_RANGES)
    }
    expected_ranges = {
        index: load_range for index, load_range in enumerate(SOFT_LOAD_RANGES, start=1)
    }
    for soft_load_id, expected_range in expected_ranges.items():
        actual_range = actual_ranges.get(soft_load_id)
        if actual_range is None:
            raise ValueError(f"Missing soft-load range information for L{soft_load_id}.")
        if actual_range != expected_range:
            raise ValueError(
                f"Soft-load range mismatch for L{soft_load_id}: "
                f"expected={expected_range}, actual={actual_range}"
            )


def _build_lookup(rows: list[SummaryRow]) -> dict[tuple[str, int, str, str], SummaryRow]:
    lookup: dict[tuple[str, int, str, str], SummaryRow] = {}
    for row in rows:
        key = (row.tightness, row.soft_load_id, row.method, row.metric)
        if key in lookup:
            raise ValueError(f"Duplicate summary row found for key={key}.")
        lookup[key] = row
    return lookup


def _formal_rows(rows: list[SummaryRow]) -> list[SummaryRow]:
    formal_tightness = {level.value for level in FORMAL_TIGHTNESS_LEVELS}
    return [
        row
        for row in rows
        if not row.sensitivity
        and row.tightness in formal_tightness
        and row.method in REQUIRED_METHODS
    ]


def _validate_required_rows(
    lookup: dict[tuple[str, int, str, str], SummaryRow],
    *,
    require_sample_count: int,
    allow_incomplete: bool,
) -> tuple[dict[tuple[str, int], int], list[str]]:
    warnings: list[str] = []
    point_sample_counts: dict[tuple[str, int], int] = {}
    batch_metric = PLOT1_METRIC
    formal_tightness = tuple(level.value for level in FORMAL_TIGHTNESS_LEVELS)

    for tightness in formal_tightness:
        for soft_load_id in range(1, len(SOFT_LOAD_RANGES) + 1):
            point_counts: set[int] = set()
            for method in REQUIRED_METHODS:
                batch_key = (tightness, soft_load_id, method, batch_metric)
                if batch_key not in lookup:
                    raise ValueError(f"Missing summary row for {batch_key}.")
                point_counts.add(lookup[batch_key].sample_count)
                if lookup[batch_key].sample_count <= 0:
                    raise ValueError(f"Non-positive sample count for {batch_key}.")

                if tightness == HardTightnessLevel.MEDIUM.value:
                    for metric in PLOT2_METRICS:
                        latency_key = (tightness, soft_load_id, method, metric)
                        if latency_key not in lookup:
                            raise ValueError(f"Missing summary row for {latency_key}.")
                        point_counts.add(lookup[latency_key].sample_count)
                        if lookup[latency_key].sample_count <= 0:
                            raise ValueError(f"Non-positive sample count for {latency_key}.")
            if len(point_counts) != 1:
                raise ValueError(
                    f"Inconsistent sample counts at point tightness={tightness}, L{soft_load_id}: "
                    f"{sorted(point_counts)}"
                )
            sample_count = point_counts.pop()
            point_sample_counts[(tightness, soft_load_id)] = sample_count
            if sample_count != require_sample_count:
                warning = (
                    f"Warning: sample_count={sample_count} for {tightness}/L{soft_load_id}, "
                    f"expected {require_sample_count}."
                )
                warnings.append(warning)
                if not allow_incomplete:
                    raise ValueError(
                        warning + " Re-run aggregation or pass --allow-incomplete."
                    )
    return point_sample_counts, warnings


def _non_symmetric_errors(row: SummaryRow, *, scale: float = 1.0) -> list[list[float]]:
    mean = row.mean * scale
    low = row.ci95_low * scale
    high = row.ci95_high * scale
    return [
        [max(0.0, mean - low)],
        [max(0.0, high - mean)],
    ]


def _get_row(
    lookup: dict[tuple[str, int, str, str], SummaryRow],
    *,
    tightness: str,
    soft_load_id: int,
    method: str,
    metric: str,
) -> SummaryRow:
    key = (tightness, soft_load_id, method, metric)
    if key not in lookup:
        raise ValueError(f"Missing required Experiment 2 summary row: {key}")
    return lookup[key]


def _plot_mean_batch_size(
    output_dir: Path,
    *,
    lookup: dict[tuple[str, int, str, str], SummaryRow],
    dpi: int,
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    tightness = HardTightnessLevel.MEDIUM.value
    x = np.arange(4)
    bar_width = 0.23
    offsets = {
        "no_batch_safe": -bar_width,
        "greedy_max_batch": 0.0,
        "proposed": bar_width,
    }
    all_upper = [
        _get_row(
            lookup,
            tightness=tightness,
            soft_load_id=soft_load_id,
            method=method,
            metric=PLOT1_METRIC,
        ).ci95_high
        for soft_load_id in range(1, len(SOFT_LOAD_RANGES) + 1)
        for method in REQUIRED_METHODS
    ]
    y_upper = max(all_upper) * 1.08
    figure, axis = plt.subplots(figsize=(6.0, 3.8))

    for method in REQUIRED_METHODS:
        rows = [
            _get_row(
                lookup,
                tightness=tightness,
                soft_load_id=soft_load_id,
                method=method,
                metric=PLOT1_METRIC,
            )
            for soft_load_id in range(1, len(SOFT_LOAD_RANGES) + 1)
        ]
        means = [row.mean for row in rows]
        axis.bar(
            x + offsets[method],
            means,
            width=bar_width,
            color=METHOD_COLORS[method],
            edgecolor="none",
            alpha=0.80,
            zorder=3,
        )
    axis.set_xticks(x)
    axis.set_xticklabels(LOAD_LABELS)
    axis.set_xlabel("Per-task offered load")
    axis.set_ylabel("Mean admitted batch size")
    axis.set_axisbelow(True)
    axis.grid(axis="y", linestyle=":", linewidth=0.6, alpha=0.40)
    axis.spines["top"].set_visible(False)
    axis.spines["right"].set_visible(False)
    axis.set_ylim(bottom=0.0, top=y_upper)
    handles = [
        Patch(facecolor=METHOD_COLORS[method], edgecolor="none", label=METHOD_LABELS[method])
        for method in REQUIRED_METHODS
    ]
    axis.legend(
        handles,
        [METHOD_LABELS[method] for method in REQUIRED_METHODS],
        loc="upper left",
        frameon=False,
    )
    figure.subplots_adjust(
        left=0.12,
        right=0.98,
        bottom=0.18,
        top=0.90,
    )
    png_path = output_dir / "experiment2_mean_batch_size.png"
    pdf_path = output_dir / "experiment2_mean_batch_size.pdf"
    figure.savefig(png_path, dpi=dpi, bbox_inches="tight")
    figure.savefig(pdf_path, bbox_inches="tight")
    plt.close(figure)
    return png_path, pdf_path


def _plot_response_time(
    output_dir: Path,
    *,
    lookup: dict[tuple[str, int, str, str], SummaryRow],
    dpi: int,
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    tightness = HardTightnessLevel.MEDIUM.value
    x = np.arange(4)
    bar_width = 0.22
    offsets = {
        "no_batch_safe": -bar_width,
        "greedy_max_batch": 0.0,
        "proposed": bar_width,
    }
    response_upper = max(
        _get_row(
            lookup,
            tightness=tightness,
            soft_load_id=soft_load_id,
            method=method,
            metric="mean_soft_job_response_time",
        ).ci95_high
        / 1000.0
        for soft_load_id in range(1, len(SOFT_LOAD_RANGES) + 1)
        for method in REQUIRED_METHODS
    )
    figure, response_axis = plt.subplots(figsize=(6.2, 4.8))
    for method in REQUIRED_METHODS:
        response_rows = [
            _get_row(
                lookup,
                tightness=tightness,
                soft_load_id=soft_load_id,
                method=method,
                metric="mean_soft_job_response_time",
            )
            for soft_load_id in range(1, len(SOFT_LOAD_RANGES) + 1)
        ]
        response_means = [row.mean / 1000.0 for row in response_rows]
        response_axis.bar(
            x + offsets[method],
            response_means,
            width=bar_width,
            color=METHOD_COLORS[method],
            alpha=0.70,
            edgecolor="none",
            zorder=2,
        )

    response_axis.set_xticks(x)
    response_axis.set_xticklabels(LOAD_LABELS)
    response_axis.set_xlabel("Per-task offered load")
    response_axis.set_ylabel("Mean soft job response time (s)")
    response_axis.set_ylim(bottom=2.0, top=response_upper * 1.12)
    response_axis.set_axisbelow(True)
    response_axis.grid(axis="y", linestyle=":", linewidth=0.6, alpha=0.40)
    response_axis.spines["top"].set_visible(False)

    response_handles = [
        Patch(
            facecolor=METHOD_COLORS[method],
            alpha=0.70,
            edgecolor="none",
            label=METHOD_LABELS[method],
        )
        for method in REQUIRED_METHODS
    ]
    response_axis.legend(handles=response_handles, loc="upper left", frameon=False)
    figure.subplots_adjust(left=0.12, right=0.98, bottom=0.18, top=0.93)
    png_path = output_dir / "experiment2_response_time.png"
    pdf_path = output_dir / "experiment2_response_time.pdf"
    figure.savefig(png_path, dpi=dpi, bbox_inches="tight")
    figure.savefig(pdf_path, bbox_inches="tight")
    plt.close(figure)
    return png_path, pdf_path


def _plot_queue_waiting(
    output_dir: Path,
    *,
    lookup: dict[tuple[str, int, str, str], SummaryRow],
    dpi: int,
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    tightness = HardTightnessLevel.MEDIUM.value
    x = np.arange(4)
    waiting_upper = max(
        _get_row(
            lookup,
            tightness=tightness,
            soft_load_id=soft_load_id,
            method=method,
            metric="mean_soft_fpga_queue_waiting_time",
        ).ci95_high
        / 1000.0
        for soft_load_id in range(1, len(SOFT_LOAD_RANGES) + 1)
        for method in REQUIRED_METHODS
    )

    figure, axis = plt.subplots(figsize=(6.2, 4.8))
    for method in REQUIRED_METHODS:
        waiting_rows = [
            _get_row(
                lookup,
                tightness=tightness,
                soft_load_id=soft_load_id,
                method=method,
                metric="mean_soft_fpga_queue_waiting_time",
            )
            for soft_load_id in range(1, len(SOFT_LOAD_RANGES) + 1)
        ]
        waiting_means = [row.mean / 1000.0 for row in waiting_rows]
        axis.plot(
            x,
            waiting_means,
            color=METHOD_COLORS[method],
            marker=METHOD_MARKERS[method],
            linestyle="-",
            linewidth=2.0,
            markersize=6.0,
            zorder=6,
        )
    axis.set_xticks(x)
    axis.set_xticklabels(LOAD_LABELS)
    axis.set_xlabel("Per-task offered load")
    axis.set_ylabel("Mean soft FPGA queue waiting time (s)")
    axis.set_ylim(bottom=0.0, top=waiting_upper * 1.15)
    axis.set_axisbelow(True)
    axis.grid(axis="y", linestyle=":", linewidth=0.6, alpha=0.40)
    axis.spines["top"].set_visible(False)
    axis.spines["right"].set_visible(False)
    waiting_handles = [
        Line2D(
            [0],
            [0],
            color=METHOD_COLORS[method],
            marker=METHOD_MARKERS[method],
            linewidth=2.0,
            label=METHOD_LABELS[method],
        )
        for method in REQUIRED_METHODS
    ]
    axis.legend(handles=waiting_handles, loc="upper left", frameon=False)
    figure.subplots_adjust(left=0.12, right=0.98, bottom=0.18, top=0.93)
    png_path = output_dir / "experiment2_queue_waiting.png"
    pdf_path = output_dir / "experiment2_queue_waiting.pdf"
    figure.savefig(png_path, dpi=dpi, bbox_inches="tight")
    figure.savefig(pdf_path, bbox_inches="tight")
    plt.close(figure)
    return png_path, pdf_path


def _write_metadata(
    output_dir: Path,
    *,
    results_dir: Path,
    lookup: dict[tuple[str, int, str, str], SummaryRow],
    point_sample_counts: dict[tuple[str, int], int],
    warnings: list[str],
    batch_paths: tuple[Path, Path],
    response_paths: tuple[Path, Path],
    waiting_paths: tuple[Path, Path],
) -> Path:
    lines = [
        f"input_results_dir={results_dir.resolve()}",
        "tightness_levels=tight,medium,loose",
        "plot1_tightness=medium",
        "plot_style=paper figures without CI whiskers; response time and FPGA queue waiting are exported as separate single-panel figures",
        "L1=[0.40,0.55]",
        "L2=[0.55,0.70]",
        "L3=[0.70,0.85]",
        "L4=[0.85,1.00]",
        "method_labels:",
        "  no_batch_safe=No-Batching",
        "  greedy_max_batch=Max-Batch",
        "  proposed=Utility-Based",
        "method_colors:",
        "  no_batch_safe=#DF7A5E",
        "  greedy_max_batch=#3C405B",
        "  proposed=#82B29A",
        "sample_counts:",
    ]
    for tightness in ("tight", "medium", "loose"):
        for soft_load_id in range(1, len(SOFT_LOAD_RANGES) + 1):
            lines.append(
                f"  {tightness}/L{soft_load_id}={point_sample_counts[(tightness, soft_load_id)]}"
            )
    lines.append("plot1_points:")
    lines.append("  metric=mean_admitted_batch_size")
    lines.append("  tightness=medium")
    for soft_load_id in range(1, len(SOFT_LOAD_RANGES) + 1):
        for method in REQUIRED_METHODS:
            row = _get_row(
                lookup,
                tightness=HardTightnessLevel.MEDIUM.value,
                soft_load_id=soft_load_id,
                method=method,
                metric=PLOT1_METRIC,
            )
            lines.append(
                f"  L{soft_load_id}/{method}={row.mean:.6f}"
            )
    lines.append("plot2_points:")
    lines.append("  response_time_metric=mean_soft_job_response_time_s")
    for soft_load_id in range(1, len(SOFT_LOAD_RANGES) + 1):
        for method in REQUIRED_METHODS:
            row = _get_row(
                lookup,
                tightness=HardTightnessLevel.MEDIUM.value,
                soft_load_id=soft_load_id,
                method=method,
                metric="mean_soft_job_response_time",
            )
            lines.append(
                f"  response/L{soft_load_id}/{method}={row.mean / 1000.0:.6f}"
            )
    lines.append("  queue_waiting_metric=mean_soft_fpga_queue_waiting_time_s")
    for soft_load_id in range(1, len(SOFT_LOAD_RANGES) + 1):
        for method in REQUIRED_METHODS:
            row = _get_row(
                lookup,
                tightness=HardTightnessLevel.MEDIUM.value,
                soft_load_id=soft_load_id,
                method=method,
                metric="mean_soft_fpga_queue_waiting_time",
            )
            lines.append(
                f"  waiting/L{soft_load_id}/{method}={row.mean / 1000.0:.6f}"
            )
    if warnings:
        lines.append("warnings:")
        lines.extend(f"  {warning}" for warning in warnings)
    lines.extend(
        [
            "outputs:",
            f"  {batch_paths[0]}",
            f"  {batch_paths[1]}",
            f"  {response_paths[0]}",
            f"  {response_paths[1]}",
            f"  {waiting_paths[0]}",
            f"  {waiting_paths[1]}",
        ]
    )
    metadata_path = output_dir / "experiment2_plot_metadata.txt"
    metadata_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return metadata_path


def main() -> None:
    args = _parse_args()
    results_dir = args.results_dir.resolve()
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    all_rows = _load_summary_rows(results_dir)
    rows = _formal_rows(all_rows)
    _validate_soft_load_ranges(rows)
    lookup = _build_lookup(rows)
    point_sample_counts, warnings = _validate_required_rows(
        lookup,
        require_sample_count=args.require_sample_count,
        allow_incomplete=args.allow_incomplete,
    )
    batch_paths = _plot_mean_batch_size(
        output_dir,
        lookup=lookup,
        dpi=args.dpi,
    )
    response_paths = _plot_response_time(
        output_dir,
        lookup=lookup,
        dpi=args.dpi,
    )
    waiting_paths = _plot_queue_waiting(
        output_dir,
        lookup=lookup,
        dpi=args.dpi,
    )
    metadata_path = _write_metadata(
        output_dir,
        results_dir=results_dir,
        lookup=lookup,
        point_sample_counts=point_sample_counts,
        warnings=warnings,
        batch_paths=batch_paths,
        response_paths=response_paths,
        waiting_paths=waiting_paths,
    )

    print(f"Loaded Experiment 2 summary from: {results_dir / 'summary.csv'}")
    print("Validated tightness levels: tight, medium, loose")
    print("Validated soft-load levels: L1, L2, L3, L4")
    if warnings:
        for warning in warnings:
            print(warning)
    print("Sample counts:")
    for tightness in ("tight", "medium", "loose"):
        for soft_load_id in range(1, len(SOFT_LOAD_RANGES) + 1):
            print(f"  {tightness}/L{soft_load_id}: {point_sample_counts[(tightness, soft_load_id)]}")
    print("Generated:")
    print(f"  {batch_paths[0]}")
    print(f"  {batch_paths[1]}")
    print(f"  {response_paths[0]}")
    print(f"  {response_paths[1]}")
    print(f"  {waiting_paths[0]}")
    print(f"  {waiting_paths[1]}")
    print(f"  {metadata_path}")


if __name__ == "__main__":
    main()
