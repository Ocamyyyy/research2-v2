"""Run and aggregate Experiment 1 / RQ2 with pilot-derived hard tightness groups."""

from __future__ import annotations

import copy
import csv
import hashlib
import json
import math
import os
import statistics
import sys
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from scipy.stats import t as student_t

from src.baselines import SchedulingMethod
from src.hard_rta import HardRTAResult, analyze_hard_task_set
from src.metrics import SoftJobMetrics, SoftJobMetricsCollector, nearest_rank_percentile
from src.model import Task
from src.platform import Platform
from src.policy import SoftSchedulingPolicy
from src.runtime import (
    ActualHardDeadlineMiss,
    AnalyticalAdmissionDeadlineViolation,
    HardJobSoftDelayCharge,
    HardPathSlackReplanError,
    HardSafetyValidationMode,
    PathSlackUpdateRecord,
    RuntimeSimulator,
)
from src.workload import (
    ExperimentWorkload,
    ExperimentWorkloadConfig,
    TaskSet,
    build_default_experiment_workload_config,
    generate_experiment_mixed_task_set,
)
from src.experiments.tightness import (
    HardPathTightnessEntry,
    HardTightnessLevel,
    HardTightnessMetrics,
    HardTightnessThresholds,
    atomic_write_json as tightness_atomic_write_json,
    collect_hard_path_tightness_entries,
    read_frozen_tightness_thresholds,
    write_frozen_tightness_thresholds,
    compute_hard_tightness_metrics,
)


CPU_COUNT = 4
RP_COUNT = 2
TIME_UNIT_MS = 1

HARD_TASK_COUNT_RANGE = (3, 5)
SOFT_TASK_COUNT_RANGE = (2, 4)
NODE_COUNT_RANGE = (5, 10)
EDGE_PROBABILITY_RANGE = (0.20, 0.35)
FPGA_NODE_RATIO_RANGE = (0.30, 0.50)

BASELINE_TIME_MEAN_MS = 200.0
BASELINE_TIME_STD_MS = 100.0
BASELINE_TIME_MIN_MS = 20
BASELINE_TIME_MAX_MS = 400

FPGA_EXECUTION_RATIO_RANGE = (0.25, 1.00)

RECONFIGURATION_TIME_MEAN_MS = 200.0
RECONFIGURATION_TIME_STD_MS = 50.0
RECONFIGURATION_TIME_MIN_MS = 100
RECONFIGURATION_TIME_MAX_MS = 300

HARD_LOAD_RANGE = (0.1, 0.2)
SOFT_LOAD_RANGES = (
    (0.40, 0.55),
    (0.55, 0.70),
    (0.70, 0.85),
    (0.85, 1.00),
)
HARD_DEADLINE_RATIO_RANGE = (0.70, 1.00)
SOFT_MAX_ACTIVE_JOBS_RANGE = (5, 8)

VALID_SAMPLE_TARGET = 30
MAX_ATTEMPTS_PER_POINT = 5000
BASE_SEED = 123
HORIZON_MULTIPLIER = 20
PROGRESS_INTERVAL = 10_000
MAX_CONSECUTIVE_UNSCHEDULABLE_ATTEMPTS = 30
T_CRITICAL_95_DF29 = 2.045
HARD_PRIORITY_GENERATE = None

PILOT_VALID_HARD_SET_TARGET = 100
PILOT_MAX_ATTEMPTS = 5000
PILOT_SOFT_LOAD_RANGE = SOFT_LOAD_RANGES[0]
PILOT_RESULTS_DIR = Path("results") / "experiment1" / "pilot"
FROZEN_THRESHOLDS_FILENAME = "frozen_tightness_thresholds.json"

DEBUG_TIGHTNESS_THRESHOLDS = HardTightnessThresholds(
    tight_upper=0.25,
    medium_upper=0.50,
)


@dataclass(slots=True, frozen=True)
class Experiment1Point:
    """Identify one formal Experiment 1 parameter point."""

    soft_load_index: int
    soft_load_range: tuple[float, float]
    tightness_level: HardTightnessLevel


@dataclass(slots=True, frozen=True)
class MethodRunArtifact:
    """Store one method's simulation result."""

    method_name: str
    metrics: SoftJobMetrics
    simulation_horizon: int


@dataclass(slots=True, frozen=True)
class AttemptExecutionResult:
    """Store one valid attempt's dual-method outcomes."""

    attempt_id: int
    seed: int
    point: Experiment1Point
    simulation_horizon: int
    tightness_metrics: HardTightnessMetrics
    static_window: MethodRunArtifact
    proposed: MethodRunArtifact


@dataclass(slots=True, frozen=True)
class PilotSample:
    """Store one schedulable hard-set tightness sample from pilot mode."""

    sample_id: int
    attempt_id: int
    seed: int
    hard_task_count: int
    hard_path_count: int
    lambda_min: float
    lambda_p10: float
    lambda_mean: float


class Experiment1DataIncompleteError(RuntimeError):
    """Raised when plot-only mode is asked to use incomplete experiment data."""


class Experiment1MethodExecutionError(RuntimeError):
    """Raised when one baseline method crashes during simulation."""


class TheoryViolationError(RuntimeError):
    """Raised when THEORY_FAIL_FAST mode detects an analytical bound violation."""


class PilotThresholdsMissingError(RuntimeError):
    """Raised when formal Experiment 1 runs without frozen pilot thresholds."""


def build_default_experiment1_policy() -> SoftSchedulingPolicy:
    """Return the shared policy used by both baselines."""

    return SoftSchedulingPolicy(
        weight_aoi=1.0,
        weight_progress=1.0,
        weight_queue=0.5,
        weight_reuse=0.5,
        weight_reconfiguration=0.25,
        weight_occupancy=0.25,
    )


def _iter_points() -> tuple[Experiment1Point, ...]:
    return tuple(
        Experiment1Point(
            soft_load_index=soft_index,
            soft_load_range=soft_load_range,
            tightness_level=tightness_level,
        )
        for soft_index, soft_load_range in enumerate(SOFT_LOAD_RANGES, start=1)
        for tightness_level in (
            HardTightnessLevel.TIGHT,
            HardTightnessLevel.MEDIUM,
            HardTightnessLevel.LOOSE,
        )
    )


def _soft_dir_name(soft_load_index: int) -> str:
    return f"soft_load{soft_load_index}"


def _point_dir(test_dir: Path, point: Experiment1Point) -> Path:
    return test_dir / _soft_dir_name(point.soft_load_index) / point.tightness_level.value


def _atomic_write_json(path: Path, payload: object) -> None:
    tightness_atomic_write_json(path, payload)


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _load_json(path: Path) -> dict | list:
    return json.loads(path.read_text(encoding="utf-8"))


def _hash_payload(payload: object) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _build_platform() -> Platform:
    from scripts.inspection_utils import build_demo_platform

    return build_demo_platform(cpu_count=CPU_COUNT, rp_count=RP_COUNT)


def _build_config(*, soft_load_range: tuple[float, float], seed: int) -> ExperimentWorkloadConfig:
    config = build_default_experiment_workload_config(
        hard_per_task_load_range=HARD_LOAD_RANGE,
        soft_per_task_load_range=soft_load_range,
        seed=seed,
    )
    return replace(
        config,
        time_unit_ms=TIME_UNIT_MS,
        hard_task_count_range=HARD_TASK_COUNT_RANGE,
        soft_task_count_range=SOFT_TASK_COUNT_RANGE,
        node_count_range=NODE_COUNT_RANGE,
        edge_probability_range=EDGE_PROBABILITY_RANGE,
        fpga_node_ratio_range=FPGA_NODE_RATIO_RANGE,
        baseline_time_mean_ms=BASELINE_TIME_MEAN_MS,
        baseline_time_std_ms=BASELINE_TIME_STD_MS,
        baseline_time_min_ms=BASELINE_TIME_MIN_MS,
        baseline_time_max_ms=BASELINE_TIME_MAX_MS,
        fpga_execution_ratio_range=FPGA_EXECUTION_RATIO_RANGE,
        reconfiguration_time_mean_ms=RECONFIGURATION_TIME_MEAN_MS,
        reconfiguration_time_std_ms=RECONFIGURATION_TIME_STD_MS,
        reconfiguration_time_min_ms=RECONFIGURATION_TIME_MIN_MS,
        reconfiguration_time_max_ms=RECONFIGURATION_TIME_MAX_MS,
        hard_deadline_ratio_range=HARD_DEADLINE_RATIO_RANGE,
        soft_max_active_jobs_range=SOFT_MAX_ACTIVE_JOBS_RANGE,
    )


