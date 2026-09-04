"""Tests for soft CPU commit and soft FPGA batch commit/replan helpers."""

from __future__ import annotations

import pytest

from src.hard_rta import HardRTAResult, TaskRTAResult
from src.hard_schedule import CPUExecutionInterval, HardJobSchedule, HardNodeScheduleEntry, HardSchedule
from src.model import Criticality, Job, Node, NodeType, Task
from src.platform import Platform, Resource, ResourceType
from src.runtime import (
    HardSafetyValidationMode,
    _apply_selected_soft_cpu_actions,
    _commit_soft_fpga_batch_and_replan_hard_schedule,
    _replan_hard_schedule_after_soft_fpga_submission,
    initialize_runtime,
    soft_job_arrival_stage,
)
from src.runtime_state import ExecutionRef, RuntimeState
from src.soft_schedule import SoftCPUActionCandidate, SoftFPGABatch, SoftFPGASchedule, SoftFPGABatchCandidate, SoftNodeInstanceRef


def _build_platform(
    *,
    n_cpus: int = 1,
    rp_ids: tuple[int, ...] = (10,),
    initial_rp_state: dict[int, str | None] | None = None,
) -> Platform:
    return Platform(
        cpus={
            cpu_id: Resource(resource_id=cpu_id, resource_type=ResourceType.CPU)
            for cpu_id in range(n_cpus)
        },
        rps={
            rp_id: Resource(resource_id=rp_id, resource_type=ResourceType.FPGA_RP)
            for rp_id in rp_ids
        },
        rec=Resource(resource_id=99, resource_type=ResourceType.REC),
        initial_rp_state={} if initial_rp_state is None else initial_rp_state,
    )


def _build_hard_cpu_task(*, task_id: int = 0, execution_time: int = 1, phase: int = 0) -> Task:
    task = Task(
        task_id=task_id,
        criticality=Criticality.HARD,
        period=50,
        deadline=50,
        phase=phase,
        priority=task_id,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=execution_time,
                mapped_resource=0,
            )
        },
    )
    task.validate_dag()
    return task


def _build_hard_fpga_task(
    *,
    task_id: int = 0,
    phase: int = 1,
    mapped_resource: int = 10,
    bitstream: str = "hard-bit",
    execution_time: int = 2,
    reconfiguration_time: int = 1,
) -> Task:
    task = Task(
        task_id=task_id,
        criticality=Criticality.HARD,
        period=50,
        deadline=50,
        phase=phase,
        priority=task_id,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.FPGA,
                execution_time=execution_time,
                reconfiguration_time=reconfiguration_time,
                mapped_resource=mapped_resource,
                bitstream=bitstream,
            )
        },
    )
    task.validate_dag()
    return task


def _build_soft_cpu_task(*, task_id: int) -> Task:
    task = Task(
        task_id=task_id,
        criticality=Criticality.SOFT,
        period=20,
        phase=0,
        priority=None,
        deadline=None,
        max_active_jobs=4,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=3,
                mapped_resource=None,
            )
        },
    )
    task.validate_dag()
    return task


def _build_soft_fpga_task(
    *,
    task_id: int = 1,
    mapped_resource: int = 10,
    bitstream: str = "soft-bit",
    execution_time: int = 4,
    reconfiguration_time: int = 2,
) -> Task:
    task = Task(
        task_id=task_id,
        criticality=Criticality.SOFT,
        period=20,
        phase=0,
        priority=None,
        deadline=None,
        max_active_jobs=4,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.FPGA,
                execution_time=execution_time,
                reconfiguration_time=reconfiguration_time,
                mapped_resource=mapped_resource,
                bitstream=bitstream,
            )
        },
    )
    task.validate_dag()
    return task


def _build_hard_rta_result(tasks: list[Task], *, slack: float = 10.0) -> HardRTAResult:
    return HardRTAResult(
        task_results={
            task.task_id: TaskRTAResult(
                task_id=task.task_id,
                deadline=task.deadline if task.deadline is not None else task.period,
                path_results={},
                worst_response_time=1.0,
                schedulable=True,
                delta_base={0: slack},
            )
            for task in tasks
        },
        schedulable=True,
    )


def test_apply_selected_soft_cpu_actions_commits_single_action() -> None:
    platform = _build_platform()
    hard_task = _build_hard_cpu_task()
    soft_task = _build_soft_cpu_task(task_id=1)
    state = initialize_runtime(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([hard_task]),
    )
    soft_job_arrival_stage(state, soft_tasks=[soft_task])

    queue = state.soft_cpu_ready_queues[(soft_task.task_id, 0)]
    selected_entry = queue[0]

    _apply_selected_soft_cpu_actions(
        runtime_state=state,
        selected_actions=(SoftCPUActionCandidate(cpu_id=0, ready_entry=selected_entry),),
    )

    assert list(queue) == []
    assert state.resource_executions[0] is selected_entry
    assert state.resource_executions[0].remaining_time == 3  # type: ignore[union-attr]


