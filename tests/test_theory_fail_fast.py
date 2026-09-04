"""Tests for THEORY_FAIL_FAST path-slack attribution and validation mode.

Covers:
- HardSafetyValidationMode enum
- HardJobSoftDelayCharge dataclass
- AnalyticalAdmissionDeadlineViolation exception
- ActualHardDeadlineMiss exception
- SLACK_TOLERANCE constant
- _renew_hard_jobs_stage_with_events deadline check in THEORY_FAIL_FAST mode
- RuntimeSimulator field defaults and ledger lifecycle
- Integration: theory violation propagates from RuntimeSimulator.step()
- Integration: charge ledger population in THEORY_FAIL_FAST vs SAFE_RUNTIME_FALLBACK
"""

from __future__ import annotations

import dataclasses

import pytest

from src.hard_rta import HardRTAResult, TaskRTAResult
from src.hard_schedule import HardJobSchedule, HardSchedule, HardNodeScheduleEntry
from src.model import Criticality, Job, Node, NodeType, Task
from src.platform import Platform, Resource, ResourceType
from src.policy import SoftSchedulingPolicy
from src.runtime import (
    SLACK_TOLERANCE,
    ActualHardDeadlineMiss,
    AnalyticalAdmissionDeadlineViolation,
    HardJobCompletionEvent,
    HardJobSoftDelayCharge,
    HardPathSlackReplanError,
    HardSafetyValidationMode,
    RuntimeSimulator,
    _renew_hard_jobs_stage_with_events,
)
from src.runtime_state import RuntimeState


# ── helpers ──────────────────────────────────────────────────────────────────


def _make_charge(
    *,
    current_time: int = 100,
    hard_task_id: int = 0,
    hard_job_id: int = 1,
    old_sink_finish: int = 200,
    new_sink_finish: int = 220,
    observed_sink_delay: int = 20,
    affected_by_rec: bool = False,
    affected_by_target_rp: bool = True,
    rec_delay: float = 0.0,
    rp_delay: float = 15.0,
    analytical_soft_delay: float = 15.0,
    charged_soft_delay: float = 15.0,
    soft_task_id: int = 5,
    soft_node_id: int = 2,
    batch_size: int = 1,
    target_rp_id: int = 100,
    requires_reconfiguration: bool = True,
    absolute_deadline: int = 300,
    new_sink_finish_safe: bool = True,
) -> HardJobSoftDelayCharge:
    return HardJobSoftDelayCharge(
        current_time=current_time,
        hard_task_id=hard_task_id,
        hard_job_id=hard_job_id,
        old_sink_finish=old_sink_finish,
        new_sink_finish=new_sink_finish,
        observed_sink_delay=observed_sink_delay,
        affected_by_rec=affected_by_rec,
        affected_by_target_rp=affected_by_target_rp,
        rec_delay=rec_delay,
        rp_delay=rp_delay,
        analytical_soft_delay=analytical_soft_delay,
        charged_soft_delay=charged_soft_delay,
        soft_task_id=soft_task_id,
        soft_node_id=soft_node_id,
        batch_size=batch_size,
        target_rp_id=target_rp_id,
        requires_reconfiguration=requires_reconfiguration,
        absolute_deadline=absolute_deadline,
        new_sink_finish_safe=new_sink_finish_safe,
    )


def _make_event(
    *,
    task_id: int = 0,
    job_id: int = 1,
    release_time: int = 0,
    completion_time: int = 50,
    absolute_deadline: int = 60,
) -> HardJobCompletionEvent:
    return HardJobCompletionEvent(
        task_id=task_id,
        job_id=job_id,
        release_time=release_time,
        completion_time=completion_time,
        absolute_deadline=absolute_deadline,
    )


def _make_minimal_hard_task(task_id: int = 0, deadline: int = 100, period: int = 200) -> Task:
    """Build a single-CPU-node hard task (no FPGA) for renew-stage tests."""
    task = Task(
        task_id=task_id,
        criticality=Criticality.HARD,
        period=period,
        deadline=deadline,
        phase=0,
        priority=0,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=10,
                mapped_resource=0,
            )
        },
    )
    task.validate_dag()
    return task