def _compute_simulation_horizon(task_set: TaskSet) -> int:
    hard_tasks = task_set.hard_tasks()
    if not hard_tasks:
        raise ValueError("Experiment 1 requires at least one hard task.")
    return HORIZON_MULTIPLIER * max(task.period for task in hard_tasks)


def _method_dir_name(method_name: str) -> str:
    return method_name


def _serialize_task(task: Task) -> dict[str, object]:
    return {
        "task_id": task.task_id,
        "criticality": task.criticality.value,
        "period": task.period,
        "deadline": task.deadline,
        "phase": task.phase,
        "priority": task.priority,
        "max_active_jobs": task.max_active_jobs,
        "nodes": [
            {
                "task_id": node.task_id,
                "node_id": node.node_id,
                "node_type": node.node_type.value,
                "execution_time": node.execution_time,
                "reconfiguration_time": node.reconfiguration_time,
                "bitstream": node.bitstream,
                "mapped_resource": node.mapped_resource,
                "predecessors": sorted(node.predecessors),
                "successors": sorted(node.successors),
            }
            for _, node in sorted(task.nodes.items())
        ],
    }


def _serialize_metadata(workload: ExperimentWorkload) -> dict[str, object]:
    metadata = asdict(workload.metadata)
    baseline_node_times = metadata.pop("baseline_node_times")
    metadata["baseline_node_times"] = {
        f"{task_id}:{node_id}": value
        for (task_id, node_id), value in sorted(baseline_node_times.items())
    }
    return metadata


def _serialize_workload(
    workload: ExperimentWorkload,
    *,
    config: ExperimentWorkloadConfig,
    simulation_horizon: int | None = None,
) -> dict[str, object]:
    return {
        "config": asdict(config),
        "task_count": len(workload.task_set.tasks),
        "simulation_horizon": simulation_horizon,
        "tasks": [_serialize_task(task) for task in workload.task_set.tasks],
        "metadata": _serialize_metadata(workload),
    }


def _tightness_json_payload(
    tightness_metrics: HardTightnessMetrics,
    *,
    hard_path_count: int,
    threshold_source: str,
) -> dict[str, object]:
    return {
        "lambda_min": tightness_metrics.minimum,
        "lambda_p10": tightness_metrics.p10,
        "lambda_mean": tightness_metrics.mean,
        "hard_path_count": hard_path_count,
        "actual_tightness": tightness_metrics.level.value,
        "tight_upper": tightness_metrics.thresholds.tight_upper,
        "medium_upper": tightness_metrics.thresholds.medium_upper,
        "threshold_source": threshold_source,
    }


def _write_tightness_json(
    attempt_dir: Path,
    *,
    tightness_metrics: HardTightnessMetrics,
    hard_path_count: int,
    threshold_source: str,
) -> None:
    _atomic_write_json(
        attempt_dir / "tightness.json",
        _tightness_json_payload(
            tightness_metrics,
            hard_path_count=hard_path_count,
            threshold_source=threshold_source,
        ),
    )


def _write_workload_report(
    attempt_dir: Path,
    *,
    config: ExperimentWorkloadConfig,
    workload: ExperimentWorkload,
    simulation_horizon: int,
    path_entries: tuple[HardPathTightnessEntry, ...] | None = None,
    tightness_metrics: HardTightnessMetrics | None = None,
) -> None:
    lines = ["[CONFIG]"]
    for key, value in asdict(config).items():
        lines.append(f"{key}={value}")
    lines.extend(
        [
            "[TASK SET SUMMARY]",
            f"task_count={len(workload.task_set.tasks)}",
            f"hard_task_count={len(workload.task_set.hard_tasks())}",
            f"soft_task_count={len(workload.task_set.soft_tasks())}",
            f"simulation_horizon={simulation_horizon}",
            "[TASK DETAILS]",
        ]
    )
    for task in workload.task_set.tasks:
        target_loads = (
            workload.metadata.hard_per_task_loads
            if task.is_hard()
            else workload.metadata.soft_per_task_loads
        )
        actual_loads = (
            workload.metadata.hard_actual_task_loads
            if task.is_hard()
            else workload.metadata.soft_actual_task_loads
        )
        lines.extend(
            [
                f"task_id={task.task_id}",
                f"criticality={task.criticality.name}",
                f"period={task.period}",
                f"deadline={task.deadline}",
                f"phase={task.phase}",
                f"priority={task.priority}",
                f"max_active_jobs={task.max_active_jobs}",
                f"target_load={target_loads[task.task_id]:.10f}",
                f"actual_load={actual_loads[task.task_id]:.10f}",
                f"node_count={len(task.nodes)}",
                f"cpu_node_count={len(task.cpu_nodes())}",
                f"fpga_node_count={len(task.fpga_nodes())}",
            ]
        )
    lines.append("[NODE DETAILS]")
    for task in workload.task_set.tasks:
        for node_id in task.topological_order():
            node = task.nodes[node_id]
            lines.extend(
                [
                    f"task_id={task.task_id}",
                    f"node_id={node.node_id}",
                    f"node_type={node.node_type.name}",
                    f"execution_time={node.execution_time}",
                    f"reconfiguration_time={node.reconfiguration_time}",
                    f"occupancy_time={node.occupancy_time()}",
                    f"mapped_resource={node.mapped_resource}",
                    f"bitstream={node.bitstream}",
                    f"predecessors={sorted(node.predecessors)}",
                    f"successors={sorted(node.successors)}",
                ]
            )
    lines.extend(
        [
            "[TARGET AND ACTUAL LOADS]",
            f"hard_per_task_loads={workload.metadata.hard_per_task_loads}",
            f"soft_per_task_loads={workload.metadata.soft_per_task_loads}",
            f"hard_actual_task_loads={workload.metadata.hard_actual_task_loads}",
            f"soft_actual_task_loads={workload.metadata.soft_actual_task_loads}",
            f"hard_actual_set_load={workload.metadata.hard_actual_set_load:.10f}",
            f"soft_actual_set_load={workload.metadata.soft_actual_set_load:.10f}",
            "[RESOURCE LOADS]",
            f"cpu_resource_loads={workload.metadata.cpu_resource_loads}",
            f"rp_resource_loads={workload.metadata.rp_resource_loads}",
            f"rec_resource_load={workload.metadata.rec_resource_load:.10f}",
            f"soft_cpu_offered_load={workload.metadata.soft_cpu_offered_load:.10f}",
        ]
    )
    if path_entries is not None and tightness_metrics is not None:
        lines.append("[HARD PATH TIGHTNESS]")
        for entry in path_entries:
            lines.extend(
                [
                    f"task_id={entry.task_id}",
                    f"path_id={entry.path_id}",
                    f"deadline={entry.deadline}",
                    f"delta_base={entry.delta_base}",
                    f"normalized_delta_base={entry.normalized_delta_base:.10f}",
                ]
            )
        lines.extend(
            [
                f"lambda_min={tightness_metrics.minimum:.10f}",
                f"lambda_p10={tightness_metrics.p10:.10f}",
                f"lambda_mean={tightness_metrics.mean:.10f}",
                f"hard_path_count={len(path_entries)}",
                f"tightness_level={tightness_metrics.level.value}",
            ]
        )
    _write_text(attempt_dir / "workload_report.txt", "\n".join(lines) + "\n")


def _write_hard_rta_report(attempt_dir: Path, rta_result: HardRTAResult) -> None:
    lines = ["[HARD RTA]", f"fully_schedulable={str(rta_result.schedulable).lower()}"]
    for task_id, task_result in sorted(rta_result.task_results.items()):
        lines.append(f"[TASK] task_id={task_id}")
        lines.append(f"schedulable={str(task_result.schedulable).lower()}")
        lines.append(f"deadline={task_result.deadline}")
        lines.append(f"worst_response_time={task_result.worst_response_time}")
        for path_id, path_result in sorted(task_result.path_results.items()):
            lines.append(
                " ".join(
                    [
                        "[PATH]",
                        f"path_id={path_id}",
                        f"nodes={path_result.path}",
                        f"response_time={path_result.response_time}",
                        f"slack={path_result.slack}",
                        f"schedulable={str(path_result.schedulable).lower()}",
                    ]
                )
            )
    _write_text(attempt_dir / "hard_rta_report.txt", "\n".join(lines) + "\n")


