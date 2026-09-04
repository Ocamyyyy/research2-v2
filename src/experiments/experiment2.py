"""Run and aggregate Experiment 2 / batching-efficiency evaluation."""

from __future__ import annotations

import copy
import csv
import enum
import json
import os
import sys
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
    VALID_SAMPLE_TARGET as EXPERIMENT1_VALID_SAMPLE_TARGET,
    HORIZON_MULTIPLIER as EXPERIMENT1_HORIZON_MULTIPLIER,
    Experiment1MethodExecutionError,
    PilotThresholdsMissingError,
    TheoryViolationError,
    _append_unique_csv_row,
    _atomic_write_json,
    _build_config,
    _build_platform,
    _compute_simulation_horizon,
    _compute_summary_stats,
    _count_valid_attempts,
    _hash_payload,
    _load_complete_method_artifact,
    _load_formal_thresholds,
    _load_json,
    _mark_attempt_status,
    _method_dir_name,
    _point_complete,
    _recoverable_attempt,
    _scan_experiment_complete,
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
from src.metrics import nearest_rank_percentile
from src.platform import Platform
from src.runtime import (
    ActualHardDeadlineMiss,
    AnalyticalAdmissionDeadlineViolation,
    HardPathSlackReplanError,
    HardSafetyValidationMode,
    RuntimeSimulator,
    RuntimeState,
    RuntimeStepResult,
    get_minimum_active_hard_path_slack,
)
from src.workload import TaskSet, generate_experiment_mixed_task_set


# ---------------------------------------------------------------------------
# Experiment 2 formal parameters
# Keep editable experiment knobs concentrated here, similar to experiment1.py.
# ---------------------------------------------------------------------------

class Experiment2TightnessMode(enum.Enum):
    """Control how hard tightness levels are accepted in Experiment 2."""

    SEPARATED = "separated"
    ALL_VALID = "all-valid"


SOFT_LOAD_RANGES = (
    (0.40, 0.55),
    (0.55, 0.70),
    (0.70, 0.85),
    (0.85, 1.00)
)
TIGHTNESS_MODE = Experiment2TightnessMode.SEPARATED
MAIN_TIGHTNESS_LEVEL = HardTightnessLevel.MEDIUM
ALL_VALID_TIGHTNESS_LABEL = "all_levels"
SENSITIVITY_SOFT_LOAD_INDEX = 4
SENSITIVITY_TIGHTNESS_LEVELS = (
    HardTightnessLevel.TIGHT,
    HardTightnessLevel.LOOSE,
)

EXPERIMENT2_METHODS = (
    SchedulingMethod.NO_BATCH_SAFE,
    SchedulingMethod.GREEDY_MAX_BATCH,
    SchedulingMethod.PROPOSED,
)
METHOD_LABELS = {
    SchedulingMethod.NO_BATCH_SAFE: "No-Batch Safe",
    SchedulingMethod.GREEDY_MAX_BATCH: "Greedy Max-Batch",
    SchedulingMethod.PROPOSED: "Proposed",
}
TIGHTNESS_SEED_OFFSETS = {
    HardTightnessLevel.TIGHT: 1_000,
    HardTightnessLevel.MEDIUM: 2_000,
    HardTightnessLevel.LOOSE: 3_000,
}

VALID_SAMPLE_TARGET = EXPERIMENT1_VALID_SAMPLE_TARGET
MAX_ATTEMPTS_PER_POINT = EXPERIMENT1_MAX_ATTEMPTS_PER_POINT
BASE_SEED = EXPERIMENT1_BASE_SEED
HORIZON_MULTIPLIER = EXPERIMENT1_HORIZON_MULTIPLIER
PROGRESS_INTERVAL = EXPERIMENT1_PROGRESS_INTERVAL

SUMMARY_METRICS = (
    "soft_throughput",
    "soft_job_completion_ratio",
    "soft_job_drop_ratio",
    "mean_soft_job_response_time",
    "reconfiguration_time_per_submitted_fpga_instance",
    "mean_admitted_batch_size",
    "mean_soft_fpga_queue_waiting_time",
)

METRIC_Y_LABELS = {
    "soft_throughput": "Soft throughput",
    "soft_job_completion_ratio": "Soft job completion ratio",
    "soft_job_drop_ratio": "Soft job drop ratio",
    "mean_soft_job_response_time": "Mean soft job response time",
    "reconfiguration_time_per_submitted_fpga_instance": (
        "Reconfiguration time per submitted FPGA instance"
    ),
    "mean_admitted_batch_size": "Mean admitted batch size",
    "mean_soft_fpga_queue_waiting_time": "Mean soft FPGA queue waiting time",
}


@dataclass(slots=True, frozen=True)
class Experiment2Point:
    """Identify one Experiment 2 parameter point."""

    soft_load_index: int
    soft_load_range: tuple[float, float]
    target_tightness_label: str
    required_tightness_level: HardTightnessLevel | None
    sensitivity: bool = False


@dataclass(slots=True, frozen=True)
class Experiment2Metrics:
    """Store finalized Experiment 2 metrics."""

    measurement_start: int
    measurement_end: int
    measurement_duration: int
    released_soft_jobs: int
    dropped_soft_jobs: int
    completed_soft_jobs: int
    pending_soft_jobs: int
    soft_throughput: float
    soft_job_completion_ratio: float
    soft_job_drop_ratio: float
    mean_soft_job_response_time: float
    median_soft_job_response_time: float
    p95_soft_job_response_time: float
    submitted_soft_fpga_batch_count: int
    submitted_soft_fpga_instance_count: int
    total_soft_reconfiguration_time: int
    reconfiguration_time_per_submitted_fpga_instance: float
    mean_admitted_batch_size: float
    mean_soft_fpga_queue_waiting_time: float
    completed_hard_jobs: int
    missed_hard_jobs: int
    hard_deadline_miss_ratio: float
    minimum_residual_path_slack: float
    theory_violation_count: int