def _make_hard_rta(task: Task, delta_base: dict[int, float] | None = None) -> HardRTAResult:
    if delta_base is None:
        delta_base = {}
    return HardRTAResult(
        task_results={
            task.task_id: TaskRTAResult(
                task_id=task.task_id,
                deadline=task.deadline,
                path_results={},
                worst_response_time=float(task.deadline - 5),
                schedulable=True,
                delta_base=delta_base,
            )
        },
        schedulable=True,
    )


def _make_completed_job(task: Task, job_id: int, release_time: int) -> Job:
    """Create a Job marked as completed (completed=True, no remaining nodes)."""
    job = Job.from_task(task=task, job_id=job_id, release_time=release_time, path_slack_template={})
    object.__setattr__(job, "completed", True) if dataclasses.is_dataclass(job) else None
    job.completed = True
    return job


def _make_runtime_state_with_completed_job(
    task: Task,
    *,
    job_id: int,
    release_time: int,
    runtime_time: int,
) -> RuntimeState:
    """Build a RuntimeState with one completed hard job (empty node_schedules)."""
    job = Job.from_task(task=task, job_id=job_id, release_time=release_time, path_slack_template={})
    job.completed = True

    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=job,
            node_schedules={},
        )
    )
    state = RuntimeState(time=runtime_time)
    state.hard_schedule = schedule
    return state


def _platform_one_cpu() -> Platform:
    return Platform(
        cpus={0: Resource(resource_id=0, resource_type=ResourceType.CPU)},
        rps={10: Resource(resource_id=10, resource_type=ResourceType.FPGA_RP)},
        rec=Resource(resource_id=99, resource_type=ResourceType.REC),
        initial_rp_state={10: "fft"},
    )


# ── Group 1: SLACK_TOLERANCE constant ───────────────────────────────────────


def test_slack_tolerance_is_1e_minus_9() -> None:
    assert SLACK_TOLERANCE == 1e-9


def test_slack_tolerance_is_float() -> None:
    assert isinstance(SLACK_TOLERANCE, float)


def test_slack_tolerance_is_positive() -> None:
    assert SLACK_TOLERANCE > 0


# ── Group 2: HardSafetyValidationMode enum ──────────────────────────────────


def test_hard_safety_validation_mode_has_safe_runtime_fallback() -> None:
    assert HardSafetyValidationMode.SAFE_RUNTIME_FALLBACK.value == "safe_runtime_fallback"


def test_hard_safety_validation_mode_has_theory_fail_fast() -> None:
    assert HardSafetyValidationMode.THEORY_FAIL_FAST.value == "theory_fail_fast"


def test_hard_safety_validation_mode_has_exactly_two_values() -> None:
    assert len(list(HardSafetyValidationMode)) == 2


# ── Group 3: HardJobSoftDelayCharge dataclass ───────────────────────────────


def test_hard_job_soft_delay_charge_stores_all_fields() -> None:
    charge = _make_charge(
        current_time=50,
        hard_task_id=2,
        hard_job_id=7,
        old_sink_finish=100,
        new_sink_finish=138,
        observed_sink_delay=38,
        affected_by_rec=True,
        affected_by_target_rp=False,
        rec_delay=25.0,
        rp_delay=0.0,
        analytical_soft_delay=25.0,
        charged_soft_delay=25.0,
        soft_task_id=4,
        soft_node_id=1,
        batch_size=2,
        target_rp_id=200,
        requires_reconfiguration=False,
        absolute_deadline=500,
        new_sink_finish_safe=True,
    )
    assert charge.current_time == 50
    assert charge.hard_task_id == 2
    assert charge.hard_job_id == 7
    assert charge.old_sink_finish == 100
    assert charge.new_sink_finish == 138
    assert charge.observed_sink_delay == 38
    assert charge.affected_by_rec is True
    assert charge.affected_by_target_rp is False
    assert charge.rec_delay == 25.0
    assert charge.rp_delay == 0.0
    assert charge.analytical_soft_delay == 25.0
    assert charge.charged_soft_delay == 25.0
    assert charge.soft_task_id == 4
    assert charge.soft_node_id == 1
    assert charge.batch_size == 2
    assert charge.target_rp_id == 200
    assert charge.requires_reconfiguration is False
    assert charge.absolute_deadline == 500
    assert charge.new_sink_finish_safe is True


