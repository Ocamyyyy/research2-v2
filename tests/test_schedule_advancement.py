"""Tests for the runtime schedule-advancement stage."""

from collections import deque

import pytest

import src.runtime as runtime_module
from src.hard_schedule import (
    CPUExecutionInterval,
    FPGAExecutionInterval,
    HardJobSchedule,
    HardNodeScheduleEntry,
    HardSchedule,
)
from src.model import Criticality, Node, NodeType, Task
from src.platform import Platform, Resource, ResourceType
from src.runtime import advance_schedule_stage, create_active_soft_job
from src.runtime_state import ExecutionRef, RuntimeState
from src.soft_schedule import SoftCPUReadyEntry, SoftFPGABatch, SoftFPGASchedule, SoftNodeInstanceRef


def _build_platform() -> Platform:
    return Platform(
        cpus={0: Resource(resource_id=0, resource_type=ResourceType.CPU)},
        rps={10: Resource(resource_id=10, resource_type=ResourceType.FPGA_RP)},
        rec=Resource(resource_id=99, resource_type=ResourceType.REC),
        initial_rp_state={10: "base"},
    )


def _build_hard_cpu_task(task_id: int = 0) -> Task:
    task = Task(
        task_id=task_id,
        criticality=Criticality.HARD,
        period=20,
        deadline=20,
        priority=task_id,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=3,
                mapped_resource=0,
            )
        },
    )
    task.validate_dag()
    return task


def _build_hard_fpga_task(
    task_id: int = 0,
    *,
    reconfiguration_time: int,
    bitstream: str,
) -> Task:
    task = Task(
        task_id=task_id,
        criticality=Criticality.HARD,
        period=20,
        deadline=20,
        priority=task_id,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.FPGA,
                execution_time=5,
                reconfiguration_time=reconfiguration_time,
                mapped_resource=10,
                bitstream=bitstream,
            )
        },
    )
    task.validate_dag()
    return task


def _build_hard_cpu_chain_task() -> Task:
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
                successors={1},
            ),
            1: Node(
                task_id=0,
                node_id=1,
                node_type=NodeType.CPU,
                execution_time=3,
                mapped_resource=0,
                predecessors={0},
            ),
        },
    )
    task.validate_dag()
    return task


def _build_hard_fpga_to_cpu_task() -> Task:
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
                node_type=NodeType.FPGA,
                execution_time=5,
                reconfiguration_time=2,
                mapped_resource=10,
                bitstream="hard-a",
                successors={1},
            ),
            1: Node(
                task_id=0,
                node_id=1,
                node_type=NodeType.CPU,
                execution_time=3,
                mapped_resource=0,
                predecessors={0},
            ),
        },
    )
    task.validate_dag()
    return task


def _build_soft_fpga_task(*, source_only: bool = False) -> Task:
    nodes = {
        0: Node(
            task_id=1,
            node_id=0,
            node_type=NodeType.FPGA,
            execution_time=3,
            reconfiguration_time=2,
            mapped_resource=10,
            bitstream="soft-a",
            successors=set() if source_only else {1, 2},
        )
    }
    if not source_only:
        nodes[1] = Node(
            task_id=1,
            node_id=1,
            node_type=NodeType.CPU,
            execution_time=4,
            predecessors={0},
        )
        nodes[2] = Node(
            task_id=1,
            node_id=2,
            node_type=NodeType.FPGA,
            execution_time=2,
            reconfiguration_time=1,
            mapped_resource=10,
            bitstream="soft-b",
            predecessors={0},
        )
    task = Task(
        task_id=1,
        criticality=Criticality.SOFT,
        period=30,
        deadline=None,
        priority=None,
        max_active_jobs=2,
        nodes=nodes,
    )
    task.validate_dag()
    return task


