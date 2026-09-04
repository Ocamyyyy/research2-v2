"""Run and aggregate Experiment 3 / hard-timing safety validation."""

from __future__ import annotations

import copy
import csv
import enum
import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt

from src.baselines import SchedulingMethod
from src.experiments.experiment1 import (
    BASE_SEED as EXPERIMENT1_BASE_SEED,
    MAX_ATTEMPTS_PER_POINT as EXPERIMENT1_MAX_ATTEMPTS_PER_POINT,
    PROGRESS_INTERVAL as EXPERIMENT1_PROGRESS_INTERVAL,
    Experiment1MethodExecutionError,
    Experiment1Point,
    PilotThresholdsMissingError,
    TheoryViolationError,
    _append_unique_csv_row,
    _atomic_write_json,
    _build_config,
    _build_platform,
    _compute_summary_stats,
    _hash_payload,
    _load_formal_thresholds,
    _load_json,
    _mark_attempt_status,
    _recoverable_attempt,
    _serialize_task,
    _serialize_workload,
    _write_completion_events,
    _write_failure_snapshot,
    _write_hard_rta_report,
    _write_path_slack_history,
    _write_text,
    _write_theory_violation_snapshot,
    _write_tightness_json,
    _write_workload_report,
    build_default_experiment1_policy,
)
from src.experiments.tightness import (
    HardTightnessLevel,
    HardTightnessMetrics,
    HardTightnessThresholds,
    collect_hard_path_tightness_entries,
    compute_hard_tightness_metrics,
)
from src.hard_rta import HardRTAResult, analyze_hard_task_set
from src.metrics import HardSafetyMetrics, HardSafetyMetricsCollector
from src.platform import Platform
from src.runtime import (
    ActualHardDeadlineMiss,
    AnalyticalAdmissionDeadlineViolation,
    HardJobSoftDelayCharge,
    HardPathSlackReplanError,
    HardSafetyValidationMode,
    RuntimeSimulator,
)
from src.workload import TaskSet, generate_experiment_mixed_task_set


SOFT_STRESS_LEVELS = (
    ("medium", (0.55, 0.70)),
    ("high", (0.85, 1.00)),
)

HARD_TIGHTNESS_LEVELS = (
    HardTightnessLevel.TIGHT,
    HardTightnessLevel.MEDIUM,
    HardTightnessLevel.LOOSE,
)

HORIZON_MULTIPLIER = 50
VALID_SAMPLE_TARGET = 20
MAX_ATTEMPTS_PER_POINT = EXPERIMENT1_MAX_ATTEMPTS_PER_POINT
BASE_SEED = EXPERIMENT1_BASE_SEED
PROGRESS_INTERVAL = EXPERIMENT1_PROGRESS_INTERVAL
RESIDUAL_SLACK_TOLERANCE = 1e-9

SUMMARY_METRICS = (
    "maximum_normalized_path_slack_consumption",
    "maximum_hard_sink_finish_shift",
    "slack_enabled_batch_ratio",
)


@dataclass(slots=True, frozen=True)
class Experiment3Point:
    """Identify one stable Experiment 3 parameter point."""

    point_id: str
    soft_stress_label: str
    soft_load_range: tuple[float, float]
    tightness_level: HardTightnessLevel
    seed_offset: int


EXPERIMENT3_POINTS = (
    Experiment3Point(
        point_id="medium__tight",
        soft_stress_label="medium",
        soft_load_range=SOFT_STRESS_LEVELS[0][1],
        tightness_level=HardTightnessLevel.TIGHT,
        seed_offset=100_000,
    ),
    Experiment3Point(
        point_id="medium__medium",
        soft_stress_label="medium",
        soft_load_range=SOFT_STRESS_LEVELS[0][1],
        tightness_level=HardTightnessLevel.MEDIUM,
        seed_offset=200_000,
    ),
    Experiment3Point(
        point_id="medium__loose",
        soft_stress_label="medium",
        soft_load_range=SOFT_STRESS_LEVELS[0][1],
        tightness_level=HardTightnessLevel.LOOSE,
        seed_offset=300_000,
    ),
    Experiment3Point(
        point_id="high__tight",
        soft_stress_label="high",
        soft_load_range=SOFT_STRESS_LEVELS[1][1],
        tightness_level=HardTightnessLevel.TIGHT,
        seed_offset=400_000,
    ),
    Experiment3Point(
        point_id="high__medium",
        soft_stress_label="high",
        soft_load_range=SOFT_STRESS_LEVELS[1][1],
        tightness_level=HardTightnessLevel.MEDIUM,
        seed_offset=500_000,
    ),
    Experiment3Point(
        point_id="high__loose",
        soft_stress_label="high",
        soft_load_range=SOFT_STRESS_LEVELS[1][1],
        tightness_level=HardTightnessLevel.LOOSE,
        seed_offset=600_000,
    ),
)


class Experiment3Method(enum.Enum):
    """Public Experiment 3 comparison methods."""

    HARD_ONLY = "hard_only"
    STATIC_WINDOW = "static_window"
    PROPOSED = "proposed"


METHOD_LABELS = {
    Experiment3Method.HARD_ONLY: "Hard-only",
    Experiment3Method.STATIC_WINDOW: "Static-Window",
    Experiment3Method.PROPOSED: "Proposed",
}


@dataclass(slots=True, frozen=True)
class Experiment3Metrics:
    """Store finalized Experiment 3 metrics."""

    measurement_start: int
    measurement_end: int
    measurement_duration: int
    completed_hard_jobs: int
    missed_hard_jobs: int
    hard_deadline_miss_ratio: float
    minimum_residual_path_slack: float
    maximum_normalized_path_slack_consumption: float
    maximum_hard_sink_finish_shift: float
    submitted_soft_fpga_batch_count: int
    slack_enabled_batch_count: int
    slack_enabled_batch_ratio: float
    theory_violation_count: int


@dataclass(slots=True)
class Experiment3MetricsCollector:
    """Collect Experiment 3 method-local counters and combine with hard safety."""

    measurement_start: int
    measurement_end: int
    submitted_soft_fpga_batch_count: int = 0
    slack_enabled_batch_count: int = 0

    def __post_init__(self) -> None:
        if self.measurement_end < self.measurement_start:
            raise ValueError("measurement_end must be >= measurement_start.")

    def observe_step(self, step_result) -> None:
        if (
            step_result.submitted_fpga_batch is not None
            and self.measurement_start <= step_result.time < self.measurement_end
        ):
            self.submitted_soft_fpga_batch_count += 1
            if step_result.slack_enabled_batch_admitted:
                self.slack_enabled_batch_count += 1

    def finalize(
        self,
        *,
        hard_safety_metrics: HardSafetyMetrics,
        theory_violation_count: int = 0,
    ) -> Experiment3Metrics:
        slack_enabled_batch_ratio = (
            0.0
            if self.submitted_soft_fpga_batch_count == 0
            else self.slack_enabled_batch_count / self.submitted_soft_fpga_batch_count
        )
        return Experiment3Metrics(
            measurement_start=hard_safety_metrics.measurement_start,
            measurement_end=hard_safety_metrics.measurement_end,
            measurement_duration=hard_safety_metrics.measurement_duration,
            completed_hard_jobs=hard_safety_metrics.completed_hard_jobs,
            missed_hard_jobs=hard_safety_metrics.missed_hard_jobs,
            hard_deadline_miss_ratio=hard_safety_metrics.hard_deadline_miss_ratio,
            minimum_residual_path_slack=hard_safety_metrics.minimum_residual_path_slack,
            maximum_normalized_path_slack_consumption=(
                hard_safety_metrics.maximum_normalized_path_slack_consumption
            ),
            maximum_hard_sink_finish_shift=hard_safety_metrics.maximum_hard_sink_finish_shift,
            submitted_soft_fpga_batch_count=self.submitted_soft_fpga_batch_count,
            slack_enabled_batch_count=self.slack_enabled_batch_count,
            slack_enabled_batch_ratio=slack_enabled_batch_ratio,
            theory_violation_count=theory_violation_count,
        )