def _write_method_metrics(method_dir: Path, metrics: SoftJobMetrics) -> None:
    _atomic_write_json(method_dir / "metrics.json", asdict(metrics))
    lines = [f"{key}={value}" for key, value in asdict(metrics).items()]
    _write_text(method_dir / "metrics.txt", "\n".join(lines) + "\n")


def _write_path_slack_history(method_dir: Path, history: list[PathSlackUpdateRecord]) -> None:
    csv_path = method_dir / "path_slack_history.csv"
    temp_path = csv_path.with_suffix(csv_path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "time",
                "task_id",
                "job_id",
                "path_id",
                "old_slack",
                "deducted_delay",
                "new_slack",
                "soft_task_id",
                "soft_node_id",
                "batch_size",
                "target_rp_id",
            ],
        )
        writer.writeheader()
        for record in history:
            writer.writerow(asdict(record))
    os.replace(temp_path, csv_path)


def _write_failure_snapshot(
    method_dir: Path,
    *,
    seed: int,
    soft_load_range: tuple[float, float],
    target_tightness: str,
    method_name: str,
    runtime_time: int,
    simulation_horizon: int,
    exception: Exception,
) -> None:
    payload: dict[str, object] = {
        "seed": seed,
        "soft_load_range": list(soft_load_range),
        "target_tightness": target_tightness,
        "method": method_name,
        "runtime_time": runtime_time,
        "simulation_horizon": simulation_horizon,
        "original_exception": repr(exception),
    }
    if isinstance(exception, HardPathSlackReplanError):
        diagnostics = exception.diagnostics
        payload["candidate"] = {
            "soft_task_id": diagnostics.soft_task_id,
            "soft_node_id": diagnostics.soft_node_id,
            "soft_batch_size": diagnostics.soft_batch_size,
            "target_rp_id": diagnostics.target_rp_id,
            "requires_reconfiguration": diagnostics.requires_reconfiguration,
            "configuration_time": diagnostics.configuration_time,
            "execution_time": diagnostics.execution_time,
            "occupancy_time": diagnostics.occupancy_time,
            "candidate_config_start": diagnostics.candidate_config_start,
            "candidate_config_end": diagnostics.candidate_config_end,
            "candidate_execution_end": diagnostics.candidate_execution_end,
        }
        payload["failing_hard_path"] = asdict(diagnostics)
        admission_diagnostic = getattr(exception, "admission_diagnostic", None)
        if admission_diagnostic is not None:
            payload["admission_diagnostic_available"] = True
            _atomic_write_json(method_dir / "admission_diagnostics.json", asdict(admission_diagnostic))
        else:
            payload["admission_diagnostic_available"] = False
    _atomic_write_json(method_dir / "failure_snapshot.json", payload)


def _write_completion_events(
    method_dir: Path,
    *,
    method_name: str,
    seed: int,
    simulation_horizon: int,
    event_lines: list[str],
    metrics: SoftJobMetrics,
) -> None:
    lines = [
        f"method={method_name}",
        f"seed={seed}",
        f"simulation_horizon={simulation_horizon}",
        *event_lines,
    ]
    lines.extend(f"{key}={value}" for key, value in asdict(metrics).items())
    _write_text(method_dir / "completion_events.txt", "\n".join(lines) + "\n")


def _write_comparison(attempt_dir: Path, result: AttemptExecutionResult) -> None:
    sw = result.static_window.metrics
    proposed = result.proposed.metrics
    lines = [
        f"attempt_number={result.attempt_id}",
        f"seed={result.seed}",
        f"soft_load_range={result.point.soft_load_range}",
        f"target_tightness={result.point.tightness_level.value}",
        f"actual_tightness={result.tightness_metrics.level.value}",
        f"simulation_horizon={result.simulation_horizon}",
        f"lambda_min={result.tightness_metrics.minimum:.10f}",
        f"lambda_p10={result.tightness_metrics.p10:.10f}",
        f"lambda_mean={result.tightness_metrics.mean:.10f}",
        "",
        "Static-Window:",
    ]
    lines.extend(f"{key}={value}" for key, value in asdict(sw).items())
    lines.append("")
    lines.append("Proposed:")
    lines.extend(f"{key}={value}" for key, value in asdict(proposed).items())
    _write_text(attempt_dir / "comparison.txt", "\n".join(lines) + "\n")


def _compute_summary_stats(values: list[float]) -> dict[str, float | int]:
    if not values:
        raise ValueError("_compute_summary_stats requires non-empty values.")
    sample_count = len(values)
    degrees_of_freedom = max(0, sample_count - 1)
    mean_value = statistics.mean(values)
    if sample_count == 1:
        sample_std = 0.0
        t_critical_95 = 0.0
        half_width = 0.0
    else:
        sample_std = statistics.stdev(values)
        t_critical_95 = float(student_t.ppf(0.975, degrees_of_freedom))
        standard_error = sample_std / math.sqrt(sample_count)
        half_width = t_critical_95 * standard_error
    return {
        "degrees_of_freedom": degrees_of_freedom,
        "t_critical_95": t_critical_95,
        "mean": mean_value,
        "sample_std": sample_std,
        "ci95_low": mean_value - half_width,
        "ci95_high": mean_value + half_width,
    }


def _attempt_valid_fieldnames() -> list[str]:
    return [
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
        "tight_upper",
        "medium_upper",
        "static_window_released",
        "static_window_completed",
        "static_window_dropped",
        "static_window_pending",
        "static_window_throughput",
        "static_window_completion_ratio",
        "static_window_drop_ratio",
        "static_window_pending_ratio",
        "static_window_mean_response_time",
        "static_window_median_response_time",
        "static_window_p95_response_time",
        "proposed_released",
        "proposed_completed",
        "proposed_dropped",
        "proposed_pending",
        "proposed_throughput",
        "proposed_completion_ratio",
        "proposed_drop_ratio",
        "proposed_pending_ratio",
        "proposed_mean_response_time",
        "proposed_median_response_time",
        "proposed_p95_response_time",
        "proposed_submitted_fpga_batches",
        "proposed_slack_enabled_batch_count",
        "proposed_slack_enabled_batch_ratio",
    ]


def _all_attempts_fieldnames() -> list[str]:
    return [
        "attempt_id",
        "seed",
        "soft_load_id",
        "target_tightness",
        "actual_tightness",
        "lambda_min",
        "lambda_p10",
        "lambda_mean",
        "generation_success",
        "hard_rta_schedulable",
        "tightness_match",
        "valid",
        "failure_reason",
    ]


def _append_unique_csv_row(path: Path, fieldnames: list[str], row: dict[str, object], *, key_field: str) -> None:
    existing: dict[str, dict[str, str]] = {}
    if path.exists():
        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            for current in reader:
                existing[current[key_field]] = current
    existing[str(row[key_field])] = {key: str(value) for key, value in row.items()}
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for key in sorted(existing, key=lambda value: int(value) if value.isdigit() else value):
            writer.writerow(existing[key])
    os.replace(temp_path, path)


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
    ):
        return False
    status_payload = _load_json(attempt_dir / "status.json")
    if status_payload.get("status") != "complete":
        return False
    workload_payload = _load_json(attempt_dir / "workload.json")
    dag_count = len(list(attempt_dir.glob("task_*_dag.png")))
    if dag_count != int(workload_payload["task_count"]):
        return False
    return _is_method_complete(attempt_dir / "static_window") and _is_method_complete(attempt_dir / "proposed")


def _mark_attempt_status(
    attempt_dir: Path,
    *,
    status: str,
    attempt_id: int,
    seed: int,
    extra: dict[str, object] | None = None,
) -> None:
    payload: dict[str, object] = {
        "status": status,
        "attempt_id": attempt_id,
        "seed": seed,
    }
    if extra is not None:
        payload.update(extra)
    _atomic_write_json(attempt_dir / "status.json", payload)


def _count_valid_attempts(point_dir: Path) -> int:
    return sum(1 for attempt_dir in point_dir.glob("attempt*") if attempt_dir.is_dir() and _attempt_is_complete(attempt_dir))


def _method_metrics_from_json(method_dir: Path) -> SoftJobMetrics:
    payload = _load_json(method_dir / "metrics.json")
    return SoftJobMetrics(**payload)


def _list_attempt_dirs(point_dir: Path) -> list[Path]:
    attempt_dirs = [
        path
        for path in point_dir.glob("attempt*")
        if path.is_dir() and path.name.replace("attempt", "").isdigit()
    ]
    return sorted(attempt_dirs, key=lambda path: int(path.name.replace("attempt", "")))