@dataclass(slots=True)
class Experiment2MetricsCollector:
    """Collect Experiment 2 metrics from structured runtime events."""

    measurement_start: int
    measurement_end: int
    released_soft_jobs: int = 0
    dropped_soft_jobs: int = 0
    completed_soft_jobs: int = 0
    submitted_soft_fpga_batch_count: int = 0
    submitted_soft_fpga_instance_count: int = 0
    total_soft_reconfiguration_time: int = 0
    completed_hard_jobs: int = 0
    missed_hard_jobs: int = 0
    minimum_residual_path_slack: float = float("inf")
    response_times: list[int] = None  # type: ignore[assignment]
    fpga_waiting_times: list[int] = None  # type: ignore[assignment]
    _seen_releases: set[tuple[int, int]] = None  # type: ignore[assignment]
    _seen_completions: set[tuple[int, int]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.measurement_end < self.measurement_start:
            raise ValueError("measurement_end must be >= measurement_start.")
        self.response_times = []
        self.fpga_waiting_times = []
        self._seen_releases = set()
        self._seen_completions = set()

    def observe_initial_state(self, runtime_state: RuntimeState | None) -> None:
        """Capture initial residual hard path slack at measurement start."""

        self.minimum_residual_path_slack = min(
            self.minimum_residual_path_slack,
            get_minimum_active_hard_path_slack(runtime_state),
        )

    def observe_step(self, step_result: RuntimeStepResult, runtime_state: RuntimeState | None) -> None:
        """Accumulate one step of Experiment 2 metrics."""

        for event in step_result.soft_job_release_events:
            key = (event.task_id, event.job_id)
            if key in self._seen_releases:
                raise ValueError(f"Duplicate soft job release event for {key}.")
            self._seen_releases.add(key)
            if self.measurement_start <= event.release_time < self.measurement_end:
                self.released_soft_jobs += 1
                if event.dropped:
                    self.dropped_soft_jobs += 1

        for event in step_result.soft_job_completion_events:
            key = (event.task_id, event.job_id)
            if key in self._seen_completions:
                raise ValueError(f"Duplicate soft job completion event for {key}.")
            self._seen_completions.add(key)
            if self.measurement_start <= event.completion_time <= self.measurement_end:
                self.completed_soft_jobs += 1
                self.response_times.append(event.completion_time - event.release_time)

        for event in step_result.hard_job_completion_events:
            if self.measurement_start <= event.completion_time <= self.measurement_end:
                self.completed_hard_jobs += 1
                if event.completion_time > event.absolute_deadline:
                    self.missed_hard_jobs += 1

        if (
            step_result.submitted_fpga_batch is not None
            and self.measurement_start <= step_result.time < self.measurement_end
        ):
            batch = step_result.submitted_fpga_batch
            wait_times = step_result.submitted_fpga_instance_wait_times
            if len(wait_times) != batch.batch_size:
                raise ValueError(
                    "Submitted FPGA instance waiting-time count does not match "
                    f"batch size: wait_count={len(wait_times)}, "
                    f"batch_size={batch.batch_size}, "
                    f"batch_id={batch.batch_id}."
                )
            if any(wait_time < 0 for wait_time in wait_times):
                raise ValueError(
                    "Submitted FPGA instance waiting times must be non-negative."
                )
            self.submitted_soft_fpga_batch_count += 1
            self.submitted_soft_fpga_instance_count += batch.batch_size
            self.total_soft_reconfiguration_time += batch.configuration_time
            self.fpga_waiting_times.extend(wait_times)

        self.minimum_residual_path_slack = min(
            self.minimum_residual_path_slack,
            get_minimum_active_hard_path_slack(runtime_state),
        )

    def finalize(self) -> Experiment2Metrics:
        """Finalize one immutable Experiment 2 metrics snapshot."""

        duration = self.measurement_end - self.measurement_start
        pending_soft_jobs = max(
            0,
            self.released_soft_jobs - self.dropped_soft_jobs - self.completed_soft_jobs,
        )
        throughput = 0.0 if duration == 0 else self.completed_soft_jobs / duration
        completion_ratio = (
            0.0 if self.released_soft_jobs == 0 else self.completed_soft_jobs / self.released_soft_jobs
        )
        drop_ratio = (
            0.0 if self.released_soft_jobs == 0 else self.dropped_soft_jobs / self.released_soft_jobs
        )
        mean_response_time = (
            0.0 if not self.response_times else sum(self.response_times) / len(self.response_times)
        )
        median_response_time = 0.0 if not self.response_times else nearest_rank_percentile(self.response_times, 0.50)
        p95_response_time = 0.0 if not self.response_times else nearest_rank_percentile(self.response_times, 0.95)
        reconfiguration_time_per_instance = (
            0.0
            if self.submitted_soft_fpga_instance_count == 0
            else self.total_soft_reconfiguration_time / self.submitted_soft_fpga_instance_count
        )
        mean_batch_size = (
            0.0
            if self.submitted_soft_fpga_batch_count == 0
            else self.submitted_soft_fpga_instance_count / self.submitted_soft_fpga_batch_count
        )
        mean_fpga_waiting_time = (
            0.0 if not self.fpga_waiting_times else sum(self.fpga_waiting_times) / len(self.fpga_waiting_times)
        )
        hard_deadline_miss_ratio = (
            0.0 if self.completed_hard_jobs == 0 else self.missed_hard_jobs / self.completed_hard_jobs
        )
        minimum_residual_path_slack = (
            0.0 if self.minimum_residual_path_slack == float("inf") else self.minimum_residual_path_slack
        )
        if len(self.fpga_waiting_times) != self.submitted_soft_fpga_instance_count:
            raise ValueError(
                "Accumulated FPGA waiting-time count does not match submitted FPGA instance count."
            )
        return Experiment2Metrics(
            measurement_start=self.measurement_start,
            measurement_end=self.measurement_end,
            measurement_duration=duration,
            released_soft_jobs=self.released_soft_jobs,
            dropped_soft_jobs=self.dropped_soft_jobs,
            completed_soft_jobs=self.completed_soft_jobs,
            pending_soft_jobs=pending_soft_jobs,
            soft_throughput=throughput,
            soft_job_completion_ratio=completion_ratio,
            soft_job_drop_ratio=drop_ratio,
            mean_soft_job_response_time=mean_response_time,
            median_soft_job_response_time=median_response_time,
            p95_soft_job_response_time=p95_response_time,
            submitted_soft_fpga_batch_count=self.submitted_soft_fpga_batch_count,
            submitted_soft_fpga_instance_count=self.submitted_soft_fpga_instance_count,
            total_soft_reconfiguration_time=self.total_soft_reconfiguration_time,
            reconfiguration_time_per_submitted_fpga_instance=reconfiguration_time_per_instance,
            mean_admitted_batch_size=mean_batch_size,
            mean_soft_fpga_queue_waiting_time=mean_fpga_waiting_time,
            completed_hard_jobs=self.completed_hard_jobs,
            missed_hard_jobs=self.missed_hard_jobs,
            hard_deadline_miss_ratio=hard_deadline_miss_ratio,
            minimum_residual_path_slack=minimum_residual_path_slack,
            theory_violation_count=0,
        )


@dataclass(slots=True, frozen=True)
class Experiment2MethodArtifact:
    """Store one Experiment 2 method run result."""

    method: SchedulingMethod
    metrics: Experiment2Metrics
    simulation_horizon: int
    workload_hash: str
    initial_rp_state_hash: str


class Experiment2DataIncompleteError(RuntimeError):
    """Raised when plot-only mode is asked to use incomplete Experiment 2 data."""


def _point_target_tightness_label(point: Experiment2Point) -> str:
    """Return the stable target-tightness label used in paths and outputs."""

    return point.target_tightness_label


def _iter_points(
    *,
    sensitivity: bool,
    tightness_mode: Experiment2TightnessMode,
    main_tightness_levels: tuple[HardTightnessLevel, ...],
) -> tuple[Experiment2Point, ...]:
    if tightness_mode is Experiment2TightnessMode.ALL_VALID and sensitivity:
        raise ValueError("sensitivity mode requires separated hard tightness levels.")
    if tightness_mode is Experiment2TightnessMode.SEPARATED and not main_tightness_levels:
        raise ValueError("separated mode requires at least one main tightness level.")

    if tightness_mode is Experiment2TightnessMode.ALL_VALID:
        return tuple(
            Experiment2Point(
                soft_load_index=soft_index,
                soft_load_range=soft_load_range,
                target_tightness_label=ALL_VALID_TIGHTNESS_LABEL,
                required_tightness_level=None,
            )
            for soft_index, soft_load_range in enumerate(SOFT_LOAD_RANGES, start=1)
        )

    points = [
        Experiment2Point(
            soft_load_index=soft_index,
            soft_load_range=soft_load_range,
            target_tightness_label=main_tightness_level.value,
            required_tightness_level=main_tightness_level,
        )
        for soft_index, soft_load_range in enumerate(SOFT_LOAD_RANGES, start=1)
        for main_tightness_level in main_tightness_levels
    ]
    if sensitivity:
        points.extend(
            Experiment2Point(
                soft_load_index=SENSITIVITY_SOFT_LOAD_INDEX,
                soft_load_range=SOFT_LOAD_RANGES[SENSITIVITY_SOFT_LOAD_INDEX - 1],
                target_tightness_label=tightness_level.value,
                required_tightness_level=tightness_level,
                sensitivity=True,
            )
            for tightness_level in SENSITIVITY_TIGHTNESS_LEVELS
        )
    return tuple(points)


def _soft_dir_name(soft_load_index: int) -> str:
    return f"soft_load{soft_load_index}"


def _normalize_main_tightness_levels(
    levels: tuple[HardTightnessLevel, ...] | list[HardTightnessLevel] | None,
    *,
    fallback_level: HardTightnessLevel,
) -> tuple[HardTightnessLevel, ...]:
    """Return deterministic de-duplicated separated-mode tightness levels."""

    if not levels:
        return (fallback_level,)
    ordered_unique: list[HardTightnessLevel] = []
    for level in levels:
        if level not in ordered_unique:
            ordered_unique.append(level)
    return tuple(ordered_unique)


def _selected_main_tightness_labels(
    *,
    tightness_mode: Experiment2TightnessMode,
    main_tightness_levels: tuple[HardTightnessLevel, ...],
) -> tuple[str, ...]:
    """Return the main plot/result labels for the current Experiment 2 run."""

    if tightness_mode is Experiment2TightnessMode.ALL_VALID:
        return (ALL_VALID_TIGHTNESS_LABEL,)
    return tuple(level.value for level in main_tightness_levels)


def _pooled_main_tightness_label(
    *,
    tightness_mode: Experiment2TightnessMode,
    main_tightness_levels: tuple[HardTightnessLevel, ...],
) -> str:
    """Return the label used for pooled root-level Experiment 2 figures."""

    if tightness_mode is Experiment2TightnessMode.ALL_VALID:
        return ALL_VALID_TIGHTNESS_LABEL
    labels = [level.value for level in main_tightness_levels]
    if len(labels) == 1:
        return labels[0]
    return "combined_" + "_".join(labels)


def _point_dir(test_dir: Path, point: Experiment2Point) -> Path:
    base = test_dir / "sensitivity" if point.sensitivity else test_dir
    return base / _soft_dir_name(point.soft_load_index) / _point_target_tightness_label(point)


def _seed_for_attempt(point: Experiment2Point, attempt_id: int) -> int:
    """Return the deterministic seed assigned to one attempt id."""

    if attempt_id <= 0:
        raise ValueError("attempt_id must be positive.")
    return (
        BASE_SEED
        + point.soft_load_index * 100_000
        + (10_000 if point.sensitivity else 0)
        + (
            0
            if point.required_tightness_level is None
            else TIGHTNESS_SEED_OFFSETS[point.required_tightness_level]
        )
        + attempt_id
        - 1
    )


def _list_attempt_dirs(point_dir: Path) -> list[Path]:
    """Return numeric attempt directories sorted by attempt id."""

    attempt_dirs = [
        path
        for path in point_dir.glob("attempt*")
        if path.is_dir() and path.name.replace("attempt", "").isdigit()
    ]
    return sorted(attempt_dirs, key=lambda path: int(path.name.replace("attempt", "")))


def _next_append_attempt(point_dir: Path, point: Experiment2Point) -> tuple[int, int]:
    """Return the next fresh attempt id/seed pair for append-only execution."""

    attempt_ids = [int(path.name.replace("attempt", "")) for path in _list_attempt_dirs(point_dir)]
    attempt_id = max(attempt_ids, default=0) + 1
    return attempt_id, _seed_for_attempt(point, attempt_id)


def _attempt_valid_fieldnames() -> list[str]:
    fields = [
        "workload_id",
        "attempt_id",
        "valid_index",
        "seed",
        "soft_load_id",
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
        "initial_rp_state_hash",
    ]
    metric_fields = [
        "soft_throughput",
        "soft_job_completion_ratio",
        "soft_job_drop_ratio",
        "mean_soft_job_response_time",
        "reconfiguration_time_per_submitted_fpga_instance",
        "mean_admitted_batch_size",
        "mean_soft_fpga_queue_waiting_time",
        "hard_deadline_miss_ratio",
        "minimum_residual_path_slack",
        "theory_violation_count",
    ]
    for method in EXPERIMENT2_METHODS:
        prefix = method.value
        fields.extend(f"{prefix}_{name}" for name in metric_fields)
    return fields


def _valid_attempts_csv_uses_current_schema(point_dir: Path) -> bool:
    """Return whether one point-level valid_attempts.csv already matches the current schema."""

    valid_path = point_dir / "valid_attempts.csv"
    if not valid_path.exists():
        return True
    with valid_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []) == _attempt_valid_fieldnames()


