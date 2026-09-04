from __future__ import annotations

import csv
from pathlib import Path

import pytest
from scipy.stats import t as student_t

from src.experiments import experiment1
from src.experiments.tightness import HardTightnessLevel, HardTightnessThresholds
from src.hard_rta import HardRTAResult, PathAnalysisResult, TaskRTAResult
from src.metrics import SoftJobMetrics
from src.model import Criticality, Node, NodeType, Task
from src.workload import ExperimentWorkload, ExperimentWorkloadMetadata, TaskSet


def _build_task_set() -> TaskSet:
    hard_node0 = Node(task_id=0, node_id=0, node_type=NodeType.CPU, execution_time=1, mapped_resource=0, successors={1})
    hard_node1 = Node(task_id=0, node_id=1, node_type=NodeType.CPU, execution_time=1, mapped_resource=0, predecessors={0})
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


def _metrics(completed: int) -> SoftJobMetrics:
    return SoftJobMetrics(
        measurement_start=0,
        measurement_end=20,
        measurement_duration=20,
        released_soft_jobs=10,
        dropped_soft_jobs=1,
        completed_soft_jobs=completed,
        pending_soft_jobs=9 - completed,
        soft_throughput=completed / 20.0,
        soft_job_completion_ratio=completed / 10.0,
        soft_job_drop_ratio=0.1,
        pending_soft_job_ratio=(9 - completed) / 10.0,
        mean_soft_job_response_time=4.0,
        median_soft_job_response_time=4.0,
        p95_soft_job_response_time=6.0,
        submitted_soft_fpga_batch_count=3,
        slack_enabled_batch_count=2,
        slack_enabled_batch_ratio=2 / 3,
    )


def _point(soft_index: int = 1, tightness: HardTightnessLevel = HardTightnessLevel.TIGHT) -> experiment1.Experiment1Point:
    return experiment1.Experiment1Point(
        soft_load_index=soft_index,
        soft_load_range=experiment1.SOFT_LOAD_RANGES[soft_index - 1],
        tightness_level=tightness,
    )


def test_compute_summary_stats_uses_dynamic_student_t_for_five_samples() -> None:
    values = [1.0, 2.0, 3.0, 4.0, 5.0]
    stats = experiment1._compute_summary_stats(values)
    assert stats["degrees_of_freedom"] == 4
    assert stats["t_critical_95"] == pytest.approx(float(student_t.ppf(0.975, 4)), rel=1e-9)


def test_compute_summary_stats_uses_dynamic_student_t_for_thirty_samples() -> None:
    values = [float(index) for index in range(1, 31)]
    stats = experiment1._compute_summary_stats(values)
    assert stats["degrees_of_freedom"] == 29
    assert stats["t_critical_95"] == pytest.approx(float(student_t.ppf(0.975, 29)), rel=1e-9)


def test_compute_summary_stats_single_sample_has_zero_width_interval() -> None:
    stats = experiment1._compute_summary_stats([3.5])
    assert stats["degrees_of_freedom"] == 0
    assert stats["t_critical_95"] == 0.0
    assert stats["mean"] == 3.5
    assert stats["sample_std"] == 0.0
    assert stats["ci95_low"] == 3.5
    assert stats["ci95_high"] == 3.5


def test_run_attempt_tightness_mismatch_does_not_become_valid(tmp_path, monkeypatch) -> None:
    point = _point(tightness=HardTightnessLevel.MEDIUM)
    point_dir = tmp_path / "soft_load1" / "medium"
    monkeypatch.setattr(experiment1, "generate_experiment_mixed_task_set", lambda **kwargs: _build_workload())
    monkeypatch.setattr(experiment1, "analyze_hard_task_set", lambda tasks: _schedulable_rta())

    valid = experiment1._run_attempt(
        point=point,
        attempt_id=1,
        point_dir=point_dir,
        seed=123,
        platform=object(),  # type: ignore[arg-type]
        policy=experiment1.build_default_experiment1_policy(),
        hard_priority_generate=None,
        thresholds=HardTightnessThresholds(tight_upper=0.25, medium_upper=0.50),
        threshold_source="test",
    )
    assert valid is False
    status = experiment1._load_json(point_dir / "attempt1" / "status.json")
    assert status["status"] == "tightness_mismatch"
    with (point_dir / "all_attempts.csv").open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["valid"] == "False"
    assert rows[0]["tightness_match"] == "False"


