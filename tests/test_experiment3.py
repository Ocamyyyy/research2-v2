import csv

import pytest

from src.experiments import experiment3
from src.experiments.tightness import (
    HardTightnessLevel,
    HardTightnessMetrics,
    HardTightnessThresholds,
)
from src.hard_rta import HardRTAResult, PathAnalysisResult, TaskRTAResult
from src.model import Criticality, Node, NodeType, Task
from src.workload import ExperimentWorkload, ExperimentWorkloadMetadata, TaskSet


def _build_task_set() -> TaskSet:
    hard_node0 = Node(
        task_id=0,
        node_id=0,
        node_type=NodeType.CPU,
        execution_time=1,
        mapped_resource=0,
        successors={1},
    )
    hard_node1 = Node(
        task_id=0,
        node_id=1,
        node_type=NodeType.CPU,
        execution_time=1,
        mapped_resource=0,
        predecessors={0},
    )
    hard_task = Task(
        task_id=0,
        criticality=Criticality.HARD,
        period=10,
        deadline=10,
        phase=0,
        priority=0,
        nodes={0: hard_node0, 1: hard_node1},
    )
    hard_task.build_static_analysis()

    soft_node0 = Node(task_id=1, node_id=0, node_type=NodeType.CPU, execution_time=1, successors={1})
    soft_node1 = Node(
        task_id=1,
        node_id=1,
        node_type=NodeType.FPGA,
        execution_time=1,
        reconfiguration_time=1,
        bitstream="bs",
        mapped_resource=100,
        predecessors={0},
    )
    soft_task = Task(
        task_id=1,
        criticality=Criticality.SOFT,
        period=8,
        deadline=None,
        phase=0,
        priority=None,
        max_active_jobs=5,
        nodes={0: soft_node0, 1: soft_node1},
    )
    return TaskSet(tasks=[hard_task, soft_task])


def _build_workload(seed: int = 123) -> ExperimentWorkload:
    task_set = _build_task_set()
    metadata = ExperimentWorkloadMetadata(
        seed=seed,
        sampled_hard_task_count=1,
        sampled_soft_task_count=1,
        hard_per_task_loads={0: 0.15},
        soft_per_task_loads={1: 0.30},
        hard_bottleneck_work={0: 2.0},
        soft_bottleneck_work={1: 2.0},
        hard_total_work={0: 2},
        soft_total_work={1: 3},
        hard_critical_paths={0: 2},
        soft_critical_paths={1: 3},
        hard_actual_task_loads={0: 0.2},
        soft_actual_task_loads={1: 0.25},
        hard_actual_set_load=0.2,
        soft_actual_set_load=0.25,
        hard_aggregate_work_ratios={0: 0.2},
        soft_aggregate_work_ratios={1: 0.375},
        cpu_resource_loads={0: 0.2, 1: 0.0, 2: 0.0, 3: 0.0},
        rp_resource_loads={100: 0.25, 101: 0.0},
        rec_resource_load=0.125,
        baseline_node_times={(0, 0): 1, (0, 1): 1, (1, 0): 1, (1, 1): 1},
        soft_cpu_offered_load=0.125,
    )
    return ExperimentWorkload(task_set=task_set, metadata=metadata)


def _schedulable_rta() -> HardRTAResult:
    return HardRTAResult(
        schedulable=True,
        task_results={
            0: TaskRTAResult(
                task_id=0,
                deadline=10,
                path_results={
                    0: PathAnalysisResult(
                        task_id=0,
                        path_id=0,
                        path=(0, 1),
                        path_length=2.0,
                        hp_interference=0.0,
                        self_interference=0.0,
                        hp_rec_blocking=0.0,
                        self_rec_blocking=0.0,
                        lp_blocking=0.0,
                        response_time=2.0,
                        slack=8.0,
                        schedulable=True,
                    )
                },
                worst_response_time=2.0,
                schedulable=True,
                delta_base={0: 2.0},
            )
        },
    )


def test_experiment3_point_order_is_stable() -> None:
    assert [point.point_id for point in experiment3._ordered_points_for_output()] == [
        "medium__tight",
        "medium__medium",
        "medium__loose",
        "high__tight",
        "high__medium",
        "high__loose",
    ]


def test_experiment3_next_append_attempt_uses_stable_seed_offset(tmp_path) -> None:
    point = experiment3.Experiment3Point(
        point_id="medium__tight",
        soft_stress_label="medium",
        soft_load_range=(0.55, 0.70),
        tightness_level=HardTightnessLevel.TIGHT,
        seed_offset=123_000,
    )
    point_dir = tmp_path / point.point_id
    (point_dir / "attempt1").mkdir(parents=True)
    (point_dir / "attempt3").mkdir(parents=True)
    attempt_id, seed = experiment3._next_append_attempt(point_dir, point)
    assert attempt_id == 4
    assert seed == experiment3._seed_for_attempt(point, 4)