def _rejected_attempts_fieldnames() -> list[str]:
    return [
        "attempt_id",
        "seed",
        "soft_load_id",
        "target_tightness",
        "actual_tightness",
        "lambda_min",
        "lambda_p10",
        "lambda_mean",
        "hard_rta_schedulable",
        "tightness_match",
        "failure_reason",
    ]


def _is_method_complete(method_dir: Path) -> bool:
    return (
        (method_dir / "method_status.json").exists()
        and (method_dir / "metrics.json").exists()
        and _load_json(method_dir / "method_status.json").get("status") == "complete"
    )


def _attempt_is_complete(attempt_dir: Path) -> bool:
    if not (
        (attempt_dir / "status.json").exists()
        and (attempt_dir / "workload.json").exists()
        and (attempt_dir / "comparison.txt").exists()
        and (attempt_dir / "tightness.json").exists()
        and (attempt_dir / "attempt_metadata.json").exists()
    ):
        return False
    status_payload = _load_json(attempt_dir / "status.json")
    if status_payload.get("status") != "complete":
        return False
    workload_payload = _load_json(attempt_dir / "workload.json")
    dag_count = len(list(attempt_dir.glob("task_*_dag.png")))
    if dag_count != int(workload_payload["task_count"]):
        return False
    return all(_is_method_complete(attempt_dir / method.value) for method in EXPERIMENT2_METHODS)


def _count_valid_point_attempts(point_dir: Path) -> int:
    return sum(1 for attempt_dir in point_dir.glob("attempt*") if attempt_dir.is_dir() and _attempt_is_complete(attempt_dir))


def _point_complete_experiment2(point_dir: Path) -> bool:
    if _count_valid_point_attempts(point_dir) < VALID_SAMPLE_TARGET:
        return False
    valid_path = point_dir / "valid_attempts.csv"
    if not valid_path.exists():
        return False
    with valid_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    return len(rows) >= VALID_SAMPLE_TARGET


def _scan_experiment2_complete(
    test_dir: Path,
    *,
    sensitivity: bool,
    tightness_mode: Experiment2TightnessMode,
    main_tightness_levels: tuple[HardTightnessLevel, ...],
) -> bool:
    return all(
        _point_complete_experiment2(_point_dir(test_dir, point))
        for point in _iter_points(
            sensitivity=sensitivity,
            tightness_mode=tightness_mode,
            main_tightness_levels=main_tightness_levels,
        )
    )