@dataclass(slots=True, frozen=True)
class Experiment3MethodArtifact:
    """Store one complete Experiment 3 method artifact."""

    method: Experiment3Method
    metrics: Experiment3Metrics
    simulation_horizon: int
    workload_hash: str
    hard_workload_hash: str
    initial_rp_state_hash: str


class Experiment3DataIncompleteError(RuntimeError):
    """Raised when plot-only or rebuild uses incomplete Experiment 3 artifacts."""


def _point_dir(test_dir: Path, point: Experiment3Point) -> Path:
    return test_dir / point.point_id


def _compute_experiment3_simulation_horizon(task_set: TaskSet) -> int:
    hard_tasks = task_set.hard_tasks()
    if not hard_tasks:
        raise ValueError("Experiment 3 requires at least one hard task.")
    return HORIZON_MULTIPLIER * max(task.period for task in hard_tasks)


def _seed_for_attempt(point: Experiment3Point, attempt_id: int) -> int:
    if attempt_id <= 0:
        raise ValueError("attempt_id must be positive.")
    return BASE_SEED + point.seed_offset + attempt_id - 1


def _list_attempt_dirs(point_dir: Path) -> list[Path]:
    attempt_dirs = [
        path
        for path in point_dir.glob("attempt*")
        if path.is_dir() and path.name.replace("attempt", "").isdigit()
    ]
    return sorted(attempt_dirs, key=lambda path: int(path.name.replace("attempt", "")))


def _next_append_attempt(point_dir: Path, point: Experiment3Point) -> tuple[int, int]:
    attempt_ids = [int(path.name.replace("attempt", "")) for path in _list_attempt_dirs(point_dir)]
    attempt_id = max(attempt_ids, default=0) + 1
    return attempt_id, _seed_for_attempt(point, attempt_id)


def _attempt_valid_fieldnames() -> list[str]:
    fields = [
        "workload_id",
        "attempt_id",
        "valid_index",
        "seed",
        "point_id",
        "soft_stress_label",
        "soft_load_min",
        "soft_load_max",
        "target_tightness",
        "actual_tightness",
        "lambda_min",
        "lambda_p10",
        "lambda_mean",
        "hard_path_count",
        "simulation_horizon",
        "workload_hash",
        "hard_workload_hash",
        "initial_rp_state_hash",
    ]
    metric_fields = [
        "completed_hard_jobs",
        "missed_hard_jobs",
        "hard_deadline_miss_ratio",
        "minimum_residual_path_slack",
        "maximum_normalized_path_slack_consumption",
        "maximum_hard_sink_finish_shift",
        "submitted_soft_fpga_batch_count",
        "slack_enabled_batch_count",
        "slack_enabled_batch_ratio",
        "theory_violation_count",
    ]
    for method in Experiment3Method:
        prefix = method.value
        fields.extend(f"{prefix}_{name}" for name in metric_fields)
    return fields


def _rejected_attempts_fieldnames() -> list[str]:
    return [
        "attempt_id",
        "seed",
        "point_id",
        "soft_stress_label",
        "target_tightness",
        "actual_tightness",
        "lambda_min",
        "lambda_p10",
        "lambda_mean",
        "hard_rta_schedulable",
        "tightness_match",
        "failure_reason",
    ]


def _valid_attempts_csv_uses_current_schema(point_dir: Path) -> bool:
    valid_path = point_dir / "valid_attempts.csv"
    if not valid_path.exists():
        return True
    with valid_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []) == _attempt_valid_fieldnames()


def _is_method_complete(method_dir: Path) -> bool:
    required_paths = (
        method_dir / "method_status.json",
        method_dir / "method_metadata.json",
        method_dir / "metrics.json",
        method_dir / "metrics.txt",
        method_dir / "completion_events.txt",
        method_dir / "path_slack_history.csv",
        method_dir / "hard_job_soft_delay_charge_ledger.json",
    )
    return all(path.exists() for path in required_paths) and _load_json(
        method_dir / "method_status.json"
    ).get("status") == "complete"


def _attempt_is_complete(attempt_dir: Path) -> bool:
    required_paths = (
        attempt_dir / "status.json",
        attempt_dir / "attempt_metadata.json",
        attempt_dir / "workload.json",
        attempt_dir / "tightness.json",
        attempt_dir / "comparison.txt",
    )
    if not all(path.exists() for path in required_paths):
        return False
    if _load_json(attempt_dir / "status.json").get("status") != "complete":
        return False
    workload_payload = _load_json(attempt_dir / "workload.json")
    if len(list(attempt_dir.glob("task_*_dag.png"))) != int(workload_payload["task_count"]):
        return False
    return all(_is_method_complete(attempt_dir / method.value) for method in Experiment3Method)


def _count_valid_point_attempts(point_dir: Path) -> int:
    return sum(1 for attempt_dir in _list_attempt_dirs(point_dir) if _attempt_is_complete(attempt_dir))


def _point_complete_experiment3(point_dir: Path) -> bool:
    if _count_valid_point_attempts(point_dir) < VALID_SAMPLE_TARGET:
        return False
    valid_path = point_dir / "valid_attempts.csv"
    if not valid_path.exists() or not _valid_attempts_csv_uses_current_schema(point_dir):
        return False
    with valid_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    return len(rows) >= VALID_SAMPLE_TARGET


def _method_metrics_from_json(method_dir: Path) -> Experiment3Metrics:
    payload = _load_json(method_dir / "metrics.json")
    return Experiment3Metrics(**payload)


def _load_complete_experiment3_method_artifact(
    attempt_dir: Path,
    *,
    method: Experiment3Method,
    simulation_horizon: int,
) -> Experiment3MethodArtifact | None:
    method_dir = attempt_dir / method.value
    if not _is_method_complete(method_dir):
        return None
    metadata = _load_json(method_dir / "method_metadata.json")
    return Experiment3MethodArtifact(
        method=method,
        metrics=_method_metrics_from_json(method_dir),
        simulation_horizon=simulation_horizon,
        workload_hash=str(metadata["workload_hash"]),
        hard_workload_hash=str(metadata["hard_workload_hash"]),
        initial_rp_state_hash=str(metadata["initial_rp_state_hash"]),
    )


def _write_method_metrics(method_dir: Path, metrics: Experiment3Metrics) -> None:
    _atomic_write_json(method_dir / "metrics.json", asdict(metrics))
    _write_text(method_dir / "metrics.txt", json.dumps(asdict(metrics), indent=2, sort_keys=True))


