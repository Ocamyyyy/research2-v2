"""Tests for the hard-job renew stage and remaining hard schedule replanning."""

from collections import deque

import pytest

from src.hard_rta import HardRTAResult, TaskRTAResult
from src.hard_schedule import (
    CPUExecutionInterval,
    FPGAExecutionInterval,
    HardJobSchedule,
    HardNodeScheduleEntry,
    HardNodeRef,
    HardSchedule,
    StaticHardScheduleAuxiliaryState,
    StaticHardScheduleTemporaryState,
    _enqueue_ready_node,
    _validate_static_hard_schedule,
)
from src.model import Criticality, Job, Node, NodeType, Task
from src.platform import Platform, Resource, ResourceType
from src.runtime import create_active_soft_job, renew_hard_jobs_stage
from src.runtime_state import ExecutionRef, RuntimeState
from src.soft_schedule import SoftCPUReadyEntry, SoftFPGABatch, SoftFPGASchedule, SoftNodeInstanceRef


def _build_platform() -> Platform:
    return Platform(
        cpus={0: Resource(resource_id=0, resource_type=ResourceType.CPU)},
        rps={10: Resource(resource_id=10, resource_type=ResourceType.FPGA_RP)},
        rec=Resource(resource_id=99, resource_type=ResourceType.REC),
        initial_rp_state={10: "base"},
    )


def _build_hard_cpu_task(
    task_id: int,
    *,
    execution_time: int,
    period: int,
    phase: int = 0,
    successors: set[int] | None = None,
    predecessors: set[int] | None = None,
) -> Task:
    task = Task(
        task_id=task_id,
        criticality=Criticality.HARD,
        period=period,
        deadline=period,
        phase=phase,
        priority=task_id,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=execution_time,
                mapped_resource=0,
                successors=set() if successors is None else successors,
                predecessors=set() if predecessors is None else predecessors,
            )
        },
    )
    task.validate_dag()
    return task


def _build_hard_cpu_chain_task(task_id: int, *, period: int) -> Task:
    task = Task(
        task_id=task_id,
        criticality=Criticality.HARD,
        period=period,
        deadline=period,
        phase=0,
        priority=task_id,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=6,
                mapped_resource=0,
                successors={1},
            ),
            1: Node(
                task_id=task_id,
                node_id=1,
                node_type=NodeType.CPU,
                execution_time=2,
                mapped_resource=0,
                predecessors={0},
            ),
        },
    )
    task.validate_dag()
    return task


def _build_hard_fpga_task(
    task_id: int,
    *,
    execution_time: int,
    reconfiguration_time: int,
    period: int,
    bitstream: str,
) -> Task:
    task = Task(
        task_id=task_id,
        criticality=Criticality.HARD,
        period=period,
        deadline=period,
        phase=0,
        priority=task_id,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.FPGA,
                execution_time=execution_time,
                reconfiguration_time=reconfiguration_time,
                mapped_resource=10,
                bitstream=bitstream,
            )
        },
    )
    task.validate_dag()
    return task


def _build_soft_cpu_task() -> Task:
    task = Task(
        task_id=7,
        criticality=Criticality.SOFT,
        period=30,
        deadline=None,
        phase=0,
        priority=None,
        max_active_jobs=2,
        nodes={
            0: Node(
                task_id=7,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=4,
                mapped_resource=None,
            )
        },
    )
    task.validate_dag()
    return task


def _build_soft_fpga_task() -> Task:
    task = Task(
        task_id=8,
        criticality=Criticality.SOFT,
        period=30,
        deadline=None,
        phase=0,
        priority=None,
        max_active_jobs=2,
        nodes={
            0: Node(
                task_id=8,
                node_id=0,
                node_type=NodeType.FPGA,
                execution_time=3,
                reconfiguration_time=2,
                mapped_resource=10,
                bitstream="soft-a",
            )
        },
    )
    task.validate_dag()
    return task