def _recoverable_attempt(point_dir: Path) -> tuple[int, int] | None:
    terminal_statuses = {
        "complete",
        "unschedulable",
        "invalid_generation",
        "tightness_mismatch",
        "theory_violation",
    }
    for attempt_dir in _list_attempt_dirs(point_dir):
        status_path = attempt_dir / "status.json"
        if not status_path.exists():
            continue
        payload = _load_json(status_path)
        status = payload.get("status")
        if status in terminal_statuses:
            continue
        attempt_id = int(payload["attempt_id"])
        seed = int(payload["seed"])
        return attempt_id, seed
    return None


def _load_complete_method_artifact(
    attempt_dir: Path,
    *,
    method_name: str,
    simulation_horizon: int,
) -> MethodRunArtifact | None:
    method_dir = attempt_dir / _method_dir_name(method_name)
    if not _is_method_complete(method_dir):
        return None
    return MethodRunArtifact(
        method_name=method_name,
        metrics=_method_metrics_from_json(method_dir),
        simulation_horizon=simulation_horizon,
    )


def _point_complete(point_dir: Path) -> bool:
    if _count_valid_attempts(point_dir) != VALID_SAMPLE_TARGET:
        return False
    valid_path = point_dir / "valid_results.csv"
    if not valid_path.exists():
        return False
    with valid_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    return len(rows) == VALID_SAMPLE_TARGET


def _write_point_status(point_dir: Path, payload: dict[str, object]) -> None:
    _atomic_write_json(point_dir / "point_status.json", payload)


def _log_attempt_start(
    *,
    point: Experiment1Point,
    attempt_id: int,
    seed: int,
    completed_valid_samples: int,
    target_valid_samples: int,
) -> None:
    print(
        "[Experiment1] "
        f"soft_load={point.soft_load_range} "
        f"tightness={point.tightness_level.value} "
        f"attempt={attempt_id} "
        f"seed={seed} "
        f"valid_progress={completed_valid_samples}/{target_valid_samples}",
        flush=True,
    )


def _load_formal_thresholds(
    *,
    pilot_dir: Path = PILOT_RESULTS_DIR,
    debug_use_default_thresholds: bool = False,
) -> tuple[HardTightnessThresholds, str]:
    frozen_path = pilot_dir / FROZEN_THRESHOLDS_FILENAME
    if frozen_path.exists():
        return read_frozen_tightness_thresholds(frozen_path), str(frozen_path)
    if debug_use_default_thresholds:
        return DEBUG_TIGHTNESS_THRESHOLDS, "DEBUG_TIGHTNESS_THRESHOLDS"
    raise PilotThresholdsMissingError(
        "Frozen tightness thresholds are missing. Run `python scripts/run_experiment1.py --pilot` first."
    )


def _write_theory_violation_snapshot(
    method_dir: Path,
    *,
    seed: int,
    method_name: str,
    runtime_time: int,
    exception: Exception,
    charge_ledger: dict[tuple[int, int], list[HardJobSoftDelayCharge]],
) -> None:
    from dataclasses import asdict

    summary: dict[str, object] = {
        "kind": type(exception).__name__,
        "method": method_name,
        "seed": seed,
        "runtime_time": runtime_time,
        "message": str(exception),
    }
    if isinstance(exception, AnalyticalAdmissionDeadlineViolation):
        summary["charge"] = asdict(exception.charge)
    elif isinstance(exception, ActualHardDeadlineMiss):
        summary["event"] = {
            "task_id": exception.event.task_id,
            "job_id": exception.event.job_id,
            "completion_time": exception.event.completion_time,
            "absolute_deadline": exception.event.absolute_deadline,
        }
        summary["charge_history"] = [asdict(c) for c in exception.charge_history]
    elif isinstance(exception, HardPathSlackReplanError):
        if exception.diagnostics is not None:
            summary["diagnostics"] = asdict(exception.diagnostics)
    _atomic_write_json(method_dir / "theory_violation_summary.json", summary)

    ledger_payload = {
        f"{t},{j}": [asdict(c) for c in charges]
        for (t, j), charges in sorted(charge_ledger.items())
    }
    _atomic_write_json(method_dir / "theory_violation_charge_ledger.json", ledger_payload)


def _run_single_method(
    *,
    method_name: str,
    attempt_dir: Path,
    seed: int,
    soft_load_range: tuple[float, float],
    target_tightness: str,
    task_set: TaskSet,
    hard_rta_result: HardRTAResult,
    platform: Platform,
    simulation_horizon: int,
    policy: SoftSchedulingPolicy,
    hard_safety_validation_mode: HardSafetyValidationMode = HardSafetyValidationMode.SAFE_RUNTIME_FALLBACK,
) -> MethodRunArtifact:
    method_dir = attempt_dir / _method_dir_name(method_name)
    method_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(
        method_dir / "method_status.json",
        {
            "status": "running",
            "method": method_name,
            "seed": seed,
            "simulation_horizon": simulation_horizon,
            "current_time": 0,
            "elapsed_wall_clock_time": 0.0,
        },
    )
    simulator = RuntimeSimulator(
        hard_tasks=[copy.deepcopy(task) for task in task_set.hard_tasks()],
        soft_tasks=[copy.deepcopy(task) for task in task_set.soft_tasks()],
        platform=platform,
        hard_rta_result=hard_rta_result,
        policy=policy,
        scheduling_method=SchedulingMethod(method_name),
        hard_safety_validation_mode=hard_safety_validation_mode,
    )
    simulator.initialize()
    collector = SoftJobMetricsCollector(measurement_start=0, measurement_end=simulation_horizon)
    event_lines: list[str] = []
    start_wall = time.perf_counter()
    try:
        while simulator.state is not None and simulator.state.time < simulation_horizon:
            step_result = simulator.step()
            collector.observe_step(step_result)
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
                        "method": method_name,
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
            method_name=method_name,
            seed=seed,
            simulation_horizon=simulation_horizon,
            event_lines=event_lines,
            metrics=metrics,
        )
        _atomic_write_json(
            method_dir / "method_status.json",
            {
                "status": "complete",
                "method": method_name,
                "seed": seed,
                "simulation_horizon": simulation_horizon,
                "current_time": simulation_horizon,
                "elapsed_wall_clock_time": time.perf_counter() - start_wall,
            },
        )
        return MethodRunArtifact(
            method_name=method_name,
            metrics=metrics,
            simulation_horizon=simulation_horizon,
        )
    except (AnalyticalAdmissionDeadlineViolation, ActualHardDeadlineMiss) as exc:
        current_time = 0 if simulator.state is None else simulator.state.time
        _write_theory_violation_snapshot(
            method_dir,
            seed=seed,
            method_name=method_name,
            runtime_time=current_time,
            exception=exc,
            charge_ledger=simulator.hard_job_soft_delay_charge_ledger,
        )
        _atomic_write_json(
            method_dir / "method_status.json",
            {
                "status": "theory_violation",
                "method": method_name,
                "seed": seed,
                "simulation_horizon": simulation_horizon,
                "current_time": current_time,
                "elapsed_wall_clock_time": time.perf_counter() - start_wall,
                "error": repr(exc),
            },
        )
        raise TheoryViolationError(
            f"Theory violation in {method_name} at time {current_time}: {exc}"
        ) from exc
    except HardPathSlackReplanError as exc:
        current_time = 0 if simulator.state is None else simulator.state.time
        if hard_safety_validation_mode is HardSafetyValidationMode.THEORY_FAIL_FAST:
            _write_theory_violation_snapshot(
                method_dir,
                seed=seed,
                method_name=method_name,
                runtime_time=current_time,
                exception=exc,
                charge_ledger=simulator.hard_job_soft_delay_charge_ledger,
            )
            _atomic_write_json(
                method_dir / "method_status.json",
                {
                    "status": "theory_violation",
                    "method": method_name,
                    "seed": seed,
                    "simulation_horizon": simulation_horizon,
                    "current_time": current_time,
                    "elapsed_wall_clock_time": time.perf_counter() - start_wall,
                    "error": repr(exc),
                },
            )
            raise TheoryViolationError(
                f"Theory violation in {method_name} at time {current_time}: {exc}"
            ) from exc
        _write_failure_snapshot(
            method_dir,
            seed=seed,
            soft_load_range=soft_load_range,
            target_tightness=target_tightness,
            method_name=method_name,
            runtime_time=current_time,
            simulation_horizon=simulation_horizon,
            exception=exc,
        )
        _write_path_slack_history(method_dir, simulator.path_slack_update_history)
        _atomic_write_json(
            method_dir / "method_status.json",
            {
                "status": "failed",
                "method": method_name,
                "seed": seed,
                "simulation_horizon": simulation_horizon,
                "current_time": current_time,
                "elapsed_wall_clock_time": time.perf_counter() - start_wall,
                "error": repr(exc),
            },
        )
        raise Experiment1MethodExecutionError(
            f"Experiment 1 method {method_name} failed at runtime time {current_time}."
        ) from exc
    except Exception as exc:
        current_time = 0 if simulator.state is None else simulator.state.time
        _write_failure_snapshot(
            method_dir,
            seed=seed,
            soft_load_range=soft_load_range,
            target_tightness=target_tightness,
            method_name=method_name,
            runtime_time=current_time,
            simulation_horizon=simulation_horizon,
            exception=exc,
        )
        _write_path_slack_history(method_dir, simulator.path_slack_update_history)
        _atomic_write_json(
            method_dir / "method_status.json",
            {
                "status": "failed",
                "method": method_name,
                "seed": seed,
                "simulation_horizon": simulation_horizon,
                "current_time": current_time,
                "elapsed_wall_clock_time": time.perf_counter() - start_wall,
                "error": repr(exc),
            },
        )
        raise Experiment1MethodExecutionError(
            f"Experiment 1 method {method_name} failed at runtime time {current_time}."
        ) from exc