def _write_charge_ledger(
    method_dir: Path,
    charge_ledger: dict[tuple[int, int], list[HardJobSoftDelayCharge]],
) -> None:
    payload = {
        f"{task_id},{job_id}": [asdict(charge) for charge in charges]
        for (task_id, job_id), charges in sorted(charge_ledger.items())
    }
    _atomic_write_json(method_dir / "hard_job_soft_delay_charge_ledger.json", payload)


def _serialize_hard_workload(task_set: TaskSet) -> dict[str, object]:
    return {"hard_tasks": [_serialize_task(task) for task in task_set.hard_tasks()]}


def _build_base_path_slacks(hard_rta_result: HardRTAResult) -> dict[tuple[int, int], float]:
    base_path_slacks: dict[tuple[int, int], float] = {}
    for task_id, task_result in sorted(hard_rta_result.task_results.items()):
        for path_id, delta_base in sorted(task_result.delta_base.items()):
            base_path_slacks[(int(task_id), int(path_id))] = float(delta_base)
    return base_path_slacks


def _method_runtime_configuration(
    method: Experiment3Method,
) -> tuple[SchedulingMethod, HardSafetyValidationMode, bool]:
    if method is Experiment3Method.HARD_ONLY:
        return (
            SchedulingMethod.PROPOSED,
            HardSafetyValidationMode.THEORY_FAIL_FAST,
            False,
        )
    if method is Experiment3Method.STATIC_WINDOW:
        return (
            SchedulingMethod.STATIC_WINDOW,
            HardSafetyValidationMode.SAFE_RUNTIME_FALLBACK,
            True,
        )
    return (
        SchedulingMethod.PROPOSED,
        HardSafetyValidationMode.THEORY_FAIL_FAST,
        True,
    )


def _assert_valid_method_metrics(
    method: Experiment3Method,
    metrics: Experiment3Metrics,
) -> None:
    if metrics.hard_deadline_miss_ratio != 0.0:
        raise AssertionError(f"{method.value} produced a hard deadline miss ratio > 0.")
    if metrics.minimum_residual_path_slack < -RESIDUAL_SLACK_TOLERANCE:
        raise AssertionError(f"{method.value} produced a negative residual path slack.")
    if metrics.theory_violation_count != 0:
        raise AssertionError(f"{method.value} reported a theory violation in a valid run.")
    if method is Experiment3Method.HARD_ONLY:
        if metrics.submitted_soft_fpga_batch_count != 0:
            raise AssertionError("Hard-only must not submit soft FPGA batches.")
        if metrics.maximum_hard_sink_finish_shift != 0.0:
            raise AssertionError("Hard-only maximum hard sink finish shift must be zero.")
        if metrics.maximum_normalized_path_slack_consumption > RESIDUAL_SLACK_TOLERANCE:
            raise AssertionError("Hard-only normalized slack consumption must remain zero.")
    if method is Experiment3Method.STATIC_WINDOW:
        if metrics.maximum_hard_sink_finish_shift > RESIDUAL_SLACK_TOLERANCE:
            raise AssertionError("Static-Window maximum hard sink finish shift must be zero.")
    if method is Experiment3Method.PROPOSED:
        if not (
            0.0 - RESIDUAL_SLACK_TOLERANCE
            <= metrics.maximum_normalized_path_slack_consumption
            <= 1.0 + RESIDUAL_SLACK_TOLERANCE
        ):
            raise AssertionError("Proposed normalized slack consumption must stay in [0, 1].")


def _record_rejected_attempt_row(
    point_dir: Path,
    *,
    attempt_id: int,
    seed: int,
    point: Experiment3Point,
    hard_rta_schedulable: bool,
    tightness_metrics: HardTightnessMetrics | None,
    tightness_match: bool,
    failure_reason: str,
) -> None:
    row: dict[str, object] = {
        "attempt_id": attempt_id,
        "seed": seed,
        "point_id": point.point_id,
        "soft_stress_label": point.soft_stress_label,
        "target_tightness": point.tightness_level.value,
        "actual_tightness": "" if tightness_metrics is None else tightness_metrics.level.value,
        "lambda_min": "" if tightness_metrics is None else tightness_metrics.minimum,
        "lambda_p10": "" if tightness_metrics is None else tightness_metrics.p10,
        "lambda_mean": "" if tightness_metrics is None else tightness_metrics.mean,
        "hard_rta_schedulable": hard_rta_schedulable,
        "tightness_match": tightness_match,
        "failure_reason": failure_reason,
    }
    _append_unique_csv_row(
        point_dir / "rejected_attempts.csv",
        _rejected_attempts_fieldnames(),
        row,
        key_field="attempt_id",
    )


def _record_valid_attempt_row(
    point_dir: Path,
    *,
    attempt_id: int,
    seed: int,
    point: Experiment3Point,
    simulation_horizon: int,
    tightness_metrics: HardTightnessMetrics,
    hard_path_count: int,
    workload_hash: str,
    hard_workload_hash: str,
    initial_rp_state_hash: str,
    artifacts: dict[Experiment3Method, Experiment3MethodArtifact],
) -> None:
    valid_index = _count_valid_point_attempts(point_dir)
    row: dict[str, object] = {
        "workload_id": f"{point.point_id}-{attempt_id}",
        "attempt_id": attempt_id,
        "valid_index": valid_index,
        "seed": seed,
        "point_id": point.point_id,
        "soft_stress_label": point.soft_stress_label,
        "soft_load_min": point.soft_load_range[0],
        "soft_load_max": point.soft_load_range[1],
        "target_tightness": point.tightness_level.value,
        "actual_tightness": tightness_metrics.level.value,
        "lambda_min": tightness_metrics.minimum,
        "lambda_p10": tightness_metrics.p10,
        "lambda_mean": tightness_metrics.mean,
        "hard_path_count": hard_path_count,
        "simulation_horizon": simulation_horizon,
        "workload_hash": workload_hash,
        "hard_workload_hash": hard_workload_hash,
        "initial_rp_state_hash": initial_rp_state_hash,
    }
    for method, artifact in artifacts.items():
        prefix = method.value
        metrics = artifact.metrics
        row[f"{prefix}_completed_hard_jobs"] = metrics.completed_hard_jobs
        row[f"{prefix}_missed_hard_jobs"] = metrics.missed_hard_jobs
        row[f"{prefix}_hard_deadline_miss_ratio"] = metrics.hard_deadline_miss_ratio
        row[f"{prefix}_minimum_residual_path_slack"] = metrics.minimum_residual_path_slack
        row[f"{prefix}_maximum_normalized_path_slack_consumption"] = (
            metrics.maximum_normalized_path_slack_consumption
        )
        row[f"{prefix}_maximum_hard_sink_finish_shift"] = metrics.maximum_hard_sink_finish_shift
        row[f"{prefix}_submitted_soft_fpga_batch_count"] = metrics.submitted_soft_fpga_batch_count
        row[f"{prefix}_slack_enabled_batch_count"] = metrics.slack_enabled_batch_count
        row[f"{prefix}_slack_enabled_batch_ratio"] = metrics.slack_enabled_batch_ratio
        row[f"{prefix}_theory_violation_count"] = metrics.theory_violation_count
    _append_unique_csv_row(
        point_dir / "valid_attempts.csv",
        _attempt_valid_fieldnames(),
        row,
        key_field="attempt_id",
    )