def test_apply_selected_soft_cpu_actions_rejects_stale_head_without_partial_mutation() -> None:
    platform = _build_platform()
    hard_task = _build_hard_cpu_task()
    soft_task = _build_soft_cpu_task(task_id=1)
    state = initialize_runtime(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([hard_task]),
    )
    soft_job_arrival_stage(state, soft_tasks=[soft_task])
    state.time = 20
    soft_job_arrival_stage(state, soft_tasks=[soft_task])

    queue = state.soft_cpu_ready_queues[(soft_task.task_id, 0)]
    stale_entry = queue[1]
    before = list(queue)

    with pytest.raises(ValueError, match="stale"):
        _apply_selected_soft_cpu_actions(
            runtime_state=state,
            selected_actions=(SoftCPUActionCandidate(cpu_id=0, ready_entry=stale_entry),),
        )

    assert list(queue) == before
    assert state.resource_executions[0] is None


def test_apply_selected_soft_cpu_actions_rejects_duplicate_cpu_atomically() -> None:
    platform = _build_platform()
    hard_task = _build_hard_cpu_task()
    soft_task_a = _build_soft_cpu_task(task_id=1)
    soft_task_b = _build_soft_cpu_task(task_id=2)
    state = initialize_runtime(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task_a, soft_task_b],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([hard_task]),
    )
    soft_job_arrival_stage(state, soft_tasks=[soft_task_a, soft_task_b])

    queue_a = state.soft_cpu_ready_queues[(soft_task_a.task_id, 0)]
    queue_b = state.soft_cpu_ready_queues[(soft_task_b.task_id, 0)]

    with pytest.raises(ValueError, match="duplicate cpu_id"):
        _apply_selected_soft_cpu_actions(
            runtime_state=state,
            selected_actions=(
                SoftCPUActionCandidate(cpu_id=0, ready_entry=queue_a[0]),
                SoftCPUActionCandidate(cpu_id=0, ready_entry=queue_b[0]),
            ),
        )

    assert len(queue_a) == 1
    assert len(queue_b) == 1
    assert state.resource_executions[0] is None


def test_commit_soft_fpga_batch_without_reconfiguration_updates_runtime_state() -> None:
    platform = _build_platform(initial_rp_state={10: "soft-bit"})
    hard_task = _build_hard_cpu_task()
    soft_task = _build_soft_fpga_task(bitstream="soft-bit", reconfiguration_time=2)
    state = initialize_runtime(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([hard_task]),
    )
    soft_job_arrival_stage(state, soft_tasks=[soft_task])

    candidate = SoftFPGABatchCandidate(
        task_id=soft_task.task_id,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=False,
        instances=(state.soft_fpga_ready_queues[(soft_task.task_id, 0)][0],),
    )

    _commit_soft_fpga_batch_and_replan_hard_schedule(
        runtime_state=state,
        candidate=candidate,
        hard_task_by_id={hard_task.task_id: hard_task},
        soft_task_by_id={soft_task.task_id: soft_task},
        platform=platform,
    )

    batch = state.soft_fpga_schedule.get_batch(1)
    assert batch.submit_time == 0
    assert batch.config_end_time == 0
    assert batch.execution_end_time == 4
    assert state.resource_executions[10] == ExecutionRef.soft_batch(1)
    assert state.rec_execution is None
    assert state.rp_state[10] == "soft-bit"
    assert len(state.soft_fpga_ready_queues[(soft_task.task_id, 0)]) == 0
    assert state.next_batch_id == 2


def test_commit_soft_fpga_batch_with_reconfiguration_occupies_rec() -> None:
    platform = _build_platform(initial_rp_state={10: "old-bit"})
    hard_task = _build_hard_cpu_task()
    soft_task = _build_soft_fpga_task(bitstream="new-bit", reconfiguration_time=2)
    state = initialize_runtime(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([hard_task]),
    )
    soft_job_arrival_stage(state, soft_tasks=[soft_task])

    candidate = SoftFPGABatchCandidate(
        task_id=soft_task.task_id,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=True,
        instances=(state.soft_fpga_ready_queues[(soft_task.task_id, 0)][0],),
    )

    _commit_soft_fpga_batch_and_replan_hard_schedule(
        runtime_state=state,
        candidate=candidate,
        hard_task_by_id={hard_task.task_id: hard_task},
        soft_task_by_id={soft_task.task_id: soft_task},
        platform=platform,
    )

    batch = state.soft_fpga_schedule.get_batch(1)
    assert batch.config_end_time == 2
    assert batch.execution_end_time == 6
    assert state.resource_executions[10] == ExecutionRef.soft_batch(1)
    assert state.rec_execution == ExecutionRef.soft_batch(1)
    assert state.rp_state[10] == "old-bit"