def _build_runtime_state(
    *,
    time: int,
    platform: Platform,
    hard_schedule: HardSchedule,
    soft_tasks: list[Task] | None = None,
    soft_schedule: SoftFPGASchedule | None = None,
) -> RuntimeState:
    soft_tasks = [] if soft_tasks is None else soft_tasks
    return RuntimeState(
        time=time,
        hard_schedule=hard_schedule,
        soft_fpga_schedule=SoftFPGASchedule() if soft_schedule is None else soft_schedule,
        active_soft_jobs={task.task_id: {} for task in soft_tasks},
        next_soft_job_ids={task.task_id: 1 for task in soft_tasks},
        soft_cpu_ready_queues={
            (task.task_id, node.node_id): deque()
            for task in soft_tasks
            for node in task.cpu_nodes()
        },
        soft_fpga_ready_queues={
            (task.task_id, node.node_id): deque()
            for task in soft_tasks
            for node in task.fpga_nodes()
        },
        resource_executions={resource_id: None for resource_id in platform.all_resource_ids()},
        rec_execution=None,
        rp_state=platform.get_initial_rp_state(),
        next_batch_id=1,
    )


def _build_hard_rta_result(tasks: list[Task], *, slack: float = 5.0) -> HardRTAResult:
    return HardRTAResult(
        task_results={
            task.task_id: TaskRTAResult(
                task_id=task.task_id,
                deadline=task.deadline if task.deadline is not None else task.period,
                path_results={},
                worst_response_time=1.0,
                schedulable=True,
                delta_base={0: slack + task.task_id},
            )
            for task in tasks
        },
        schedulable=True,
    )


def test_renew_hard_jobs_stage_is_noop_without_completed_jobs() -> None:
    platform = _build_platform()
    hard_task = _build_hard_cpu_task(0, execution_time=3, period=10)
    job = Job.from_task(hard_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(
                job=job,
                node_schedules={
                    0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(2, 5)])
                },
            )
        }
    )
    runtime_state = _build_runtime_state(time=2, platform=platform, hard_schedule=schedule)
    before_keys = list(runtime_state.hard_schedule.jobs)

    result = renew_hard_jobs_stage(
        runtime_state,
        hard_tasks=[hard_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([hard_task]),
    )

    assert result is runtime_state
    assert list(runtime_state.hard_schedule.jobs) == before_keys
    assert runtime_state.hard_schedule.get_job(0, 1).job.job_id == 1


def test_renew_replaces_completed_job_and_uses_delta_base_template() -> None:
    platform = _build_platform()
    hard_task = _build_hard_cpu_task(0, execution_time=3, period=10)
    completed_job = Job.from_task(hard_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    completed_job.completed = True
    completed_job.completed_node_count = 1
    completed_job.node_instances[0].completed = True
    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(
                job=completed_job,
                node_schedules={},
            )
        }
    )
    runtime_state = _build_runtime_state(time=3, platform=platform, hard_schedule=schedule)
    hard_rta_result = _build_hard_rta_result([hard_task], slack=9.0)

    renew_hard_jobs_stage(
        runtime_state,
        hard_tasks=[hard_task],
        platform=platform,
        hard_rta_result=hard_rta_result,
    )

    assert (0, 1) not in runtime_state.hard_schedule.jobs
    renewed = runtime_state.hard_schedule.get_job(0, 2)
    assert renewed.job.release_time == 10
    assert renewed.job.path_slack == {0: 9.0}
    assert renewed.job.path_slack is not hard_rta_result.task_results[0].delta_base
    assert [(it.start, it.end) for it in renewed.node_schedules[0].cpu_intervals] == [(10, 13)]