def _build_runtime_state(
    *,
    time: int,
    platform: Platform,
    hard_schedule: HardSchedule | None = None,
    soft_schedule: SoftFPGASchedule | None = None,
    soft_tasks: list[Task] | None = None,
) -> RuntimeState:
    soft_tasks = [] if soft_tasks is None else soft_tasks
    return RuntimeState(
        time=time,
        hard_schedule=HardSchedule() if hard_schedule is None else hard_schedule,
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


def test_hard_cpu_interval_start_and_end() -> None:
    platform = _build_platform()
    hard_task = _build_hard_cpu_task()
    from src.model import Job

    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(hard_task, job_id=1, release_time=0),
            node_schedules={
                0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(start=2, end=5)])
            },
        )
    )
    runtime_state = _build_runtime_state(time=1, platform=platform, hard_schedule=schedule)

    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert runtime_state.resource_executions[0] is None

    runtime_state.time = 2
    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert runtime_state.resource_executions[0] == ExecutionRef.hard_node(0, 1, 0)

    runtime_state.time = 5
    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert runtime_state.resource_executions[0] is None
    assert (0, 1) in runtime_state.hard_schedule.jobs
    assert runtime_state.hard_schedule.get_job(0, 1).node_schedules == {}


def test_hard_cpu_start_preempts_running_soft_cpu_and_requeues_remaining_time() -> None:
    platform = _build_platform()
    hard_task = _build_hard_cpu_task()
    soft_task = Task(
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
                execution_time=5,
                mapped_resource=None,
            )
        },
    )
    soft_task.validate_dag()
    from src.model import Job

    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(hard_task, job_id=1, release_time=0),
            node_schedules={
                0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(start=2, end=5)])
            },
        )
    )
    runtime_state = _build_runtime_state(time=2, platform=platform, hard_schedule=schedule, soft_tasks=[soft_task])
    runtime_state.add_active_soft_job(create_active_soft_job(soft_task, job_id=1, release_time=0))
    runtime_state.resource_executions[0] = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
        remaining_time=3,
    )

    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[soft_task], platform=platform)

    assert runtime_state.resource_executions[0] == ExecutionRef.hard_node(0, 1, 0)
    assert list(runtime_state.soft_cpu_ready_queues[(1, 0)]) == [
        SoftCPUReadyEntry(
            node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
            remaining_time=3,
        )
    ]


def test_hard_cpu_start_raises_on_running_hard_node_conflict() -> None:
    platform = _build_platform()
    task_a = _build_hard_cpu_task(task_id=0)
    task_b = _build_hard_cpu_task(task_id=1)
    from src.model import Job

    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(task_a, job_id=1, release_time=0),
            node_schedules={0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(3, 6)])},
        )
    )
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(task_b, job_id=1, release_time=0),
            node_schedules={0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(3, 7)])},
        )
    )
    runtime_state = _build_runtime_state(time=3, platform=platform, hard_schedule=schedule)
    runtime_state.resource_executions[0] = ExecutionRef.hard_node(9, 1, 0)

    with pytest.raises(ValueError, match="Hard schedule conflict"):
        advance_schedule_stage(runtime_state, hard_tasks=[task_a, task_b], soft_tasks=[], platform=platform)


def test_hard_cpu_completion_updates_job_counts_and_successor_pred_counts() -> None:
    platform = _build_platform()
    hard_task = _build_hard_cpu_chain_task()
    from src.model import Job

    job = Job.from_task(hard_task, job_id=1, release_time=0)
    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=job,
            node_schedules={
                0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(start=0, end=2)]),
                1: HardNodeScheduleEntry(node_id=1, cpu_intervals=[CPUExecutionInterval(start=2, end=5)]),
            },
        )
    )
    runtime_state = _build_runtime_state(time=2, platform=platform, hard_schedule=schedule)
    runtime_state.resource_executions[0] = ExecutionRef.hard_node(0, 1, 0)

    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert job.completed_node_count == 1
    assert job.node_instances[0].completed is True
    assert job.remaining_pred_count[1] == 0
    assert 0 not in runtime_state.hard_schedule.get_job(0, 1).node_schedules
    assert 1 in runtime_state.hard_schedule.get_job(0, 1).node_schedules