def test_run_attempt_reuses_completed_method_and_only_reruns_missing_one(tmp_path, monkeypatch) -> None:
    point = _point()
    point_dir = tmp_path / "soft_load1" / "tight"
    attempt_dir = point_dir / "attempt1"
    static_dir = attempt_dir / "static_window"
    static_dir.mkdir(parents=True, exist_ok=True)
    experiment1._atomic_write_json(static_dir / "method_status.json", {"status": "complete"})
    experiment1._atomic_write_json(static_dir / "metrics.json", experiment1.asdict(_metrics(3)))

    monkeypatch.setattr(experiment1, "generate_experiment_mixed_task_set", lambda **kwargs: _build_workload())
    monkeypatch.setattr(experiment1, "analyze_hard_task_set", lambda tasks: _schedulable_rta())

    calls: list[str] = []

    def fake_run_single_method(**kwargs):
        method_name = kwargs["method_name"]
        calls.append(method_name)
        method_dir = kwargs["attempt_dir"] / method_name
        method_dir.mkdir(parents=True, exist_ok=True)
        metrics = _metrics(5 if method_name == "proposed" else 3)
        experiment1._atomic_write_json(method_dir / "method_status.json", {"status": "complete"})
        experiment1._atomic_write_json(method_dir / "metrics.json", experiment1.asdict(metrics))
        return experiment1.MethodRunArtifact(
            method_name=method_name,
            metrics=metrics,
            simulation_horizon=20,
        )

    monkeypatch.setattr(experiment1, "_run_single_method", fake_run_single_method)

    valid = experiment1._run_attempt(
        point=point,
        attempt_id=1,
        point_dir=point_dir,
        seed=123,
        platform=object(),  # type: ignore[arg-type]
        policy=experiment1.build_default_experiment1_policy(),
        hard_priority_generate=None,
        thresholds=HardTightnessThresholds(tight_upper=0.25, medium_upper=0.50),
        threshold_source="test",
    )
    assert valid is True
    assert calls == ["proposed"]
    assert (attempt_dir / "comparison.txt").exists()