def _rebuild_point_valid_attempts_csv(point_dir: Path, point: Experiment3Point) -> None:
    rows: list[dict[str, object]] = []
    valid_index = 0
    for attempt_dir in _list_attempt_dirs(point_dir):
        if not _attempt_is_complete(attempt_dir):
            continue
        attempt_metadata = dict(_load_json(attempt_dir / "attempt_metadata.json"))
        tightness_payload = dict(_load_json(attempt_dir / "tightness.json"))
        simulation_horizon = int(attempt_metadata["simulation_horizon"])
        artifacts: dict[Experiment3Method, Experiment3MethodArtifact] = {}
        for method in Experiment3Method:
            artifact = _load_complete_experiment3_method_artifact(
                attempt_dir,
                method=method,
                simulation_horizon=simulation_horizon,
            )
            if artifact is None:
                raise Experiment3DataIncompleteError(
                    f"Cannot rebuild {point_dir / 'valid_attempts.csv'} because "
                    f"{attempt_dir / method.value} is incomplete."
                )
            artifacts[method] = artifact
        valid_index += 1
        row: dict[str, object] = {
            "workload_id": f"{point.point_id}-{int(attempt_metadata['attempt_id'])}",
            "attempt_id": int(attempt_metadata["attempt_id"]),
            "valid_index": valid_index,
            "seed": int(attempt_metadata["seed"]),
            "point_id": point.point_id,
            "soft_stress_label": point.soft_stress_label,
            "soft_load_min": point.soft_load_range[0],
            "soft_load_max": point.soft_load_range[1],
            "target_tightness": point.tightness_level.value,
            "actual_tightness": str(tightness_payload["actual_tightness"]),
            "lambda_min": float(tightness_payload["lambda_min"]),
            "lambda_p10": float(tightness_payload["lambda_p10"]),
            "lambda_mean": float(tightness_payload["lambda_mean"]),
            "hard_path_count": int(tightness_payload["hard_path_count"]),
            "simulation_horizon": simulation_horizon,
            "workload_hash": str(attempt_metadata["workload_hash"]),
            "hard_workload_hash": str(attempt_metadata["hard_workload_hash"]),
            "initial_rp_state_hash": str(attempt_metadata["initial_rp_state_hash"]),
        }
        for method, artifact in artifacts.items():
            prefix = method.value
            metrics = artifact.metrics
            row[f"{prefix}_completed_hard_jobs"] = metrics.completed_hard_jobs
            row[f"{prefix}_missed_hard_jobs"] = metrics.missed_hard_jobs
            row[f"{prefix}_hard_deadline_miss_ratio"] = metrics.hard_deadline_miss_ratio
            row[f"{prefix}_minimum_residual_path_slack"] = metrics.minimum_residual_path_slack
            row[f"{prefix}_maximum_normalized_path_slack_consumption"] = (
                metrics.maximum_normalized_path_slack_consumption
            )
            row[f"{prefix}_maximum_hard_sink_finish_shift"] = metrics.maximum_hard_sink_finish_shift
            row[f"{prefix}_submitted_soft_fpga_batch_count"] = metrics.submitted_soft_fpga_batch_count
            row[f"{prefix}_slack_enabled_batch_count"] = metrics.slack_enabled_batch_count
            row[f"{prefix}_slack_enabled_batch_ratio"] = metrics.slack_enabled_batch_ratio
            row[f"{prefix}_theory_violation_count"] = metrics.theory_violation_count
        rows.append(row)
    temp_path = point_dir / "valid_attempts.csv.tmp"
    with temp_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=_attempt_valid_fieldnames())
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    os.replace(temp_path, point_dir / "valid_attempts.csv")


def _write_comparison(
    attempt_dir: Path,
    *,
    point: Experiment3Point,
    attempt_id: int,
    seed: int,
    simulation_horizon: int,
    tightness_metrics: HardTightnessMetrics,
    artifacts: dict[Experiment3Method, Experiment3MethodArtifact],
) -> None:
    lines = [
        f"Experiment 3 attempt {attempt_id}",
        f"point_id={point.point_id}",
        f"seed={seed}",
        f"soft_stress_label={point.soft_stress_label}",
        f"soft_load_range={point.soft_load_range}",
        f"target_tightness={point.tightness_level.value}",
        f"actual_tightness={tightness_metrics.level.value}",
        f"simulation_horizon={simulation_horizon}",
        "",
    ]
    for method in Experiment3Method:
        metrics = artifacts[method].metrics
        lines.extend(
            [
                f"[{METHOD_LABELS[method]}]",
                f"completed_hard_jobs={metrics.completed_hard_jobs}",
                f"missed_hard_jobs={metrics.missed_hard_jobs}",
                f"hard_deadline_miss_ratio={metrics.hard_deadline_miss_ratio}",
                f"minimum_residual_path_slack={metrics.minimum_residual_path_slack}",
                f"maximum_normalized_path_slack_consumption={metrics.maximum_normalized_path_slack_consumption}",
                f"maximum_hard_sink_finish_shift={metrics.maximum_hard_sink_finish_shift}",
                f"submitted_soft_fpga_batch_count={metrics.submitted_soft_fpga_batch_count}",
                f"slack_enabled_batch_count={metrics.slack_enabled_batch_count}",
                f"slack_enabled_batch_ratio={metrics.slack_enabled_batch_ratio}",
                "",
            ]
        )
    _write_text(attempt_dir / "comparison.txt", "\n".join(lines).strip() + "\n")


