import csv
from dataclasses import asdict

import pytest

from src.experiments import experiment1, experiment2
from src.runtime import (
    HardJobCompletionEvent,
    RuntimeExecutionSnapshot,
    RuntimeState,
    RuntimeStepResult,
    SoftJobCompletionEvent,
    SoftJobReleaseEvent,
)
from src.soft_schedule import SoftFPGABatch, SoftNodeInstanceRef


def _empty_snapshot() -> RuntimeExecutionSnapshot:
    return RuntimeExecutionSnapshot(
        start=0,
        end=1,
        resource_executions={},
        rec_execution=None,
        active_batches={},
    )


def test_experiment2_metrics_collector_computes_new_efficiency_metrics() -> None:
    collector = experiment2.Experiment2MetricsCollector(measurement_start=0, measurement_end=10)
    state = RuntimeState()
    collector.observe_initial_state(state)
    batch = SoftFPGABatch(
        batch_id=1,
        task_id=2,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=True,
        instances=(
            SoftNodeInstanceRef(task_id=2, job_id=1, node_id=0),
            SoftNodeInstanceRef(task_id=2, job_id=2, node_id=0),
        ),
        submit_time=3,
        config_end_time=5,
        execution_end_time=9,
    )
    collector.observe_step(
        RuntimeStepResult(
            time=0,
            next_time=1,
            hard_renew_fired=False,
            soft_cpu_actions=(),
            soft_fpga_batch=None,
            submitted_fpga_batch=batch,
            submitted_fpga_instance_wait_times=(3, 4),
            execution_snapshot=_empty_snapshot(),
            soft_job_release_events=(
                SoftJobReleaseEvent(task_id=2, job_id=1, release_time=0, dropped=False),
                SoftJobReleaseEvent(task_id=2, job_id=2, release_time=0, dropped=False),
            ),
            soft_job_completion_events=(
                SoftJobCompletionEvent(task_id=2, job_id=1, release_time=0, completion_time=6),
                SoftJobCompletionEvent(task_id=2, job_id=2, release_time=0, completion_time=8),
            ),
            hard_job_completion_events=(
                HardJobCompletionEvent(
                    task_id=1,
                    job_id=1,
                    release_time=0,
                    completion_time=7,
                    absolute_deadline=9,
                ),
            ),
        ),
        state,
    )
    metrics = collector.finalize()
    assert metrics.submitted_soft_fpga_batch_count == 1
    assert metrics.submitted_soft_fpga_instance_count == 2
    assert metrics.total_soft_reconfiguration_time == 2
    assert metrics.reconfiguration_time_per_submitted_fpga_instance == 1.0
    assert metrics.mean_admitted_batch_size == 2.0
    assert metrics.mean_soft_fpga_queue_waiting_time == 3.5
    assert metrics.hard_deadline_miss_ratio == 0.0
    assert "slack_enabled_batch_ratio" not in asdict(metrics)


def test_experiment2_metrics_collector_new_reconfiguration_metric_ignores_completed_count() -> None:
    collector = experiment2.Experiment2MetricsCollector(measurement_start=0, measurement_end=10)
    collector.observe_initial_state(RuntimeState())
    batch_one = SoftFPGABatch(
        batch_id=1,
        task_id=2,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=True,
        instances=(
            SoftNodeInstanceRef(task_id=2, job_id=1, node_id=0),
            SoftNodeInstanceRef(task_id=2, job_id=2, node_id=0),
        ),
        submit_time=0,
        config_end_time=100,
        execution_end_time=200,
    )
    batch_two = SoftFPGABatch(
        batch_id=2,
        task_id=2,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=False,
        instances=(
            SoftNodeInstanceRef(task_id=2, job_id=3, node_id=0),
            SoftNodeInstanceRef(task_id=2, job_id=4, node_id=0),
            SoftNodeInstanceRef(task_id=2, job_id=5, node_id=0),
        ),
        submit_time=1,
        config_end_time=1,
        execution_end_time=9,
    )
    collector.observe_step(
        RuntimeStepResult(
            time=0,
            next_time=1,
            hard_renew_fired=False,
            soft_cpu_actions=(),
            soft_fpga_batch=None,
            submitted_fpga_batch=batch_one,
            submitted_fpga_instance_wait_times=(1, 2),
            execution_snapshot=_empty_snapshot(),
            soft_job_release_events=(),
            soft_job_completion_events=(),
            hard_job_completion_events=(),
        ),
        RuntimeState(),
    )
    collector.observe_step(
        RuntimeStepResult(
            time=1,
            next_time=2,
            hard_renew_fired=False,
            soft_cpu_actions=(),
            soft_fpga_batch=None,
            submitted_fpga_batch=batch_two,
            submitted_fpga_instance_wait_times=(0, 1, 2),
            execution_snapshot=_empty_snapshot(),
            soft_job_release_events=(),
            soft_job_completion_events=(
                SoftJobCompletionEvent(task_id=2, job_id=1, release_time=0, completion_time=4),
            ),
            hard_job_completion_events=(),
        ),
        RuntimeState(),
    )
    metrics = collector.finalize()
    assert metrics.completed_soft_jobs == 1
    assert metrics.total_soft_reconfiguration_time == 100
    assert metrics.submitted_soft_fpga_instance_count == 5
    assert metrics.reconfiguration_time_per_submitted_fpga_instance == 20.0