def test_renew_uses_earliest_new_release_as_replan_time() -> None:
    platform = _build_platform()
    fast_task = _build_hard_cpu_task(0, execution_time=2, period=5)
    slow_task = _build_hard_cpu_task(1, execution_time=2, period=9)
    fast_job = Job.from_task(fast_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    slow_job = Job.from_task(slow_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    for job in (fast_job, slow_job):
        job.completed = True
        job.completed_node_count = 1
        job.node_instances[0].completed = True
    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(job=fast_job, node_schedules={}),
            (1, 1): HardJobSchedule(job=slow_job, node_schedules={}),
        }
    )
    runtime_state = _build_runtime_state(time=1, platform=platform, hard_schedule=schedule)

    renew_hard_jobs_stage(
        runtime_state,
        hard_tasks=[fast_task, slow_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([fast_task, slow_task]),
    )

    assert runtime_state.hard_schedule.get_job(0, 2).job.release_time == 5
    assert runtime_state.hard_schedule.get_job(1, 2).job.release_time == 9
    assert runtime_state.hard_schedule.get_node_entry(0, 2, 0).cpu_intervals[0].start == 5


def test_renew_with_future_replan_does_not_stop_running_soft_cpu() -> None:
    platform = _build_platform()
    hard_task = _build_hard_cpu_task(0, execution_time=3, period=10)
    soft_task = _build_soft_cpu_task()
    completed_job = Job.from_task(hard_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    completed_job.completed = True
    completed_job.completed_node_count = 1
    completed_job.node_instances[0].completed = True
    schedule = HardSchedule(jobs={(0, 1): HardJobSchedule(job=completed_job, node_schedules={})})
    runtime_state = _build_runtime_state(
        time=5,
        platform=platform,
        hard_schedule=schedule,
        soft_tasks=[soft_task],
    )
    runtime_state.add_active_soft_job(create_active_soft_job(soft_task, job_id=1, release_time=0))
    running_soft = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=soft_task.task_id, job_id=1, node_id=0),
        remaining_time=3,
    )
    runtime_state.resource_executions[0] = running_soft

    renew_hard_jobs_stage(
        runtime_state,
        hard_tasks=[hard_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([hard_task]),
    )

    assert runtime_state.resource_executions[0] == running_soft
    assert list(runtime_state.soft_cpu_ready_queues[(soft_task.task_id, 0)]) == []
    assert runtime_state.hard_schedule.get_node_entry(0, 2, 0).cpu_intervals[0].start == 10


def test_renew_with_immediate_replan_requeues_soft_cpu_and_starts_hard_cpu() -> None:
    platform = _build_platform()
    hard_task = _build_hard_cpu_task(0, execution_time=3, period=5)
    soft_task = _build_soft_cpu_task()
    completed_job = Job.from_task(hard_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    completed_job.completed = True
    completed_job.completed_node_count = 1
    completed_job.node_instances[0].completed = True
    schedule = HardSchedule(jobs={(0, 1): HardJobSchedule(job=completed_job, node_schedules={})})
    runtime_state = _build_runtime_state(
        time=5,
        platform=platform,
        hard_schedule=schedule,
        soft_tasks=[soft_task],
    )
    runtime_state.add_active_soft_job(create_active_soft_job(soft_task, job_id=1, release_time=0))
    running_soft = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=soft_task.task_id, job_id=1, node_id=0),
        remaining_time=2,
    )
    runtime_state.resource_executions[0] = running_soft

    renew_hard_jobs_stage(
        runtime_state,
        hard_tasks=[hard_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([hard_task]),
    )

    assert runtime_state.resource_executions[0] == ExecutionRef.hard_node(0, 2, 0)
    assert list(runtime_state.soft_cpu_ready_queues[(soft_task.task_id, 0)]) == [running_soft]


def test_renew_predicts_existing_cpu_completion_without_updating_real_job_state() -> None:
    platform = _build_platform()
    completed_task = _build_hard_cpu_task(0, execution_time=1, period=4)
    existing_task = Task(
        task_id=1,
        criticality=Criticality.HARD,
        period=20,
        deadline=20,
        phase=0,
        priority=1,
        nodes={
            0: Node(
                task_id=1,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=4,
                mapped_resource=0,
                successors={1},
            ),
            1: Node(
                task_id=1,
                node_id=1,
                node_type=NodeType.CPU,
                execution_time=2,
                mapped_resource=0,
                predecessors={0},
            ),
        },
    )
    existing_task.validate_dag()
    completed_job = Job.from_task(completed_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    completed_job.completed = True
    completed_job.completed_node_count = 1
    completed_job.node_instances[0].completed = True
    existing_job = Job.from_task(existing_task, job_id=1, release_time=0, path_slack_template={0: 2.0})
    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(job=completed_job, node_schedules={}),
            (1, 1): HardJobSchedule(
                job=existing_job,
                node_schedules={
                    0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(0, 4)]),
                    1: HardNodeScheduleEntry(node_id=1, cpu_intervals=[CPUExecutionInterval(6, 8)]),
                },
            ),
        }
    )
    runtime_state = _build_runtime_state(time=1, platform=platform, hard_schedule=schedule)

    renew_hard_jobs_stage(
        runtime_state,
        hard_tasks=[completed_task, existing_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([completed_task, existing_task]),
    )

    assert existing_job.node_instances[0].completed is False
    assert existing_job.remaining_pred_count[1] == 1
    renewed_entry = runtime_state.hard_schedule.get_node_entry(1, 1, 1)
    assert renewed_entry.cpu_intervals[0].start >= 4


def test_renew_fixed_cpu_segment_with_same_node_remaining_work_delays_successor_release() -> None:
    platform = _build_platform()
    completed_task = _build_hard_cpu_task(0, execution_time=1, period=4)
    existing_task = _build_hard_cpu_chain_task(1, period=20)
    completed_job = Job.from_task(completed_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    completed_job.completed = True
    completed_job.completed_node_count = 1
    completed_job.node_instances[0].completed = True
    existing_job = Job.from_task(existing_task, job_id=1, release_time=0, path_slack_template={0: 2.0})
    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(job=completed_job, node_schedules={}),
            (1, 1): HardJobSchedule(
                job=existing_job,
                node_schedules={
                    0: HardNodeScheduleEntry(
                        node_id=0,
                        cpu_intervals=[CPUExecutionInterval(0, 4), CPUExecutionInterval(8, 10)],
                    ),
                    1: HardNodeScheduleEntry(node_id=1, cpu_intervals=[CPUExecutionInterval(10, 12)]),
                },
            ),
        }
    )
    runtime_state = _build_runtime_state(time=1, platform=platform, hard_schedule=schedule)

    renew_hard_jobs_stage(
        runtime_state,
        hard_tasks=[completed_task, existing_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([completed_task, existing_task]),
    )

    node0_intervals = runtime_state.hard_schedule.get_node_entry(1, 1, 0).cpu_intervals
    node1_intervals = runtime_state.hard_schedule.get_node_entry(1, 1, 1).cpu_intervals
    assert [(it.start, it.end) for it in node0_intervals] == [(0, 4), (5, 7)]
    assert [(it.start, it.end) for it in node1_intervals] == [(7, 9)]


def test_renew_truncates_crossing_cpu_interval_when_new_higher_priority_job_can_preempt() -> None:
    platform = _build_platform()
    high_task = _build_hard_cpu_task(0, execution_time=2, period=5)
    low_task = Task(
        task_id=1,
        criticality=Criticality.HARD,
        period=20,
        deadline=20,
        phase=0,
        priority=1,
        nodes={
            0: Node(
                task_id=1,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=8,
                mapped_resource=0,
            )
        },
    )
    low_task.validate_dag()
    completed_job = Job.from_task(high_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    completed_job.completed = True
    completed_job.completed_node_count = 1
    completed_job.node_instances[0].completed = True
    existing_job = Job.from_task(low_task, job_id=1, release_time=0, path_slack_template={0: 2.0})
    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(job=completed_job, node_schedules={}),
            (1, 1): HardJobSchedule(
                job=existing_job,
                node_schedules={
                    0: HardNodeScheduleEntry(
                        node_id=0,
                        cpu_intervals=[CPUExecutionInterval(0, 6), CPUExecutionInterval(8, 10)],
                    )
                },
            ),
        }
    )
    runtime_state = _build_runtime_state(time=1, platform=platform, hard_schedule=schedule)

    renew_hard_jobs_stage(
        runtime_state,
        hard_tasks=[high_task, low_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([high_task, low_task]),
    )

    low_intervals = runtime_state.hard_schedule.get_node_entry(1, 1, 0).cpu_intervals
    high_intervals = runtime_state.hard_schedule.get_node_entry(0, 2, 0).cpu_intervals
    assert [(it.start, it.end) for it in low_intervals] == [(0, 5), (7, 10)]
    assert [(it.start, it.end) for it in high_intervals] == [(5, 7)]


def test_renew_keeps_active_existing_fpga_interval_fixed_until_finish() -> None:
    platform = _build_platform()
    completed_task = _build_hard_cpu_task(0, execution_time=1, period=5)
    existing_task = _build_hard_fpga_task(
        1,
        execution_time=4,
        reconfiguration_time=4,
        period=20,
        bitstream="hard-a",
    )
    completed_job = Job.from_task(completed_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    completed_job.completed = True
    completed_job.completed_node_count = 1
    completed_job.node_instances[0].completed = True
    existing_job = Job.from_task(existing_task, job_id=1, release_time=0, path_slack_template={0: 2.0})
    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(job=completed_job, node_schedules={}),
            (1, 1): HardJobSchedule(
                job=existing_job,
                node_schedules={
                    0: HardNodeScheduleEntry(
                        node_id=0,
                        fpga_interval=FPGAExecutionInterval(config_start=2, config_end=6, execution_end=10),
                    )
                },
            ),
        }
    )
    runtime_state = _build_runtime_state(time=3, platform=platform, hard_schedule=schedule)

    renew_hard_jobs_stage(
        runtime_state,
        hard_tasks=[completed_task, existing_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([completed_task, existing_task]),
    )

    existing_interval = runtime_state.hard_schedule.get_node_entry(1, 1, 0).fpga_interval
    renewed_interval = runtime_state.hard_schedule.get_node_entry(0, 2, 0).cpu_intervals[0]
    assert existing_interval == FPGAExecutionInterval(config_start=2, config_end=6, execution_end=10)
    assert renewed_interval.start == 5


def test_renew_respects_active_soft_batch_fixed_occupancy_without_mutating_real_soft_state() -> None:
    platform = _build_platform()
    hard_task = _build_hard_fpga_task(0, execution_time=2, reconfiguration_time=1, period=5, bitstream="hard-a")
    soft_task = _build_soft_fpga_task()
    completed_job = Job.from_task(hard_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    completed_job.completed = True
    completed_job.completed_node_count = 1
    completed_job.node_instances[0].completed = True
    schedule = HardSchedule(jobs={(0, 1): HardJobSchedule(job=completed_job, node_schedules={})})
    soft_schedule = SoftFPGASchedule()
    batch = SoftFPGABatch(
        batch_id=1,
        task_id=soft_task.task_id,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=True,
        instances=(SoftNodeInstanceRef(task_id=soft_task.task_id, job_id=1, node_id=0),),
        submit_time=4,
        config_end_time=7,
        execution_end_time=10,
    )
    soft_schedule.add_batch(batch)
    runtime_state = _build_runtime_state(
        time=2,
        platform=platform,
        hard_schedule=schedule,
        soft_tasks=[soft_task],
        soft_schedule=soft_schedule,
    )
    runtime_state.add_active_soft_job(create_active_soft_job(soft_task, job_id=1, release_time=0))

    renew_hard_jobs_stage(
        runtime_state,
        hard_tasks=[hard_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([hard_task]),
    )

    renewed_interval = runtime_state.hard_schedule.get_node_entry(0, 2, 0).fpga_interval
    assert renewed_interval is not None
    assert renewed_interval.config_start == 10
    assert runtime_state.soft_fpga_schedule.get_batch(1) == batch
    assert runtime_state.active_soft_jobs[soft_task.task_id][1].job_id == 1


def test_duplicate_temporary_enqueue_raises_clear_error() -> None:
    task = _build_hard_cpu_task(0, execution_time=2, period=10)
    temporary_state = StaticHardScheduleTemporaryState(
        event_table=[],
        ready_queues={0: []},
        resource_execution={0: None},
        rec_execution=None,
    )
    auxiliary_state = StaticHardScheduleAuxiliaryState(current_time=0, remaining_pred_count={})
    del auxiliary_state
    node_ref = HardNodeRef(task_id=0, job_id=1, node_id=0)

    _enqueue_ready_node(task=task, node_ref=node_ref, temporary_state=temporary_state)
    with pytest.raises(ValueError, match="duplicate hard ready enqueue"):
        _enqueue_ready_node(task=task, node_ref=node_ref, temporary_state=temporary_state)


def test_remaining_schedule_validation_allows_completed_nodes_to_be_missing() -> None:
    task = Task(
        task_id=0,
        criticality=Criticality.HARD,
        period=20,
        deadline=20,
        priority=0,
        nodes={
            0: Node(task_id=0, node_id=0, node_type=NodeType.CPU, execution_time=2, mapped_resource=0, successors={1}),
            1: Node(task_id=0, node_id=1, node_type=NodeType.CPU, execution_time=3, mapped_resource=0, predecessors={0}),
        },
    )
    task.validate_dag()
    job = Job.from_task(task, job_id=1, release_time=0, path_slack_template={})
    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(
                job=job,
                node_schedules={1: HardNodeScheduleEntry(node_id=1, cpu_intervals=[CPUExecutionInterval(5, 8)])},
            )
        }
    )

    _validate_static_hard_schedule(tasks={0: task}, schedule=schedule, validation_mode="remaining")


def test_remaining_schedule_validation_still_rejects_resource_overlap() -> None:
    task_a = _build_hard_cpu_task(0, execution_time=2, period=10)
    task_b = _build_hard_cpu_task(1, execution_time=2, period=10)
    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(
                job=Job.from_task(task_a, job_id=1, release_time=0, path_slack_template={}),
                node_schedules={0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(5, 7)])},
            ),
            (1, 1): HardJobSchedule(
                job=Job.from_task(task_b, job_id=1, release_time=0, path_slack_template={}),
                node_schedules={0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(6, 8)])},
            ),
        }
    )

    with pytest.raises(ValueError, match="overlapping"):
        _validate_static_hard_schedule(
            tasks={0: task_a, 1: task_b},
            schedule=schedule,
            validation_mode="remaining",
        )