def _method_metrics_from_json(method_dir: Path) -> Experiment2Metrics:
    metrics_path = method_dir / "metrics.json"
    payload = dict(_load_json(metrics_path))
    if "reconfiguration_time_per_submitted_fpga_instance" not in payload:
        if (
            "reconfiguration_time_per_completed_soft_job" in payload
            and "total_soft_reconfiguration_time" in payload
            and "submitted_soft_fpga_instance_count" in payload
        ):
            submitted_count = int(payload["submitted_soft_fpga_instance_count"])
            payload["reconfiguration_time_per_submitted_fpga_instance"] = (
                0.0
                if submitted_count == 0
                else float(payload["total_soft_reconfiguration_time"]) / submitted_count
            )
            payload.pop("reconfiguration_time_per_completed_soft_job", None)
            print(
                f"[Experiment2] Migrated legacy metrics schema at {metrics_path}.",
                file=sys.stderr,
                flush=True,
            )
            _atomic_write_json(metrics_path, payload)
        else:
            raise Experiment2DataIncompleteError(
                f"Experiment 2 metrics at {metrics_path} are incompatible with the current "
                "reconfiguration metric schema. Re-run or re-aggregate this experiment."
            )
    return Experiment2Metrics(**payload)


def _rebuild_point_valid_attempts_csv(point_dir: Path, point: Experiment2Point) -> None:
    """Rebuild one point-level valid_attempts.csv from complete attempt artifacts."""

    rows: list[dict[str, object]] = []
    valid_index = 0
    for attempt_dir in _list_attempt_dirs(point_dir):
        if not _attempt_is_complete(attempt_dir):
            continue
        attempt_metadata = dict(_load_json(attempt_dir / "attempt_metadata.json"))
        tightness_payload = dict(_load_json(attempt_dir / "tightness.json"))
        simulation_horizon = int(attempt_metadata["simulation_horizon"])
        artifacts: dict[SchedulingMethod, Experiment2MethodArtifact] = {}
        for method in EXPERIMENT2_METHODS:
            artifact = _load_complete_experiment2_method_artifact(
                attempt_dir,
                method=method,
                simulation_horizon=simulation_horizon,
            )
            if artifact is None:
                raise Experiment2DataIncompleteError(
                    f"Cannot rebuild {point_dir / 'valid_attempts.csv'} because "
                    f"{attempt_dir / method.value} is incomplete."
                )
            artifacts[method] = artifact
        valid_index += 1
        row: dict[str, object] = {
            "workload_id": f"{point.soft_load_index}-{int(attempt_metadata['attempt_id'])}",
            "attempt_id": int(attempt_metadata["attempt_id"]),
            "valid_index": valid_index,
            "seed": int(attempt_metadata["seed"]),
            "soft_load_id": point.soft_load_index,
            "soft_load_min": point.soft_load_range[0],
            "soft_load_max": point.soft_load_range[1],
            "target_tightness": _point_target_tightness_label(point),
            "actual_tightness": str(tightness_payload["actual_tightness"]),
            "lambda_min": float(tightness_payload["lambda_min"]),
            "lambda_p10": float(tightness_payload["lambda_p10"]),
            "lambda_mean": float(tightness_payload["lambda_mean"]),
            "hard_path_count": int(tightness_payload["hard_path_count"]),
            "simulation_horizon": simulation_horizon,
            "workload_hash": str(attempt_metadata["workload_hash"]),
            "initial_rp_state_hash": str(attempt_metadata["initial_rp_state_hash"]),
        }
        for method in EXPERIMENT2_METHODS:
            metrics = artifacts[method].metrics
            prefix = method.value
            row[f"{prefix}_soft_throughput"] = metrics.soft_throughput
            row[f"{prefix}_soft_job_completion_ratio"] = metrics.soft_job_completion_ratio
            row[f"{prefix}_soft_job_drop_ratio"] = metrics.soft_job_drop_ratio
            row[f"{prefix}_mean_soft_job_response_time"] = metrics.mean_soft_job_response_time
            row[f"{prefix}_reconfiguration_time_per_submitted_fpga_instance"] = (
                metrics.reconfiguration_time_per_submitted_fpga_instance
            )
            row[f"{prefix}_mean_admitted_batch_size"] = metrics.mean_admitted_batch_size
            row[f"{prefix}_mean_soft_fpga_queue_waiting_time"] = metrics.mean_soft_fpga_queue_waiting_time
            row[f"{prefix}_hard_deadline_miss_ratio"] = metrics.hard_deadline_miss_ratio
            row[f"{prefix}_minimum_residual_path_slack"] = metrics.minimum_residual_path_slack
            row[f"{prefix}_theory_violation_count"] = metrics.theory_violation_count
        rows.append(row)
    temp_path = point_dir / "valid_attempts.csv.tmp"
    with temp_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=_attempt_valid_fieldnames())
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    os.replace(temp_path, point_dir / "valid_attempts.csv")
    print(
        f"[Experiment2] Rebuilt point-level valid_attempts.csv at {point_dir / 'valid_attempts.csv'} "
        "to match the current metric schema.",
        file=sys.stderr,
        flush=True,
    )


def _load_complete_experiment2_method_artifact(
    attempt_dir: Path,
    *,
    method: SchedulingMethod,
    simulation_horizon: int,
) -> Experiment2MethodArtifact | None:
    method_dir = attempt_dir / _method_dir_name(method.value)
    if not _is_method_complete(method_dir):
        return None
    metadata = _load_json(method_dir / "method_metadata.json")
    return Experiment2MethodArtifact(
        method=method,
        metrics=_method_metrics_from_json(method_dir),
        simulation_horizon=simulation_horizon,
        workload_hash=str(metadata["workload_hash"]),
        initial_rp_state_hash=str(metadata["initial_rp_state_hash"]),
    )


def _write_method_metrics(method_dir: Path, metrics: Experiment2Metrics) -> None:
    _atomic_write_json(method_dir / "metrics.json", asdict(metrics))
    _write_text(
        method_dir / "metrics.txt",
        "\n".join(f"{key}={value}" for key, value in asdict(metrics).items()) + "\n",
    )


def _write_comparison(
    attempt_dir: Path,
    *,
    point: Experiment2Point,
    attempt_id: int,
    seed: int,
    simulation_horizon: int,
    tightness_metrics: HardTightnessMetrics,
    artifacts: dict[SchedulingMethod, Experiment2MethodArtifact],
) -> None:
    lines = [
        f"attempt_number={attempt_id}",
        f"seed={seed}",
        f"soft_load_range={point.soft_load_range}",
        f"target_tightness={_point_target_tightness_label(point)}",
        f"actual_tightness={tightness_metrics.level.value}",
        f"simulation_horizon={simulation_horizon}",
        f"lambda_min={tightness_metrics.minimum:.10f}",
        f"lambda_p10={tightness_metrics.p10:.10f}",
        f"lambda_mean={tightness_metrics.mean:.10f}",
        "",
    ]
    for method in EXPERIMENT2_METHODS:
        lines.append(f"{METHOD_LABELS[method]}:")
        lines.extend(f"{key}={value}" for key, value in asdict(artifacts[method].metrics).items())
        lines.append("")
    _write_text(attempt_dir / "comparison.txt", "\n".join(lines).rstrip() + "\n")