@pytest.mark.parametrize(
    ("configuration_time", "batch_size", "expected"),
    [
        (0, 0, 0.0),
        (100, 1, 100.0),
        (100, 4, 25.0),
    ],
)
def test_experiment2_metrics_collector_reconfiguration_metric_examples(
    configuration_time: int,
    batch_size: int,
    expected: float,
) -> None:
    collector = experiment2.Experiment2MetricsCollector(measurement_start=0, measurement_end=10)
    collector.observe_initial_state(RuntimeState())
    if batch_size > 0:
        batch = SoftFPGABatch(
            batch_id=1,
            task_id=2,
            node_id=0,
            target_rp_id=10,
            requires_reconfiguration=configuration_time > 0,
            instances=tuple(
                SoftNodeInstanceRef(task_id=2, job_id=index + 1, node_id=0)
                for index in range(batch_size)
            ),
            submit_time=0,
            config_end_time=configuration_time,
            execution_end_time=configuration_time + 1,
        )
        collector.observe_step(
            RuntimeStepResult(
                time=0,
                next_time=1,
                hard_renew_fired=False,
                soft_cpu_actions=(),
                soft_fpga_batch=None,
                submitted_fpga_batch=batch,
                submitted_fpga_instance_wait_times=tuple(0 for _ in range(batch_size)),
                execution_snapshot=_empty_snapshot(),
                soft_job_release_events=(),
                soft_job_completion_events=(),
                hard_job_completion_events=(),
            ),
            RuntimeState(),
        )
    metrics = collector.finalize()
    assert metrics.reconfiguration_time_per_submitted_fpga_instance == expected


def test_experiment2_metrics_collector_rejects_wait_count_batch_size_mismatch() -> None:
    collector = experiment2.Experiment2MetricsCollector(measurement_start=0, measurement_end=10)
    collector.observe_initial_state(RuntimeState())
    batch = SoftFPGABatch(
        batch_id=1,
        task_id=2,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=True,
        instances=(SoftNodeInstanceRef(task_id=2, job_id=1, node_id=0),),
        submit_time=0,
        config_end_time=1,
        execution_end_time=2,
    )
    with pytest.raises(ValueError, match="waiting-time count does not match batch size"):
        collector.observe_step(
            RuntimeStepResult(
                time=0,
                next_time=1,
                hard_renew_fired=False,
                soft_cpu_actions=(),
                soft_fpga_batch=None,
                submitted_fpga_batch=batch,
                submitted_fpga_instance_wait_times=(1, 2),
                execution_snapshot=_empty_snapshot(),
                soft_job_release_events=(),
                soft_job_completion_events=(),
                hard_job_completion_events=(),
            ),
            RuntimeState(),
        )


def test_experiment2_metrics_collector_rejects_negative_waiting_time() -> None:
    collector = experiment2.Experiment2MetricsCollector(measurement_start=0, measurement_end=10)
    collector.observe_initial_state(RuntimeState())
    batch = SoftFPGABatch(
        batch_id=1,
        task_id=2,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=True,
        instances=(SoftNodeInstanceRef(task_id=2, job_id=1, node_id=0),),
        submit_time=0,
        config_end_time=1,
        execution_end_time=2,
    )
    with pytest.raises(ValueError, match="must be non-negative"):
        collector.observe_step(
            RuntimeStepResult(
                time=0,
                next_time=1,
                hard_renew_fired=False,
                soft_cpu_actions=(),
                soft_fpga_batch=None,
                submitted_fpga_batch=batch,
                submitted_fpga_instance_wait_times=(-1,),
                execution_snapshot=_empty_snapshot(),
                soft_job_release_events=(),
                soft_job_completion_events=(),
                hard_job_completion_events=(),
            ),
            RuntimeState(),
        )