# ── release-time constraint tests ─────────────────────────────────────────────


def _build_hard_mixed_cpu_fpga_task(task_id: int, *, period: int) -> Task:
    """Build a hard task with a CPU source → FPGA sink chain."""
    task = Task(
        task_id=task_id,
        criticality=Criticality.HARD,
        period=period,
        deadline=period,
        phase=0,
        priority=task_id,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=2,
                mapped_resource=0,
                successors={1},
            ),
            1: Node(
                task_id=task_id,
                node_id=1,
                node_type=NodeType.FPGA,
                execution_time=3,
                reconfiguration_time=2,
                mapped_resource=10,
                bitstream=f"mixed-bs-{task_id}",
                predecessors={0},
            ),
        },
    )
    task.validate_dag()
    return task


def test_renew_existing_job_at_boundary_release_treated_as_released() -> None:
    """release_time == replan_time は released 扱いになり、ノードが ready queue に積まれる。"""
    platform = _build_platform()
    completed_task = _build_hard_cpu_task(0, execution_time=2, period=5)
    boundary_task = _build_hard_cpu_task(1, execution_time=3, period=20)

    completed_job = Job.from_task(completed_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    completed_job.completed = True
    completed_job.completed_node_count = 1
    completed_job.node_instances[0].completed = True

    # release_time=5 == replan_time=5
    boundary_job = Job.from_task(boundary_task, job_id=1, release_time=5, path_slack_template={0: 2.0})

    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(job=completed_job, node_schedules={}),
            (1, 1): HardJobSchedule(
                job=boundary_job,
                node_schedules={
                    0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(5, 8)]),
                },
            ),
        }
    )
    runtime_state = _build_runtime_state(time=5, platform=platform, hard_schedule=schedule)

    renew_hard_jobs_stage(
        runtime_state,
        hard_tasks=[completed_task, boundary_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([completed_task, boundary_task]),
    )

    # boundary job が released として扱われ、スケジュールが生成される
    boundary_entry = runtime_state.hard_schedule.get_node_entry(1, 1, 0)
    assert boundary_entry.cpu_intervals, "boundary job node must be scheduled"
    assert boundary_entry.cpu_intervals[0].start >= 5


def test_renew_unreleased_cpu_existing_job_gets_arrival_and_delayed_schedule() -> None:
    """release_time > replan_time の existing CPU job は JOB_ARRIVAL 経由でスケジュールされる。"""
    platform = _build_platform()
    completed_task = _build_hard_cpu_task(0, execution_time=2, period=5)
    unreleased_task = _build_hard_cpu_task(1, execution_time=3, period=20)

    completed_job = Job.from_task(completed_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    completed_job.completed = True
    completed_job.completed_node_count = 1
    completed_job.node_instances[0].completed = True

    # release_time=10 > replan_time=5
    unreleased_job = Job.from_task(unreleased_task, job_id=1, release_time=10, path_slack_template={0: 2.0})

    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(job=completed_job, node_schedules={}),
            (1, 1): HardJobSchedule(
                job=unreleased_job,
                node_schedules={
                    0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(10, 13)]),
                },
            ),
        }
    )
    runtime_state = _build_runtime_state(time=5, platform=platform, hard_schedule=schedule)

    renew_hard_jobs_stage(
        runtime_state,
        hard_tasks=[completed_task, unreleased_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([completed_task, unreleased_task]),
    )

    # 未释放 job のノードは release_time 以降にスケジュールされる
    unreleased_entry = runtime_state.hard_schedule.get_node_entry(1, 1, 0)
    assert unreleased_entry.cpu_intervals, "unreleased job node must be scheduled"
    assert unreleased_entry.cpu_intervals[0].start >= 10


def test_renew_unreleased_fpga_existing_job_gets_arrival_and_delayed_schedule() -> None:
    """release_time > replan_time の existing FPGA job は JOB_ARRIVAL 経由でスケジュールされる。"""
    platform = _build_platform()
    completed_task = _build_hard_cpu_task(0, execution_time=2, period=5)
    unreleased_fpga_task = _build_hard_fpga_task(
        1, execution_time=3, reconfiguration_time=2, period=20, bitstream="unrel-a"
    )

    completed_job = Job.from_task(completed_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    completed_job.completed = True
    completed_job.completed_node_count = 1
    completed_job.node_instances[0].completed = True

    # release_time=10 > replan_time=5
    unreleased_job = Job.from_task(unreleased_fpga_task, job_id=1, release_time=10, path_slack_template={0: 2.0})

    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(job=completed_job, node_schedules={}),
            (1, 1): HardJobSchedule(
                job=unreleased_job,
                node_schedules={
                    0: HardNodeScheduleEntry(
                        node_id=0,
                        fpga_interval=FPGAExecutionInterval(
                            config_start=10, config_end=12, execution_end=15
                        ),
                    ),
                },
            ),
        }
    )
    runtime_state = _build_runtime_state(time=5, platform=platform, hard_schedule=schedule)

    renew_hard_jobs_stage(
        runtime_state,
        hard_tasks=[completed_task, unreleased_fpga_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([completed_task, unreleased_fpga_task]),
    )

    unreleased_fpga_entry = runtime_state.hard_schedule.get_node_entry(1, 1, 0)
    assert unreleased_fpga_entry.fpga_interval is not None
    assert unreleased_fpga_entry.fpga_interval.config_start >= 10


def test_renew_unreleased_mixed_cpu_fpga_job_gets_single_arrival_event_without_error() -> None:
    """CPU+FPGA 混在の unreleased job に対して JOB_ARRIVAL が一度だけ追加されエラーなく完了する。"""
    platform = _build_platform()
    completed_task = _build_hard_cpu_task(0, execution_time=2, period=5)
    mixed_task = _build_hard_mixed_cpu_fpga_task(1, period=30)

    completed_job = Job.from_task(completed_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    completed_job.completed = True
    completed_job.completed_node_count = 1
    completed_job.node_instances[0].completed = True

    # release_time=10 > replan_time=5; 両ノードとも release_time 以降に開始
    unreleased_job = Job.from_task(mixed_task, job_id=1, release_time=10, path_slack_template={0: 2.0})

    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(job=completed_job, node_schedules={}),
            (1, 1): HardJobSchedule(
                job=unreleased_job,
                node_schedules={
                    0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(10, 12)]),
                    1: HardNodeScheduleEntry(
                        node_id=1,
                        fpga_interval=FPGAExecutionInterval(config_start=12, config_end=14, execution_end=17),
                    ),
                },
            ),
        }
    )
    runtime_state = _build_runtime_state(time=5, platform=platform, hard_schedule=schedule)

    # 重複 JOB_ARRIVAL がないため ValueError なく完了する
    renew_hard_jobs_stage(
        runtime_state,
        hard_tasks=[completed_task, mixed_task],
        platform=platform,
        hard_rta_result=_build_hard_rta_result([completed_task, mixed_task]),
    )

    cpu_entry = runtime_state.hard_schedule.get_node_entry(1, 1, 0)
    fpga_entry = runtime_state.hard_schedule.get_node_entry(1, 1, 1)
    assert cpu_entry.cpu_intervals[0].start >= 10
    assert fpga_entry.fpga_interval is not None
    assert fpga_entry.fpga_interval.config_start >= 12