def test_hard_cpu_preempted_intervals_release_and_restart_without_completing_job() -> None:
    platform = _build_platform()
    hard_task = _build_hard_cpu_task()
    from src.model import Job

    job = Job.from_task(hard_task, job_id=1, release_time=0)
    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=job,
            node_schedules={
                0: HardNodeScheduleEntry(
                    node_id=0,
                    cpu_intervals=[
                        CPUExecutionInterval(start=0, end=2),
                        CPUExecutionInterval(start=4, end=7),
                    ],
                )
            },
        )
    )
    runtime_state = _build_runtime_state(time=0, platform=platform, hard_schedule=schedule)

    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert runtime_state.resource_executions[0] == ExecutionRef.hard_node(0, 1, 0)
    assert not job.node_instances[0].completed

    runtime_state.time = 2
    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert runtime_state.resource_executions[0] is None
    assert not job.node_instances[0].completed
    remaining_entry = runtime_state.hard_schedule.get_node_entry(0, 1, 0)
    assert [(interval.start, interval.end) for interval in remaining_entry.cpu_intervals] == [(4, 7)]

    runtime_state.time = 4
    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert runtime_state.resource_executions[0] == ExecutionRef.hard_node(0, 1, 0)

    runtime_state.time = 7
    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert runtime_state.resource_executions[0] is None
    assert job.node_instances[0].completed is True
    assert job.completed_node_count == 1
    assert (0, 1) in runtime_state.hard_schedule.jobs
    assert runtime_state.hard_schedule.get_job(0, 1).node_schedules == {}


def test_hard_fpga_with_configuration_projects_rp_and_rec_boundaries() -> None:
    platform = _build_platform()
    hard_task = _build_hard_fpga_task(reconfiguration_time=2, bitstream="hard-a")
    from src.model import Job

    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(hard_task, job_id=1, release_time=0),
            node_schedules={
                0: HardNodeScheduleEntry(
                    node_id=0,
                    fpga_interval=FPGAExecutionInterval(config_start=1, config_end=3, execution_end=8),
                )
            },
        )
    )
    runtime_state = _build_runtime_state(time=1, platform=platform, hard_schedule=schedule)

    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert runtime_state.resource_executions[10] == ExecutionRef.hard_node(0, 1, 0)
    assert runtime_state.rec_execution == ExecutionRef.hard_node(0, 1, 0)
    assert runtime_state.rp_state[10] == "base"

    runtime_state.time = 3
    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert runtime_state.resource_executions[10] == ExecutionRef.hard_node(0, 1, 0)
    assert runtime_state.rec_execution is None
    assert runtime_state.rp_state[10] == "hard-a"
    assert 0 in runtime_state.hard_schedule.get_job(0, 1).node_schedules

    runtime_state.time = 8
    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert runtime_state.resource_executions[10] is None
    assert (0, 1) in runtime_state.hard_schedule.jobs
    assert runtime_state.hard_schedule.get_job(0, 1).node_schedules == {}


def test_hard_fpga_execution_end_updates_job_counts_and_successor_pred_counts() -> None:
    platform = _build_platform()
    hard_task = _build_hard_fpga_to_cpu_task()
    from src.model import Job

    job = Job.from_task(hard_task, job_id=1, release_time=0)
    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=job,
            node_schedules={
                0: HardNodeScheduleEntry(
                    node_id=0,
                    fpga_interval=FPGAExecutionInterval(config_start=1, config_end=3, execution_end=8),
                ),
                1: HardNodeScheduleEntry(node_id=1, cpu_intervals=[CPUExecutionInterval(start=8, end=11)]),
            },
        )
    )
    runtime_state = _build_runtime_state(time=8, platform=platform, hard_schedule=schedule)
    runtime_state.resource_executions[10] = ExecutionRef.hard_node(0, 1, 0)

    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert job.completed_node_count == 1
    assert job.node_instances[0].completed is True
    assert job.remaining_pred_count[1] == 0
    assert 0 not in runtime_state.hard_schedule.get_job(0, 1).node_schedules
    assert 1 in runtime_state.hard_schedule.get_job(0, 1).node_schedules


