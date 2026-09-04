"""Generate paper-ready Experiment 3 figures from existing summary results."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.experiments.experiment3 import (  # noqa: E402
    EXPERIMENT3_POINTS,
    METHOD_LABELS,
    SUMMARY_METRICS,
    VALID_SAMPLE_TARGET,
    Experiment3Method,
)


plt.rcParams.update(
    {
        "font.size": 10,
        "axes.labelsize": 11,
        "axes.titlesize": 11,
        "legend.fontsize": 9.5,
        "xtick.labelsize": 9,
        "ytick.labelsize": 9,
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
    }
)

COLORS = {
    "hard_only": "#DF7A5E",
    "static_window": "#3C405B",
    "proposed": "#82B29A",
}

POINT_ORDER = tuple(EXPERIMENT3_POINTS)
POINT_ID_ORDER = tuple(point.point_id for point in POINT_ORDER)
REQUIRED_METRICS = (
    "maximum_normalized_path_slack_consumption",
    "maximum_hard_sink_finish_shift",
    "slack_enabled_batch_ratio",
)
TIGHTNESS_PANEL_ORDER = ("tight", "medium", "loose")
SOFT_STRESS_ORDER = ("medium", "high")
POINT_SHORT_LABELS = {
    "medium__tight": "L2-T",
    "medium__medium": "L2-M",
    "medium__loose": "L2-L",
    "high__tight": "L4-T",
    "high__medium": "L4-M",
    "high__loose": "L4-L",
}
POINT_LONG_LABELS = {
    "L2-T": "L2 per-task offered load / Tight hard workload",
    "L2-M": "L2 per-task offered load / Medium hard workload",
    "L2-L": "L2 per-task offered load / Loose hard workload",
    "L4-T": "L4 per-task offered load / Tight hard workload",
    "L4-M": "L4 per-task offered load / Medium hard workload",
    "L4-L": "L4 per-task offered load / Loose hard workload",
}
POINT_ID_TO_POINT = {point.point_id: point for point in POINT_ORDER}


@dataclass(slots=True, frozen=True)
class SummaryRow:
    """Store one parsed Experiment 3 summary row."""

    point_id: str
    soft_stress_label: str
    soft_load_min: float
    soft_load_max: float
    tightness: str
    method: str
    metric: str
    sample_count: int
    mean: float
    ci95_low: float
    ci95_high: float


class Experiment3PlotError(RuntimeError):
    """Raised when Experiment 3 plot inputs are invalid."""


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate paper-ready Experiment 3 figures from summary.csv."
    )
    parser.add_argument(
        "--results-dir",
        type=Path,
        default=PROJECT_ROOT / "results" / "experiment3" / "test1",
        help="Experiment 3 result directory containing summary.csv.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "plots" / "experiment",
        help="Directory for Experiment 3 paper figure outputs.",
    )
    parser.add_argument(
        "--dpi",
        type=int,
        default=300,
        help="PNG output resolution.",
    )
    parser.add_argument(
        "--allow-incomplete",
        action="store_true",
        help="Allow plotting when some points have fewer samples than the configured target.",
    )
    parser.add_argument(
        "--require-sample-count",
        type=int,
        default=None,
        help="Required per-point sample count. Defaults to manifest.json valid_sample_target.",
    )
    return parser.parse_args()


def _load_json_or_none(path: Path) -> dict[str, object] | None:
    if not path.exists():
        return None
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise Experiment3PlotError(f"{path} must contain a JSON object.")
    return payload


def _resolve_required_sample_count(
    results_dir: Path,
    *,
    explicit_value: int | None,
) -> tuple[int, list[str], dict[str, object] | None]:
    warnings: list[str] = []
    manifest = _load_json_or_none(results_dir / "manifest.json")
    if explicit_value is not None:
        return explicit_value, warnings, manifest
    if manifest is not None and "valid_sample_target" in manifest:
        return int(manifest["valid_sample_target"]), warnings, manifest
    warnings.append(
        "manifest.json is missing or does not contain valid_sample_target; "
        f"falling back to VALID_SAMPLE_TARGET={VALID_SAMPLE_TARGET}."
    )
    return VALID_SAMPLE_TARGET, warnings, manifest


def _load_summary_metadata(results_dir: Path) -> dict[str, object] | None:
    return _load_json_or_none(results_dir / "summary_metadata.json")


def _load_summary_rows(results_dir: Path) -> list[SummaryRow]:
    summary_path = results_dir / "summary.csv"
    if not summary_path.exists():
        raise Experiment3PlotError(
            "Experiment 3 summary.csv is missing. "
            "Run scripts/run_experiment3.py first, or point --results-dir at an aggregated result directory."
        )
    with summary_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        required_fields = {
            "point_id",
            "soft_stress_label",
            "soft_load_min",
            "soft_load_max",
            "tightness",
            "method",
            "metric",
            "sample_count",
            "mean",
            "ci95_low",
            "ci95_high",
        }
        fieldnames = set(reader.fieldnames or [])
        missing_fields = required_fields - fieldnames
        if missing_fields:
            raise Experiment3PlotError(
                "Experiment 3 summary.csv is missing required fields: "
                + ", ".join(sorted(missing_fields))
            )
        rows = [
            SummaryRow(
                point_id=row["point_id"],
                soft_stress_label=row["soft_stress_label"],
                soft_load_min=float(row["soft_load_min"]),
                soft_load_max=float(row["soft_load_max"]),
                tightness=row["tightness"],
                method=row["method"],
                metric=row["metric"],
                sample_count=int(row["sample_count"]),
                mean=float(row["mean"]),
                ci95_low=float(row["ci95_low"]),
                ci95_high=float(row["ci95_high"]),
            )
            for row in reader
        ]
    if not rows:
        raise Experiment3PlotError("Experiment 3 summary.csv is empty.")
    return rows


def _build_lookup(rows: list[SummaryRow]) -> dict[tuple[str, str, str], SummaryRow]:
    lookup: dict[tuple[str, str, str], SummaryRow] = {}
    for row in rows:
        key = (row.point_id, row.method, row.metric)
        if key in lookup:
            raise Experiment3PlotError(f"Duplicate Experiment 3 summary row detected: {key}")
        lookup[key] = row
    return lookup


def _get_row(
    lookup: dict[tuple[str, str, str], SummaryRow],
    *,
    point_id: str,
    method: str,
    metric: str,
) -> SummaryRow:
    key = (point_id, method, metric)
    if key not in lookup:
        raise Experiment3PlotError(f"Missing Experiment 3 summary row: {key}")
    return lookup[key]


def _validate_summary_rows(
    rows: list[SummaryRow],
    *,
    lookup: dict[tuple[str, str, str], SummaryRow],
    required_sample_count: int,
    allow_incomplete: bool,
    manifest: dict[str, object] | None,
    summary_metadata: dict[str, object] | None,
) -> tuple[dict[str, int], list[str], dict[str, list[str]]]:
    point_sample_counts: dict[str, int] = {}
    warnings: list[str] = []
    incomplete_points: list[str] = []

    point_ids_in_rows = {row.point_id for row in rows}
    missing_points = [point_id for point_id in POINT_ID_ORDER if point_id not in point_ids_in_rows]
    if missing_points:
        raise Experiment3PlotError(
            "Experiment 3 summary.csv is missing configured points: " + ", ".join(missing_points)
        )

    if manifest is not None and "points" in manifest:
        manifest_points = [str(item["point_id"]) for item in manifest["points"]]  # type: ignore[index]
        if manifest_points != list(POINT_ID_ORDER):
            raise Experiment3PlotError(
                "manifest.json point order does not match EXPERIMENT3_POINTS."
            )
    if summary_metadata is not None:
        configured_points = [str(item) for item in summary_metadata.get("configured_points", [])]
        if configured_points and configured_points != list(POINT_ID_ORDER):
            raise Experiment3PlotError(
                "summary_metadata.json configured_points does not match EXPERIMENT3_POINTS."
            )

    for row in rows:
        if row.ci95_low > row.mean or row.mean > row.ci95_high:
            raise Experiment3PlotError(
                f"CI ordering is invalid for point={row.point_id}, method={row.method}, metric={row.metric}."
            )
        if row.metric == "maximum_normalized_path_slack_consumption" and not (0.0 <= row.mean <= 1.0):
            raise Experiment3PlotError(
                f"{row.metric} mean must stay in [0,1] for point={row.point_id}, method={row.method}."
            )
        if row.metric == "maximum_hard_sink_finish_shift" and row.mean < 0.0:
            raise Experiment3PlotError(
                f"{row.metric} mean must stay >= 0 for point={row.point_id}, method={row.method}."
            )
        if row.metric == "slack_enabled_batch_ratio" and not (0.0 <= row.mean <= 1.0):
            raise Experiment3PlotError(
                f"{row.metric} mean must stay in [0,1] for point={row.point_id}, method={row.method}."
            )

    for point in POINT_ORDER:
        expected_load_min, expected_load_max = point.soft_load_range
        point_counts: set[int] = set()
        for method in Experiment3Method:
            for metric in REQUIRED_METRICS:
                row = _get_row(
                    lookup,
                    point_id=point.point_id,
                    method=method.value,
                    metric=metric,
                )
                if row.sample_count <= 0:
                    raise Experiment3PlotError(f"{point.point_id} has non-positive sample_count.")
                if row.soft_stress_label != point.soft_stress_label:
                    raise Experiment3PlotError(
                        f"{point.point_id} soft_stress_label mismatch: "
                        f"{row.soft_stress_label} vs {point.soft_stress_label}."
                    )
                if row.tightness != point.tightness_level.value:
                    raise Experiment3PlotError(
                        f"{point.point_id} tightness mismatch: {row.tightness} vs {point.tightness_level.value}."
                    )
                if abs(row.soft_load_min - expected_load_min) > 1e-12 or abs(
                    row.soft_load_max - expected_load_max
                ) > 1e-12:
                    raise Experiment3PlotError(
                        f"{point.point_id} soft-load range mismatch in summary.csv."
                    )
                point_counts.add(row.sample_count)
        if len(point_counts) != 1:
            raise Experiment3PlotError(
                f"{point.point_id} has inconsistent sample counts across methods/metrics: {sorted(point_counts)}."
            )
        sample_count = next(iter(point_counts))
        point_sample_counts[point.point_id] = sample_count
        if sample_count < required_sample_count:
            incomplete_points.append(point.point_id)
            warnings.append(
                f"WARNING: {point.point_id} has sample_count={sample_count} < required_sample_count={required_sample_count}."
            )

    if incomplete_points and not allow_incomplete:
        raise Experiment3PlotError(
            "Experiment 3 has insufficient samples for: "
            + ", ".join(incomplete_points)
            + ". Re-run with --allow-incomplete to generate pilot plots."
        )

    baseline_zero_checks = {
        "static_window_slack_consumption_zero": [],
        "hard_only_shift_zero": [],
        "static_window_shift_zero": [],
    }
    for point in POINT_ORDER:
        static_slack = _get_row(
            lookup,
            point_id=point.point_id,
            method=Experiment3Method.STATIC_WINDOW.value,
            metric="maximum_normalized_path_slack_consumption",
        ).mean
        if abs(static_slack) > 1e-9:
            raise Experiment3PlotError(
                f"Static-Window slack consumption is non-zero at {point.point_id}: {static_slack}"
            )
        baseline_zero_checks["static_window_slack_consumption_zero"].append(point.point_id)

        for method, bucket in (
            (Experiment3Method.HARD_ONLY, "hard_only_shift_zero"),
            (Experiment3Method.STATIC_WINDOW, "static_window_shift_zero"),
        ):
            shift = _get_row(
                lookup,
                point_id=point.point_id,
                method=method.value,
                metric="maximum_hard_sink_finish_shift",
            ).mean
            if abs(shift) > 1e-9:
                raise Experiment3PlotError(
                    f"{method.value} maximum_hard_sink_finish_shift is non-zero at {point.point_id}: {shift}"
                )
            baseline_zero_checks[bucket].append(point.point_id)

    return point_sample_counts, warnings, baseline_zero_checks


def _ratio_display_errors(row: SummaryRow, *, percent: bool = False) -> tuple[float, float, float]:
    scale = 100.0 if percent else 1.0
    mean = row.mean * scale
    ci_low = max(0.0, row.ci95_low)
    ci_high = min(1.0, row.ci95_high)
    return mean, mean - (ci_low * scale), (ci_high * scale) - mean


def _plain_display_errors(
    row: SummaryRow,
    *,
    scale: float = 1.0,
) -> tuple[float, float, float]:
    mean = row.mean * scale
    ci_low = row.ci95_low * scale
    ci_high = row.ci95_high * scale
    return mean, mean - ci_low, ci_high - mean


def _plot_slack_utilization(
    output_dir: Path,
    *,
    lookup: dict[tuple[str, str, str], SummaryRow],
    dpi: int,
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    figure, axis = plt.subplots(figsize=(9.8, 3.8))
    x = np.arange(len(POINT_ORDER))
    means: list[float] = []
    lower_errors: list[float] = []
    upper_errors: list[float] = []
    for point in POINT_ORDER:
        row = _get_row(
            lookup,
            point_id=point.point_id,
            method=Experiment3Method.PROPOSED.value,
            metric="maximum_normalized_path_slack_consumption",
        )
        mean, lower, upper = _ratio_display_errors(row, percent=False)
        means.append(mean)
        lower_errors.append(lower)
        upper_errors.append(upper)
    axis.bar(
        x,
        means,
        width=0.55,
        color=COLORS["proposed"],
        yerr=[lower_errors, upper_errors],
        error_kw={"elinewidth": 0.9, "capsize": 3.0, "capthick": 0.9},
        zorder=3,
    )
    axis.set_xticks(x)
    axis.set_xticklabels([POINT_SHORT_LABELS[point.point_id] for point in POINT_ORDER])
    axis.set_ylabel("Maximum normalized path-slack consumption")
    axis.set_ylim(0.0, 1.05)
    axis.grid(axis="y", linestyle=":", linewidth=0.6, alpha=0.40)
    axis.set_axisbelow(True)
    axis.spines["top"].set_visible(False)
    axis.spines["right"].set_visible(False)
    figure.supxlabel("Per-task offered load / hard tightness")
    figure.subplots_adjust(left=0.12, right=0.99, bottom=0.24, top=0.94)
    png_path = output_dir / "experiment3_slack_utilization.png"
    pdf_path = output_dir / "experiment3_slack_utilization.pdf"
    figure.savefig(png_path, dpi=dpi, bbox_inches="tight")
    figure.savefig(pdf_path, bbox_inches="tight")
    plt.close(figure)
    return png_path, pdf_path


def _plot_controlled_delay(
    output_dir: Path,
    *,
    lookup: dict[tuple[str, str, str], SummaryRow],
    dpi: int,
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    figure, axis = plt.subplots(figsize=(6.0, 4.0))
    x = np.arange(len(POINT_ORDER))
    point_tick_labels = [POINT_SHORT_LABELS[point.point_id] for point in POINT_ORDER]

    shift_means: list[float] = []
    shift_lower: list[float] = []
    shift_upper: list[float] = []
    for point in POINT_ORDER:
        row = _get_row(
            lookup,
            point_id=point.point_id,
            method=Experiment3Method.PROPOSED.value,
            metric="maximum_hard_sink_finish_shift",
        )
        mean, lower, upper = _plain_display_errors(row, scale=1.0 / 1000.0)
        shift_means.append(mean)
        shift_lower.append(lower)
        shift_upper.append(upper)

    axis.bar(
        x,
        shift_means,
        width=0.58,
        color=COLORS["proposed"],
        yerr=[shift_lower, shift_upper],
        error_kw={"elinewidth": 0.9, "capsize": 3.0, "capthick": 0.9},
        zorder=3,
    )
    axis.set_xticks(x)
    axis.set_xticklabels(point_tick_labels)
    axis.set_ylabel("Maximum hard sink-finish shift (s)")
    axis.set_ylim(0.0, max(value + error for value, error in zip(shift_means, shift_upper)) * 1.10)
    axis.grid(axis="y", linestyle=":", linewidth=0.6, alpha=0.40)
    axis.set_axisbelow(True)
    axis.spines["top"].set_visible(False)
    axis.spines["right"].set_visible(False)
    figure.supxlabel("Per-task offered load / hard tightness")
    figure.subplots_adjust(left=0.12, right=0.99, bottom=0.22, top=0.96)
    png_path = output_dir / "experiment3_controlled_delay.png"
    pdf_path = output_dir / "experiment3_controlled_delay.pdf"
    figure.savefig(png_path, dpi=dpi, bbox_inches="tight")
    figure.savefig(pdf_path, bbox_inches="tight")
    plt.close(figure)
    return png_path, pdf_path


def _plot_slack_enabled_ratio(
    output_dir: Path,
    *,
    lookup: dict[tuple[str, str, str], SummaryRow],
    dpi: int,
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    figure, axis = plt.subplots(figsize=(6.0, 4.0))
    x = np.arange(len(POINT_ORDER))
    point_tick_labels = [POINT_SHORT_LABELS[point.point_id] for point in POINT_ORDER]

    ratio_means: list[float] = []
    ratio_lower: list[float] = []
    ratio_upper: list[float] = []
    for point in POINT_ORDER:
        row = _get_row(
            lookup,
            point_id=point.point_id,
            method=Experiment3Method.PROPOSED.value,
            metric="slack_enabled_batch_ratio",
        )
        mean, lower, upper = _ratio_display_errors(row, percent=True)
        ratio_means.append(mean)
        ratio_lower.append(lower)
        ratio_upper.append(upper)

    axis.bar(
        x,
        ratio_means,
        width=0.58,
        color=COLORS["proposed"],
        alpha=0.82,
        yerr=[ratio_lower, ratio_upper],
        error_kw={"elinewidth": 0.9, "capsize": 3.0, "capthick": 0.9},
        zorder=3,
    )
    axis.set_xticks(x)
    axis.set_xticklabels(point_tick_labels)
    axis.set_ylabel("Slack-enabled batch ratio (%)")
    axis.set_ylim(0.0, max(value + error for value, error in zip(ratio_means, ratio_upper)) * 1.10)
    axis.grid(axis="y", linestyle=":", linewidth=0.6, alpha=0.40)
    axis.set_axisbelow(True)
    axis.spines["top"].set_visible(False)
    axis.spines["right"].set_visible(False)
    figure.supxlabel("Per-task offered load / hard tightness")
    figure.subplots_adjust(left=0.12, right=0.99, bottom=0.22, top=0.96)
    png_path = output_dir / "experiment3_slack_enabled_ratio.png"
    pdf_path = output_dir / "experiment3_slack_enabled_ratio.pdf"
    figure.savefig(png_path, dpi=dpi, bbox_inches="tight")
    figure.savefig(pdf_path, bbox_inches="tight")
    plt.close(figure)
    return png_path, pdf_path


def _write_metadata(
    output_dir: Path,
    *,
    results_dir: Path,
    required_sample_count: int,
    point_sample_counts: dict[str, int],
    warnings: list[str],
    baseline_zero_checks: dict[str, list[str]],
    lookup: dict[tuple[str, str, str], SummaryRow],
    summary_metadata: dict[str, object] | None,
    slack_paths: tuple[Path, Path],
    delay_paths: tuple[Path, Path],
    ratio_paths: tuple[Path, Path],
) -> Path:
    included_points = (
        [str(item) for item in summary_metadata.get("included_points", [])]
        if summary_metadata is not None
        else list(POINT_ID_ORDER)
    )
    missing_points = (
        [str(item) for item in summary_metadata.get("missing_points", [])]
        if summary_metadata is not None
        else []
    )
    lines = [
        f"input_results_dir={results_dir.resolve()}",
        f"configured_sample_target={required_sample_count}",
        "included_points=" + ",".join(included_points),
        "missing_points=" + ",".join(missing_points),
        "metrics=maximum_normalized_path_slack_consumption,maximum_hard_sink_finish_shift,slack_enabled_batch_ratio",
        "L2=[0.55,0.70]",
        "L4=[0.85,1.00]",
        "L2-T=L2 per-task offered load / Tight hard workload",
        "L2-M=L2 per-task offered load / Medium hard workload",
        "L2-L=L2 per-task offered load / Loose hard workload",
        "L4-T=L4 per-task offered load / Tight hard workload",
        "L4-M=L4 per-task offered load / Medium hard workload",
        "L4-L=L4 per-task offered load / Loose hard workload",
        "sample_counts:",
    ]
    for point in POINT_ORDER:
        lines.append(f"  {point.point_id}={point_sample_counts[point.point_id]}")
    if warnings:
        lines.append("warnings:")
        lines.extend(f"  {warning}" for warning in warnings)
    lines.append("baseline_zero_validation:")
    for key, point_ids in baseline_zero_checks.items():
        lines.append(f"  {key}=" + ",".join(point_ids))
    lines.append("point_metrics:")
    for point in POINT_ORDER:
        short_label = POINT_SHORT_LABELS[point.point_id]
        lines.append(f"  point_id={point.point_id}")
        lines.append(f"    label={short_label} ({POINT_LONG_LABELS[short_label]})")
        lines.append(f"    sample_count={point_sample_counts[point.point_id]}")
        for metric in REQUIRED_METRICS:
            for method in Experiment3Method:
                row = _get_row(
                    lookup,
                    point_id=point.point_id,
                    method=method.value,
                    metric=metric,
                )
                lines.append(
                    "    "
                    + f"{method.value}/{metric}=mean:{row.mean:.6f},ci95_low:{row.ci95_low:.6f},ci95_high:{row.ci95_high:.6f}"
                )
    metadata_path = output_dir / "experiment3_plot_metadata.txt"
    lines.extend(
        [
            "outputs:",
            f"  {slack_paths[0]}",
            f"  {slack_paths[1]}",
            f"  {delay_paths[0]}",
            f"  {delay_paths[1]}",
            f"  {ratio_paths[0]}",
            f"  {ratio_paths[1]}",
            f"  {metadata_path}",
        ]
    )
    metadata_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return metadata_path


def main() -> None:
    args = _parse_args()
    results_dir = args.results_dir.resolve()
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    required_sample_count, warnings, manifest = _resolve_required_sample_count(
        results_dir,
        explicit_value=args.require_sample_count,
    )
    summary_metadata = _load_summary_metadata(results_dir)
    rows = _load_summary_rows(results_dir)
    lookup = _build_lookup(rows)
    point_sample_counts, validation_warnings, baseline_zero_checks = _validate_summary_rows(
        rows,
        lookup=lookup,
        required_sample_count=required_sample_count,
        allow_incomplete=args.allow_incomplete,
        manifest=manifest,
        summary_metadata=summary_metadata,
    )
    warnings.extend(validation_warnings)

    slack_paths = _plot_slack_utilization(output_dir, lookup=lookup, dpi=args.dpi)
    delay_paths = _plot_controlled_delay(output_dir, lookup=lookup, dpi=args.dpi)
    ratio_paths = _plot_slack_enabled_ratio(output_dir, lookup=lookup, dpi=args.dpi)
    metadata_path = _write_metadata(
        output_dir,
        results_dir=results_dir,
        required_sample_count=required_sample_count,
        point_sample_counts=point_sample_counts,
        warnings=warnings,
        baseline_zero_checks=baseline_zero_checks,
        lookup=lookup,
        summary_metadata=summary_metadata,
        slack_paths=slack_paths,
        delay_paths=delay_paths,
        ratio_paths=ratio_paths,
    )

    print(f"Loaded Experiment 3 summary from: {results_dir / 'summary.csv'}")
    print(f"Configured sample target: {required_sample_count}")
    print("Validated points:")
    for point in POINT_ORDER:
        print(f"  {point.point_id}: {point_sample_counts[point.point_id]}")
    if warnings:
        print("Warnings:")
        for warning in warnings:
            print(f"  {warning}")
    print("Baseline zero checks:")
    print(
        "  static_window maximum_normalized_path_slack_consumption == 0: "
        + ", ".join(baseline_zero_checks["static_window_slack_consumption_zero"])
    )
    print(
        "  hard_only maximum_hard_sink_finish_shift == 0: "
        + ", ".join(baseline_zero_checks["hard_only_shift_zero"])
    )
    print(
        "  static_window maximum_hard_sink_finish_shift == 0: "
        + ", ".join(baseline_zero_checks["static_window_shift_zero"])
    )
    print("Generated:")
    print(f"  {slack_paths[0]}")
    print(f"  {slack_paths[1]}")
    print(f"  {delay_paths[0]}")
    print(f"  {delay_paths[1]}")
    print(f"  {ratio_paths[0]}")
    print(f"  {ratio_paths[1]}")
    print(f"  {metadata_path}")


if __name__ == "__main__":
    main()