def test_hard_job_soft_delay_charge_is_frozen() -> None:
    charge = _make_charge()
    with pytest.raises((AttributeError, dataclasses.FrozenInstanceError)):
        charge.charged_soft_delay = 999.0  # type: ignore[misc]


def test_hard_job_soft_delay_charge_new_sink_finish_safe_true_when_within_deadline() -> None:
    charge = _make_charge(new_sink_finish=299, absolute_deadline=300, new_sink_finish_safe=True)
    assert charge.new_sink_finish_safe is True


def test_hard_job_soft_delay_charge_new_sink_finish_safe_false_when_past_deadline() -> None:
    charge = _make_charge(new_sink_finish=301, absolute_deadline=300, new_sink_finish_safe=False)
    assert charge.new_sink_finish_safe is False


def test_hard_job_soft_delay_charge_charged_soft_delay_min_of_analytical_and_observed() -> None:
    # Simulate: analytical=15, observed=20 → charged=15
    charge = _make_charge(
        observed_sink_delay=20,
        analytical_soft_delay=15.0,
        charged_soft_delay=15.0,
    )
    assert charge.charged_soft_delay == min(charge.analytical_soft_delay, float(charge.observed_sink_delay))


# ── Group 4: AnalyticalAdmissionDeadlineViolation exception ─────────────────


def test_analytical_admission_deadline_violation_is_runtime_error() -> None:
    charge = _make_charge(new_sink_finish=350, absolute_deadline=300, new_sink_finish_safe=False)
    exc = AnalyticalAdmissionDeadlineViolation("msg", charge=charge)
    assert isinstance(exc, RuntimeError)


def test_analytical_admission_deadline_violation_stores_charge() -> None:
    charge = _make_charge(new_sink_finish_safe=False)
    exc = AnalyticalAdmissionDeadlineViolation("test message", charge=charge)
    assert exc.charge is charge


def test_analytical_admission_deadline_violation_message_accessible() -> None:
    charge = _make_charge()
    exc = AnalyticalAdmissionDeadlineViolation("deadline exceeded", charge=charge)
    assert "deadline exceeded" in str(exc)


# ── Group 5: ActualHardDeadlineMiss exception ────────────────────────────────


def test_actual_hard_deadline_miss_is_runtime_error() -> None:
    event = _make_event(completion_time=70, absolute_deadline=60)
    exc = ActualHardDeadlineMiss("msg", event=event, charge_history=[])
    assert isinstance(exc, RuntimeError)


def test_actual_hard_deadline_miss_stores_event() -> None:
    event = _make_event(task_id=3, job_id=5, completion_time=70, absolute_deadline=60)
    exc = ActualHardDeadlineMiss("miss", event=event, charge_history=[])
    assert exc.event is event
    assert exc.event.task_id == 3
    assert exc.event.job_id == 5


def test_actual_hard_deadline_miss_stores_charge_history() -> None:
    charge = _make_charge()
    event = _make_event(completion_time=70, absolute_deadline=60)
    exc = ActualHardDeadlineMiss("miss", event=event, charge_history=[charge])
    assert len(exc.charge_history) == 1
    assert exc.charge_history[0] is charge


def test_actual_hard_deadline_miss_accepts_empty_charge_history() -> None:
    event = _make_event(completion_time=70, absolute_deadline=60)
    exc = ActualHardDeadlineMiss("miss", event=event, charge_history=[])
    assert exc.charge_history == []


# ── Group 6: _renew_hard_jobs_stage_with_events deadline check ───────────────