def _record_rejected_attempt_row(
    point_dir: Path,
    *,
    attempt_id: int,
    seed: int,
    point: Experiment2Point,
    hard_rta_schedulable: bool,
    tightness_metrics: HardTightnessMetrics | None,
    tightness_match: bool,
    failure_reason: str,
) -> None:
    _append_unique_csv_row(
        point_dir / "rejected_attempts.csv",
        _rejected_attempts_fieldnames(),
        {
            "attempt_id": attempt_id,
            "seed": seed,
            "soft_load_id": point.soft_load_index,
            "target_tightness": _point_target_tightness_label(point),
            "actual_tightness": "" if tightness_metrics is None else tightness_metrics.level.value,
            "lambda_min": "" if tightness_metrics is None else tightness_metrics.minimum,
            "lambda_p10": "" if tightness_metrics is None else tightness_metrics.p10,
            "lambda_mean": "" if tightness_metrics is None else tightness_metrics.mean,
            "hard_rta_schedulable": hard_rta_schedulable,
            "tightness_match": tightness_match,
            "failure_reason": failure_reason,
        },
        key_field="attempt_id",
    )


def _record_valid_attempt_row(
    point_dir: Path,
    *,
    attempt_id: int,
    seed: int,
    point: Experiment2Point,
    simulation_horizon: int,
    tightness_metrics: HardTightnessMetrics,
    hard_path_count: int,
    workload_hash: str,
    initial_rp_state_hash: str,
    artifacts: dict[SchedulingMethod, Experiment2MethodArtifact],
) -> None:
    valid_index = _count_valid_point_attempts(point_dir)
    row: dict[str, object] = {
        "workload_id": f"{point.soft_load_index}-{attempt_id}",
        "attempt_id": attempt_id,
        "valid_index": valid_index,
        "seed": seed,
        "soft_load_id": point.soft_load_index,
        "soft_load_min": point.soft_load_range[0],
        "soft_load_max": point.soft_load_range[1],
        "target_tightness": _point_target_tightness_label(point),
        "actual_tightness": tightness_metrics.level.value,
        "lambda_min": tightness_metrics.minimum,
        "lambda_p10": tightness_metrics.p10,
        "lambda_mean": tightness_metrics.mean,
        "hard_path_count": hard_path_count,
        "simulation_horizon": simulation_horizon,
        "workload_hash": workload_hash,
        "initial_rp_state_hash": initial_rp_state_hash,
    }
    for method in EXPERIMENT2_METHODS:
        metrics = artifacts[method].metrics
        prefix = method.value
        row[f"{prefix}_soft_throughput"] = metrics.soft_throughput
        row[f"{prefix}_soft_job_completion_ratio"] = metrics.soft_job_completion_ratio
        row[f"{prefix}_soft_job_drop_ratio"] = metrics.soft_job_drop_ratio
        row[f"{prefix}_mean_soft_job_response_time"] = metrics.mean_soft_job_response_time
        row[f"{prefix}_reconfiguration_time_per_submitted_fpga_instance"] = (
            metrics.reconfiguration_time_per_submitted_fpga_instance
        )
        row[f"{prefix}_mean_admitted_batch_size"] = metrics.mean_admitted_batch_size
        row[f"{prefix}_mean_soft_fpga_queue_waiting_time"] = metrics.mean_soft_fpga_queue_waiting_time
        row[f"{prefix}_hard_deadline_miss_ratio"] = metrics.hard_deadline_miss_ratio
        row[f"{prefix}_minimum_residual_path_slack"] = metrics.minimum_residual_path_slack
        row[f"{prefix}_theory_violation_count"] = metrics.theory_violation_count
    if not _valid_attempts_csv_uses_current_schema(point_dir):
        _rebuild_point_valid_attempts_csv(point_dir, point)
    _append_unique_csv_row(
        point_dir / "valid_attempts.csv",
        _attempt_valid_fieldnames(),
        row,
        key_field="attempt_id",
    )


def _plot_metric(
    *,
    output_path: Path,
    metric: str,
    summary_rows: list[dict[str, str]],
    tightness_label: str,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    main_rows = [
        row
        for row in summary_rows
        if row["tightness"] == tightness_label
        and row["metric"] == metric
        and row.get("sensitivity", "False") != "True"
    ]
    if len(main_rows) != len(SOFT_LOAD_RANGES) * len(EXPERIMENT2_METHODS):
        raise Experiment2DataIncompleteError(f"Incomplete summary rows for metric {metric}.")

    x_positions = list(range(len(SOFT_LOAD_RANGES)))
    width = 0.24
    offsets = {
        SchedulingMethod.NO_BATCH_SAFE.value: -width,
        SchedulingMethod.GREEDY_MAX_BATCH.value: 0.0,
        SchedulingMethod.PROPOSED.value: width,
    }
    fig, ax = plt.subplots(figsize=(8.5, 4.8))
    for method in EXPERIMENT2_METHODS:
        method_rows = sorted(
            [row for row in main_rows if row["method"] == method.value],
            key=lambda row: int(row["soft_load_id"]),
        )
        means = [float(row["mean"]) for row in method_rows]
        low = [float(row["ci95_low"]) for row in method_rows]
        high = [float(row["ci95_high"]) for row in method_rows]
        if metric in {"soft_job_completion_ratio", "soft_job_drop_ratio"}:
            display_low = [max(0.0, value) for value in low]
            display_high = [min(1.0, value) for value in high]
        else:
            display_low = low
            display_high = high
        errors = [
            [max(0.0, mean - lo) for mean, lo in zip(means, display_low, strict=True)],
            [max(0.0, hi - mean) for mean, hi in zip(means, display_high, strict=True)],
        ]
        ax.bar(
            [x + offsets[method.value] for x in x_positions],
            means,
            width=width,
            yerr=errors,
            capsize=4,
            label=METHOD_LABELS[method],
        )
    ax.set_xticks(x_positions)
    ax.set_xticklabels([f"[{low:.2f}, {high:.2f}]" for low, high in SOFT_LOAD_RANGES], rotation=10)
    ax.set_xlabel("Soft per-task offered load")
    ax.set_ylabel(METRIC_Y_LABELS.get(metric, metric))
    ax.legend()
    ax.grid(axis="y", alpha=0.25)
    fig.tight_layout()
    fig.savefig(output_path, dpi=200)
    plt.close(fig)


def _plot_metric_grid_by_tightness(
    *,
    test_dir: Path,
    metric: str,
    summary_rows: list[dict[str, str]],
    tightness_labels: tuple[str, ...],
) -> None:
    if len(tightness_labels) <= 1:
        return
    figures_dir = test_dir / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)
    width = 0.24
    offsets = {
        SchedulingMethod.NO_BATCH_SAFE.value: -width,
        SchedulingMethod.GREEDY_MAX_BATCH.value: 0.0,
        SchedulingMethod.PROPOSED.value: width,
    }
    figure, axes = plt.subplots(1, len(tightness_labels), figsize=(6.2 * len(tightness_labels), 4.8), sharey=False)
    if len(tightness_labels) == 1:
        axes = [axes]
    x_positions = list(range(len(SOFT_LOAD_RANGES)))
    for axis, tightness_label in zip(axes, tightness_labels, strict=True):
        label_rows = [
            row
            for row in summary_rows
            if row["tightness"] == tightness_label
            and row["metric"] == metric
            and row.get("sensitivity", "False") != "True"
        ]
        if len(label_rows) != len(SOFT_LOAD_RANGES) * len(EXPERIMENT2_METHODS):
            raise Experiment2DataIncompleteError(
                f"Incomplete summary rows for metric {metric} and tightness {tightness_label}."
            )
        for method in EXPERIMENT2_METHODS:
            method_rows = sorted(
                [row for row in label_rows if row["method"] == method.value],
                key=lambda row: int(row["soft_load_id"]),
            )
            means = [float(row["mean"]) for row in method_rows]
            low = [float(row["ci95_low"]) for row in method_rows]
            high = [float(row["ci95_high"]) for row in method_rows]
            if metric in {"soft_job_completion_ratio", "soft_job_drop_ratio"}:
                display_low = [max(0.0, value) for value in low]
                display_high = [min(1.0, value) for value in high]
            else:
                display_low = low
                display_high = high
            errors = [
                [max(0.0, mean - lo) for mean, lo in zip(means, display_low, strict=True)],
                [max(0.0, hi - mean) for mean, hi in zip(means, display_high, strict=True)],
            ]
            axis.bar(
                [x + offsets[method.value] for x in x_positions],
                means,
                width=width,
                yerr=errors,
                capsize=4,
                label=METHOD_LABELS[method],
            )
        axis.set_xticks(x_positions)
        axis.set_xticklabels([f"[{low:.2f}, {high:.2f}]" for low, high in SOFT_LOAD_RANGES], rotation=10)
        axis.set_xlabel("Soft per-task offered load")
        axis.set_ylabel(METRIC_Y_LABELS.get(metric, metric))
        axis.set_title(tightness_label)
        axis.grid(axis="y", alpha=0.25)
    handles, labels = axes[0].get_legend_handles_labels()
    if handles:
        figure.legend(handles, labels, loc="upper center", ncol=len(handles), bbox_to_anchor=(0.5, 1.02))
    figure.tight_layout()
    figure.savefig(figures_dir / f"{metric}_by_tightness.png", dpi=200, bbox_inches="tight")
    plt.close(figure)