def test_renew_unreleased_cpu_interval_starting_before_release_raises() -> None:
    """unreleased job の CPU 区間が release_time より前から始まる場合は ValueError。"""
    platform = _build_platform()
    completed_task = _build_hard_cpu_task(0, execution_time=1, period=5)
    unreleased_task = _build_hard_cpu_task(1, execution_time=3, period=20)

    completed_job = Job.from_task(completed_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    completed_job.completed = True
    completed_job.completed_node_count = 1
    completed_job.node_instances[0].completed = True

    unreleased_job = Job.from_task(unreleased_task, job_id=1, release_time=10, path_slack_template={0: 2.0})

    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(job=completed_job, node_schedules={}),
            (1, 1): HardJobSchedule(
                job=unreleased_job,
                node_schedules={
                    # start=8 < release_time=10: 矛盾した状態
                    0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(8, 11)]),
                },
            ),
        }
    )
    runtime_state = _build_runtime_state(time=5, platform=platform, hard_schedule=schedule)

    with pytest.raises(ValueError, match="Unreleased hard job has a CPU interval"):
        renew_hard_jobs_stage(
            runtime_state,
            hard_tasks=[completed_task, unreleased_task],
            platform=platform,
            hard_rta_result=_build_hard_rta_result([completed_task, unreleased_task]),
        )


