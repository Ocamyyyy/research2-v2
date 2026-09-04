"""Tests for soft CPU progress and next-boundary completion semantics."""

from collections import deque

import pytest

from src.hard_schedule import CPUExecutionInterval, HardJobSchedule, HardNodeScheduleEntry, HardSchedule
from src.model import Criticality, Node, NodeType, Task
from src.platform import Platform, Resource, ResourceType
from src.runtime import advance_schedule_stage, create_active_soft_job, soft_cpu_progress_stage
from src.runtime_state import ExecutionRef, RuntimeState
from src.soft_schedule import SoftCPUReadyEntry, SoftFPGASchedule, SoftNodeInstanceRef


def _build_platform(*, cpu_ids: tuple[int, ...] = (0,)) -> Platform:
    return Platform(
        cpus={
            cpu_id: Resource(resource_id=cpu_id, resource_type=ResourceType.CPU)
            for cpu_id in cpu_ids
        },
        rps={10: Resource(resource_id=10, resource_type=ResourceType.FPGA_RP)},
        rec=Resource(resource_id=99, resource_type=ResourceType.REC),
        initial_rp_state={10: "base"},
    )


def _build_runtime_state(
    *,
    time: int,
    platform: Platform,
    soft_tasks: list[Task] | None = None,
    hard_schedule: HardSchedule | None = None,
) -> RuntimeState:
    soft_tasks = [] if soft_tasks is None else soft_tasks
    return RuntimeState(
        time=time,
        hard_schedule=HardSchedule() if hard_schedule is None else hard_schedule,
        soft_fpga_schedule=SoftFPGASchedule(),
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
        latest_valid_release_times={task.task_id: None for task in soft_tasks},
    )


def _build_single_soft_cpu_task() -> Task:
    task = Task(
        task_id=1,
        criticality=Criticality.SOFT,
        period=20,
        deadline=None,
        priority=None,
        max_active_jobs=2,
        nodes={
            0: Node(
                task_id=1,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=3,
                mapped_resource=None,
            )
        },
    )
    task.validate_dag()
    return task


def _build_soft_fork_task() -> Task:
    task = Task(
        task_id=1,
        criticality=Criticality.SOFT,
        period=20,
        deadline=None,
        priority=None,
        max_active_jobs=2,
        nodes={
            0: Node(
                task_id=1,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=2,
                mapped_resource=None,
                successors={1, 2},
            ),
            1: Node(
                task_id=1,
                node_id=1,
                node_type=NodeType.CPU,
                execution_time=4,
                mapped_resource=None,
                predecessors={0},
            ),
            2: Node(
                task_id=1,
                node_id=2,
                node_type=NodeType.FPGA,
                execution_time=5,
                reconfiguration_time=1,
                mapped_resource=10,
                bitstream="soft-b",
                predecessors={0},
            ),
        },
    )
    task.validate_dag()
    return task


def _build_soft_join_task() -> Task:
    task = Task(
        task_id=1,
        criticality=Criticality.SOFT,
        period=20,
        deadline=None,
        priority=None,
        max_active_jobs=2,
        nodes={
            0: Node(
                task_id=1,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=2,
                mapped_resource=None,
                successors={2},
            ),
            1: Node(
                task_id=1,
                node_id=1,
                node_type=NodeType.CPU,
                execution_time=2,
                mapped_resource=None,
                successors={2},
            ),
            2: Node(
                task_id=1,
                node_id=2,
                node_type=NodeType.CPU,
                execution_time=3,
                mapped_resource=None,
                predecessors={0, 1},
            ),
        },
    )
    task.validate_dag()
    return task


def _build_hard_cpu_task() -> Task:
    task = Task(
        task_id=0,
        criticality=Criticality.HARD,
        period=20,
        deadline=20,
        priority=0,
        nodes={
            0: Node(
                task_id=0,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=2,
                mapped_resource=0,
            )
        },
    )
    task.validate_dag()
    return task