def _run_single_method(
    *,
    method: Experiment3Method,
    attempt_dir: Path,
    seed: int,
    point: Experiment3Point,
    task_set: TaskSet,
    hard_rta_result: HardRTAResult,
    platform: Platform,
    simulation_horizon: int,
    workload_hash: str,
    hard_workload_hash: str,
    initial_rp_state_hash: str,
) -> Experiment3MethodArtifact:
    method_dir = attempt_dir / method.value
    method_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(
        method_dir / "method_status.json",
        {
            "status": "running",
            "method": method.value,
            "seed": seed,
            "simulation_horizon": simulation_horizon,
            "current_time": 0,
            "elapsed_wall_clock_time": 0.0,
        },
    )
    _atomic_write_json(
        method_dir / "method_metadata.json",
        {
            "method": method.value,
            "point_id": point.point_id,
            "soft_stress_label": point.soft_stress_label,
            "soft_load_min": point.soft_load_range[0],
            "soft_load_max": point.soft_load_range[1],
            "target_tightness": point.tightness_level.value,
            "simulation_horizon": simulation_horizon,
            "horizon_multiplier": HORIZON_MULTIPLIER,
            "workload_hash": workload_hash,
            "hard_workload_hash": hard_workload_hash,
            "initial_rp_state_hash": initial_rp_state_hash,
        },
    )
    scheduling_method, validation_mode, include_soft_tasks = _method_runtime_configuration(method)
    simulator = RuntimeSimulator(
        hard_tasks=[copy.deepcopy(task) for task in task_set.hard_tasks()],
        soft_tasks=[copy.deepcopy(task) for task in task_set.soft_tasks()] if include_soft_tasks else [],
        platform=platform,
        hard_rta_result=hard_rta_result,
        policy=build_default_experiment1_policy(),
        scheduling_method=scheduling_method,
        hard_safety_validation_mode=validation_mode,
    )
    simulator.initialize()
    hard_safety_collector = HardSafetyMetricsCollector(
        measurement_start=0,
        measurement_end=simulation_horizon,
        base_path_slacks=_build_base_path_slacks(hard_rta_result),
    )
    batch_collector = Experiment3MetricsCollector(measurement_start=0, measurement_end=simulation_horizon)
    hard_safety_collector.observe_initial_state(simulator.state)
    event_lines: list[str] = []
    start_wall = time.perf_counter()
    try:
        while simulator.state is not None and simulator.state.time < simulation_horizon:
            step_result = simulator.step()
            batch_collector.observe_step(step_result)
            hard_safety_collector.observe_step(step_result, simulator.state)
            for event in step_result.hard_job_completion_events:
                event_lines.append(
                    f"time={event.completion_time} kind=hard_job_completed task_id={event.task_id} "
                    f"job_id={event.job_id} release_time={event.release_time} deadline={event.absolute_deadline}"
                )
            if simulator.state.time % PROGRESS_INTERVAL == 0:
                _atomic_write_json(
                    method_dir / "method_status.json",
                    {
                        "status": "running",
                        "method": method.value,
                        "seed": seed,
                        "simulation_horizon": simulation_horizon,
                        "current_time": simulator.state.time,
                        "elapsed_wall_clock_time": time.perf_counter() - start_wall,
                    },
                )
        for charges in simulator.hard_job_soft_delay_charge_ledger.values():
            for charge in charges:
                hard_safety_collector.observe_delay_charge(charge)
        hard_safety_metrics = hard_safety_collector.finalize()
        metrics = batch_collector.finalize(hard_safety_metrics=hard_safety_metrics)
        _assert_valid_method_metrics(method, metrics)
        _write_method_metrics(method_dir, metrics)
        _write_completion_events(
            method_dir,
            method_name=method.value,
            seed=seed,
            simulation_horizon=simulation_horizon,
            event_lines=event_lines,
            metrics=metrics,  # type: ignore[arg-type]
        )
        _write_path_slack_history(method_dir, simulator.path_slack_update_history)
        _write_charge_ledger(method_dir, simulator.hard_job_soft_delay_charge_ledger)
        _atomic_write_json(
            method_dir / "method_status.json",
            {
                "status": "complete",
                "method": method.value,
                "seed": seed,
                "simulation_horizon": simulation_horizon,
                "current_time": simulation_horizon,
                "elapsed_wall_clock_time": time.perf_counter() - start_wall,
            },
        )
        return Experiment3MethodArtifact(
            method=method,
            metrics=metrics,
            simulation_horizon=simulation_horizon,
            workload_hash=workload_hash,
            hard_workload_hash=hard_workload_hash,
            initial_rp_state_hash=initial_rp_state_hash,
        )
    except (AnalyticalAdmissionDeadlineViolation, ActualHardDeadlineMiss, HardPathSlackReplanError) as exc:
        current_time = 0 if simulator.state is None else simulator.state.time
        if method is Experiment3Method.PROPOSED:
            _write_theory_violation_snapshot(
                method_dir,
                seed=seed,
                method_name=method.value,
                runtime_time=current_time,
                exception=exc,
                charge_ledger=simulator.hard_job_soft_delay_charge_ledger,
            )
            _write_path_slack_history(method_dir, simulator.path_slack_update_history)
            _write_charge_ledger(method_dir, simulator.hard_job_soft_delay_charge_ledger)
            _atomic_write_json(
                method_dir / "method_status.json",
                {
                    "status": "theory_violation",
                    "method": method.value,
                    "seed": seed,
                    "simulation_horizon": simulation_horizon,
                    "current_time": current_time,
                    "elapsed_wall_clock_time": time.perf_counter() - start_wall,
                    "error": repr(exc),
                },
            )
            raise TheoryViolationError(
                f"Theory violation in {method.value} at time {current_time}: {exc}"
            ) from exc
        _write_failure_snapshot(
            method_dir,
            seed=seed,
            soft_load_range=point.soft_load_range,
            target_tightness=point.tightness_level.value,
            method_name=method.value,
            runtime_time=current_time,
            simulation_horizon=simulation_horizon,
            exception=exc,
        )
        _write_path_slack_history(method_dir, simulator.path_slack_update_history)
        _write_charge_ledger(method_dir, simulator.hard_job_soft_delay_charge_ledger)
        _atomic_write_json(
            method_dir / "method_status.json",
            {
                "status": "failed",
                "method": method.value,
                "seed": seed,
                "simulation_horizon": simulation_horizon,
                "current_time": current_time,
                "elapsed_wall_clock_time": time.perf_counter() - start_wall,
                "error": repr(exc),
            },
        )
        raise Experiment1MethodExecutionError(
            f"Experiment 3 method {method.value} failed at runtime time {current_time}."
        ) from exc
    except Exception as exc:
        current_time = 0 if simulator.state is None else simulator.state.time
        _write_failure_snapshot(
            method_dir,
            seed=seed,
            soft_load_range=point.soft_load_range,
            target_tightness=point.tightness_level.value,
            method_name=method.value,
            runtime_time=current_time,
            simulation_horizon=simulation_horizon,
            exception=exc,
        )
        _write_path_slack_history(method_dir, simulator.path_slack_update_history)
        _write_charge_ledger(method_dir, simulator.hard_job_soft_delay_charge_ledger)
        _atomic_write_json(
            method_dir / "method_status.json",
            {
                "status": "failed",
                "method": method.value,
                "seed": seed,
                "simulation_horizon": simulation_horizon,
                "current_time": current_time,
                "elapsed_wall_clock_time": time.perf_counter() - start_wall,
                "error": repr(exc),
            },
        )
        raise Experiment1MethodExecutionError(
            f"Experiment 3 method {method.value} failed at runtime time {current_time}."
        ) from exc


