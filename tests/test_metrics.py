from types import SimpleNamespace

import pytest

from src.metrics import (
    HardSafetyMetricsCollector,
    SoftJobMetricsCollector,
    nearest_rank_percentile,
)
from src.runtime import (
    HardJobCompletionEvent,
    HardJobSoftDelayCharge,
    RuntimeExecutionSnapshot,
    RuntimeStepResult,
    SoftJobCompletionEvent,
    SoftJobReleaseEvent,
)


def _step(
    *,
    release_events=(),
    completion_events=(),
    submitted=False,
    slack_enabled=False,
):
    return RuntimeStepResult(
        time=0,
        next_time=1,
        hard_renew_fired=False,
        soft_cpu_actions=(),
        soft_fpga_batch=None,
        submitted_fpga_batch=object() if submitted else None,  # type: ignore[arg-type]
        execution_snapshot=RuntimeExecutionSnapshot(
            start=0,
            end=1,
            resource_executions={},
            rec_execution=None,
            active_batches={},
        ),
        soft_job_release_events=tuple(release_events),
        soft_job_completion_events=tuple(completion_events),
        hard_job_completion_events=(
            HardJobCompletionEvent(
                task_id=0,
                job_id=1,
                release_time=0,
                completion_time=1,
                absolute_deadline=10,
            ),
        ),
        slack_enabled_batch_admitted=slack_enabled,
    )


def test_nearest_rank_percentile_uses_reproducible_rule() -> None:
    assert nearest_rank_percentile([1.0, 2.0, 3.0, 4.0], 0.10) == 1.0
    assert nearest_rank_percentile([1.0, 2.0, 3.0, 4.0], 0.50) == 2.0
    assert nearest_rank_percentile([1.0, 2.0, 3.0, 4.0], 0.95) == 4.0


def test_metrics_collector_counts_core_and_diagnostic_metrics() -> None:
    collector = SoftJobMetricsCollector(measurement_start=0, measurement_end=10)
    collector.observe_step(
        _step(
            release_events=(
                SoftJobReleaseEvent(task_id=1, job_id=1, release_time=0, dropped=False),
                SoftJobReleaseEvent(task_id=1, job_id=2, release_time=1, dropped=True),
                SoftJobReleaseEvent(task_id=1, job_id=3, release_time=2, dropped=False),
            ),
            completion_events=(
                SoftJobCompletionEvent(task_id=1, job_id=1, release_time=0, completion_time=3),
                SoftJobCompletionEvent(task_id=1, job_id=3, release_time=2, completion_time=7),
            ),
            submitted=True,
            slack_enabled=True,
        )
    )
    metrics = collector.finalize()
    assert metrics.released_soft_jobs == 3
    assert metrics.dropped_soft_jobs == 1
    assert metrics.completed_soft_jobs == 2
    assert metrics.pending_soft_jobs == 0
    assert metrics.soft_throughput == 0.2
    assert metrics.soft_job_completion_ratio == 2 / 3
    assert metrics.soft_job_drop_ratio == 1 / 3
    assert metrics.pending_soft_job_ratio == 0.0
    assert metrics.mean_soft_job_response_time == 4.0
    assert metrics.median_soft_job_response_time == 3
    assert metrics.p95_soft_job_response_time == 5
    assert metrics.submitted_soft_fpga_batch_count == 1
    assert metrics.slack_enabled_batch_count == 1
    assert metrics.slack_enabled_batch_ratio == 1.0


def test_metrics_collector_counts_unfinished_jobs_only_in_denominator() -> None:
    collector = SoftJobMetricsCollector(measurement_start=0, measurement_end=5)
    collector.observe_step(
        _step(
            release_events=(SoftJobReleaseEvent(task_id=1, job_id=1, release_time=0, dropped=False),),
        )
    )
    metrics = collector.finalize()
    assert metrics.released_soft_jobs == 1
    assert metrics.completed_soft_jobs == 0
    assert metrics.pending_soft_jobs == 1
    assert metrics.soft_job_completion_ratio == 0.0
    assert metrics.pending_soft_job_ratio == 1.0


def test_metrics_collector_no_release_does_not_divide_by_zero() -> None:
    collector = SoftJobMetricsCollector(measurement_start=0, measurement_end=10)
    metrics = collector.finalize()
    assert metrics.released_soft_jobs == 0
    assert metrics.soft_job_completion_ratio == 0.0
    assert metrics.soft_job_drop_ratio == 0.0
    assert metrics.pending_soft_job_ratio == 0.0
    assert metrics.mean_soft_job_response_time == 0.0