def test_hard_fpga_zero_reconfiguration_start_updates_rp_state() -> None:
    platform = _build_platform()
    hard_task = _build_hard_fpga_task(reconfiguration_time=0, bitstream="base")
    from src.model import Job

    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(hard_task, job_id=1, release_time=0),
            node_schedules={
                0: HardNodeScheduleEntry(
                    node_id=0,
                    fpga_interval=FPGAExecutionInterval(config_start=1, config_end=1, execution_end=6),
                )
            },
        )
    )
    runtime_state = _build_runtime_state(time=1, platform=platform, hard_schedule=schedule)
    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert runtime_state.rec_execution is None
    assert runtime_state.resource_executions[10] == ExecutionRef.hard_node(0, 1, 0)
    assert runtime_state.rp_state[10] == "base"

    runtime_state = _build_runtime_state(time=1, platform=platform, hard_schedule=schedule)
    runtime_state.rp_state[10] = "wrong"
    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert runtime_state.rec_execution is None
    assert runtime_state.resource_executions[10] == ExecutionRef.hard_node(0, 1, 0)
    assert runtime_state.rp_state[10] == "base"


def test_submitted_soft_batch_end_boundaries_still_update_rp_rec_and_ready_successors() -> None:
    platform = _build_platform()
    soft_task = _build_soft_fpga_task()
    runtime_state = _build_runtime_state(time=4, platform=platform, soft_tasks=[soft_task])
    active_job = create_active_soft_job(soft_task, job_id=1, release_time=0)
    runtime_state.add_active_soft_job(active_job)
    batch = SoftFPGABatch(
        batch_id=1,
        task_id=soft_task.task_id,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=True,
        instances=(SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),),
        submit_time=2,
        config_end_time=4,
        execution_end_time=7,
    )
    runtime_state.soft_fpga_schedule.add_batch(batch)
    runtime_state.resource_executions[10] = ExecutionRef.soft_batch(1)
    runtime_state.rec_execution = ExecutionRef.soft_batch(1)

    advance_schedule_stage(runtime_state, hard_tasks=[], soft_tasks=[soft_task], platform=platform)
    assert runtime_state.resource_executions[10] == ExecutionRef.soft_batch(1)
    assert runtime_state.rec_execution is None
    assert runtime_state.rp_state[10] == "soft-a"
    assert 1 in runtime_state.soft_fpga_schedule.batches

    runtime_state.time = 7
    advance_schedule_stage(runtime_state, hard_tasks=[], soft_tasks=[soft_task], platform=platform)
    assert runtime_state.resource_executions[10] is None
    assert 1 not in runtime_state.soft_fpga_schedule.batches
    assert len(runtime_state.soft_cpu_ready_queues[(1, 1)]) == 1
    assert runtime_state.soft_cpu_ready_queues[(1, 1)][0].remaining_time == 4
    assert list(runtime_state.soft_fpga_ready_queues[(1, 2)]) == [
        SoftNodeInstanceRef(task_id=1, job_id=1, node_id=2)
    ]


def test_advance_schedule_stage_does_not_auto_start_soft_batch() -> None:
    platform = _build_platform()
    soft_task = _build_soft_fpga_task(source_only=True)
    runtime_state = _build_runtime_state(time=5, platform=platform, soft_tasks=[soft_task])
    runtime_state.rp_state[10] = "soft-a"
    active_job = create_active_soft_job(soft_task, job_id=1, release_time=0)
    runtime_state.add_active_soft_job(active_job)
    batch = SoftFPGABatch(
        batch_id=3,
        task_id=soft_task.task_id,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=False,
        instances=(SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),),
        submit_time=5,
        config_end_time=5,
        execution_end_time=8,
    )
    runtime_state.soft_fpga_schedule.add_batch(batch)

    advance_schedule_stage(runtime_state, hard_tasks=[], soft_tasks=[soft_task], platform=platform)
    assert runtime_state.rec_execution is None
    assert runtime_state.resource_executions[10] is None
    assert 3 in runtime_state.soft_fpga_schedule.batches


def test_runtime_module_no_longer_exports_soft_schedule_start_boundary_handler() -> None:
    assert not hasattr(runtime_module, "_process_soft_schedule_start_boundaries")