def _run_attempt(
    *,
    point: Experiment3Point,
    attempt_id: int,
    point_dir: Path,
    seed: int,
    platform: Platform,
    thresholds: HardTightnessThresholds,
    threshold_source: str,
) -> bool:
    attempt_dir = point_dir / f"attempt{attempt_id}"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    _mark_attempt_status(
        attempt_dir,
        status="running",
        attempt_id=attempt_id,
        seed=seed,
        extra={
            "point_id": point.point_id,
            "soft_load_range": point.soft_load_range,
            "target_tightness": point.tightness_level.value,
        },
    )
    config = _build_config(soft_load_range=point.soft_load_range, seed=seed)
    try:
        workload = generate_experiment_mixed_task_set(
            config=config,
            platform=platform,
            hard_priority_generate=None,
        )
    except Exception as exc:
        _mark_attempt_status(
            attempt_dir,
            status="invalid_generation",
            attempt_id=attempt_id,
            seed=seed,
            extra={"failure_reason": str(exc)},
        )
        _record_rejected_attempt_row(
            point_dir,
            attempt_id=attempt_id,
            seed=seed,
            point=point,
            hard_rta_schedulable=False,
            tightness_metrics=None,
            tightness_match=False,
            failure_reason=str(exc),
        )
        return False

    simulation_horizon = _compute_experiment3_simulation_horizon(workload.task_set)
    workload_payload = _serialize_workload(workload, config=config, simulation_horizon=simulation_horizon)
    workload_hash = _hash_payload(workload_payload)
    hard_workload_hash = _hash_payload(_serialize_hard_workload(workload.task_set))
    _atomic_write_json(
        attempt_dir / "workload.json",
        {**workload_payload, "workload_hash": workload_hash, "hard_workload_hash": hard_workload_hash},
    )
    workload.task_set.visualize(output_dir=attempt_dir, show=False)
    hard_rta_result = analyze_hard_task_set(workload.task_set.hard_tasks())
    _write_hard_rta_report(attempt_dir, hard_rta_result)
    if not hard_rta_result.schedulable:
        _write_workload_report(
            attempt_dir,
            config=config,
            workload=workload,
            simulation_horizon=simulation_horizon,
        )
        _mark_attempt_status(
            attempt_dir,
            status="unschedulable",
            attempt_id=attempt_id,
            seed=seed,
            extra={"simulation_horizon": simulation_horizon},
        )
        _record_rejected_attempt_row(
            point_dir,
            attempt_id=attempt_id,
            seed=seed,
            point=point,
            hard_rta_schedulable=False,
            tightness_metrics=None,
            tightness_match=False,
            failure_reason="hard_rta_unschedulable",
        )
        return False

    path_entries = collect_hard_path_tightness_entries(
        hard_tasks=workload.task_set.hard_tasks(),
        hard_rta_result=hard_rta_result,
    )
    tightness_metrics = compute_hard_tightness_metrics(
        hard_tasks=workload.task_set.hard_tasks(),
        hard_rta_result=hard_rta_result,
        thresholds=thresholds,
    )
    _write_tightness_json(
        attempt_dir,
        tightness_metrics=tightness_metrics,
        hard_path_count=len(path_entries),
        threshold_source=threshold_source,
    )
    _write_workload_report(
        attempt_dir,
        config=config,
        workload=workload,
        simulation_horizon=simulation_horizon,
        path_entries=path_entries,
        tightness_metrics=tightness_metrics,
    )
    if tightness_metrics.level is not point.tightness_level:
        _mark_attempt_status(
            attempt_dir,
            status="tightness_mismatch",
            attempt_id=attempt_id,
            seed=seed,
            extra={"simulation_horizon": simulation_horizon},
        )
        _record_rejected_attempt_row(
            point_dir,
            attempt_id=attempt_id,
            seed=seed,
            point=point,
            hard_rta_schedulable=True,
            tightness_metrics=tightness_metrics,
            tightness_match=False,
            failure_reason="tightness_mismatch",
        )
        return False

    initial_rp_state_hash = _hash_payload(dict(sorted(platform.initial_rp_state.items())))
    _atomic_write_json(
        attempt_dir / "attempt_metadata.json",
        {
            "attempt_id": attempt_id,
            "seed": seed,
            "point_id": point.point_id,
            "soft_stress_label": point.soft_stress_label,
            "soft_load_min": point.soft_load_range[0],
            "soft_load_max": point.soft_load_range[1],
            "target_tightness": point.tightness_level.value,
            "simulation_horizon": simulation_horizon,
            "horizon_multiplier": HORIZON_MULTIPLIER,
            "workload_hash": workload_hash,
            "hard_workload_hash": hard_workload_hash,
            "initial_rp_state": dict(sorted(platform.initial_rp_state.items())),
            "initial_rp_state_hash": initial_rp_state_hash,
            "method_order": [method.value for method in Experiment3Method],
        },
    )

    artifacts: dict[Experiment3Method, Experiment3MethodArtifact] = {}
    try:
        for method in Experiment3Method:
            artifact = _load_complete_experiment3_method_artifact(
                attempt_dir,
                method=method,
                simulation_horizon=simulation_horizon,
            )
            if artifact is None:
                artifact = _run_single_method(
                    method=method,
                    attempt_dir=attempt_dir,
                    seed=seed,
                    point=point,
                    task_set=workload.task_set,
                    hard_rta_result=hard_rta_result,
                    platform=platform,
                    simulation_horizon=simulation_horizon,
                    workload_hash=workload_hash,
                    hard_workload_hash=hard_workload_hash,
                    initial_rp_state_hash=initial_rp_state_hash,
                )
            artifacts[method] = artifact
    except TheoryViolationError as exc:
        _mark_attempt_status(
            attempt_dir,
            status="theory_violation",
            attempt_id=attempt_id,
            seed=seed,
            extra={"failure_reason": repr(exc)},
        )
        _record_rejected_attempt_row(
            point_dir,
            attempt_id=attempt_id,
            seed=seed,
            point=point,
            hard_rta_schedulable=True,
            tightness_metrics=tightness_metrics,
            tightness_match=True,
            failure_reason="theory_violation",
        )
        raise
    except Exception as exc:
        _mark_attempt_status(
            attempt_dir,
            status="failed",
            attempt_id=attempt_id,
            seed=seed,
            extra={"failure_reason": repr(exc)},
        )
        _record_rejected_attempt_row(
            point_dir,
            attempt_id=attempt_id,
            seed=seed,
            point=point,
            hard_rta_schedulable=True,
            tightness_metrics=tightness_metrics,
            tightness_match=True,
            failure_reason=repr(exc),
        )
        raise

    if any(artifact.workload_hash != workload_hash for artifact in artifacts.values()):
        raise AssertionError("Experiment 3 paired methods used mismatched workload hashes.")
    if any(artifact.hard_workload_hash != hard_workload_hash for artifact in artifacts.values()):
        raise AssertionError("Experiment 3 paired methods used mismatched hard workload hashes.")
    if any(artifact.initial_rp_state_hash != initial_rp_state_hash for artifact in artifacts.values()):
        raise AssertionError("Experiment 3 paired methods used mismatched initial RP state hashes.")
    if any(artifact.simulation_horizon != simulation_horizon for artifact in artifacts.values()):
        raise AssertionError("Experiment 3 paired methods used mismatched simulation horizons.")

    _write_comparison(
        attempt_dir,
        point=point,
        attempt_id=attempt_id,
        seed=seed,
        simulation_horizon=simulation_horizon,
        tightness_metrics=tightness_metrics,
        artifacts=artifacts,
    )
    _mark_attempt_status(
        attempt_dir,
        status="complete",
        attempt_id=attempt_id,
        seed=seed,
        extra={"simulation_horizon": simulation_horizon},
    )
    _record_valid_attempt_row(
        point_dir,
        attempt_id=attempt_id,
        seed=seed,
        point=point,
        simulation_horizon=simulation_horizon,
        tightness_metrics=tightness_metrics,
        hard_path_count=len(path_entries),
        workload_hash=workload_hash,
        hard_workload_hash=hard_workload_hash,
        initial_rp_state_hash=initial_rp_state_hash,
        artifacts=artifacts,
    )
    return True


def _ordered_points_for_output() -> tuple[Experiment3Point, ...]:
    return EXPERIMENT3_POINTS