def _write_safety_summary(output_path: Path, valid_rows: list[dict[str, str]], *, label: str) -> None:
    lines = [f"[Experiment2 Safety Summary] tightness={label}"]
    for method in EXPERIMENT2_METHODS:
        prefix = method.value
        miss_ok = all(float(row[f"{prefix}_hard_deadline_miss_ratio"]) == 0.0 for row in valid_rows)
        violation_ok = all(float(row[f"{prefix}_theory_violation_count"]) == 0.0 for row in valid_rows)
        slack_ok = all(float(row[f"{prefix}_minimum_residual_path_slack"]) >= -1e-9 for row in valid_rows)
        lines.append(f"{METHOD_LABELS[method]}: hard_deadline_miss_ratio_zero={miss_ok}")
        lines.append(f"{METHOD_LABELS[method]}: theory_violation_count_zero={violation_ok}")
        lines.append(f"{METHOD_LABELS[method]}: minimum_residual_path_slack_nonnegative={slack_ok}")
    _write_text(output_path, "\n".join(lines) + "\n")


def plot_experiment2_results(
    test_dir: Path,
    *,
    sensitivity: bool = False,
    tightness_mode: Experiment2TightnessMode = TIGHTNESS_MODE,
    main_tightness_level: HardTightnessLevel = MAIN_TIGHTNESS_LEVEL,
    main_tightness_levels: tuple[HardTightnessLevel, ...] | None = None,
) -> None:
    """Rebuild Experiment 2 plots and summaries from existing CSV outputs."""

    valid_path = test_dir / "valid_attempts.csv"
    summary_path = test_dir / "summary.csv"
    if not valid_path.exists() or not summary_path.exists():
        raise Experiment2DataIncompleteError("Experiment 2 aggregated CSV files are missing.")
    with valid_path.open("r", encoding="utf-8", newline="") as handle:
        valid_rows = list(csv.DictReader(handle))
    if not valid_rows:
        raise Experiment2DataIncompleteError("Experiment 2 valid_attempts.csv is empty.")
    with summary_path.open("r", encoding="utf-8", newline="") as handle:
        summary_rows = list(csv.DictReader(handle))
    normalized_main_levels = _normalize_main_tightness_levels(
        main_tightness_levels,
        fallback_level=main_tightness_level,
    )
    target_labels = _selected_main_tightness_labels(
        tightness_mode=tightness_mode,
        main_tightness_levels=normalized_main_levels,
    )
    pooled_label = _pooled_main_tightness_label(
        tightness_mode=tightness_mode,
        main_tightness_levels=normalized_main_levels,
    )
    figures_dir = test_dir / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)
    for tightness_label in target_labels:
        label_valid_rows = [
            row
            for row in valid_rows
            if row["target_tightness"] == tightness_label
        ]
        if not label_valid_rows:
            raise Experiment2DataIncompleteError(
                f"No valid rows were found for Experiment 2 tightness {tightness_label}."
            )
        for metric in SUMMARY_METRICS:
            _plot_metric(
                output_path=figures_dir / tightness_label / f"{metric}.png",
                metric=metric,
                summary_rows=summary_rows,
                tightness_label=tightness_label,
            )
        _write_safety_summary(
            figures_dir / tightness_label / "safety_summary.txt",
            label_valid_rows,
            label=tightness_label,
        )
    pooled_valid_rows = [
        row
        for row in valid_rows
        if row["target_tightness"] in set(target_labels)
    ]
    if not pooled_valid_rows:
        raise Experiment2DataIncompleteError("No pooled Experiment 2 valid rows were found for root figures.")
    for metric in SUMMARY_METRICS:
        _plot_metric(
            output_path=figures_dir / f"{metric}.png",
            metric=metric,
            summary_rows=summary_rows,
            tightness_label=pooled_label,
        )
    _write_safety_summary(figures_dir / "safety_summary.txt", pooled_valid_rows, label=pooled_label)
    for metric in SUMMARY_METRICS:
        _plot_metric_grid_by_tightness(
            test_dir=test_dir,
            metric=metric,
            summary_rows=summary_rows,
            tightness_labels=target_labels,
        )