def test_same_time_cpu_handoff_releases_before_starting() -> None:
    platform = _build_platform()
    task_a = _build_hard_cpu_task(task_id=0)
    task_b = _build_hard_cpu_task(task_id=1)
    from src.model import Job

    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(task_a, job_id=1, release_time=0),
            node_schedules={0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(2, 5)])},
        )
    )
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(task_b, job_id=1, release_time=0),
            node_schedules={0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(5, 9)])},
        )
    )
    runtime_state = _build_runtime_state(time=5, platform=platform, hard_schedule=schedule)
    runtime_state.resource_executions[0] = ExecutionRef.hard_node(0, 1, 0)

    advance_schedule_stage(runtime_state, hard_tasks=[task_a, task_b], soft_tasks=[], platform=platform)
    assert runtime_state.resource_executions[0] == ExecutionRef.hard_node(1, 1, 0)
    assert (0, 1) in runtime_state.hard_schedule.jobs
    assert runtime_state.hard_schedule.get_job(0, 1).node_schedules == {}
    assert 0 in runtime_state.hard_schedule.get_job(1, 1).node_schedules


def test_hard_fpga_start_raises_when_rp_is_occupied_by_soft_batch() -> None:
    platform = _build_platform()
    hard_task = _build_hard_fpga_task(task_id=0, reconfiguration_time=2, bitstream="hard-a")
    soft_task = _build_soft_fpga_task(source_only=True)
    from src.model import Job

    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(hard_task, job_id=1, release_time=0),
            node_schedules={
                0: HardNodeScheduleEntry(
                    node_id=0,
                    fpga_interval=FPGAExecutionInterval(config_start=1, config_end=5, execution_end=5),
                )
            },
        )
    )
    runtime_state = _build_runtime_state(time=1, platform=platform, hard_schedule=schedule, soft_tasks=[soft_task])
    batch = SoftFPGABatch(
        batch_id=4,
        task_id=soft_task.task_id,
        node_id=0,
        target_rp_id=10,
        requires_reconfiguration=True,
        instances=(SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),),
        submit_time=5,
        config_end_time=7,
        execution_end_time=10,
    )
    runtime_state.soft_fpga_schedule.add_batch(batch)
    runtime_state.resource_executions[10] = ExecutionRef.soft_batch(4)

    with pytest.raises(ValueError, match="not idle"):
        advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[soft_task], platform=platform)


def test_multiple_hard_nodes_can_finish_at_same_time_without_iteration_errors() -> None:
    platform = Platform(
        cpus={
            0: Resource(resource_id=0, resource_type=ResourceType.CPU),
            1: Resource(resource_id=1, resource_type=ResourceType.CPU),
        },
        rps={10: Resource(resource_id=10, resource_type=ResourceType.FPGA_RP)},
        rec=Resource(resource_id=99, resource_type=ResourceType.REC),
        initial_rp_state={10: "base"},
    )
    task_a = Task(
        task_id=0,
        criticality=Criticality.HARD,
        period=20,
        deadline=20,
        priority=0,
        nodes={0: Node(task_id=0, node_id=0, node_type=NodeType.CPU, execution_time=1, mapped_resource=0)},
    )
    task_b = Task(
        task_id=1,
        criticality=Criticality.HARD,
        period=20,
        deadline=20,
        priority=1,
        nodes={0: Node(task_id=1, node_id=0, node_type=NodeType.CPU, execution_time=1, mapped_resource=1)},
    )
    task_a.validate_dag()
    task_b.validate_dag()
    from src.model import Job

    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(task_a, job_id=1, release_time=0),
            node_schedules={0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(0, 5)])},
        )
    )
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(task_b, job_id=1, release_time=0),
            node_schedules={0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(2, 5)])},
        )
    )
    runtime_state = _build_runtime_state(time=5, platform=platform, hard_schedule=schedule)
    runtime_state.resource_executions[0] = ExecutionRef.hard_node(0, 1, 0)
    runtime_state.resource_executions[1] = ExecutionRef.hard_node(1, 1, 0)

    advance_schedule_stage(runtime_state, hard_tasks=[task_a, task_b], soft_tasks=[], platform=platform)
    assert runtime_state.resource_executions[0] is None
    assert runtime_state.resource_executions[1] is None
    assert set(runtime_state.hard_schedule.jobs) == {(0, 1), (1, 1)}
    assert runtime_state.hard_schedule.get_job(0, 1).node_schedules == {}
    assert runtime_state.hard_schedule.get_job(1, 1).node_schedules == {}