def test_experiment3_smoke_resume_rebuild_and_incremental_points(tmp_path, monkeypatch) -> None:
    point_one = experiment3.Experiment3Point(
        point_id="medium__tight",
        soft_stress_label="medium",
        soft_load_range=experiment3.SOFT_STRESS_LEVELS[0][1],
        tightness_level=HardTightnessLevel.TIGHT,
        seed_offset=100_000,
    )
    point_two = experiment3.Experiment3Point(
        point_id="high__tight",
        soft_stress_label="high",
        soft_load_range=experiment3.SOFT_STRESS_LEVELS[1][1],
        tightness_level=HardTightnessLevel.TIGHT,
        seed_offset=400_000,
    )
    monkeypatch.setattr(experiment3, "VALID_SAMPLE_TARGET", 1)
    monkeypatch.setattr(experiment3, "MAX_ATTEMPTS_PER_POINT", 200)
    monkeypatch.setattr(
        experiment3,
        "_compute_experiment3_simulation_horizon",
        lambda task_set: max(task.period for task in task_set.hard_tasks()),
    )
    monkeypatch.setattr(
        experiment3,
        "generate_experiment_mixed_task_set",
        lambda **kwargs: _build_workload(kwargs["config"].seed),
    )
    monkeypatch.setattr(experiment3, "analyze_hard_task_set", lambda tasks: _schedulable_rta())
    monkeypatch.setattr(
        experiment3,
        "compute_hard_tightness_metrics",
        lambda **kwargs: HardTightnessMetrics(
            normalized_path_slacks=(0.1,),
            minimum=0.1,
            p10=0.1,
            mean=0.1,
            level=HardTightnessLevel.TIGHT,
            thresholds=HardTightnessThresholds(tight_upper=0.2, medium_upper=0.4),
        ),
    )
    monkeypatch.setattr(experiment3, "EXPERIMENT3_POINTS", (point_one,))

    results_root = tmp_path / "results"
    experiment3.run_experiment3(
        results_root,
        test_name="smoke",
        debug_use_default_thresholds=True,
    )

    test_dir = results_root / "smoke"
    point_one_dir = test_dir / point_one.point_id
    assert (point_one_dir / "attempt1").exists()
    assert not (point_one_dir / "attempt2").exists()
    assert (test_dir / "hard_timing_safety_summary.csv").exists()
    assert (test_dir / "slack_utilization_under_hard_tightness.png").exists()
    assert (test_dir / "controlled_hard_delay_and_slack_enabled_admission.pdf").exists()
    assert not (test_dir / "soft_throughput.png").exists()

    with (test_dir / "valid_attempts.csv").open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["point_id"] == point_one.point_id
    assert rows[0]["workload_hash"]
    assert rows[0]["hard_workload_hash"]
    assert rows[0]["initial_rp_state_hash"]
    assert float(rows[0]["hard_only_submitted_soft_fpga_batch_count"]) == 0.0
    assert float(rows[0]["hard_only_slack_enabled_batch_ratio"]) == 0.0
    assert float(rows[0]["hard_only_maximum_hard_sink_finish_shift"]) == 0.0
    assert float(rows[0]["static_window_maximum_hard_sink_finish_shift"]) == 0.0
    assert float(rows[0]["proposed_theory_violation_count"]) == 0.0

    experiment3.run_experiment3(
        results_root,
        test_name="smoke",
        debug_use_default_thresholds=True,
    )
    assert (point_one_dir / "attempt1").exists()
    assert not (point_one_dir / "attempt2").exists()

    (point_one_dir / "valid_attempts.csv").unlink()
    experiment3.run_experiment3(
        results_root,
        test_name="smoke",
        plot_only=True,
        allow_incomplete_plots=False,
        debug_use_default_thresholds=True,
    )
    assert (point_one_dir / "valid_attempts.csv").exists()

    monkeypatch.setattr(experiment3, "EXPERIMENT3_POINTS", (point_one, point_two))
    with pytest.raises(experiment3.Experiment3DataIncompleteError):
        experiment3.run_experiment3(
            results_root,
            test_name="smoke",
            plot_only=True,
            allow_incomplete_plots=False,
            debug_use_default_thresholds=True,
        )
    experiment3.run_experiment3(
        results_root,
        test_name="smoke",
        plot_only=True,
        allow_incomplete_plots=True,
        debug_use_default_thresholds=True,
    )
    metadata = experiment3._load_json(test_dir / "summary_metadata.json")
    assert point_two.point_id in metadata["missing_points"]

    experiment3.run_experiment3(
        results_root,
        test_name="smoke",
        debug_use_default_thresholds=True,
        allow_incomplete_plots=True,
    )
    assert (test_dir / point_two.point_id / "attempt1").exists()
    with (test_dir / "valid_attempts.csv").open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert {row["point_id"] for row in rows} == {point_one.point_id, point_two.point_id}