def test_experiment2_smoke_run_and_plot_only(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(experiment2, "VALID_SAMPLE_TARGET", 1)
    monkeypatch.setattr(experiment2, "MAX_ATTEMPTS_PER_POINT", 200)
    monkeypatch.setattr(
        experiment2,
        "_compute_simulation_horizon",
        lambda task_set: max(task.period for task in task_set.hard_tasks()),
    )
    test_dir = tmp_path / "experiment2"
    experiment2.run_experiment2(test_dir, debug_use_default_thresholds=True)
    experiment2.run_experiment2(test_dir, plot_only=True, debug_use_default_thresholds=True)

    valid_path = test_dir / "valid_attempts.csv"
    assert valid_path.exists()
    with valid_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 4
    for row in rows:
        assert row["workload_hash"]
        assert row["initial_rp_state_hash"]
        assert float(row["no_batch_safe_theory_violation_count"]) == 0.0
        assert float(row["greedy_max_batch_theory_violation_count"]) == 0.0
        assert float(row["proposed_theory_violation_count"]) == 0.0
        assert float(row["no_batch_safe_hard_deadline_miss_ratio"]) == 0.0
        assert float(row["greedy_max_batch_hard_deadline_miss_ratio"]) == 0.0
        assert float(row["proposed_hard_deadline_miss_ratio"]) == 0.0
        assert "no_batch_safe_reconfiguration_time_per_submitted_fpga_instance" in row
        assert "reconfiguration_time_per_completed_soft_job" not in row
        assert "slack_enabled_batch_ratio" not in row

    assert (test_dir / "figures" / "soft_throughput.png").exists()
    assert (test_dir / "figures" / "reconfiguration_time_per_submitted_fpga_instance.png").exists()
    with (test_dir / "summary.csv").open("r", encoding="utf-8", newline="") as handle:
        summary_rows = list(csv.DictReader(handle))
    assert all(int(row["sample_count"]) == 1 for row in summary_rows)
    assert all(int(row["degrees_of_freedom"]) == 0 for row in summary_rows)
    assert all(float(row["t_critical_95"]) == 0.0 for row in summary_rows)


def test_next_append_attempt_uses_next_numeric_attempt_id_and_seed(tmp_path) -> None:
    point = experiment2.Experiment2Point(
        soft_load_index=1,
        soft_load_range=experiment2.SOFT_LOAD_RANGES[0],
        target_tightness_label=experiment2.MAIN_TIGHTNESS_LEVEL.value,
        required_tightness_level=experiment2.MAIN_TIGHTNESS_LEVEL,
    )
    point_dir = tmp_path / "soft_load1" / "medium"
    (point_dir / "attempt1").mkdir(parents=True)
    (point_dir / "attempt3").mkdir(parents=True)
    attempt_id, seed = experiment2._next_append_attempt(point_dir, point)
    assert attempt_id == 4
    assert seed == experiment2._seed_for_attempt(point, 4)


def test_iter_points_supports_all_valid_mode() -> None:
    points = experiment2._iter_points(
        sensitivity=False,
        tightness_mode=experiment2.Experiment2TightnessMode.ALL_VALID,
        main_tightness_levels=(experiment2.MAIN_TIGHTNESS_LEVEL,),
    )
    assert len(points) == len(experiment2.SOFT_LOAD_RANGES)
    assert all(point.required_tightness_level is None for point in points)
    assert all(point.target_tightness_label == experiment2.ALL_VALID_TIGHTNESS_LABEL for point in points)


def test_iter_points_supports_multiple_separated_levels() -> None:
    points = experiment2._iter_points(
        sensitivity=False,
        tightness_mode=experiment2.Experiment2TightnessMode.SEPARATED,
        main_tightness_levels=(
            experiment2.HardTightnessLevel.TIGHT,
            experiment2.HardTightnessLevel.MEDIUM,
        ),
    )
    assert len(points) == len(experiment2.SOFT_LOAD_RANGES) * 2
    assert {point.target_tightness_label for point in points} == {"tight", "medium"}


def test_plot_results_separates_figures_by_tightness(tmp_path) -> None:
    test_dir = tmp_path / "experiment2"
    test_dir.mkdir()
    summary_rows: list[dict[str, object]] = []
    for tightness in ("tight", "medium"):
        for soft_load_id, (low, high) in enumerate(experiment2.SOFT_LOAD_RANGES, start=1):
            for method in experiment2.EXPERIMENT2_METHODS:
                for metric in experiment2.SUMMARY_METRICS:
                    mean = 0.5 if metric in {"soft_job_completion_ratio", "soft_job_drop_ratio"} else 1.0
                    ci95_low = -0.2 if metric in {"soft_job_completion_ratio", "soft_job_drop_ratio"} else 1.0
                    ci95_high = 1.2 if metric in {"soft_job_completion_ratio", "soft_job_drop_ratio"} else 1.0
                    summary_rows.append(
                        {
                            "soft_load_id": soft_load_id,
                            "soft_load_min": low,
                            "soft_load_max": high,
                            "tightness": tightness,
                            "sensitivity": False,
                            "method": method.value,
                            "metric": metric,
                            "sample_count": 1,
                            "mean": mean,
                            "sample_std": 0.0,
                            "ci95_low": ci95_low,
                            "ci95_high": ci95_high,
                        }
                    )
    for soft_load_id, (low, high) in enumerate(experiment2.SOFT_LOAD_RANGES, start=1):
        for method in experiment2.EXPERIMENT2_METHODS:
            for metric in experiment2.SUMMARY_METRICS:
                mean = 0.5 if metric in {"soft_job_completion_ratio", "soft_job_drop_ratio"} else 1.0
                ci95_low = -0.2 if metric in {"soft_job_completion_ratio", "soft_job_drop_ratio"} else 1.0
                ci95_high = 1.2 if metric in {"soft_job_completion_ratio", "soft_job_drop_ratio"} else 1.0
                summary_rows.append(
                    {
                        "soft_load_id": soft_load_id,
                        "soft_load_min": low,
                        "soft_load_max": high,
                        "tightness": "combined_tight_medium",
                        "sensitivity": False,
                        "method": method.value,
                        "metric": metric,
                        "sample_count": 2,
                        "mean": mean,
                        "sample_std": 0.0,
                        "ci95_low": ci95_low,
                        "ci95_high": ci95_high,
                    }
                )
    with (test_dir / "summary.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(summary_rows[0].keys()))
        writer.writeheader()
        writer.writerows(summary_rows)

    valid_fields = [
        "target_tightness",
        "no_batch_safe_hard_deadline_miss_ratio",
        "greedy_max_batch_hard_deadline_miss_ratio",
        "proposed_hard_deadline_miss_ratio",
        "no_batch_safe_theory_violation_count",
        "greedy_max_batch_theory_violation_count",
        "proposed_theory_violation_count",
        "no_batch_safe_minimum_residual_path_slack",
        "greedy_max_batch_minimum_residual_path_slack",
        "proposed_minimum_residual_path_slack",
    ]
    valid_rows = []
    for tightness in ("tight", "medium"):
        valid_rows.append(
            {
                "target_tightness": tightness,
                "no_batch_safe_hard_deadline_miss_ratio": "0.0",
                "greedy_max_batch_hard_deadline_miss_ratio": "0.0",
                "proposed_hard_deadline_miss_ratio": "0.0",
                "no_batch_safe_theory_violation_count": "0.0",
                "greedy_max_batch_theory_violation_count": "0.0",
                "proposed_theory_violation_count": "0.0",
                "no_batch_safe_minimum_residual_path_slack": "0.0",
                "greedy_max_batch_minimum_residual_path_slack": "0.0",
                "proposed_minimum_residual_path_slack": "0.0",
            }
        )
    with (test_dir / "valid_attempts.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=valid_fields)
        writer.writeheader()
        writer.writerows(valid_rows)

    experiment2.plot_experiment2_results(
        test_dir,
        tightness_mode=experiment2.Experiment2TightnessMode.SEPARATED,
        main_tightness_levels=(
            experiment2.HardTightnessLevel.TIGHT,
            experiment2.HardTightnessLevel.MEDIUM,
        ),
    )

    assert (test_dir / "figures" / "tight" / "soft_throughput.png").exists()
    assert (test_dir / "figures" / "medium" / "soft_throughput.png").exists()
    assert (test_dir / "figures" / "soft_throughput.png").exists()
    assert (test_dir / "figures" / "soft_throughput_by_tightness.png").exists()
    assert (test_dir / "figures" / "reconfiguration_time_per_submitted_fpga_instance.png").exists()


def test_experiment2_uses_shared_summary_helper() -> None:
    values = [1.0, 2.0, 4.0, 8.0, 16.0]
    assert experiment2._compute_summary_stats(values) == experiment1._compute_summary_stats(values)


def test_method_metrics_from_json_migrates_legacy_reconfiguration_metric(tmp_path) -> None:
    method_dir = tmp_path / "proposed"
    method_dir.mkdir()
    payload = asdict(_minimal_metrics())
    payload["total_soft_reconfiguration_time"] = 100
    payload["submitted_soft_fpga_instance_count"] = 4
    payload["reconfiguration_time_per_completed_soft_job"] = 50.0
    payload.pop("reconfiguration_time_per_submitted_fpga_instance")
    experiment2._atomic_write_json(method_dir / "metrics.json", payload)
    metrics = experiment2._method_metrics_from_json(method_dir)
    assert metrics.reconfiguration_time_per_submitted_fpga_instance == 25.0
    migrated_payload = experiment2._load_json(method_dir / "metrics.json")
    assert "reconfiguration_time_per_completed_soft_job" not in migrated_payload
    assert migrated_payload["reconfiguration_time_per_submitted_fpga_instance"] == 25.0


def test_point_complete_accepts_existing_results_above_target(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(experiment2, "VALID_SAMPLE_TARGET", 2)
    point_dir = tmp_path / "soft_load1" / "medium"
    point_dir.mkdir(parents=True)
    for attempt_id in (1, 2, 3):
        attempt_dir = point_dir / f"attempt{attempt_id}"
        attempt_dir.mkdir()
        experiment2._atomic_write_json(attempt_dir / "status.json", {"status": "complete"})
        experiment2._atomic_write_json(attempt_dir / "workload.json", {"task_count": 0})
        experiment2._atomic_write_json(attempt_dir / "tightness.json", {})
        experiment2._atomic_write_json(attempt_dir / "attempt_metadata.json", {})
        (attempt_dir / "comparison.txt").write_text("", encoding="utf-8")
        for method in experiment2.EXPERIMENT2_METHODS:
            method_dir = attempt_dir / method.value
            method_dir.mkdir()
            experiment2._atomic_write_json(method_dir / "method_status.json", {"status": "complete"})
            experiment2._atomic_write_json(method_dir / "metrics.json", asdict(_minimal_metrics()))
    with (point_dir / "valid_attempts.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=experiment2._attempt_valid_fieldnames())
        writer.writeheader()
        for attempt_id in (1, 2, 3):
            writer.writerow(_minimal_valid_row(attempt_id))
    assert experiment2._point_complete_experiment2(point_dir) is True


def _minimal_metrics() -> experiment2.Experiment2Metrics:
    return experiment2.Experiment2Metrics(
        measurement_start=0,
        measurement_end=1,
        measurement_duration=1,
        released_soft_jobs=0,
        dropped_soft_jobs=0,
        completed_soft_jobs=0,
        pending_soft_jobs=0,
        soft_throughput=0.0,
        soft_job_completion_ratio=0.0,
        soft_job_drop_ratio=0.0,
        mean_soft_job_response_time=0.0,
        median_soft_job_response_time=0.0,
        p95_soft_job_response_time=0.0,
        submitted_soft_fpga_batch_count=0,
        submitted_soft_fpga_instance_count=0,
        total_soft_reconfiguration_time=0,
        reconfiguration_time_per_submitted_fpga_instance=0.0,
        mean_admitted_batch_size=0.0,
        mean_soft_fpga_queue_waiting_time=0.0,
        completed_hard_jobs=0,
        missed_hard_jobs=0,
        hard_deadline_miss_ratio=0.0,
        minimum_residual_path_slack=0.0,
        theory_violation_count=0,
    )


def _minimal_valid_row(attempt_id: int) -> dict[str, object]:
    row: dict[str, object] = {
        "workload_id": f"1-{attempt_id}",
        "attempt_id": attempt_id,
        "valid_index": attempt_id,
        "seed": 100 + attempt_id,
        "soft_load_id": 1,
        "soft_load_min": 0.40,
        "soft_load_max": 0.55,
        "target_tightness": "medium",
        "actual_tightness": "medium",
        "lambda_min": 0.1,
        "lambda_p10": 0.2,
        "lambda_mean": 0.3,
        "hard_path_count": 1,
        "simulation_horizon": 10,
        "workload_hash": f"hash-{attempt_id}",
        "initial_rp_state_hash": "rp-hash",
    }
    for method in experiment2.EXPERIMENT2_METHODS:
        prefix = method.value
        for metric in (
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
        ):
            row[f"{prefix}_{metric}"] = 0.0
    return row