def aggregate_experiment3_results(
    test_dir: Path,
    *,
    allow_incomplete_plots: bool = False,
) -> None:
    merged_rows: list[dict[str, str]] = []
    missing_points: list[str] = []
    included_points: list[str] = []
    for point in _ordered_points_for_output():
        point_dir = _point_dir(test_dir, point)
        valid_path = point_dir / "valid_attempts.csv"
        if not valid_path.exists() and _count_valid_point_attempts(point_dir) > 0:
            _rebuild_point_valid_attempts_csv(point_dir, point)
        if not valid_path.exists():
            missing_points.append(point.point_id)
            continue
        if not _valid_attempts_csv_uses_current_schema(point_dir):
            _rebuild_point_valid_attempts_csv(point_dir, point)
        if not _point_complete_experiment3(point_dir):
            missing_points.append(point.point_id)
            if not allow_incomplete_plots:
                continue
        included_points.append(point.point_id)
        with valid_path.open("r", encoding="utf-8", newline="") as handle:
            point_rows = list(csv.DictReader(handle))
        for row in point_rows:
            merged = dict(row)
            merged["point_dir"] = str(point_dir.relative_to(test_dir))
            merged_rows.append(merged)

    if missing_points and not allow_incomplete_plots:
        raise Experiment3DataIncompleteError(
            "Experiment 3 is missing complete data for: " + ", ".join(missing_points)
        )
    if not merged_rows:
        raise Experiment3DataIncompleteError("No valid Experiment 3 rows were found for aggregation.")

    fieldnames = ["point_dir", *_attempt_valid_fieldnames()]
    with (test_dir / "valid_attempts.csv.tmp").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in merged_rows:
            writer.writerow(row)
    os.replace(test_dir / "valid_attempts.csv.tmp", test_dir / "valid_attempts.csv")

    summary_rows: list[dict[str, object]] = []
    for point in _ordered_points_for_output():
        point_rows = [row for row in merged_rows if row["point_id"] == point.point_id]
        if not point_rows:
            continue
        for method in Experiment3Method:
            prefix = method.value
            for metric in SUMMARY_METRICS:
                values = [float(row[f"{prefix}_{metric}"]) for row in point_rows]
                stats = _compute_summary_stats(values)
                summary_rows.append(
                    {
                        "point_id": point.point_id,
                        "soft_stress_label": point.soft_stress_label,
                        "soft_load_min": point.soft_load_range[0],
                        "soft_load_max": point.soft_load_range[1],
                        "tightness": point.tightness_level.value,
                        "method": method.value,
                        "metric": metric,
                        "sample_count": len(values),
                        **stats,
                    }
                )
    with (test_dir / "summary.csv.tmp").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(summary_rows[0].keys()))
        writer.writeheader()
        for row in summary_rows:
            writer.writerow(row)
    os.replace(test_dir / "summary.csv.tmp", test_dir / "summary.csv")
    _atomic_write_json(test_dir / "summary.json", summary_rows)
    _atomic_write_json(
        test_dir / "summary_metadata.json",
        {
            "configured_points": [point.point_id for point in _ordered_points_for_output()],
            "included_points": included_points,
            "missing_points": missing_points,
            "allow_incomplete_plots": allow_incomplete_plots,
        },
    )
    _write_hard_timing_safety_summary(test_dir, merged_rows)


def _write_hard_timing_safety_summary(test_dir: Path, valid_rows: list[dict[str, str]]) -> None:
    summary_rows: list[dict[str, object]] = []
    for method in Experiment3Method:
        prefix = method.value
        method_rows = valid_rows
        completed = sum(int(float(row[f"{prefix}_completed_hard_jobs"])) for row in method_rows)
        missed = sum(int(float(row[f"{prefix}_missed_hard_jobs"])) for row in method_rows)
        miss_ratio = 0.0 if completed == 0 else missed / completed
        minimum_residual = min(
            float(row[f"{prefix}_minimum_residual_path_slack"]) for row in method_rows
        )
        theory_violations = sum(int(float(row[f"{prefix}_theory_violation_count"])) for row in method_rows)
        negative_runs = sum(
            1
            for row in method_rows
            if float(row[f"{prefix}_minimum_residual_path_slack"]) < -RESIDUAL_SLACK_TOLERANCE
        )
        summary_rows.append(
            {
                "method": METHOD_LABELS[method],
                "completed_hard_jobs": completed,
                "missed_hard_jobs": missed,
                "hard_deadline_miss_ratio": miss_ratio,
                "minimum_observed_residual_path_slack": minimum_residual,
                "theory_violation_count": theory_violations,
                "runs_with_negative_residual_path_slack": negative_runs,
                "valid_run_count": len(method_rows),
            }
        )
    with (test_dir / "hard_timing_safety_summary.csv.tmp").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=list(summary_rows[0].keys()))
        writer.writeheader()
        for row in summary_rows:
            writer.writerow(row)
    os.replace(
        test_dir / "hard_timing_safety_summary.csv.tmp",
        test_dir / "hard_timing_safety_summary.csv",
    )
    text_lines = ["Hard timing safety summary", ""]
    for row in summary_rows:
        text_lines.extend([f"{key}: {value}" for key, value in row.items()])
        text_lines.append("")
    _write_text(test_dir / "hard_timing_safety_summary.txt", "\n".join(text_lines).strip() + "\n")
    tex_lines = [
        "\\begin{tabular}{lrrrrrr}",
        "Method & Completed & Missed & Miss ratio & Min residual & Theory violations & Negative runs \\\\",
        "\\hline",
    ]
    for row in summary_rows:
        tex_lines.append(
            f"{row['method']} & {row['completed_hard_jobs']} & {row['missed_hard_jobs']} & "
            f"{row['hard_deadline_miss_ratio']:.6f} & {row['minimum_observed_residual_path_slack']:.6f} & "
            f"{row['theory_violation_count']} & {row['runs_with_negative_residual_path_slack']} \\\\"
        )
    tex_lines.append("\\end{tabular}")
    _write_text(test_dir / "hard_timing_safety_summary.tex", "\n".join(tex_lines) + "\n")


def _load_summary_rows(test_dir: Path) -> list[dict[str, str]]:
    summary_path = test_dir / "summary.csv"
    if not summary_path.exists():
        raise Experiment3DataIncompleteError("Experiment 3 summary.csv is missing.")
    with summary_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        raise Experiment3DataIncompleteError("Experiment 3 summary.csv is empty.")
    return rows


def _point_display_label(point: Experiment3Point) -> str:
    return f"{point.soft_stress_label.capitalize()} / {point.tightness_level.value.capitalize()}"


def _summary_lookup(
    summary_rows: list[dict[str, str]],
    *,
    metric: str,
    method: Experiment3Method,
    point_id: str,
) -> dict[str, str]:
    for row in summary_rows:
        if row["metric"] == metric and row["method"] == method.value and row["point_id"] == point_id:
            return row
    raise Experiment3DataIncompleteError(
        f"Missing Experiment 3 summary row for metric={metric}, method={method.value}, point_id={point_id}."
    )