def test_plot_experiment1_results_rebuilds_12_point_outputs(tmp_path, monkeypatch) -> None:
    test_dir = tmp_path / "test1"
    monkeypatch.setattr(experiment1, "VALID_SAMPLE_TARGET", 1)

    for point in experiment1._iter_points():
        point_dir = test_dir / f"soft_load{point.soft_load_index}" / point.tightness_level.value
        attempt_dir = point_dir / "attempt1"
        attempt_dir.mkdir(parents=True, exist_ok=True)
        experiment1._atomic_write_json(attempt_dir / "status.json", {"status": "complete"})
        experiment1._atomic_write_json(attempt_dir / "workload.json", {"task_count": 1})
        experiment1._atomic_write_json(
            attempt_dir / "tightness.json",
            {
                "lambda_min": 0.2,
                "lambda_p10": 0.2,
                "lambda_mean": 0.4,
                "actual_tightness": point.tightness_level.value,
                "tight_upper": 0.25,
                "medium_upper": 0.50,
                "threshold_source": "test",
                "hard_path_count": 1,
            },
        )
        (attempt_dir / "comparison.txt").write_text("ok\n", encoding="utf-8")
        (attempt_dir / "task_0_dag.png").write_bytes(b"png")
        for method_name in ("static_window", "proposed"):
            method_dir = attempt_dir / method_name
            method_dir.mkdir(parents=True, exist_ok=True)
            experiment1._atomic_write_json(method_dir / "method_status.json", {"status": "complete"})
            experiment1._atomic_write_json(method_dir / "metrics.json", experiment1.asdict(_metrics(4)))

        with (point_dir / "valid_results.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=experiment1._attempt_valid_fieldnames())
            writer.writeheader()
            writer.writerow(
                {
                    "workload_id": point.soft_load_index,
                    "attempt_id": 1,
                    "valid_index": 1,
                    "seed": 123,
                    "soft_load_id": point.soft_load_index,
                    "soft_load_min": point.soft_load_range[0],
                    "soft_load_max": point.soft_load_range[1],
                    "target_tightness": point.tightness_level.value,
                    "actual_tightness": point.tightness_level.value,
                    "lambda_min": 0.2,
                    "lambda_p10": 0.2,
                    "lambda_mean": 0.4,
                    "hard_path_count": 1,
                    "tight_upper": 0.25,
                    "medium_upper": 0.50,
                    "static_window_released": 10,
                    "static_window_completed": 4,
                    "static_window_dropped": 1,
                    "static_window_pending": 5,
                    "static_window_throughput": 0.2,
                    "static_window_completion_ratio": 0.4,
                    "static_window_drop_ratio": 0.1,
                    "static_window_pending_ratio": 0.5,
                    "static_window_mean_response_time": 4.0,
                    "static_window_median_response_time": 4.0,
                    "static_window_p95_response_time": 6.0,
                    "proposed_released": 10,
                    "proposed_completed": 5,
                    "proposed_dropped": 1,
                    "proposed_pending": 4,
                    "proposed_throughput": 0.25,
                    "proposed_completion_ratio": 0.5,
                    "proposed_drop_ratio": 0.1,
                    "proposed_pending_ratio": 0.4,
                    "proposed_mean_response_time": 4.0,
                    "proposed_median_response_time": 4.0,
                    "proposed_p95_response_time": 6.0,
                    "proposed_submitted_fpga_batches": 3,
                    "proposed_slack_enabled_batch_count": 2,
                    "proposed_slack_enabled_batch_ratio": 2 / 3,
                }
            )

    experiment1.plot_experiment1_results(test_dir, require_complete_data=True)
    assert (test_dir / "soft_throughput_by_tightness.png").exists()
    assert (test_dir / "soft_completion_ratio_by_tightness.png").exists()
    assert (test_dir / "soft_drop_ratio_by_tightness.png").exists()
    assert (test_dir / "soft_mean_response_time_by_tightness.png").exists()
    assert (test_dir / "slack_enabled_batch_ratio.png").exists()
    assert (test_dir / "experiment1_tightness_combined.png").exists()
    assert (test_dir / "experiment1_tightness_combined.pdf").exists()
    assert (test_dir / "valid_results_all.csv").exists()
    assert (test_dir / "valid_results_summary.json").exists()


def test_run_experiment1_plot_only_requires_complete_data(tmp_path) -> None:
    with pytest.raises(experiment1.Experiment1DataIncompleteError):
        experiment1.run_experiment1(tmp_path / "test1", plot_only=True)


def test_run_experiment1_requires_frozen_thresholds_without_debug(tmp_path) -> None:
    with pytest.raises(experiment1.PilotThresholdsMissingError):
        experiment1.run_experiment1(tmp_path / "test1")


def test_complete_data_skips_simulation_and_only_plots(tmp_path, monkeypatch) -> None:
    test_dir = tmp_path / "test1"
    called = {"plot": 0}
    monkeypatch.setattr(experiment1, "_scan_experiment_complete", lambda path: True)
    monkeypatch.setattr(
        experiment1,
        "plot_experiment1_results",
        lambda path, require_complete_data=True: called.__setitem__("plot", called["plot"] + 1),
    )
    monkeypatch.setattr(
        experiment1,
        "generate_experiment_mixed_task_set",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("should not generate workload")),
    )
    experiment1.run_experiment1(test_dir, debug_use_default_thresholds=True)
    assert called["plot"] == 1


def test_run_experiment1_pilot_writes_frozen_thresholds(tmp_path, monkeypatch) -> None:
    pilot_dir = tmp_path / "pilot"
    monkeypatch.setattr(experiment1, "PILOT_VALID_HARD_SET_TARGET", 2)
    monkeypatch.setattr(experiment1, "PILOT_MAX_ATTEMPTS", 5)
    monkeypatch.setattr(experiment1, "_build_platform", lambda: object())
    monkeypatch.setattr(experiment1, "generate_experiment_mixed_task_set", lambda **kwargs: _build_workload(kwargs["config"].seed))
    monkeypatch.setattr(experiment1, "analyze_hard_task_set", lambda tasks: _schedulable_rta())

    experiment1.run_experiment1_pilot(pilot_dir)

    assert (pilot_dir / "tightness_distribution.csv").exists()
    assert (pilot_dir / "tightness_summary.json").exists()
    assert (pilot_dir / "tightness_quantiles.txt").exists()
    assert (pilot_dir / "tightness_histogram.png").exists()
    assert (pilot_dir / "tightness_ecdf.png").exists()
    assert (pilot_dir / experiment1.FROZEN_THRESHOLDS_FILENAME).exists()