def test_conflict_detection_and_wrong_execution_ref_are_not_silent() -> None:
    platform = _build_platform()
    task_a = _build_hard_cpu_task(task_id=0)
    task_b = _build_hard_cpu_task(task_id=1)
    from src.model import Job

    conflict_schedule = HardSchedule()
    conflict_schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(task_a, job_id=1, release_time=0),
            node_schedules={0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(3, 6)])},
        )
    )
    conflict_schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(task_b, job_id=1, release_time=0),
            node_schedules={0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(3, 7)])},
        )
    )
    runtime_state = _build_runtime_state(time=3, platform=platform, hard_schedule=conflict_schedule)
    with pytest.raises(ValueError, match="Hard schedule conflict"):
        advance_schedule_stage(runtime_state, hard_tasks=[task_a, task_b], soft_tasks=[], platform=platform)

    wrong_ref_schedule = HardSchedule()
    wrong_ref_schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(task_a, job_id=1, release_time=0),
            node_schedules={0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(1, 4)])},
        )
    )
    runtime_state = _build_runtime_state(time=4, platform=platform, hard_schedule=wrong_ref_schedule)
    runtime_state.resource_executions[0] = ExecutionRef.hard_node(1, 1, 0)
    with pytest.raises(ValueError, match="mismatch"):
        advance_schedule_stage(runtime_state, hard_tasks=[task_a], soft_tasks=[], platform=platform)
    assert 0 in runtime_state.hard_schedule.get_job(0, 1).node_schedules
    assert runtime_state.resource_executions[0] == ExecutionRef.hard_node(1, 1, 0)


def test_hard_schedule_raises_for_expired_head_cpu_interval() -> None:
    platform = _build_platform()
    hard_task = _build_hard_cpu_task()
    from src.model import Job

    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(hard_task, job_id=1, release_time=0),
            node_schedules={
                0: HardNodeScheduleEntry(
                    node_id=0,
                    cpu_intervals=[CPUExecutionInterval(1, 3), CPUExecutionInterval(5, 7)],
                )
            },
        )
    )
    runtime_state = _build_runtime_state(time=4, platform=platform, hard_schedule=schedule)
    with pytest.raises(ValueError, match="Expired remaining CPU interval"):
        advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)


def test_hard_schedule_raises_for_expired_fpga_interval() -> None:
    platform = _build_platform()
    hard_task = _build_hard_fpga_task(reconfiguration_time=2, bitstream="hard-a")
    from src.model import Job

    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(hard_task, job_id=1, release_time=0),
            node_schedules={
                0: HardNodeScheduleEntry(
                    node_id=0,
                    fpga_interval=FPGAExecutionInterval(config_start=1, config_end=3, execution_end=6),
                )
            },
        )
    )
    runtime_state = _build_runtime_state(time=7, platform=platform, hard_schedule=schedule)
    with pytest.raises(ValueError, match="Expired remaining FPGA interval"):
        advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)


def test_hard_schedule_raises_for_non_monotonic_cpu_intervals() -> None:
    platform = _build_platform()
    hard_task = _build_hard_cpu_task()
    from src.model import Job

    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(hard_task, job_id=1, release_time=0),
            node_schedules={
                0: HardNodeScheduleEntry(
                    node_id=0,
                    cpu_intervals=[CPUExecutionInterval(0, 4), CPUExecutionInterval(2, 3)],
                )
            },
        )
    )
    runtime_state = _build_runtime_state(time=3, platform=platform, hard_schedule=schedule)
    with pytest.raises(ValueError, match="non-monotonic remaining CPU intervals"):
        advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)


def test_advance_schedule_stage_does_not_advance_time() -> None:
    platform = _build_platform()
    hard_task = _build_hard_cpu_task()
    from src.model import Job

    schedule = HardSchedule()
    schedule.add_job(
        HardJobSchedule(
            job=Job.from_task(hard_task, job_id=1, release_time=0),
            node_schedules={0: HardNodeScheduleEntry(node_id=0, cpu_intervals=[CPUExecutionInterval(2, 5)])},
        )
    )
    runtime_state = _build_runtime_state(time=2, platform=platform, hard_schedule=schedule)

    advance_schedule_stage(runtime_state, hard_tasks=[hard_task], soft_tasks=[], platform=platform)
    assert runtime_state.time == 2