def test_soft_cpu_progress_stage_only_decrements_running_soft_nodes_and_advances_time() -> None:
    platform = _build_platform(cpu_ids=(0, 1))
    soft_task = _build_single_soft_cpu_task()
    runtime_state = _build_runtime_state(time=5, platform=platform, soft_tasks=[soft_task])
    active_job = create_active_soft_job(soft_task, job_id=1, release_time=0)
    runtime_state.add_active_soft_job(active_job)
    runtime_state.resource_executions[0] = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
        remaining_time=3,
    )
    runtime_state.resource_executions[1] = ExecutionRef.hard_node(9, 1, 0)

    soft_cpu_progress_stage(runtime_state, platform=platform)

    assert runtime_state.time == 6
    assert runtime_state.resource_executions[0].remaining_time == 2
    assert runtime_state.resource_executions[1] == ExecutionRef.hard_node(9, 1, 0)
    assert active_job.completed_node_count == 0
    assert active_job.completed_node_ids == set()
    assert list(runtime_state.soft_cpu_ready_queues[(1, 0)]) == []


def test_soft_cpu_progress_stage_keeps_zero_remaining_entry_until_next_boundary() -> None:
    platform = _build_platform()
    soft_task = _build_single_soft_cpu_task()
    runtime_state = _build_runtime_state(time=7, platform=platform, soft_tasks=[soft_task])
    active_job = create_active_soft_job(soft_task, job_id=1, release_time=3)
    runtime_state.add_active_soft_job(active_job)
    runtime_state.resource_executions[0] = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
        remaining_time=1,
    )

    soft_cpu_progress_stage(runtime_state, platform=platform)

    assert runtime_state.time == 8
    assert runtime_state.resource_executions[0].remaining_time == 0
    assert active_job.completed_node_count == 0
    assert active_job.completed is False
    assert runtime_state.active_soft_jobs[1][1] is active_job


def test_soft_cpu_progress_stage_rejects_non_positive_remaining_time() -> None:
    platform = _build_platform()
    soft_task = _build_single_soft_cpu_task()
    runtime_state = _build_runtime_state(time=1, platform=platform, soft_tasks=[soft_task])
    runtime_state.add_active_soft_job(create_active_soft_job(soft_task, job_id=1, release_time=0))
    runtime_state.resource_executions[0] = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
        remaining_time=1,
    )
    runtime_state.resource_executions[0].remaining_time = 0

    with pytest.raises(ValueError, match="non-positive"):
        soft_cpu_progress_stage(runtime_state, platform=platform)


def test_advance_schedule_stage_ignores_soft_cpu_entries_with_positive_remaining_time() -> None:
    platform = _build_platform()
    soft_task = _build_single_soft_cpu_task()
    runtime_state = _build_runtime_state(time=9, platform=platform, soft_tasks=[soft_task])
    active_job = create_active_soft_job(soft_task, job_id=1, release_time=4)
    runtime_state.add_active_soft_job(active_job)
    runtime_state.resource_executions[0] = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
        remaining_time=2,
    )

    advance_schedule_stage(runtime_state, hard_tasks=[], soft_tasks=[soft_task], platform=platform)

    assert runtime_state.time == 9
    assert runtime_state.resource_executions[0].remaining_time == 2
    assert active_job.completed_node_count == 0
    assert runtime_state.latest_valid_release_times[1] is None


def test_advance_schedule_stage_completes_soft_cpu_and_enqueues_successors() -> None:
    platform = _build_platform()
    soft_task = _build_soft_fork_task()
    runtime_state = _build_runtime_state(time=10, platform=platform, soft_tasks=[soft_task])
    active_job = create_active_soft_job(soft_task, job_id=1, release_time=4)
    runtime_state.add_active_soft_job(active_job)
    runtime_state.resource_executions[0] = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
        remaining_time=1,
    )
    runtime_state.resource_executions[0].remaining_time = 0

    advance_schedule_stage(runtime_state, hard_tasks=[], soft_tasks=[soft_task], platform=platform)

    assert runtime_state.resource_executions[0] is None
    assert active_job.completed_node_count == 1
    assert active_job.completed_node_ids == {0}
    assert list(runtime_state.soft_cpu_ready_queues[(1, 1)]) == [
        SoftCPUReadyEntry(
            node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=1),
            remaining_time=4,
        )
    ]
    assert list(runtime_state.soft_fpga_ready_queues[(1, 2)]) == [
        SoftNodeInstanceRef(task_id=1, job_id=1, node_id=2)
    ]
    assert runtime_state.latest_valid_release_times[1] is None
    assert runtime_state.active_soft_jobs[1][1] is active_job