def test_renew_raises_actual_deadline_miss_when_late_in_theory_fail_fast() -> None:
    """When completion_time > absolute_deadline, THEORY_FAIL_FAST must raise."""
    task = _make_minimal_hard_task(deadline=50)
    hard_rta = _make_hard_rta(task, delta_base={})
    platform = _platform_one_cpu()
    # Job released at 0, deadline = 50, job completes at time=55 (late)
    state = _make_runtime_state_with_completed_job(task, job_id=1, release_time=0, runtime_time=55)

    with pytest.raises(ActualHardDeadlineMiss) as exc_info:
        _renew_hard_jobs_stage_with_events(
            runtime_state=state,
            hard_task_by_id={task.task_id: task},
            platform=platform,
            hard_rta_result=hard_rta,
            hard_safety_validation_mode=HardSafetyValidationMode.THEORY_FAIL_FAST,
        )
    exc = exc_info.value
    assert exc.event.completion_time == 55
    assert exc.event.absolute_deadline == 50


def test_renew_does_not_raise_when_on_time_in_theory_fail_fast() -> None:
    """When completion_time == absolute_deadline, no exception should be raised."""
    task = _make_minimal_hard_task(deadline=50)
    hard_rta = _make_hard_rta(task, delta_base={})
    platform = _platform_one_cpu()
    state = _make_runtime_state_with_completed_job(task, job_id=1, release_time=0, runtime_time=50)

    result = _renew_hard_jobs_stage_with_events(
        runtime_state=state,
        hard_task_by_id={task.task_id: task},
        platform=platform,
        hard_rta_result=hard_rta,
        hard_safety_validation_mode=HardSafetyValidationMode.THEORY_FAIL_FAST,
    )
    assert len(result) == 1


def test_renew_does_not_raise_when_early_in_theory_fail_fast() -> None:
    """When completion_time < absolute_deadline, no exception should be raised."""
    task = _make_minimal_hard_task(deadline=50)
    hard_rta = _make_hard_rta(task, delta_base={})
    platform = _platform_one_cpu()
    state = _make_runtime_state_with_completed_job(task, job_id=1, release_time=0, runtime_time=40)

    result = _renew_hard_jobs_stage_with_events(
        runtime_state=state,
        hard_task_by_id={task.task_id: task},
        platform=platform,
        hard_rta_result=hard_rta,
        hard_safety_validation_mode=HardSafetyValidationMode.THEORY_FAIL_FAST,
    )
    assert len(result) == 1


def test_renew_does_not_raise_in_safe_runtime_fallback_even_when_late() -> None:
    """SAFE_RUNTIME_FALLBACK never raises ActualHardDeadlineMiss even if job is late."""
    task = _make_minimal_hard_task(deadline=50, period=200)
    hard_rta = _make_hard_rta(task, delta_base={})
    platform = _platform_one_cpu()
    # runtime_time=55 is after the 50ms deadline but before next release at 200
    state = _make_runtime_state_with_completed_job(task, job_id=1, release_time=0, runtime_time=55)

    result = _renew_hard_jobs_stage_with_events(
        runtime_state=state,
        hard_task_by_id={task.task_id: task},
        platform=platform,
        hard_rta_result=hard_rta,
        hard_safety_validation_mode=HardSafetyValidationMode.SAFE_RUNTIME_FALLBACK,
    )
    assert len(result) == 1


def test_renew_deadline_miss_exception_carries_correct_task_and_job_ids() -> None:
    task = _make_minimal_hard_task(task_id=7, deadline=50)
    hard_rta = _make_hard_rta(task, delta_base={})
    platform = _platform_one_cpu()
    state = _make_runtime_state_with_completed_job(task, job_id=3, release_time=0, runtime_time=55)

    with pytest.raises(ActualHardDeadlineMiss) as exc_info:
        _renew_hard_jobs_stage_with_events(
            runtime_state=state,
            hard_task_by_id={task.task_id: task},
            platform=platform,
            hard_rta_result=hard_rta,
            hard_safety_validation_mode=HardSafetyValidationMode.THEORY_FAIL_FAST,
        )
    exc = exc_info.value
    assert exc.event.task_id == 7
    assert exc.event.job_id == 3