def test_metrics_collector_rejects_duplicate_events() -> None:
    collector = SoftJobMetricsCollector(measurement_start=0, measurement_end=10)
    release_event = SoftJobReleaseEvent(task_id=1, job_id=1, release_time=0, dropped=False)
    completion_event = SoftJobCompletionEvent(task_id=1, job_id=1, release_time=0, completion_time=2)
    collector.observe_step(_step(release_events=(release_event,), completion_events=(completion_event,)))

    try:
        collector.observe_step(_step(release_events=(release_event,)))
    except ValueError as exc:
        assert "Duplicate soft job release event" in str(exc)
    else:
        raise AssertionError("Expected duplicate release detection.")

    try:
        collector.observe_step(_step(completion_events=(completion_event,)))
    except ValueError as exc:
        assert "Duplicate soft job completion event" in str(exc)
    else:
        raise AssertionError("Expected duplicate completion detection.")


def _runtime_state_with_path_slacks(*path_specs: tuple[int, int, dict[int, float]]):
    jobs = {}
    for task_id, job_id, path_slack in path_specs:
        jobs[(task_id, job_id)] = SimpleNamespace(
            job=SimpleNamespace(task_id=task_id, job_id=job_id, path_slack=dict(path_slack))
        )
    return SimpleNamespace(hard_schedule=SimpleNamespace(jobs=jobs))


def test_hard_safety_metrics_collector_tracks_normalized_consumption() -> None:
    collector = HardSafetyMetricsCollector(
        measurement_start=0,
        measurement_end=10,
        base_path_slacks={(1, 0): 10.0},
    )
    collector.observe_initial_state(_runtime_state_with_path_slacks((1, 0, {0: 10.0})))
    collector.observe_step(_step(), _runtime_state_with_path_slacks((1, 0, {0: 7.0})))
    metrics = collector.finalize()
    assert metrics.minimum_residual_path_slack == 7.0
    assert metrics.maximum_normalized_path_slack_consumption == pytest.approx(0.3)


def test_hard_safety_metrics_collector_uses_global_max_across_jobs_and_paths() -> None:
    collector = HardSafetyMetricsCollector(
        measurement_start=0,
        measurement_end=10,
        base_path_slacks={(1, 0): 10.0, (1, 1): 20.0, (2, 0): 4.0},
    )
    collector.observe_initial_state(
        _runtime_state_with_path_slacks(
            (1, 0, {0: 10.0, 1: 20.0}),
            (2, 0, {0: 4.0}),
        )
    )
    collector.observe_step(
        _step(),
        _runtime_state_with_path_slacks(
            (1, 0, {0: 9.0, 1: 5.0}),
            (2, 1, {0: 1.0}),
        ),
    )
    metrics = collector.finalize()
    assert metrics.maximum_normalized_path_slack_consumption == pytest.approx(0.75)


def test_hard_safety_metrics_collector_accepts_zero_base_zero_residual() -> None:
    collector = HardSafetyMetricsCollector(
        measurement_start=0,
        measurement_end=10,
        base_path_slacks={(1, 0): 0.0},
    )
    collector.observe_initial_state(_runtime_state_with_path_slacks((1, 0, {0: 0.0})))
    metrics = collector.finalize()
    assert metrics.maximum_normalized_path_slack_consumption == 0.0


def test_hard_safety_metrics_collector_rejects_negative_residual_for_zero_base() -> None:
    collector = HardSafetyMetricsCollector(
        measurement_start=0,
        measurement_end=10,
        base_path_slacks={(1, 0): 0.0},
    )
    with pytest.raises(ValueError, match="zero-base hard path"):
        collector.observe_initial_state(_runtime_state_with_path_slacks((1, 0, {0: -1.0})))


def test_hard_safety_metrics_collector_rejects_consumption_above_one() -> None:
    collector = HardSafetyMetricsCollector(
        measurement_start=0,
        measurement_end=10,
        base_path_slacks={(1, 0): 10.0},
    )
    with pytest.raises(ValueError, match="became negative outside tolerance"):
        collector.observe_initial_state(_runtime_state_with_path_slacks((1, 0, {0: -0.5})))