def _aggregate_results(
    test_dir: Path,
    *,
    sensitivity: bool,
    tightness_mode: Experiment2TightnessMode,
    main_tightness_level: HardTightnessLevel,
    main_tightness_levels: tuple[HardTightnessLevel, ...] | None = None,
) -> None:
    normalized_main_levels = _normalize_main_tightness_levels(
        main_tightness_levels,
        fallback_level=main_tightness_level,
    )
    merged_rows: list[dict[str, str]] = []
    for point in _iter_points(
        sensitivity=sensitivity,
        tightness_mode=tightness_mode,
        main_tightness_levels=normalized_main_levels,
    ):
        point_dir = _point_dir(test_dir, point)
        valid_path = point_dir / "valid_attempts.csv"
        if not valid_path.exists() and _count_valid_point_attempts(point_dir) > 0:
            _rebuild_point_valid_attempts_csv(point_dir, point)
        if not valid_path.exists():
            continue
        if not _valid_attempts_csv_uses_current_schema(point_dir):
            _rebuild_point_valid_attempts_csv(point_dir, point)
        with valid_path.open("r", encoding="utf-8", newline="") as handle:
            point_rows = list(csv.DictReader(handle))
        for row in point_rows:
            merged = dict(row)
            merged["point_dir"] = str(point_dir.relative_to(test_dir))
            merged["sensitivity"] = str(point.sensitivity)
            merged_rows.append(merged)
    if not merged_rows:
        raise Experiment2DataIncompleteError("No valid Experiment 2 rows were found for aggregation.")

    fieldnames = ["point_dir", "sensitivity", *_attempt_valid_fieldnames()]
    with (test_dir / "valid_attempts.csv.tmp").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in merged_rows:
            writer.writerow(row)
    os.replace(test_dir / "valid_attempts.csv.tmp", test_dir / "valid_attempts.csv")

    summary_rows: list[dict[str, object]] = []
    selected_labels = _selected_main_tightness_labels(
        tightness_mode=tightness_mode,
        main_tightness_levels=normalized_main_levels,
    )
    pooled_label = _pooled_main_tightness_label(
        tightness_mode=tightness_mode,
        main_tightness_levels=normalized_main_levels,
    )
    for point in _iter_points(
        sensitivity=sensitivity,
        tightness_mode=tightness_mode,
        main_tightness_levels=normalized_main_levels,
    ):
        point_rows = [row for row in merged_rows if row["point_dir"] == str(_point_dir(test_dir, point).relative_to(test_dir))]
        if not point_rows:
            continue
        for method in EXPERIMENT2_METHODS:
            prefix = method.value
            for metric in SUMMARY_METRICS:
                values = [float(row[f"{prefix}_{metric}"]) for row in point_rows]
                stats = _compute_summary_stats(values)
                summary_rows.append(
                    {
                        "soft_load_id": point.soft_load_index,
                        "soft_load_min": point.soft_load_range[0],
                        "soft_load_max": point.soft_load_range[1],
                        "tightness": _point_target_tightness_label(point),
                        "sensitivity": point.sensitivity,
                        "method": method.value,
                        "metric": metric,
                        "sample_count": len(values),
                        **stats,
                    }
                )
    if len(selected_labels) > 1:
        for soft_load_index, soft_load_range in enumerate(SOFT_LOAD_RANGES, start=1):
            pooled_point_rows = [
                row
                for row in merged_rows
                if row["sensitivity"] != "True"
                and int(row["soft_load_id"]) == soft_load_index
                and row["target_tightness"] in selected_labels
            ]
            if not pooled_point_rows:
                continue
            for method in EXPERIMENT2_METHODS:
                prefix = method.value
                for metric in SUMMARY_METRICS:
                    values = [float(row[f"{prefix}_{metric}"]) for row in pooled_point_rows]
                    stats = _compute_summary_stats(values)
                    summary_rows.append(
                        {
                            "soft_load_id": soft_load_index,
                            "soft_load_min": soft_load_range[0],
                            "soft_load_max": soft_load_range[1],
                            "tightness": pooled_label,
                            "sensitivity": False,
                            "method": method.value,
                            "metric": metric,
                            "sample_count": len(values),
                            **stats,
                        }
                    )
    summary_fieldnames = [
        "soft_load_id",
        "soft_load_min",
        "soft_load_max",
        "tightness",
        "sensitivity",
        "method",
        "metric",
        "sample_count",
        "degrees_of_freedom",
        "t_critical_95",
        "mean",
        "sample_std",
        "ci95_low",
        "ci95_high",
    ]
    with (test_dir / "summary.csv.tmp").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=summary_fieldnames)
        writer.writeheader()
        for row in summary_rows:
            writer.writerow(row)
    os.replace(test_dir / "summary.csv.tmp", test_dir / "summary.csv")
    _atomic_write_json(test_dir / "summary.json", summary_rows)
    plot_experiment2_results(
        test_dir,
        sensitivity=sensitivity,
        tightness_mode=tightness_mode,
        main_tightness_level=main_tightness_level,
        main_tightness_levels=normalized_main_levels,
    )


def _run_single_method(
    *,
    method: SchedulingMethod,
    attempt_dir: Path,
    seed: int,
    task_set: TaskSet,
    hard_rta_result: HardRTAResult,
    platform: Platform,
    simulation_horizon: int,
    workload_hash: str,
    initial_rp_state_hash: str,
) -> Experiment2MethodArtifact:
    method_dir = attempt_dir / _method_dir_name(method.value)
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
            "workload_hash": workload_hash,
            "initial_rp_state_hash": initial_rp_state_hash,
        },
    )
    simulator = RuntimeSimulator(
        hard_tasks=[copy.deepcopy(task) for task in task_set.hard_tasks()],
        soft_tasks=[copy.deepcopy(task) for task in task_set.soft_tasks()],
        platform=platform,
        hard_rta_result=hard_rta_result,
        policy=build_default_experiment1_policy(),
        scheduling_method=method,
        hard_safety_validation_mode=HardSafetyValidationMode.THEORY_FAIL_FAST,
    )
    simulator.initialize()
    collector = Experiment2MetricsCollector(measurement_start=0, measurement_end=simulation_horizon)
    collector.observe_initial_state(simulator.state)
    event_lines: list[str] = []
    start_wall = time.perf_counter()
    try:
        while simulator.state is not None and simulator.state.time < simulation_horizon:
            step_result = simulator.step()
            collector.observe_step(step_result, simulator.state)
            for event in step_result.hard_job_completion_events:
                event_lines.append(
                    f"time={event.completion_time} kind=hard_job_completed task_id={event.task_id} "
                    f"job_id={event.job_id} release_time={event.release_time} deadline={event.absolute_deadline}"
                )
            for event in step_result.soft_job_completion_events:
                event_lines.append(
                    f"time={event.completion_time} kind=soft_job_completed task_id={event.task_id} "
                    f"job_id={event.job_id} release_time={event.release_time}"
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
        metrics = collector.finalize()
        _write_method_metrics(method_dir, metrics)
        _write_completion_events(
            method_dir,
            method_name=method.value,
            seed=seed,
            simulation_horizon=simulation_horizon,
            event_lines=event_lines,
            metrics=metrics,  # type: ignore[arg-type]
        )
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
        return Experiment2MethodArtifact(
            method=method,
            metrics=metrics,
            simulation_horizon=simulation_horizon,
            workload_hash=workload_hash,
            initial_rp_state_hash=initial_rp_state_hash,
        )
    except (AnalyticalAdmissionDeadlineViolation, ActualHardDeadlineMiss) as exc:
        current_time = 0 if simulator.state is None else simulator.state.time
        _write_theory_violation_snapshot(
            method_dir,
            seed=seed,
            method_name=method.value,
            runtime_time=current_time,
            exception=exc,
            charge_ledger=simulator.hard_job_soft_delay_charge_ledger,
        )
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
    except HardPathSlackReplanError as exc:
        current_time = 0 if simulator.state is None else simulator.state.time
        _write_theory_violation_snapshot(
            method_dir,
            seed=seed,
            method_name=method.value,
            runtime_time=current_time,
            exception=exc,
            charge_ledger=simulator.hard_job_soft_delay_charge_ledger,
        )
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
    except Exception as exc:
        current_time = 0 if simulator.state is None else simulator.state.time
        _write_failure_snapshot(
            method_dir,
            seed=seed,
            soft_load_range=(0.0, 0.0),
            target_tightness="experiment2",
            method_name=method.value,
            runtime_time=current_time,
            simulation_horizon=simulation_horizon,
            exception=exc,
        )
        _write_path_slack_history(method_dir, simulator.path_slack_update_history)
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
            f"Experiment 2 method {method.value} failed at runtime time {current_time}."
        ) from exc


