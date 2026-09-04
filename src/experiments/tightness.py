"""Hard timing-tightness helpers for Experiment 1 grouping and pilot analysis."""

from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path

from src.hard_rta import HardRTAResult
from src.metrics import nearest_rank_percentile
from src.model import Task


class HardTightnessLevel(Enum):
    """Enumerate formal hard timing-tightness groups."""

    TIGHT = "tight"
    MEDIUM = "medium"
    LOOSE = "loose"


@dataclass(slots=True, frozen=True)
class HardTightnessThresholds:
    """Store the frozen p10-based group boundaries."""

    tight_upper: float
    medium_upper: float


@dataclass(slots=True, frozen=True)
class HardTightnessMetrics:
    """Store the normalized hard-path slack distribution summary for one task set."""

    normalized_path_slacks: tuple[float, ...]
    minimum: float
    p10: float
    mean: float
    level: HardTightnessLevel
    thresholds: HardTightnessThresholds


@dataclass(slots=True, frozen=True)
class HardPathTightnessEntry:
    """Store one path-level normalized base slack record."""

    task_id: int
    path_id: int
    deadline: int
    delta_base: float
    normalized_delta_base: float


def classify_hard_tightness(
    p10: float,
    thresholds: HardTightnessThresholds,
) -> HardTightnessLevel:
    """Classify one p10 value into tight / medium / loose."""

    if p10 <= thresholds.tight_upper:
        return HardTightnessLevel.TIGHT
    if p10 <= thresholds.medium_upper:
        return HardTightnessLevel.MEDIUM
    return HardTightnessLevel.LOOSE


def collect_hard_path_tightness_entries(
    *,
    hard_tasks: list[Task],
    hard_rta_result: HardRTAResult,
) -> tuple[HardPathTightnessEntry, ...]:
    """Return all normalized hard-path base slacks for a fully schedulable hard set."""

    if not hard_rta_result.schedulable:
        raise ValueError("compute_hard_tightness_metrics requires a fully schedulable hard task set.")
    entries: list[HardPathTightnessEntry] = []
    for task in hard_tasks:
        if not task.is_hard():
            raise ValueError(f"Task {task.task_id} is not hard.")
        if task.deadline is None or task.deadline <= 0:
            raise ValueError(f"Hard task {task.task_id} must have a positive deadline.")
        task_result = hard_rta_result.task_results.get(task.task_id)
        if task_result is None or not task_result.schedulable:
            raise ValueError(f"Missing schedulable hard RTA result for task {task.task_id}.")
        for path_id in sorted(task_result.delta_base):
            delta_base = task_result.delta_base[path_id]
            if delta_base < 0:
                raise ValueError(
                    f"Hard task {task.task_id} path {path_id} has negative delta_base {delta_base}."
                )
            entries.append(
                HardPathTightnessEntry(
                    task_id=task.task_id,
                    path_id=path_id,
                    deadline=task.deadline,
                    delta_base=delta_base,
                    normalized_delta_base=delta_base / task.deadline,
                )
            )
    if not entries:
        raise ValueError("No hard paths were found for tightness computation.")
    return tuple(entries)


def compute_hard_tightness_metrics(
    *,
    hard_tasks: list[Task],
    hard_rta_result: HardRTAResult,
    thresholds: HardTightnessThresholds,
) -> HardTightnessMetrics:
    """Compute min / p10 / mean normalized path slack and classify the task set."""

    entries = collect_hard_path_tightness_entries(
        hard_tasks=hard_tasks,
        hard_rta_result=hard_rta_result,
    )
    normalized_path_slacks = tuple(entry.normalized_delta_base for entry in entries)
    minimum = min(normalized_path_slacks)
    p10 = nearest_rank_percentile(list(normalized_path_slacks), 0.10)
    mean = sum(normalized_path_slacks) / len(normalized_path_slacks)
    return HardTightnessMetrics(
        normalized_path_slacks=normalized_path_slacks,
        minimum=minimum,
        p10=p10,
        mean=mean,
        level=classify_hard_tightness(p10, thresholds),
        thresholds=thresholds,
    )


def atomic_write_json(path: Path, payload: object) -> None:
    """Write JSON atomically for pilot and frozen-threshold artifacts."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temp_path, path)


def write_frozen_tightness_thresholds(
    path: Path,
    *,
    hard_load_range: tuple[float, float],
    pilot_valid_sample_count: int,
    thresholds: HardTightnessThresholds,
) -> None:
    """Persist frozen formal thresholds derived from pilot lambda_p10 quantiles."""

    atomic_write_json(
        path,
        {
            "hard_load_range": list(hard_load_range),
            "pilot_valid_sample_count": pilot_valid_sample_count,
            "tight_upper": thresholds.tight_upper,
            "medium_upper": thresholds.medium_upper,
            "source": "lambda_p10 Q33/Q67",
            "frozen": True,
        },
    )


def read_frozen_tightness_thresholds(path: Path) -> HardTightnessThresholds:
    """Load frozen formal thresholds or raise clearly when missing or invalid."""

    payload = json.loads(path.read_text(encoding="utf-8"))
    if not payload.get("frozen", False):
        raise ValueError(f"Frozen tightness threshold file {path} is not marked frozen.")
    return HardTightnessThresholds(
        tight_upper=float(payload["tight_upper"]),
        medium_upper=float(payload["medium_upper"]),
    )