def test_hard_safety_metrics_collector_tracks_maximum_sink_shift() -> None:
    collector = HardSafetyMetricsCollector(
        measurement_start=0,
        measurement_end=10,
        base_path_slacks={(1, 0): 1.0},
    )
    collector.observe_initial_state(_runtime_state_with_path_slacks((1, 0, {0: 1.0})))
    for shift in (0, 3, 2):
        collector.observe_delay_charge(
            HardJobSoftDelayCharge(
                current_time=1,
                hard_task_id=1,
                hard_job_id=1,
                old_sink_finish=0,
                new_sink_finish=shift,
                observed_sink_delay=shift,
                affected_by_rec=False,
                affected_by_target_rp=False,
                rec_delay=0.0,
                rp_delay=0.0,
                analytical_soft_delay=float(shift),
                charged_soft_delay=float(shift),
                soft_task_id=2,
                soft_node_id=0,
                batch_size=1,
                target_rp_id=100,
                requires_reconfiguration=False,
                absolute_deadline=10,
                new_sink_finish_safe=True,
            )
        )
    metrics = collector.finalize()
    assert metrics.maximum_hard_sink_finish_shift == 3.0


def test_hard_safety_metrics_collector_uses_half_open_measurement_window() -> None:
    collector = HardSafetyMetricsCollector(
        measurement_start=0,
        measurement_end=5,
        base_path_slacks={(1, 0): 1.0},
    )
    collector.observe_initial_state(_runtime_state_with_path_slacks((1, 0, {0: 1.0})))
    collector.observe_step(
        RuntimeStepResult(
            time=0,
            next_time=1,
            hard_renew_fired=False,
            soft_cpu_actions=(),
            soft_fpga_batch=None,
            submitted_fpga_batch=None,
            execution_snapshot=RuntimeExecutionSnapshot(
                start=0,
                end=1,
                resource_executions={},
                rec_execution=None,
                active_batches={},
            ),
        ),
        _runtime_state_with_path_slacks((1, 0, {0: 1.0})),
    )
    collector.observe_step(
        RuntimeStepResult(
            time=4,
            next_time=5,
            hard_renew_fired=False,
            soft_cpu_actions=(),
            soft_fpga_batch=None,
            submitted_fpga_batch=None,
            execution_snapshot=RuntimeExecutionSnapshot(
                start=4,
                end=5,
                resource_executions={},
                rec_execution=None,
                active_batches={},
            ),
            hard_job_completion_events=(
                HardJobCompletionEvent(
                    task_id=1,
                    job_id=1,
                    release_time=0,
                    completion_time=5,
                    absolute_deadline=10,
                ),
            ),
        ),
        _runtime_state_with_path_slacks((1, 1, {0: 1.0})),
    )
    metrics = collector.finalize()
    assert metrics.completed_hard_jobs == 0


def test_hard_safety_metrics_collector_rejects_duplicate_completion_events() -> None:
    collector = HardSafetyMetricsCollector(
        measurement_start=0,
        measurement_end=10,
        base_path_slacks={(1, 0): 1.0},
    )
    collector.observe_initial_state(_runtime_state_with_path_slacks((1, 0, {0: 1.0})))
    event = HardJobCompletionEvent(
        task_id=1,
        job_id=1,
        release_time=0,
        completion_time=1,
        absolute_deadline=10,
    )
    collector.observe_step(
        _step(completion_events=()),
        _runtime_state_with_path_slacks((1, 1, {0: 1.0})),
    )
    collector.observe_step(
        RuntimeStepResult(
            time=0,
            next_time=1,
            hard_renew_fired=False,
            soft_cpu_actions=(),
            soft_fpga_batch=None,
            submitted_fpga_batch=None,
            execution_snapshot=RuntimeExecutionSnapshot(
                start=0,
                end=1,
                resource_executions={},
                rec_execution=None,
                active_batches={},
            ),
            hard_job_completion_events=(event,),
        ),
        _runtime_state_with_path_slacks((1, 2, {0: 1.0})),
    )
    with pytest.raises(ValueError, match="Duplicate hard job completion event"):
        collector.observe_step(
            RuntimeStepResult(
                time=1,
                next_time=2,
                hard_renew_fired=False,
                soft_cpu_actions=(),
                soft_fpga_batch=None,
                submitted_fpga_batch=None,
                execution_snapshot=RuntimeExecutionSnapshot(
                    start=1,
                    end=2,
                    resource_executions={},
                    rec_execution=None,
                    active_batches={},
                ),
                hard_job_completion_events=(event,),
            ),
            _runtime_state_with_path_slacks((1, 3, {0: 1.0})),
        )


def test_hard_safety_metrics_collector_defaults_sink_shift_to_zero_without_charges() -> None:
    collector = HardSafetyMetricsCollector(
        measurement_start=0,
        measurement_end=10,
        base_path_slacks={(1, 0): 1.0},
    )
    collector.observe_initial_state(_runtime_state_with_path_slacks((1, 0, {0: 1.0})))
    metrics = collector.finalize()
    assert metrics.maximum_hard_sink_finish_shift == 0.0