def test_renew_unreleased_fpga_interval_starting_before_release_raises() -> None:
    """unreleased job の FPGA config_start が release_time より前の場合は ValueError。"""
    platform = _build_platform()
    completed_task = _build_hard_cpu_task(0, execution_time=1, period=5)
    unreleased_fpga_task = _build_hard_fpga_task(
        1, execution_time=3, reconfiguration_time=2, period=20, bitstream="unrel-b"
    )

    completed_job = Job.from_task(completed_task, job_id=1, release_time=0, path_slack_template={0: 1.0})
    completed_job.completed = True
    completed_job.completed_node_count = 1
    completed_job.node_instances[0].completed = True

    unreleased_job = Job.from_task(unreleased_fpga_task, job_id=1, release_time=10, path_slack_template={0: 2.0})

    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(job=completed_job, node_schedules={}),
            (1, 1): HardJobSchedule(
                job=unreleased_job,
                node_schedules={
                    # config_start=8 < release_time=10: 矛盾した状態
                    0: HardNodeScheduleEntry(
                        node_id=0,
                        fpga_interval=FPGAExecutionInterval(config_start=8, config_end=10, execution_end=13),
                    ),
                },
            ),
        }
    )
    runtime_state = _build_runtime_state(time=5, platform=platform, hard_schedule=schedule)

    with pytest.raises(ValueError, match="Unreleased hard job has an FPGA interval"):
        renew_hard_jobs_stage(
            runtime_state,
            hard_tasks=[completed_task, unreleased_fpga_task],
            platform=platform,
            hard_rta_result=_build_hard_rta_result([completed_task, unreleased_fpga_task]),
        )