def _plot_series(
    ax,
    *,
    points: tuple[Experiment3Point, ...],
    summary_rows: list[dict[str, str]],
    metric: str,
    methods: tuple[Experiment3Method, ...],
    title: str,
    ylabel: str,
    incomplete_note: str | None = None,
    y_limit: tuple[float, float] | None = None,
) -> None:
    x = list(range(len(points)))
    width = 0.8 / max(1, len(methods))
    for index, method in enumerate(methods):
        means = []
        lower = []
        upper = []
        for point in points:
            row = _summary_lookup(summary_rows, metric=metric, method=method, point_id=point.point_id)
            mean = float(row["mean"])
            ci_low = float(row["ci95_low"])
            ci_high = float(row["ci95_high"])
            means.append(mean)
            lower.append(max(0.0, mean - ci_low))
            upper.append(max(0.0, ci_high - mean))
        offsets = [value + (index - (len(methods) - 1) / 2.0) * width for value in x]
        ax.bar(
            offsets,
            means,
            width=width,
            label=METHOD_LABELS[method],
            yerr=[lower, upper],
            capsize=4,
        )
    ax.set_xticks(x)
    ax.set_xticklabels([_point_display_label(point) for point in points], rotation=30, ha="right")
    ax.set_title(title if incomplete_note is None else f"{title}\n{incomplete_note}")
    ax.set_ylabel(ylabel)
    if y_limit is not None:
        ax.set_ylim(*y_limit)
    ax.legend()


def plot_experiment3_results(
    test_dir: Path,
    *,
    allow_incomplete_plots: bool = False,
) -> None:
    metadata = _load_json(test_dir / "summary_metadata.json")
    included_ids = set(str(item) for item in metadata["included_points"])
    missing_ids = [str(item) for item in metadata["missing_points"]]
    points = tuple(point for point in _ordered_points_for_output() if point.point_id in included_ids)
    if not points:
        raise Experiment3DataIncompleteError("Experiment 3 has no complete points available for plotting.")
    summary_rows = _load_summary_rows(test_dir)
    incomplete_note = None
    if missing_ids:
        if not allow_incomplete_plots:
            raise Experiment3DataIncompleteError(
                "Experiment 3 plot-only requires complete data for all configured points."
            )
        incomplete_note = "Incomplete: missing " + ", ".join(missing_ids)

    fig, ax = plt.subplots(figsize=(11, 5))
    _plot_series(
        ax,
        points=points,
        summary_rows=summary_rows,
        metric="maximum_normalized_path_slack_consumption",
        methods=(Experiment3Method.STATIC_WINDOW, Experiment3Method.PROPOSED),
        title="Slack utilization under hard tightness",
        ylabel="Maximum normalized path-slack consumption",
        incomplete_note=incomplete_note,
        y_limit=(0.0, 1.0),
    )
    fig.tight_layout()
    fig.savefig(test_dir / "slack_utilization_under_hard_tightness.png")
    fig.savefig(test_dir / "slack_utilization_under_hard_tightness.pdf")
    plt.close(fig)

    fig, axes = plt.subplots(1, 2, figsize=(14, 5))
    _plot_series(
        axes[0],
        points=points,
        summary_rows=summary_rows,
        metric="maximum_hard_sink_finish_shift",
        methods=(
            Experiment3Method.HARD_ONLY,
            Experiment3Method.STATIC_WINDOW,
            Experiment3Method.PROPOSED,
        ),
        title="Maximum hard sink finish shift",
        ylabel="Maximum hard sink finish shift",
        incomplete_note=incomplete_note,
    )
    _plot_series(
        axes[1],
        points=points,
        summary_rows=summary_rows,
        metric="slack_enabled_batch_ratio",
        methods=(Experiment3Method.PROPOSED,),
        title="Slack-enabled batch ratio",
        ylabel="Slack-enabled batch ratio",
        incomplete_note=incomplete_note,
    )
    fig.tight_layout()
    fig.savefig(test_dir / "controlled_hard_delay_and_slack_enabled_admission.png")
    fig.savefig(test_dir / "controlled_hard_delay_and_slack_enabled_admission.pdf")
    plt.close(fig)


def run_experiment3(
    results_dir: Path,
    *,
    test_name: str = "test1",
    plot_only: bool = False,
    allow_incomplete_plots: bool = False,
    debug_use_default_thresholds: bool = False,
) -> None:
    test_dir = results_dir / test_name
    test_dir.mkdir(parents=True, exist_ok=True)
    if plot_only:
        aggregate_experiment3_results(test_dir, allow_incomplete_plots=allow_incomplete_plots)
        plot_experiment3_results(test_dir, allow_incomplete_plots=allow_incomplete_plots)
        return

    thresholds, threshold_source = _load_formal_thresholds(
        debug_use_default_thresholds=debug_use_default_thresholds
    )
    _atomic_write_json(
        test_dir / "manifest.json",
        {
            "experiment": "experiment3",
            "soft_stress_levels": [
                {"label": label, "soft_load_range": list(load_range)}
                for label, load_range in SOFT_STRESS_LEVELS
            ],
            "hard_tightness_levels": [level.value for level in HARD_TIGHTNESS_LEVELS],
            "points": [
                {
                    "point_id": point.point_id,
                    "soft_stress_label": point.soft_stress_label,
                    "soft_load_range": list(point.soft_load_range),
                    "tightness_level": point.tightness_level.value,
                    "seed_offset": point.seed_offset,
                }
                for point in _ordered_points_for_output()
            ],
            "methods": [method.value for method in Experiment3Method],
            "valid_sample_target": VALID_SAMPLE_TARGET,
            "max_attempts_per_point": MAX_ATTEMPTS_PER_POINT,
            "base_seed": BASE_SEED,
            "horizon_multiplier": HORIZON_MULTIPLIER,
            "threshold_source": threshold_source,
            "confidence_interval": {
                "type": "student_t",
                "confidence_level": 0.95,
                "degrees_of_freedom_rule": "sample_count_minus_one",
                "dynamic_t_critical": True,
            },
        },
    )

    platform = _build_platform()
    for point in _ordered_points_for_output():
        point_dir = _point_dir(test_dir, point)
        point_dir.mkdir(parents=True, exist_ok=True)
        if _point_complete_experiment3(point_dir):
            continue
        recoverable = _recoverable_attempt(point_dir)
        if recoverable is not None:
            next_attempt_id, next_seed = recoverable
        else:
            next_attempt_id, next_seed = _next_append_attempt(point_dir, point)
        while _count_valid_point_attempts(point_dir) < VALID_SAMPLE_TARGET:
            if next_attempt_id > MAX_ATTEMPTS_PER_POINT:
                raise RuntimeError(
                    f"Experiment 3 exceeded MAX_ATTEMPTS_PER_POINT for {point_dir}."
                )
            print(
                "[Experiment3] "
                f"point={point.point_id} "
                f"attempt={next_attempt_id} "
                f"seed={next_seed} "
                f"valid_progress={_count_valid_point_attempts(point_dir)}/{VALID_SAMPLE_TARGET}",
                flush=True,
            )
            _run_attempt(
                point=point,
                attempt_id=next_attempt_id,
                point_dir=point_dir,
                seed=next_seed,
                platform=platform,
                thresholds=thresholds,
                threshold_source=threshold_source,
            )
            next_attempt_id += 1
            next_seed = _seed_for_attempt(point, next_attempt_id)

    aggregate_experiment3_results(test_dir, allow_incomplete_plots=allow_incomplete_plots)
    plot_experiment3_results(test_dir, allow_incomplete_plots=allow_incomplete_plots)