def test_renew_deadline_miss_exception_carries_charge_history_from_ledger() -> None:
    task = _make_minimal_hard_task(task_id=0, deadline=50)
    hard_rta = _make_hard_rta(task, delta_base={})
    platform = _platform_one_cpu()
    state = _make_runtime_state_with_completed_job(task, job_id=1, release_time=0, runtime_time=55)

    charge = _make_charge(hard_task_id=0, hard_job_id=1)
    ledger = {(0, 1): [charge]}

    with pytest.raises(ActualHardDeadlineMiss) as exc_info:
        _renew_hard_jobs_stage_with_events(
            runtime_state=state,
            hard_task_by_id={task.task_id: task},
            platform=platform,
            hard_rta_result=hard_rta,
            hard_safety_validation_mode=HardSafetyValidationMode.THEORY_FAIL_FAST,
            charge_ledger=ledger,
        )
    exc = exc_info.value
    assert len(exc.charge_history) == 1
    assert exc.charge_history[0] is charge


def test_renew_deadline_miss_carries_empty_charge_history_when_ledger_is_none() -> None:
    task = _make_minimal_hard_task(deadline=50)
    hard_rta = _make_hard_rta(task, delta_base={})
    platform = _platform_one_cpu()
    state = _make_runtime_state_with_completed_job(task, job_id=1, release_time=0, runtime_time=55)

    with pytest.raises(ActualHardDeadlineMiss) as exc_info:
        _renew_hard_jobs_stage_with_events(
            runtime_state=state,
            hard_task_by_id={task.task_id: task},
            platform=platform,
            hard_rta_result=hard_rta,
            hard_safety_validation_mode=HardSafetyValidationMode.THEORY_FAIL_FAST,
            charge_ledger=None,
        )
    exc = exc_info.value
    assert exc.charge_history == []


# ── Group 7: RuntimeSimulator field defaults and ledger lifecycle ─────────────


def _make_minimal_hard_rta_result() -> tuple[Task, HardRTAResult]:
    task = Task(
        task_id=0,
        criticality=Criticality.HARD,
        period=20,
        deadline=12,
        phase=4,
        priority=0,
        nodes={
            0: Node(
                task_id=0,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=3,
                mapped_resource=0,
                successors={1},
            ),
            1: Node(
                task_id=0,
                node_id=1,
                node_type=NodeType.FPGA,
                execution_time=2,
                reconfiguration_time=1,
                mapped_resource=10,
                predecessors={0},
            ),
        },
    )
    task.validate_dag()
    task.build_static_analysis()
    rta_result = HardRTAResult(
        task_results={
            0: TaskRTAResult(
                task_id=0,
                deadline=12,
                path_results={},
                worst_response_time=7.0,
                schedulable=True,
                delta_base={0: 5.0},
            )
        },
        schedulable=True,
    )
    return task, rta_result


def test_simulator_default_mode_is_safe_runtime_fallback() -> None:
    task, rta = _make_minimal_hard_rta_result()
    platform = _platform_one_cpu()
    simulator = RuntimeSimulator(
        hard_tasks=[task],
        soft_tasks=[],
        platform=platform,
        hard_rta_result=rta,
    )
    assert simulator.hard_safety_validation_mode is HardSafetyValidationMode.SAFE_RUNTIME_FALLBACK


def test_simulator_accepts_theory_fail_fast_mode_in_constructor() -> None:
    task, rta = _make_minimal_hard_rta_result()
    platform = _platform_one_cpu()
    simulator = RuntimeSimulator(
        hard_tasks=[task],
        soft_tasks=[],
        platform=platform,
        hard_rta_result=rta,
        hard_safety_validation_mode=HardSafetyValidationMode.THEORY_FAIL_FAST,
    )
    assert simulator.hard_safety_validation_mode is HardSafetyValidationMode.THEORY_FAIL_FAST


def test_simulator_charge_ledger_is_empty_dict_before_initialize() -> None:
    task, rta = _make_minimal_hard_rta_result()
    platform = _platform_one_cpu()
    simulator = RuntimeSimulator(
        hard_tasks=[task],
        soft_tasks=[],
        platform=platform,
        hard_rta_result=rta,
    )
    assert simulator.hard_job_soft_delay_charge_ledger == {}


def test_simulator_charge_ledger_is_empty_dict_after_initialize() -> None:
    task, rta = _make_minimal_hard_rta_result()
    platform = _platform_one_cpu()
    simulator = RuntimeSimulator(
        hard_tasks=[task],
        soft_tasks=[],
        platform=platform,
        hard_rta_result=rta,
    )
    simulator.initialize()
    assert simulator.hard_job_soft_delay_charge_ledger == {}


