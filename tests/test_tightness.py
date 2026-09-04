from pathlib import Path

import pytest

from src.experiments.tightness import (
    HardTightnessLevel,
    HardTightnessThresholds,
    classify_hard_tightness,
    collect_hard_path_tightness_entries,
    compute_hard_tightness_metrics,
    read_frozen_tightness_thresholds,
    write_frozen_tightness_thresholds,
)
from src.hard_rta import HardRTAResult, PathAnalysisResult, TaskRTAResult
from src.model import Criticality, Node, NodeType, Task


def _hard_task(task_id: int = 0, deadline: int = 20) -> Task:
    node0 = Node(task_id=task_id, node_id=0, node_type=NodeType.CPU, execution_time=2, successors={1}, mapped_resource=0)
    node1 = Node(task_id=task_id, node_id=1, node_type=NodeType.CPU, execution_time=2, predecessors={0}, mapped_resource=0)
    task = Task(
        task_id=task_id,
        criticality=Criticality.HARD,
        period=30,
        deadline=deadline,
        phase=0,
        priority=0,
        nodes={0: node0, 1: node1},
    )
    task.build_static_analysis()
    return task


def _schedulable_rta() -> HardRTAResult:
    return HardRTAResult(
        schedulable=True,
        task_results={
            0: TaskRTAResult(
                task_id=0,
                deadline=20,
                path_results={
                    0: PathAnalysisResult(
                        task_id=0,
                        path_id=0,
                        path=(0, 1),
                        path_length=4.0,
                        hp_interference=0.0,
                        self_interference=0.0,
                        hp_rec_blocking=0.0,
                        self_rec_blocking=0.0,
                        lp_blocking=0.0,
                        response_time=8.0,
                        slack=12.0,
                        schedulable=True,
                    ),
                    1: PathAnalysisResult(
                        task_id=0,
                        path_id=1,
                        path=(0,),
                        path_length=2.0,
                        hp_interference=0.0,
                        self_interference=0.0,
                        hp_rec_blocking=0.0,
                        self_rec_blocking=0.0,
                        lp_blocking=0.0,
                        response_time=5.0,
                        slack=15.0,
                        schedulable=True,
                    ),
                },
                worst_response_time=8.0,
                schedulable=True,
                delta_base={0: 4.0, 1: 10.0},
            )
        },
    )


def test_compute_hard_tightness_metrics_uses_normalized_path_slacks() -> None:
    thresholds = HardTightnessThresholds(tight_upper=0.25, medium_upper=0.50)
    metrics = compute_hard_tightness_metrics(
        hard_tasks=[_hard_task()],
        hard_rta_result=_schedulable_rta(),
        thresholds=thresholds,
    )
    assert metrics.normalized_path_slacks == (0.2, 0.5)
    assert metrics.minimum == 0.2
    assert metrics.p10 == 0.2
    assert metrics.mean == 0.35
    assert metrics.level is HardTightnessLevel.TIGHT


def test_collect_hard_path_tightness_entries_rejects_unschedulable_input() -> None:
    with pytest.raises(ValueError, match="fully schedulable"):
        collect_hard_path_tightness_entries(
            hard_tasks=[_hard_task()],
            hard_rta_result=HardRTAResult(schedulable=False, task_results={}),
        )


def test_classify_hard_tightness_respects_boundaries() -> None:
    thresholds = HardTightnessThresholds(tight_upper=0.25, medium_upper=0.50)
    assert classify_hard_tightness(0.25, thresholds) is HardTightnessLevel.TIGHT
    assert classify_hard_tightness(0.30, thresholds) is HardTightnessLevel.MEDIUM
    assert classify_hard_tightness(0.60, thresholds) is HardTightnessLevel.LOOSE


def test_frozen_threshold_json_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "frozen_tightness_thresholds.json"
    thresholds = HardTightnessThresholds(tight_upper=0.31, medium_upper=0.57)
    write_frozen_tightness_thresholds(
        path,
        hard_load_range=(0.1, 0.2),
        pilot_valid_sample_count=100,
        thresholds=thresholds,
    )
    loaded = read_frozen_tightness_thresholds(path)
    assert loaded == thresholds