def _run_attempt(
    *,
    point: Experiment2Point,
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
            "soft_load_range": point.soft_load_range,
            "target_tightness": _point_target_tightness_label(point),
        },
    )
    config = _build_config(soft_load_range=point.soft_load_range, seed=seed)
    try:
        workload = generate_experiment_mixed_task_set(config=config, platform=platform, hard_priority_generate=None)
    except Exception as exc:
        _mark_attempt_status(attempt_dir, status="invalid_generation", attempt_id=attempt_id, seed=seed, extra={"failure_reason": str(exc)})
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

    simulation_horizon = _compute_simulation_horizon(workload.task_set)
    workload_payload = _serialize_workload(workload, config=config, simulation_horizon=simulation_horizon)
    workload_hash = _hash_payload(workload_payload)
    _atomic_write_json(
        attempt_dir / "workload.json",
        {**workload_payload, "workload_hash": workload_hash},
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
        _mark_attempt_status(attempt_dir, status="unschedulable", attempt_id=attempt_id, seed=seed, extra={"simulation_horizon": simulation_horizon})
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
    if (
        point.required_tightness_level is not None
        and tightness_metrics.level is not point.required_tightness_level
    ):
        _mark_attempt_status(attempt_dir, status="tightness_mismatch", attempt_id=attempt_id, seed=seed, extra={"simulation_horizon": simulation_horizon})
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
            "simulation_horizon": simulation_horizon,
            "workload_hash": workload_hash,
            "initial_rp_state": dict(sorted(platform.initial_rp_state.items())),
            "initial_rp_state_hash": initial_rp_state_hash,
            "method_order": [method.value for method in EXPERIMENT2_METHODS],
        },
    )

    artifacts: dict[SchedulingMethod, Experiment2MethodArtifact] = {}
    try:
        for method in EXPERIMENT2_METHODS:
            artifact = _load_complete_experiment2_method_artifact(
                attempt_dir,
                method=method,
                simulation_horizon=simulation_horizon,
            )
            if artifact is None:
                artifact = _run_single_method(
                    method=method,
                    attempt_dir=attempt_dir,
                    seed=seed,
                    task_set=workload.task_set,
                    hard_rta_result=hard_rta_result,
                    platform=platform,
                    simulation_horizon=simulation_horizon,
                    workload_hash=workload_hash,
                    initial_rp_state_hash=initial_rp_state_hash,
                )
            artifacts[method] = artifact
    except TheoryViolationError as exc:
        print(f"[theory_violation] {attempt_dir.name} seed={seed} | {exc}", file=sys.stderr)
        _mark_attempt_status(attempt_dir, status="theory_violation", attempt_id=attempt_id, seed=seed, extra={"failure_reason": repr(exc)})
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
        return False
    except Exception as exc:
        _mark_attempt_status(attempt_dir, status="failed", attempt_id=attempt_id, seed=seed, extra={"failure_reason": repr(exc)})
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
        raise AssertionError("Experiment 2 paired methods used mismatched workload hashes.")
    if any(artifact.initial_rp_state_hash != initial_rp_state_hash for artifact in artifacts.values()):
        raise AssertionError("Experiment 2 paired methods used mismatched initial RP state hashes.")

    _write_comparison(
        attempt_dir,
        point=point,
        attempt_id=attempt_id,
        seed=seed,
        simulation_horizon=simulation_horizon,
        tightness_metrics=tightness_metrics,
        artifacts=artifacts,
    )
    _mark_attempt_status(attempt_dir, status="complete", attempt_id=attempt_id, seed=seed, extra={"simulation_horizon": simulation_horizon})
    _record_valid_attempt_row(
        point_dir,
        attempt_id=attempt_id,
        seed=seed,
        point=point,
        simulation_horizon=simulation_horizon,
        tightness_metrics=tightness_metrics,
        hard_path_count=len(path_entries),
        workload_hash=workload_hash,
        initial_rp_state_hash=initial_rp_state_hash,
        artifacts=artifacts,
    )
    return True


def run_experiment2(
    test_dir: Path,
    *,
    plot_only: bool = False,
    sensitivity: bool = False,
    debug_use_default_thresholds: bool = False,
    tightness_mode: Experiment2TightnessMode = TIGHTNESS_MODE,
    main_tightness_level: HardTightnessLevel = MAIN_TIGHTNESS_LEVEL,
    main_tightness_levels: tuple[HardTightnessLevel, ...] | None = None,
) -> None:
    """Run or re-plot Experiment 2 results."""

    normalized_main_levels = _normalize_main_tightness_levels(
        main_tightness_levels,
        fallback_level=main_tightness_level,
    )
    test_dir.mkdir(parents=True, exist_ok=True)
    if plot_only:
        plot_experiment2_results(
            test_dir,
            sensitivity=sensitivity,
            tightness_mode=tightness_mode,
            main_tightness_level=main_tightness_level,
            main_tightness_levels=normalized_main_levels,
        )
        return

    thresholds, threshold_source = _load_formal_thresholds(
        debug_use_default_thresholds=debug_use_default_thresholds
    )
    _atomic_write_json(
        test_dir / "manifest.json",
        {
            "experiment": "experiment2",
            "soft_load_ranges": [list(item) for item in SOFT_LOAD_RANGES],
            "tightness_mode": tightness_mode.value,
            "main_tightness_level": main_tightness_level.value,
            "main_tightness_levels": [level.value for level in normalized_main_levels],
            "main_tightness_labels": list(
                _selected_main_tightness_labels(
                    tightness_mode=tightness_mode,
                    main_tightness_levels=normalized_main_levels,
                )
            ),
            "pooled_main_tightness_label": _pooled_main_tightness_label(
                tightness_mode=tightness_mode,
                main_tightness_levels=normalized_main_levels,
            ),
            "methods": [method.value for method in EXPERIMENT2_METHODS],
            "valid_sample_target": VALID_SAMPLE_TARGET,
            "max_attempts_per_point": MAX_ATTEMPTS_PER_POINT,
            "base_seed": BASE_SEED,
            "horizon_multiplier": HORIZON_MULTIPLIER,
            "threshold_source": threshold_source,
            "sensitivity_enabled": sensitivity,
            "confidence_interval": {
                "type": "student_t",
                "confidence_level": 0.95,
                "degrees_of_freedom_rule": "sample_count_minus_one",
                "dynamic_t_critical": True,
            },
        },
    )

    platform = _build_platform()
    for point in _iter_points(
        sensitivity=sensitivity,
        tightness_mode=tightness_mode,
        main_tightness_levels=normalized_main_levels,
    ):
        point_dir = _point_dir(test_dir, point)
        point_dir.mkdir(parents=True, exist_ok=True)
        if _point_complete_experiment2(point_dir):
            continue
        recoverable = _recoverable_attempt(point_dir)
        if recoverable is not None:
            next_attempt_id, next_seed = recoverable
        else:
            next_attempt_id, next_seed = _next_append_attempt(point_dir, point)
        while _count_valid_point_attempts(point_dir) < VALID_SAMPLE_TARGET:
            if next_attempt_id > MAX_ATTEMPTS_PER_POINT:
                raise RuntimeError(
                    f"Experiment 2 exceeded MAX_ATTEMPTS_PER_POINT for {point_dir}."
                )
            print(
                "[Experiment2] "
                f"soft_load={point.soft_load_range} "
                f"tightness={_point_target_tightness_label(point)} "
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

    _aggregate_results(
        test_dir,
        sensitivity=sensitivity,
        tightness_mode=tightness_mode,
        main_tightness_level=main_tightness_level,
        main_tightness_levels=normalized_main_levels,
    )