def test_commit_soft_fpga_batch_with_zero_length_reconfiguration_does_not_hold_rec() -> None:
    platform = _build_platform(initial_rp_state={10: "old-bit"})
    hard_task = _build_hard_cpu_task()
    soft_task = _build_soft_fpga_task(bitstream="new-bit", reconfiguration_time=0)
    state = initialize_runtime(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([hard_task]),
    )
    soft_job_arrival_stage(state, soft_tasks=[soft_task])

    candidate = SoftFPGABatchCandidate(
        task_id=soft_task.task_id,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=True,
        instances=(state.soft_fpga_ready_queues[(soft_task.task_id, 0)][0],),
    )

    _commit_soft_fpga_batch_and_replan_hard_schedule(
        runtime_state=state,
        candidate=candidate,
        hard_task_by_id={hard_task.task_id: hard_task},
        soft_task_by_id={soft_task.task_id: soft_task},
        platform=platform,
    )

    batch = state.soft_fpga_schedule.get_batch(1)
    assert batch.config_end_time == 0
    assert state.resource_executions[10] == ExecutionRef.soft_batch(1)
    assert state.rec_execution is None
    assert state.rp_state[10] == "new-bit"


def test_commit_soft_fpga_batch_rejects_stale_fifo_prefix() -> None:
    platform = _build_platform(initial_rp_state={10: "soft-bit"})
    hard_task = _build_hard_cpu_task()
    soft_task = _build_soft_fpga_task(bitstream="soft-bit", reconfiguration_time=0)
    state = initialize_runtime(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([hard_task]),
    )
    soft_job_arrival_stage(state, soft_tasks=[soft_task])
    state.time = 20
    soft_job_arrival_stage(state, soft_tasks=[soft_task])

    queue = state.soft_fpga_ready_queues[(soft_task.task_id, 0)]
    stale_candidate = SoftFPGABatchCandidate(
        task_id=soft_task.task_id,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=False,
        instances=(queue[1],),
    )

    with pytest.raises(ValueError, match="FIFO prefix"):
        _commit_soft_fpga_batch_and_replan_hard_schedule(
            runtime_state=state,
            candidate=stale_candidate,
            hard_task_by_id={hard_task.task_id: hard_task},
            soft_task_by_id={soft_task.task_id: soft_task},
            platform=platform,
        )

    assert len(queue) == 2
    assert len(state.soft_fpga_schedule) == 0
    assert state.resource_executions[10] is None


def test_commit_soft_fpga_batch_replans_unreleased_hard_fpga_job_and_deducts_slack() -> None:
    platform = _build_platform(initial_rp_state={10: "soft-bit"})
    hard_task = _build_hard_fpga_task(phase=1, mapped_resource=10, bitstream="hard-bit")
    soft_task = _build_soft_fpga_task(mapped_resource=10, bitstream="soft-bit", reconfiguration_time=0)
    state = initialize_runtime(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([hard_task], slack=10.0),
    )
    original_interval = state.hard_schedule.get_node_entry(hard_task.task_id, 1, 0).fpga_interval
    assert original_interval is not None
    assert (original_interval.config_start, original_interval.config_end, original_interval.execution_end) == (1, 2, 4)

    soft_job_arrival_stage(state, soft_tasks=[soft_task])
    candidate = SoftFPGABatchCandidate(
        task_id=soft_task.task_id,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=False,
        instances=(state.soft_fpga_ready_queues[(soft_task.task_id, 0)][0],),
    )

    _commit_soft_fpga_batch_and_replan_hard_schedule(
        runtime_state=state,
        candidate=candidate,
        hard_task_by_id={hard_task.task_id: hard_task},
        soft_task_by_id={soft_task.task_id: soft_task},
        platform=platform,
    )

    replanned = state.hard_schedule.get_node_entry(hard_task.task_id, 1, 0).fpga_interval
    assert replanned is not None
    assert (replanned.config_start, replanned.config_end, replanned.execution_end) == (4, 5, 7)
    assert state.hard_schedule.get_job(hard_task.task_id, 1).job.path_slack == {0: 7.0}