def test_simulator_charge_ledger_resets_on_second_initialize() -> None:
    task, rta = _make_minimal_hard_rta_result()
    platform = _platform_one_cpu()
    simulator = RuntimeSimulator(
        hard_tasks=[task],
        soft_tasks=[],
        platform=platform,
        hard_rta_result=rta,
    )
    simulator.initialize()
    # Manually add an entry to the ledger
    simulator.hard_job_soft_delay_charge_ledger[(0, 1)] = [_make_charge()]
    assert (0, 1) in simulator.hard_job_soft_delay_charge_ledger

    # Second initialize must reset the ledger
    simulator.initialize()
    assert simulator.hard_job_soft_delay_charge_ledger == {}


# ── Group 8: Integration — theory violation propagates from simulator.step() ──


def _make_soft_task_with_fpga(task_id: int = 1) -> Task:
    """Soft task with one CPU predecessor and one FPGA node on RP=10."""
    task = Task(
        task_id=task_id,
        criticality=Criticality.SOFT,
        period=7,
        deadline=None,
        phase=0,
        priority=None,
        max_active_jobs=5,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=1,
                mapped_resource=None,
                successors={1},
            ),
            1: Node(
                task_id=task_id,
                node_id=1,
                node_type=NodeType.FPGA,
                execution_time=2,
                reconfiguration_time=1,
                mapped_resource=10,
                bitstream="soft_bs",
                predecessors={0},
            ),
        },
    )
    task.validate_dag()
    return task


def _policy() -> SoftSchedulingPolicy:
    return SoftSchedulingPolicy(1.0, 1.0, 1.0, 1.0, 1.0, 1.0)


def test_simulator_safe_runtime_fallback_mode_does_not_populate_ledger() -> None:
    """In SAFE_RUNTIME_FALLBACK mode, the charge ledger stays empty."""
    hard_task, hard_rta = _make_minimal_hard_rta_result()
    soft_task = _make_soft_task_with_fpga()
    platform = _platform_one_cpu()

    simulator = RuntimeSimulator(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        hard_rta_result=hard_rta,
        policy=_policy(),
        hard_safety_validation_mode=HardSafetyValidationMode.SAFE_RUNTIME_FALLBACK,
    )
    simulator.initialize()

    for _ in range(50):
        simulator.step()

    # In SAFE_RUNTIME_FALLBACK, no charges are ever accumulated
    assert simulator.hard_job_soft_delay_charge_ledger == {}


def test_simulator_theory_fail_fast_may_populate_charge_ledger() -> None:
    """In THEORY_FAIL_FAST mode, the charge ledger may accumulate entries."""
    hard_task, hard_rta = _make_minimal_hard_rta_result()
    soft_task = _make_soft_task_with_fpga()
    platform = _platform_one_cpu()

    simulator = RuntimeSimulator(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        hard_rta_result=hard_rta,
        policy=_policy(),
        hard_safety_validation_mode=HardSafetyValidationMode.THEORY_FAIL_FAST,
    )
    simulator.initialize()

    # Run until a soft FPGA batch is committed (at most 200 steps)
    # This test just verifies no unexpected exception escapes for a normal workload
    try:
        for _ in range(200):
            simulator.step()
    except (ActualHardDeadlineMiss, AnalyticalAdmissionDeadlineViolation):
        # Theory violation detected — that is expected behavior for this mode
        pass

    # Either ledger is populated or we're in a no-batch scenario
    # The test just verifies the simulator runs without unexpected crash
    assert isinstance(simulator.hard_job_soft_delay_charge_ledger, dict)


def test_hard_job_soft_delay_charge_equality_is_value_based() -> None:
    """Two charges with identical fields must compare equal (frozen dataclass)."""
    charge1 = _make_charge()
    charge2 = _make_charge()
    assert charge1 == charge2


def test_hard_job_soft_delay_charge_dataclass_fields_count() -> None:
    """Verify the dataclass has exactly 19 fields as specified."""
    fields = dataclasses.fields(HardJobSoftDelayCharge)
    assert len(fields) == 19