def test_advance_schedule_stage_completes_terminal_soft_cpu_and_updates_aoi() -> None:
    platform = _build_platform()
    soft_task = _build_single_soft_cpu_task()
    runtime_state = _build_runtime_state(time=12, platform=platform, soft_tasks=[soft_task])
    active_job = create_active_soft_job(soft_task, job_id=1, release_time=6)
    runtime_state.add_active_soft_job(active_job)
    runtime_state.resource_executions[0] = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
        remaining_time=1,
    )
    runtime_state.resource_executions[0].remaining_time = 0

    advance_schedule_stage(runtime_state, hard_tasks=[], soft_tasks=[soft_task], platform=platform)

    assert runtime_state.resource_executions[0] is None
    assert runtime_state.latest_valid_release_times[1] == 6
    assert runtime_state.active_soft_jobs[1] == {}


def test_soft_cpu_completion_precedes_same_tick_hard_cpu_start() -> None:
    platform = _build_platform()
    soft_task = _build_single_soft_cpu_task()
    hard_task = _build_hard_cpu_task()
    from src.model import Job

    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(hard_task, job_id=1, release_time=0),
            node_schedules={
                0: HardNodeScheduleEntry(
                    node_id=0,
                    cpu_intervals=[CPUExecutionInterval(start=6, end=8)],
                )
            },
        )
    )
    runtime_state = _build_runtime_state(
        time=6,
        platform=platform,
        soft_tasks=[soft_task],
        hard_schedule=schedule,
    )
    runtime_state.add_active_soft_job(create_active_soft_job(soft_task, job_id=1, release_time=2))
    runtime_state.resource_executions[0] = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
        remaining_time=1,
    )
    runtime_state.resource_executions[0].remaining_time = 0

    advance_schedule_stage(
        runtime_state,
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
    )

    assert runtime_state.resource_executions[0] == ExecutionRef.hard_node(0, 1, 0)
    assert list(runtime_state.soft_cpu_ready_queues[(1, 0)]) == []
    assert runtime_state.latest_valid_release_times[1] == 2
    assert runtime_state.active_soft_jobs[1] == {}


def test_two_soft_cpu_completions_on_same_tick_release_join_successor_once() -> None:
    platform = _build_platform(cpu_ids=(0, 1))
    soft_task = _build_soft_join_task()
    runtime_state = _build_runtime_state(time=15, platform=platform, soft_tasks=[soft_task])
    active_job = create_active_soft_job(soft_task, job_id=1, release_time=5)
    runtime_state.add_active_soft_job(active_job)
    runtime_state.resource_executions[0] = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
        remaining_time=1,
    )
    runtime_state.resource_executions[1] = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=1),
        remaining_time=1,
    )
    runtime_state.resource_executions[0].remaining_time = 0
    runtime_state.resource_executions[1].remaining_time = 0

    advance_schedule_stage(runtime_state, hard_tasks=[], soft_tasks=[soft_task], platform=platform)

    assert runtime_state.resource_executions[0] is None
    assert runtime_state.resource_executions[1] is None
    assert active_job.completed_node_ids == {0, 1}
    assert active_job.completed_node_count == 2
    assert list(runtime_state.soft_cpu_ready_queues[(1, 2)]) == [
        SoftCPUReadyEntry(
            node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=2),
            remaining_time=3,
        )
    ]