def test_safe_runtime_fallback_caps_path_slack_deduction_at_zero() -> None:
    platform = _build_platform(initial_rp_state={10: "soft-bit"})
    hard_task = _build_hard_fpga_task(phase=1, mapped_resource=10, bitstream="hard-bit")
    soft_task = _build_soft_fpga_task(mapped_resource=10, bitstream="soft-bit", reconfiguration_time=0)
    state = initialize_runtime(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([hard_task], slack=2.0),
    )

    soft_job_arrival_stage(state, soft_tasks=[soft_task])
    candidate = SoftFPGABatchCandidate(
        task_id=soft_task.task_id,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=False,
        instances=(state.soft_fpga_ready_queues[(soft_task.task_id, 0)][0],),
    )

    _commit_soft_fpga_batch_and_replan_hard_schedule(
        runtime_state=state,
        candidate=candidate,
        hard_task_by_id={hard_task.task_id: hard_task},
        soft_task_by_id={soft_task.task_id: soft_task},
        platform=platform,
        hard_safety_validation_mode=HardSafetyValidationMode.SAFE_RUNTIME_FALLBACK,
    )

    replanned = state.hard_schedule.get_node_entry(hard_task.task_id, 1, 0).fpga_interval
    assert replanned is not None
    assert (replanned.config_start, replanned.config_end, replanned.execution_end) == (4, 5, 7)
    assert state.hard_schedule.get_job(hard_task.task_id, 1).job.path_slack == {0: 0.0}


def test_replan_preserves_running_cpu_interval_and_replans_future_cpu_interval() -> None:
    platform = _build_platform(initial_rp_state={10: "soft-bit"})
    hard_task = _build_hard_cpu_task(execution_time=4, phase=0)
    job = Job.from_task(hard_task, job_id=1, release_time=0, path_slack_template={0: 10.0})
    hard_schedule = HardSchedule(
        jobs={
            (hard_task.task_id, 1): HardJobSchedule(
                job=job,
                node_schedules={
                    0: HardNodeScheduleEntry(
                        node_id=0,
                        cpu_intervals=[CPUExecutionInterval(0, 2), CPUExecutionInterval(5, 7)],
                    )
                },
            )
        }
    )
    state = RuntimeState(
        time=0,
        hard_schedule=hard_schedule,
        soft_fpga_schedule=SoftFPGASchedule(
            batches={
                1: SoftFPGABatch(
                    batch_id=1,
                    task_id=1,
                    node_id=0,
                    target_rp_id=10,
                    requires_reconfiguration=False,
                    instances=(SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),),
                    submit_time=0,
                    config_end_time=0,
                    execution_end_time=1,
                )
            }
        ),
        active_soft_jobs={},
        next_soft_job_ids={},
        soft_cpu_ready_queues={},
        soft_fpga_ready_queues={},
        resource_executions={0: ExecutionRef.hard_node(0, 1, 0), 10: ExecutionRef.soft_batch(1)},
        rec_execution=None,
        rp_state=platform.get_initial_rp_state(),
        next_batch_id=2,
    )

    _replan_hard_schedule_after_soft_fpga_submission(
        runtime_state=state,
        submitted_batch=state.soft_fpga_schedule.get_batch(1),
        hard_task_by_id={hard_task.task_id: hard_task},
        platform=platform,
    )

    intervals = state.hard_schedule.get_node_entry(hard_task.task_id, 1, 0).cpu_intervals
    assert (intervals[0].start, intervals[0].end) == (0, 2)
    assert len(intervals) == 2
    assert (intervals[1].start, intervals[1].end) == (2, 4)


def test_replan_restores_other_active_soft_batches() -> None:
    platform = _build_platform(rp_ids=(10, 11), initial_rp_state={10: "x", 11: "y"})
    hard_task = _build_hard_fpga_task(phase=1, mapped_resource=10, bitstream="hard-bit")
    state = initialize_runtime(
        hard_tasks=[hard_task],
        soft_tasks=[],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([hard_task], slack=10.0),
    )
    state.soft_fpga_schedule.add_batch(
        SoftFPGABatch(
            batch_id=1,
            task_id=5,
            node_id=0,
            target_rp_id=10,
            requires_reconfiguration=False,
            instances=(SoftNodeInstanceRef(task_id=5, job_id=1, node_id=0),),
            submit_time=0,
            config_end_time=0,
            execution_end_time=4,
        )
    )
    state.soft_fpga_schedule.add_batch(
        SoftFPGABatch(
            batch_id=2,
            task_id=6,
            node_id=0,
            target_rp_id=11,
            requires_reconfiguration=False,
            instances=(SoftNodeInstanceRef(task_id=6, job_id=1, node_id=0),),
            submit_time=0,
            config_end_time=0,
            execution_end_time=3,
        )
    )
    state.resource_executions[10] = ExecutionRef.soft_batch(1)
    state.resource_executions[11] = ExecutionRef.soft_batch(2)

    _replan_hard_schedule_after_soft_fpga_submission(
        runtime_state=state,
        submitted_batch=state.soft_fpga_schedule.get_batch(2),
        hard_task_by_id={hard_task.task_id: hard_task},
        platform=platform,
    )

    replanned = state.hard_schedule.get_node_entry(hard_task.task_id, 1, 0).fpga_interval
    assert replanned is not None
    assert replanned.config_start == 4