def _record_all_attempt_row(
    point_dir: Path,
    *,
    attempt_id: int,
    seed: int,
    point: Experiment1Point,
    generation_success: bool,
    hard_rta_schedulable: bool,
    tightness_match: bool,
    valid: bool,
    failure_reason: str,
    tightness_metrics: HardTightnessMetrics | None,
) -> None:
    _append_unique_csv_row(
        point_dir / "all_attempts.csv",
        _all_attempts_fieldnames(),
        {
            "attempt_id": attempt_id,
            "seed": seed,
            "soft_load_id": point.soft_load_index,
            "target_tightness": point.tightness_level.value,
            "actual_tightness": "" if tightness_metrics is None else tightness_metrics.level.value,
            "lambda_min": "" if tightness_metrics is None else tightness_metrics.minimum,
            "lambda_p10": "" if tightness_metrics is None else tightness_metrics.p10,
            "lambda_mean": "" if tightness_metrics is None else tightness_metrics.mean,
            "generation_success": generation_success,
            "hard_rta_schedulable": hard_rta_schedulable,
            "tightness_match": tightness_match,
            "valid": valid,
            "failure_reason": failure_reason,
        },
        key_field="attempt_id",
    )


def _run_attempt(
    *,
    point: Experiment1Point,
    attempt_id: int,
    point_dir: Path,
    seed: int,
    platform: Platform,
    policy: SoftSchedulingPolicy,
    hard_priority_generate: str | None,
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
            "target_tightness": point.tightness_level.value,
            "hard_load_range": HARD_LOAD_RANGE,
        },
    )
    config = _build_config(soft_load_range=point.soft_load_range, seed=seed)
    try:
        workload = generate_experiment_mixed_task_set(
            config=config,
            platform=platform,
            hard_priority_generate=hard_priority_generate,
        )
    except Exception as exc:
        _mark_attempt_status(
            attempt_dir,
            status="invalid_generation",
            attempt_id=attempt_id,
            seed=seed,
            extra={"failure_reason": str(exc)},
        )
        _record_all_attempt_row(
            point_dir,
            attempt_id=attempt_id,
            seed=seed,
            point=point,
            generation_success=False,
            hard_rta_schedulable=False,
            tightness_match=False,
            valid=False,
            failure_reason=str(exc),
            tightness_metrics=None,
        )
        return False

    simulation_horizon = _compute_simulation_horizon(workload.task_set)
    _atomic_write_json(
        attempt_dir / "workload.json",
        {
            **_serialize_workload(workload, config=config, simulation_horizon=simulation_horizon),
            "workload_hash": _hash_payload(_serialize_workload(workload, config=config, simulation_horizon=simulation_horizon)),
        },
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
        _record_all_attempt_row(
            point_dir,
            attempt_id=attempt_id,
            seed=seed,
            point=point,
            generation_success=True,
            hard_rta_schedulable=False,
            tightness_match=False,
            valid=False,
            failure_reason="hard_rta_unschedulable",
            tightness_metrics=None,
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
        _record_all_attempt_row(
            point_dir,
            attempt_id=attempt_id,
            seed=seed,
            point=point,
            generation_success=True,
            hard_rta_schedulable=True,
            tightness_match=False,
            valid=False,
            failure_reason="tightness_mismatch",
            tightness_metrics=tightness_metrics,
        )
        return False

    try:
        static_window = _load_complete_method_artifact(
            attempt_dir,
            method_name=SchedulingMethod.STATIC_WINDOW.value,
            simulation_horizon=simulation_horizon,
        )
        if static_window is None:
            static_window = _run_single_method(
                method_name=SchedulingMethod.STATIC_WINDOW.value,
                attempt_dir=attempt_dir,
                seed=seed,
                soft_load_range=point.soft_load_range,
                target_tightness=point.tightness_level.value,
                task_set=workload.task_set,
                hard_rta_result=hard_rta_result,
                platform=platform,
                simulation_horizon=simulation_horizon,
                policy=policy,
            )
        proposed = _load_complete_method_artifact(
            attempt_dir,
            method_name=SchedulingMethod.PROPOSED.value,
            simulation_horizon=simulation_horizon,
        )
        if proposed is None:
            proposed = _run_single_method(
                method_name=SchedulingMethod.PROPOSED.value,
                attempt_dir=attempt_dir,
                seed=seed,
                soft_load_range=point.soft_load_range,
                target_tightness=point.tightness_level.value,
                task_set=workload.task_set,
                hard_rta_result=hard_rta_result,
                platform=platform,
                simulation_horizon=simulation_horizon,
                policy=policy,
                hard_safety_validation_mode=HardSafetyValidationMode.THEORY_FAIL_FAST,
            )
    except TheoryViolationError as exc:
        cause = exc.__cause__
        if isinstance(cause, AnalyticalAdmissionDeadlineViolation):
            c = cause.charge
            _detail = (
                f"AnalyticalAdmissionDeadlineViolation | t={c.current_time} | "
                f"hard job {c.hard_task_id}:{c.hard_job_id} | "
                f"new_finish={c.new_sink_finish} > deadline={c.absolute_deadline}"
            )
        elif isinstance(cause, ActualHardDeadlineMiss):
            ev = cause.event
            _detail = (
                f"ActualHardDeadlineMiss | "
                f"hard job {ev.task_id}:{ev.job_id} | "
                f"completion={ev.completion_time} > deadline={ev.absolute_deadline}"
            )
        elif isinstance(cause, HardPathSlackReplanError) and cause.diagnostics is not None:
            d = cause.diagnostics
            _detail = (
                f"HardPathSlackReplanError | t={d.current_time} | "
                f"hard job {d.hard_task_id}:{d.hard_job_id} path_id={d.path_id} | "
                f"delay={d.measured_delay} > slack={d.old_slack}"
            )
        else:
            _detail = str(exc)
        print(
            f"[theory_violation] {attempt_dir.name} seed={seed} | {_detail}",
            file=sys.stderr,
        )
        _mark_attempt_status(
            attempt_dir,
            status="theory_violation",
            attempt_id=attempt_id,
            seed=seed,
            extra={"failure_reason": repr(exc)},
        )
        _record_all_attempt_row(
            point_dir,
            attempt_id=attempt_id,
            seed=seed,
            point=point,
            generation_success=True,
            hard_rta_schedulable=True,
            tightness_match=True,
            valid=False,
            failure_reason="theory_violation",
            tightness_metrics=tightness_metrics,
        )
        return False
    except Exception as exc:
        _mark_attempt_status(
            attempt_dir,
            status="failed",
            attempt_id=attempt_id,
            seed=seed,
            extra={"failure_reason": repr(exc)},
        )
        _record_all_attempt_row(
            point_dir,
            attempt_id=attempt_id,
            seed=seed,
            point=point,
            generation_success=True,
            hard_rta_schedulable=True,
            tightness_match=True,
            valid=False,
            failure_reason=repr(exc),
            tightness_metrics=tightness_metrics,
        )
        raise

    result = AttemptExecutionResult(
        attempt_id=attempt_id,
        seed=seed,
        point=point,
        simulation_horizon=simulation_horizon,
        tightness_metrics=tightness_metrics,
        static_window=static_window,
        proposed=proposed,
    )
    _write_comparison(attempt_dir, result)
    _mark_attempt_status(
        attempt_dir,
        status="complete",
        attempt_id=attempt_id,
        seed=seed,
        extra={"simulation_horizon": simulation_horizon},
    )
    _record_all_attempt_row(
        point_dir,
        attempt_id=attempt_id,
        seed=seed,
        point=point,
        generation_success=True,
        hard_rta_schedulable=True,
        tightness_match=True,
        valid=True,
        failure_reason="",
        tightness_metrics=tightness_metrics,
    )
    valid_index = _count_valid_attempts(point_dir)
    _append_unique_csv_row(
        point_dir / "valid_results.csv",
        _attempt_valid_fieldnames(),
        {
            "workload_id": point.soft_load_index,
            "attempt_id": attempt_id,
            "valid_index": valid_index,
            "seed": seed,
            "soft_load_id": point.soft_load_index,
            "soft_load_min": point.soft_load_range[0],
            "soft_load_max": point.soft_load_range[1],
            "target_tightness": point.tightness_level.value,
            "actual_tightness": tightness_metrics.level.value,
            "lambda_min": tightness_metrics.minimum,
            "lambda_p10": tightness_metrics.p10,
            "lambda_mean": tightness_metrics.mean,
            "hard_path_count": len(path_entries),
            "tight_upper": thresholds.tight_upper,
            "medium_upper": thresholds.medium_upper,
            "static_window_released": static_window.metrics.released_soft_jobs,
            "static_window_completed": static_window.metrics.completed_soft_jobs,
            "static_window_dropped": static_window.metrics.dropped_soft_jobs,
            "static_window_pending": static_window.metrics.pending_soft_jobs,
            "static_window_throughput": static_window.metrics.soft_throughput,
            "static_window_completion_ratio": static_window.metrics.soft_job_completion_ratio,
            "static_window_drop_ratio": static_window.metrics.soft_job_drop_ratio,
            "static_window_pending_ratio": static_window.metrics.pending_soft_job_ratio,
            "static_window_mean_response_time": static_window.metrics.mean_soft_job_response_time,
            "static_window_median_response_time": static_window.metrics.median_soft_job_response_time,
            "static_window_p95_response_time": static_window.metrics.p95_soft_job_response_time,
            "proposed_released": proposed.metrics.released_soft_jobs,
            "proposed_completed": proposed.metrics.completed_soft_jobs,
            "proposed_dropped": proposed.metrics.dropped_soft_jobs,
            "proposed_pending": proposed.metrics.pending_soft_jobs,
            "proposed_throughput": proposed.metrics.soft_throughput,
            "proposed_completion_ratio": proposed.metrics.soft_job_completion_ratio,
            "proposed_drop_ratio": proposed.metrics.soft_job_drop_ratio,
            "proposed_pending_ratio": proposed.metrics.pending_soft_job_ratio,
            "proposed_mean_response_time": proposed.metrics.mean_soft_job_response_time,
            "proposed_median_response_time": proposed.metrics.median_soft_job_response_time,
            "proposed_p95_response_time": proposed.metrics.p95_soft_job_response_time,
            "proposed_submitted_fpga_batches": proposed.metrics.submitted_soft_fpga_batch_count,
            "proposed_slack_enabled_batch_count": proposed.metrics.slack_enabled_batch_count,
            "proposed_slack_enabled_batch_ratio": proposed.metrics.slack_enabled_batch_ratio,
        },
        key_field="attempt_id",
    )
    return True


def _aggregate_point_results(point: Experiment1Point, point_dir: Path) -> dict[str, object]:
    with (point_dir / "valid_results.csv").open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    metric_columns = [
        "static_window_throughput",
        "proposed_throughput",
        "static_window_completion_ratio",
        "proposed_completion_ratio",
        "static_window_drop_ratio",
        "proposed_drop_ratio",
        "static_window_mean_response_time",
        "proposed_mean_response_time",
        "proposed_slack_enabled_batch_ratio",
    ]
    summary = {
        "soft_load_range": point.soft_load_range,
        "tightness_level": point.tightness_level.value,
        "sample_count": len(rows),
        "metrics": {
            column: _compute_summary_stats([float(row[column]) for row in rows])
            for column in metric_columns
        },
    }
    _atomic_write_json(point_dir / "summary.json", summary)
    lines = [
        f"soft_load_range={point.soft_load_range}",
        f"tightness_level={point.tightness_level.value}",
        f"sample_count={len(rows)}",
    ]
    for column, stats in summary["metrics"].items():
        lines.append(
            f"{column}: mean={stats['mean']:.10f} std={stats['sample_std']:.10f} "
            f"ci95=[{stats['ci95_low']:.10f}, {stats['ci95_high']:.10f}]"
        )
    _write_text(point_dir / "summary.txt", "\n".join(lines) + "\n")
    return summary


def _aggregate_test_level_valid_results(test_dir: Path) -> dict[str, object]:
    merged_rows: list[dict[str, str]] = []
    point_summaries: list[dict[str, object]] = []
    for point in _iter_points():
        point_dir = _point_dir(test_dir, point)
        path = point_dir / "valid_results.csv"
        if not path.exists():
            continue
        with path.open("r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        for row in rows:
            merged = dict(row)
            merged["point_dir"] = str(point_dir.relative_to(test_dir))
            merged_rows.append(merged)
        point_summaries.append(
            {
                "point_dir": str(point_dir.relative_to(test_dir)),
                "soft_load_range": point.soft_load_range,
                "tightness_level": point.tightness_level.value,
                "valid_sample_count": len(rows),
            }
        )
    fieldnames = ["point_dir", *_attempt_valid_fieldnames()]
    csv_path = test_dir / "valid_results_all.csv"
    temp_path = csv_path.with_suffix(csv_path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in merged_rows:
            writer.writerow(row)
    os.replace(temp_path, csv_path)
    summary = {
        "test_dir": test_dir.name,
        "total_valid_samples": len(merged_rows),
        "points": point_summaries,
    }
    _atomic_write_json(test_dir / "valid_results_summary.json", summary)
    _write_text(
        test_dir / "valid_results_summary.txt",
        "\n".join(
            [
                f"test_dir={test_dir.name}",
                f"total_valid_samples={len(merged_rows)}",
                *[
                    f"{point_summary['point_dir']}: valid_sample_count={point_summary['valid_sample_count']}"
                    for point_summary in point_summaries
                ],
            ]
        )
        + "\n",
    )
    return summary


def _plot_metric_grid(
    test_dir: Path,
    *,
    summaries_by_point: dict[tuple[int, str], dict[str, object]],
    static_metric: str,
    proposed_metric: str,
    y_label: str,
    output_png: str,
) -> None:
    figure, axes = plt.subplots(1, 3, figsize=(13, 4), sharex=True)
    for axis, tightness_level in zip(
        axes,
        (
            HardTightnessLevel.TIGHT,
            HardTightnessLevel.MEDIUM,
            HardTightnessLevel.LOOSE,
        ),
        strict=True,
    ):
        x_positions = list(range(1, len(SOFT_LOAD_RANGES) + 1))
        tick_labels = [f"[{low:.1f},{high:.1f}]" for low, high in SOFT_LOAD_RANGES]
        sw_means: list[float] = []
        sw_errs: list[float] = []
        pr_means: list[float] = []
        pr_errs: list[float] = []
        for soft_index in range(1, len(SOFT_LOAD_RANGES) + 1):
            summary = summaries_by_point[(soft_index, tightness_level.value)]
            sw_stats = summary["metrics"][static_metric]
            pr_stats = summary["metrics"][proposed_metric]
            sw_means.append(sw_stats["mean"])
            sw_errs.append(sw_stats["ci95_high"] - sw_stats["mean"])
            pr_means.append(pr_stats["mean"])
            pr_errs.append(pr_stats["ci95_high"] - pr_stats["mean"])
        axis.errorbar(x_positions, sw_means, yerr=sw_errs, marker="o", linestyle="-", label="Static-Window")
        axis.errorbar(x_positions, pr_means, yerr=pr_errs, marker="s", linestyle="-", label="Proposed")
        axis.set_xticks(x_positions, tick_labels)
        axis.set_title(tightness_level.value.capitalize())
        axis.set_xlabel("Per-task soft offered-load range")
        axis.grid(True, linestyle="--", linewidth=0.5, alpha=0.5)
        axis.legend()
    axes[0].set_ylabel(y_label)
    figure.tight_layout()
    figure.savefig(test_dir / output_png, dpi=180, bbox_inches="tight")
    plt.close(figure)


def plot_experiment1_results(
    test_dir: Path,
    *,
    require_complete_data: bool = True,
) -> None:
    """Re-aggregate CSV results and redraw all final Experiment 1 figures."""

    summaries_by_point: dict[tuple[int, str], dict[str, object]] = {}
    for point in _iter_points():
        point_dir = _point_dir(test_dir, point)
        if require_complete_data and not _point_complete(point_dir):
            raise Experiment1DataIncompleteError(f"Incomplete experiment point: {point_dir}")
        if not (point_dir / "valid_results.csv").exists():
            continue
        summaries_by_point[(point.soft_load_index, point.tightness_level.value)] = _aggregate_point_results(point, point_dir)
    _aggregate_test_level_valid_results(test_dir)
    if require_complete_data and len(summaries_by_point) != len(_iter_points()):
        raise Experiment1DataIncompleteError("Not all 12 Experiment 1 points are complete.")

    _plot_metric_grid(
        test_dir,
        summaries_by_point=summaries_by_point,
        static_metric="static_window_throughput",
        proposed_metric="proposed_throughput",
        y_label="Soft throughput",
        output_png="soft_throughput_by_tightness.png",
    )
    _plot_metric_grid(
        test_dir,
        summaries_by_point=summaries_by_point,
        static_metric="static_window_completion_ratio",
        proposed_metric="proposed_completion_ratio",
        y_label="Soft job completion ratio",
        output_png="soft_completion_ratio_by_tightness.png",
    )
    _plot_metric_grid(
        test_dir,
        summaries_by_point=summaries_by_point,
        static_metric="static_window_drop_ratio",
        proposed_metric="proposed_drop_ratio",
        y_label="Soft job drop ratio",
        output_png="soft_drop_ratio_by_tightness.png",
    )
    _plot_metric_grid(
        test_dir,
        summaries_by_point=summaries_by_point,
        static_metric="static_window_mean_response_time",
        proposed_metric="proposed_mean_response_time",
        y_label="Mean soft job response time",
        output_png="soft_mean_response_time_by_tightness.png",
    )
    _plot_metric_grid(
        test_dir,
        summaries_by_point=summaries_by_point,
        static_metric="proposed_slack_enabled_batch_ratio",
        proposed_metric="proposed_slack_enabled_batch_ratio",
        y_label="Slack-enabled batch ratio",
        output_png="slack_enabled_batch_ratio.png",
    )

    figure, axes = plt.subplots(4, 3, figsize=(15, 14), sharex=True)
    metric_grid = [
        ("static_window_throughput", "proposed_throughput", "Soft throughput"),
        ("static_window_completion_ratio", "proposed_completion_ratio", "Completion ratio"),
        ("static_window_drop_ratio", "proposed_drop_ratio", "Drop ratio"),
        ("static_window_mean_response_time", "proposed_mean_response_time", "Mean response time"),
    ]
    tightness_levels = (
        HardTightnessLevel.TIGHT,
        HardTightnessLevel.MEDIUM,
        HardTightnessLevel.LOOSE,
    )
    for row_index, (sw_metric, pr_metric, ylabel) in enumerate(metric_grid):
        for col_index, tightness_level in enumerate(tightness_levels):
            axis = axes[row_index][col_index]
            x_positions = list(range(1, len(SOFT_LOAD_RANGES) + 1))
            tick_labels = [f"[{low:.1f},{high:.1f}]" for low, high in SOFT_LOAD_RANGES]
            sw_means = []
            sw_errs = []
            pr_means = []
            pr_errs = []
            for soft_index in range(1, len(SOFT_LOAD_RANGES) + 1):
                summary = summaries_by_point[(soft_index, tightness_level.value)]
                sw_stats = summary["metrics"][sw_metric]
                pr_stats = summary["metrics"][pr_metric]
                sw_means.append(sw_stats["mean"])
                sw_errs.append(sw_stats["ci95_high"] - sw_stats["mean"])
                pr_means.append(pr_stats["mean"])
                pr_errs.append(pr_stats["ci95_high"] - pr_stats["mean"])
            axis.errorbar(x_positions, sw_means, yerr=sw_errs, marker="o", linestyle="-", label="Static-Window")
            axis.errorbar(x_positions, pr_means, yerr=pr_errs, marker="s", linestyle="-", label="Proposed")
            axis.set_xticks(x_positions, tick_labels)
            axis.set_title(tightness_level.value.capitalize())
            axis.grid(True, linestyle="--", linewidth=0.5, alpha=0.5)
            if col_index == 0:
                axis.set_ylabel(ylabel)
            if row_index == len(metric_grid) - 1:
                axis.set_xlabel("Per-task soft offered-load range")
    handles, labels = axes[0][0].get_legend_handles_labels()
    figure.legend(handles, labels, loc="upper center", ncol=2)
    figure.tight_layout(rect=(0, 0, 1, 0.97))
    figure.savefig(test_dir / "experiment1_tightness_combined.png", dpi=180, bbox_inches="tight")
    figure.savefig(test_dir / "experiment1_tightness_combined.pdf", bbox_inches="tight")
    plt.close(figure)


def _scan_experiment_complete(test_dir: Path) -> bool:
    return all(_point_complete(_point_dir(test_dir, point)) for point in _iter_points())


def _pilot_distribution_fieldnames() -> list[str]:
    return [
        "sample_id",
        "attempt_id",
        "seed",
        "hard_rta_schedulable",
        "hard_task_count",
        "hard_path_count",
        "lambda_min",
        "lambda_p10",
        "lambda_mean",
    ]


def _plot_pilot_histogram(samples: list[PilotSample], output_path: Path) -> None:
    values = [sample.lambda_p10 for sample in samples]
    figure, axis = plt.subplots(figsize=(7, 4))
    axis.hist(values, bins=min(15, max(5, len(values) // 5)))
    axis.set_xlabel("lambda_p10")
    axis.set_ylabel("Count")
    axis.set_title("Pilot lambda_p10 histogram")
    figure.tight_layout()
    figure.savefig(output_path, dpi=180, bbox_inches="tight")
    plt.close(figure)


def _plot_pilot_ecdf(samples: list[PilotSample], output_path: Path) -> None:
    values = sorted(sample.lambda_p10 for sample in samples)
    figure, axis = plt.subplots(figsize=(7, 4))
    y_values = [(index + 1) / len(values) for index in range(len(values))]
    axis.step(values, y_values, where="post")
    axis.set_xlabel("lambda_p10")
    axis.set_ylabel("ECDF")
    axis.set_title("Pilot lambda_p10 ECDF")
    figure.tight_layout()
    figure.savefig(output_path, dpi=180, bbox_inches="tight")
    plt.close(figure)


def _pilot_series_summary(values: list[float]) -> dict[str, float]:
    return {
        "minimum": min(values),
        "maximum": max(values),
        "mean": statistics.mean(values),
        "sample_std": statistics.stdev(values) if len(values) > 1 else 0.0,
        "q10": nearest_rank_percentile(values, 0.10),
        "q25": nearest_rank_percentile(values, 0.25),
        "q33": nearest_rank_percentile(values, 0.33),
        "q50": nearest_rank_percentile(values, 0.50),
        "q67": nearest_rank_percentile(values, 0.67),
        "q75": nearest_rank_percentile(values, 0.75),
        "q90": nearest_rank_percentile(values, 0.90),
    }


def run_experiment1_pilot(pilot_dir: Path = PILOT_RESULTS_DIR) -> None:
    """Collect schedulable hard-set tightness samples and freeze formal thresholds."""

    _atomic_write_json(
        pilot_dir / "pilot_status.json",
        {
            "status": "running",
            "hard_load_range": HARD_LOAD_RANGE,
            "valid_target": PILOT_VALID_HARD_SET_TARGET,
            "max_attempts": PILOT_MAX_ATTEMPTS,
        },
    )
    platform = _build_platform()
    samples: list[PilotSample] = []
    total_attempts = 0
    for attempt_id in range(1, PILOT_MAX_ATTEMPTS + 1):
        total_attempts = attempt_id
        seed = BASE_SEED + attempt_id - 1
        try:
            workload = generate_experiment_mixed_task_set(
                config=_build_config(soft_load_range=PILOT_SOFT_LOAD_RANGE, seed=seed),
                platform=platform,
                hard_priority_generate=HARD_PRIORITY_GENERATE,
            )
        except Exception:
            continue
        hard_rta_result = analyze_hard_task_set(workload.task_set.hard_tasks())
        if not hard_rta_result.schedulable:
            continue
        path_entries = collect_hard_path_tightness_entries(
            hard_tasks=workload.task_set.hard_tasks(),
            hard_rta_result=hard_rta_result,
        )
        normalized = [entry.normalized_delta_base for entry in path_entries]
        samples.append(
            PilotSample(
                sample_id=len(samples) + 1,
                attempt_id=attempt_id,
                seed=seed,
                hard_task_count=len(workload.task_set.hard_tasks()),
                hard_path_count=len(path_entries),
                lambda_min=min(normalized),
                lambda_p10=nearest_rank_percentile(normalized, 0.10),
                lambda_mean=sum(normalized) / len(normalized),
            )
        )
        if len(samples) >= PILOT_VALID_HARD_SET_TARGET:
            break
    if len(samples) < PILOT_VALID_HARD_SET_TARGET:
        raise RuntimeError(
            f"Pilot collected only {len(samples)} schedulable samples within {PILOT_MAX_ATTEMPTS} attempts."
        )

    csv_path = pilot_dir / "tightness_distribution.csv"
    temp_path = csv_path.with_suffix(csv_path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=_pilot_distribution_fieldnames())
        writer.writeheader()
        for sample in samples:
            writer.writerow(
                {
                    "sample_id": sample.sample_id,
                    "attempt_id": sample.attempt_id,
                    "seed": sample.seed,
                    "hard_rta_schedulable": True,
                    "hard_task_count": sample.hard_task_count,
                    "hard_path_count": sample.hard_path_count,
                    "lambda_min": sample.lambda_min,
                    "lambda_p10": sample.lambda_p10,
                    "lambda_mean": sample.lambda_mean,
                }
            )
    os.replace(temp_path, csv_path)

    min_values = [sample.lambda_min for sample in samples]
    p10_values = [sample.lambda_p10 for sample in samples]
    mean_values = [sample.lambda_mean for sample in samples]
    summary_payload = {
        "pilot_valid_sample_count": len(samples),
        "total_attempts": total_attempts,
        "hard_rta_acceptance_rate": len(samples) / total_attempts,
        "lambda_min": _pilot_series_summary(min_values),
        "lambda_p10": _pilot_series_summary(p10_values),
        "lambda_mean": _pilot_series_summary(mean_values),
    }
    _atomic_write_json(pilot_dir / "tightness_summary.json", summary_payload)
    _write_text(
        pilot_dir / "tightness_quantiles.txt",
        "\n".join(
            [
                f"pilot_valid_sample_count={len(samples)}",
                f"total_attempts={total_attempts}",
                f"hard_rta_acceptance_rate={len(samples) / total_attempts:.10f}",
                *[
                    f"{key}={value:.10f}"
                    for key, value in summary_payload["lambda_p10"].items()
                ],
            ]
        )
        + "\n",
    )
    thresholds = HardTightnessThresholds(
        tight_upper=summary_payload["lambda_p10"]["q33"],
        medium_upper=summary_payload["lambda_p10"]["q67"],
    )
    write_frozen_tightness_thresholds(
        pilot_dir / FROZEN_THRESHOLDS_FILENAME,
        hard_load_range=HARD_LOAD_RANGE,
        pilot_valid_sample_count=len(samples),
        thresholds=thresholds,
    )
    _plot_pilot_histogram(samples, pilot_dir / "tightness_histogram.png")
    _plot_pilot_ecdf(samples, pilot_dir / "tightness_ecdf.png")
    _atomic_write_json(
        pilot_dir / "pilot_status.json",
        {
            "status": "complete",
            "pilot_valid_sample_count": len(samples),
            "total_attempts": total_attempts,
            "hard_rta_acceptance_rate": len(samples) / total_attempts,
        },
    )


def run_experiment1(
    test_dir: Path,
    *,
    plot_only: bool = False,
    pilot: bool = False,
    debug_use_default_thresholds: bool = False,
) -> None:
    """Run or redraw Experiment 1, or collect pilot thresholds."""

    if pilot:
        run_experiment1_pilot()
        return
    if plot_only:
        plot_experiment1_results(test_dir, require_complete_data=True)
        return
    if _scan_experiment_complete(test_dir):
        plot_experiment1_results(test_dir, require_complete_data=True)
        return

    thresholds, threshold_source = _load_formal_thresholds(
        pilot_dir=test_dir.parent / "pilot",
        debug_use_default_thresholds=debug_use_default_thresholds,
    )
    policy = build_default_experiment1_policy()
    platform = _build_platform()
    _atomic_write_json(
        test_dir / "test_status.json",
        {
            "status": "running",
            "hard_load_range": HARD_LOAD_RANGE,
            "soft_load_ranges": SOFT_LOAD_RANGES,
            "thresholds": asdict(thresholds),
            "threshold_source": threshold_source,
        },
    )

    for point in _iter_points():
        point_dir = _point_dir(test_dir, point)
        point_dir.mkdir(parents=True, exist_ok=True)
        _write_point_status(
            point_dir,
            {
                "status": "running",
                "soft_load_range": point.soft_load_range,
                "tightness_level": point.tightness_level.value,
                "target_valid_samples": VALID_SAMPLE_TARGET,
                "max_attempts": MAX_ATTEMPTS_PER_POINT,
            },
        )
        consecutive_unschedulable_attempts = 0
        attempt_counter = 0
        while _count_valid_attempts(point_dir) < VALID_SAMPLE_TARGET:
            recoverable = _recoverable_attempt(point_dir)
            if recoverable is None:
                attempt_counter += 1
                if attempt_counter > MAX_ATTEMPTS_PER_POINT:
                    _write_point_status(
                        point_dir,
                        {
                            "status": "insufficient_samples",
                            "soft_load_range": point.soft_load_range,
                            "tightness_level": point.tightness_level.value,
                            "valid_samples": _count_valid_attempts(point_dir),
                        },
                    )
                    break
                attempt_ids = [
                    int(path.name.replace("attempt", ""))
                    for path in point_dir.glob("attempt*")
                    if path.is_dir() and path.name.replace("attempt", "").isdigit()
                ]
                attempt_id = max(attempt_ids, default=0) + 1
                seed = BASE_SEED + (point.soft_load_index - 1) * 100_000 + attempt_id - 1
            else:
                attempt_id, seed = recoverable

            completed_valid_samples = _count_valid_attempts(point_dir)
            _log_attempt_start(
                point=point,
                attempt_id=attempt_id,
                seed=seed,
                completed_valid_samples=completed_valid_samples,
                target_valid_samples=VALID_SAMPLE_TARGET,
            )
            _run_attempt(
                point=point,
                attempt_id=attempt_id,
                point_dir=point_dir,
                seed=seed,
                platform=platform,
                policy=policy,
                hard_priority_generate=HARD_PRIORITY_GENERATE,
                thresholds=thresholds,
                threshold_source=threshold_source,
            )
            attempt_status = _load_json(point_dir / f"attempt{attempt_id}" / "status.json")["status"]
            if attempt_status == "unschedulable":
                consecutive_unschedulable_attempts += 1
                if consecutive_unschedulable_attempts > MAX_CONSECUTIVE_UNSCHEDULABLE_ATTEMPTS:
                    raise RuntimeError(
                        "Experiment 1 aborted because hard RTA produced too many consecutive unschedulable samples. "
                        f"point={point}, hard_load_range={HARD_LOAD_RANGE}."
                    )
            elif attempt_status == "complete":
                consecutive_unschedulable_attempts = 0
            else:
                consecutive_unschedulable_attempts = 0
        if _point_complete(point_dir):
            _write_point_status(
                point_dir,
                {
                    "status": "complete",
                    "soft_load_range": point.soft_load_range,
                    "tightness_level": point.tightness_level.value,
                    "valid_samples": _count_valid_attempts(point_dir),
                },
            )
        elif attempt_counter > MAX_ATTEMPTS_PER_POINT:
            continue

    if not _scan_experiment_complete(test_dir):
        _atomic_write_json(test_dir / "test_status.json", {"status": "incomplete"})
        return
    _atomic_write_json(test_dir / "test_status.json", {"status": "complete"})
    plot_experiment1_results(test_dir, require_complete_data=True)
