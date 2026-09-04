"""Tests for soft_job_arrival_stage."""

from __future__ import annotations

from collections import deque

import pytest

from src.hard_rta import HardRTAResult, TaskRTAResult
from src.model import Criticality, Node, NodeType, Task
from src.platform import Platform, Resource, ResourceType
from src.runtime import initialize_runtime, soft_job_arrival_stage
from src.runtime_state import ActiveSoftJob, RuntimeState
from src.soft_schedule import SoftCPUReadyEntry, SoftFPGASchedule, SoftNodeInstanceRef


# ── platform / task helpers ───────────────────────────────────────────────────


def _build_platform() -> Platform:
    return Platform(
        cpus={0: Resource(resource_id=0, resource_type=ResourceType.CPU)},
        rps={10: Resource(resource_id=10, resource_type=ResourceType.FPGA_RP)},
        rec=Resource(resource_id=99, resource_type=ResourceType.REC),
        initial_rp_state={10: None},
    )


def _build_minimal_hard_task() -> Task:
    task = Task(
        task_id=0,
        criticality=Criticality.HARD,
        period=1000,
        deadline=900,
        phase=0,
        priority=0,
        nodes={
            0: Node(
                task_id=0,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=1,
                mapped_resource=0,
            ),
        },
    )
    task.validate_dag()
    return task


def _build_minimal_hard_rta(hard_task: Task) -> HardRTAResult:
    return HardRTAResult(
        task_results={
            hard_task.task_id: TaskRTAResult(
                task_id=hard_task.task_id,
                deadline=hard_task.deadline,
                path_results={},
                worst_response_time=1.0,
                schedulable=True,
                delta_base={0: 5.0},
            )
        },
        schedulable=True,
    )


def _build_soft_cpu_task(
    task_id: int,
    *,
    period: int = 20,
    phase: int = 0,
    max_active_jobs: int = 2,
    execution_time: int = 3,
) -> Task:
    """Soft task with a single CPU source node (no FPGA)."""
    task = Task(
        task_id=task_id,
        criticality=Criticality.SOFT,
        period=period,
        phase=phase,
        priority=None,
        deadline=None,
        max_active_jobs=max_active_jobs,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=execution_time,
                mapped_resource=None,
            ),
        },
    )
    task.validate_dag()
    return task


def _build_soft_fpga_task(
    task_id: int,
    *,
    period: int = 20,
    phase: int = 0,
    max_active_jobs: int = 2,
    execution_time: int = 4,
) -> Task:
    """Soft task with a single FPGA source node."""
    task = Task(
        task_id=task_id,
        criticality=Criticality.SOFT,
        period=period,
        phase=phase,
        priority=None,
        deadline=None,
        max_active_jobs=max_active_jobs,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.FPGA,
                execution_time=execution_time,
                reconfiguration_time=2,
                mapped_resource=10,
            ),
        },
    )
    task.validate_dag()
    return task


def _build_soft_multi_source_task(
    task_id: int,
    *,
    period: int = 30,
    phase: int = 0,
    max_active_jobs: int = 2,
) -> Task:
    """Soft task with two independent source nodes: CPU (0) and FPGA (1), then a CPU sink (2)."""
    task = Task(
        task_id=task_id,
        criticality=Criticality.SOFT,
        period=period,
        phase=phase,
        priority=None,
        deadline=None,
        max_active_jobs=max_active_jobs,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=2,
                mapped_resource=None,
                successors={2},
            ),
            1: Node(
                task_id=task_id,
                node_id=1,
                node_type=NodeType.FPGA,
                execution_time=3,
                reconfiguration_time=1,
                mapped_resource=10,
                successors={2},
            ),
            2: Node(
                task_id=task_id,
                node_id=2,
                node_type=NodeType.CPU,
                execution_time=1,
                mapped_resource=None,
                predecessors={0, 1},
            ),
        },
    )
    task.validate_dag()
    return task


def _initialized_runtime(soft_tasks: list[Task], *, time: int = 0) -> RuntimeState:
    """Return a fully initialized RuntimeState for the given soft tasks at a given time."""
    platform = _build_platform()
    hard_task = _build_minimal_hard_task()
    hard_rta = _build_minimal_hard_rta(hard_task)
    state = initialize_runtime(
        hard_tasks=[hard_task],
        soft_tasks=soft_tasks,
        platform=platform,
        hard_rta_result=hard_rta,
    )
    state.time = time
    return state


# ── tests ─────────────────────────────────────────────────────────────────────


def test_arrival_stage_noop_at_non_arrival_time() -> None:
    """No job is created when time does not satisfy the periodic arrival condition."""
    task = _build_soft_cpu_task(1, period=20, phase=0)
    state = _initialized_runtime([task], time=1)  # 1 ≢ 0 (mod 20)

    soft_job_arrival_stage(state, soft_tasks=[task])

    assert state.next_soft_job_ids[1] == 1  # no id consumed
    assert state.active_soft_jobs[1] == {}
    assert len(state.soft_cpu_ready_queues[(1, 0)]) == 0


def test_arrival_stage_noop_before_phase() -> None:
    """No job is created when current time is before the task's phase."""
    task = _build_soft_cpu_task(1, period=10, phase=5)
    state = _initialized_runtime([task], time=3)  # 3 < phase=5

    soft_job_arrival_stage(state, soft_tasks=[task])

    assert state.next_soft_job_ids[1] == 1
    assert state.active_soft_jobs[1] == {}


def test_arrival_at_phase_creates_first_job_and_enqueues_cpu_source() -> None:
    """Arrival at time == phase allocates job_id=1 and creates an ActiveSoftJob."""
    task = _build_soft_cpu_task(1, period=20, phase=5, execution_time=3)
    state = _initialized_runtime([task], time=5)

    soft_job_arrival_stage(state, soft_tasks=[task])

    assert state.next_soft_job_ids[1] == 2
    assert 1 in state.active_soft_jobs[1]
    job = state.active_soft_jobs[1][1]
    assert job.task_id == 1
    assert job.job_id == 1
    assert job.release_time == 5
    assert job.remaining_pred_count[0] == 0  # source node

    queue = state.soft_cpu_ready_queues[(1, 0)]
    assert len(queue) == 1
    entry = queue[0]
    assert entry.node.task_id == 1
    assert entry.node.job_id == 1
    assert entry.node.node_id == 0
    assert entry.remaining_time == 3


def test_arrival_at_periodic_time_creates_new_job() -> None:
    """Arrival at phase + k * period creates a new job each period."""
    task = _build_soft_cpu_task(1, period=10, phase=3, max_active_jobs=5)
    state = _initialized_runtime([task], time=3)
    soft_job_arrival_stage(state, soft_tasks=[task])

    state.time = 13  # phase + 1 * period
    soft_job_arrival_stage(state, soft_tasks=[task])

    state.time = 23  # phase + 2 * period
    soft_job_arrival_stage(state, soft_tasks=[task])

    assert state.next_soft_job_ids[1] == 4  # 3 arrivals consumed
    assert set(state.active_soft_jobs[1].keys()) == {1, 2, 3}
    assert len(state.soft_cpu_ready_queues[(1, 0)]) == 3


def test_arrival_enqueues_cpu_source_node_with_correct_remaining_time() -> None:
    """CPU source node entry has remaining_time equal to node.execution_time."""
    task = _build_soft_cpu_task(1, period=20, phase=0, execution_time=7)
    state = _initialized_runtime([task], time=0)

    soft_job_arrival_stage(state, soft_tasks=[task])

    entry = state.soft_cpu_ready_queues[(1, 0)][0]
    assert isinstance(entry, SoftCPUReadyEntry)
    assert entry.remaining_time == 7
    assert entry.node == SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0)


def test_arrival_enqueues_fpga_source_node_and_does_not_create_batch() -> None:
    """FPGA source node enters FPGA ready queue; soft_fpga_schedule stays empty."""
    task = _build_soft_fpga_task(1, period=20, phase=0)
    state = _initialized_runtime([task], time=0)

    soft_job_arrival_stage(state, soft_tasks=[task])

    fpga_queue = state.soft_fpga_ready_queues[(1, 0)]
    assert len(fpga_queue) == 1
    assert fpga_queue[0] == SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0)
    assert len(state.soft_fpga_schedule) == 0


def test_arrival_multi_source_dag_enqueues_all_source_nodes_only() -> None:
    """Multi-source DAG: both source nodes enter queues; non-source node 2 is not enqueued."""
    task = _build_soft_multi_source_task(1, period=30, phase=0)
    state = _initialized_runtime([task], time=0)

    soft_job_arrival_stage(state, soft_tasks=[task])

    assert len(state.soft_cpu_ready_queues[(1, 0)]) == 1   # node 0 (CPU source)
    assert len(state.soft_fpga_ready_queues[(1, 1)]) == 1  # node 1 (FPGA source)
    assert len(state.soft_cpu_ready_queues[(1, 2)]) == 0   # node 2 (non-source sink)


def test_arrival_accepted_when_capacity_not_full() -> None:
    """Job is accepted when active count is below max_active_jobs."""
    task = _build_soft_cpu_task(1, period=5, phase=0, max_active_jobs=2)
    state = _initialized_runtime([task], time=0)
    # pre-populate one active job manually
    state.active_soft_jobs[1][99] = ActiveSoftJob(
        task_id=1, job_id=99, release_time=0, remaining_pred_count={0: 0}
    )
    state.next_soft_job_ids[1] = 1  # still at first arrival

    soft_job_arrival_stage(state, soft_tasks=[task])

    assert state.next_soft_job_ids[1] == 2  # id consumed
    assert 1 in state.active_soft_jobs[1]
    assert len(state.soft_cpu_ready_queues[(1, 0)]) == 1


def test_arrival_dropped_when_capacity_full_but_job_id_still_consumed() -> None:
    """When capacity is full, job id increments but no ActiveSoftJob is created."""
    task = _build_soft_cpu_task(1, period=5, phase=0, max_active_jobs=2)
    state = _initialized_runtime([task], time=0)
    # pre-fill capacity
    state.active_soft_jobs[1][97] = ActiveSoftJob(
        task_id=1, job_id=97, release_time=0, remaining_pred_count={0: 0}
    )
    state.active_soft_jobs[1][98] = ActiveSoftJob(
        task_id=1, job_id=98, release_time=0, remaining_pred_count={0: 0}
    )
    state.next_soft_job_ids[1] = 1

    soft_job_arrival_stage(state, soft_tasks=[task])

    assert state.next_soft_job_ids[1] == 2          # id consumed
    assert 1 not in state.active_soft_jobs[1]       # no new ActiveSoftJob
    assert set(state.active_soft_jobs[1].keys()) == {97, 98}  # existing jobs intact
    assert len(state.soft_cpu_ready_queues[(1, 0)]) == 0


def test_dropped_job_id_is_not_reused_by_subsequent_accepted_arrival() -> None:
    """Job id tracks true arrival count even when some arrivals are dropped."""
    task = _build_soft_cpu_task(1, period=5, phase=0, max_active_jobs=1)
    state = _initialized_runtime([task], time=0)

    # arrival 1 at t=0: accepted (job_id=1)
    soft_job_arrival_stage(state, soft_tasks=[task])
    assert state.next_soft_job_ids[1] == 2
    assert 1 in state.active_soft_jobs[1]

    # arrival 2 at t=5: dropped (capacity full); job_id=2 consumed
    state.time = 5
    soft_job_arrival_stage(state, soft_tasks=[task])
    assert state.next_soft_job_ids[1] == 3
    assert 2 not in state.active_soft_jobs[1]

    # manually clear capacity (simulate job 1 completing)
    del state.active_soft_jobs[1][1]

    # arrival 3 at t=10: accepted — must use job_id=3, not 2
    state.time = 10
    soft_job_arrival_stage(state, soft_tasks=[task])
    assert state.next_soft_job_ids[1] == 4
    assert 3 in state.active_soft_jobs[1]
    assert 2 not in state.active_soft_jobs[1]


def test_multiple_soft_tasks_arrive_independently() -> None:
    """Two soft tasks at the same time receive independent job ids and queue entries."""
    task_a = _build_soft_cpu_task(1, period=10, phase=0)
    task_b = _build_soft_cpu_task(2, period=10, phase=0, execution_time=7)
    state = _initialized_runtime([task_a, task_b], time=0)

    soft_job_arrival_stage(state, soft_tasks=[task_a, task_b])

    assert state.next_soft_job_ids[1] == 2
    assert state.next_soft_job_ids[2] == 2
    assert 1 in state.active_soft_jobs[1]
    assert 1 in state.active_soft_jobs[2]
    assert state.active_soft_jobs[2][1].release_time == 0
    entry_b = state.soft_cpu_ready_queues[(2, 0)][0]
    assert entry_b.remaining_time == 7
    assert entry_b.node.task_id == 2


def test_arrival_does_not_modify_isolated_state_fields() -> None:
    """Arrival stage must not mutate hard_schedule, soft_fpga_schedule, resource_executions,
    rec_execution, rp_state, time, or next_batch_id."""
    task = _build_soft_cpu_task(1, period=10, phase=0)
    state = _initialized_runtime([task], time=0)

    hard_schedule_before = state.hard_schedule
    fpga_sched_len_before = len(state.soft_fpga_schedule)
    exec_snapshot = dict(state.resource_executions)
    rec_before = state.rec_execution
    rp_state_before = dict(state.rp_state)
    next_batch_before = state.next_batch_id

    soft_job_arrival_stage(state, soft_tasks=[task])

    assert state.hard_schedule is hard_schedule_before
    assert len(state.soft_fpga_schedule) == fpga_sched_len_before
    assert state.resource_executions == exec_snapshot
    assert state.rec_execution == rec_before
    assert state.rp_state == rp_state_before
    assert state.time == 0
    assert state.next_batch_id == next_batch_before


# ── input validation tests ────────────────────────────────────────────────────


def test_validation_rejects_hard_task() -> None:
    hard_task = _build_minimal_hard_task()
    soft_task = _build_soft_cpu_task(1)
    state = _initialized_runtime([soft_task])
    with pytest.raises(ValueError, match="not a soft task"):
        soft_job_arrival_stage(state, soft_tasks=[soft_task, hard_task])


def test_validation_rejects_none_max_active_jobs() -> None:
    soft_task = _build_soft_cpu_task(1)
    state = _initialized_runtime([soft_task])
    bad_task = Task(
        task_id=2,
        criticality=Criticality.SOFT,
        period=10,
        phase=0,
        priority=None,
        deadline=None,
        max_active_jobs=None,
        nodes={
            0: Node(task_id=2, node_id=0, node_type=NodeType.CPU, execution_time=1, mapped_resource=None)
        },
    )
    bad_task.validate_dag()
    state.next_soft_job_ids[2] = 1
    state.active_soft_jobs[2] = {}
    state.soft_cpu_ready_queues[(2, 0)] = deque()
    with pytest.raises(ValueError, match="max_active_jobs"):
        soft_job_arrival_stage(state, soft_tasks=[soft_task, bad_task])


def test_validation_rejects_zero_max_active_jobs() -> None:
    soft_task = _build_soft_cpu_task(1)
    state = _initialized_runtime([soft_task])
    bad_task = Task(
        task_id=2,
        criticality=Criticality.SOFT,
        period=10,
        phase=0,
        priority=None,
        deadline=None,
        max_active_jobs=0,
        nodes={
            0: Node(task_id=2, node_id=0, node_type=NodeType.CPU, execution_time=1, mapped_resource=None)
        },
    )
    bad_task.validate_dag()
    state.next_soft_job_ids[2] = 1
    state.active_soft_jobs[2] = {}
    state.soft_cpu_ready_queues[(2, 0)] = deque()
    with pytest.raises(ValueError, match="max_active_jobs"):
        soft_job_arrival_stage(state, soft_tasks=[soft_task, bad_task])


def test_validation_rejects_duplicate_task_id_in_list() -> None:
    task_a = _build_soft_cpu_task(1)
    task_b = _build_soft_cpu_task(1)  # same task_id
    state = _initialized_runtime([task_a])
    with pytest.raises(ValueError, match="Duplicate"):
        soft_job_arrival_stage(state, soft_tasks=[task_a, task_b])


def test_validation_rejects_unregistered_soft_task() -> None:
    """Task not registered in runtime_state.next_soft_job_ids raises ValueError."""
    task = _build_soft_cpu_task(1)
    state = _initialized_runtime([])  # soft tasks list is empty

    # state has no entry for task_id=1
    with pytest.raises(ValueError, match="not registered"):
        soft_job_arrival_stage(state, soft_tasks=[task])


def test_validation_rejects_missing_cpu_ready_queue_key() -> None:
    """If the CPU ready queue for a soft node is missing, raise ValueError."""
    task = _build_soft_cpu_task(1)
    state = _initialized_runtime([task])
    del state.soft_cpu_ready_queues[(1, 0)]  # remove the preinitialized queue

    with pytest.raises(ValueError, match="Soft CPU ready queue missing"):
        soft_job_arrival_stage(state, soft_tasks=[task])


def test_validation_rejects_dict_key_mismatch() -> None:
    """Dict key must match task.task_id."""
    task = _build_soft_cpu_task(1)
    state = _initialized_runtime([task])
    with pytest.raises(ValueError, match="does not match"):
        soft_job_arrival_stage(state, soft_tasks={99: task})  # wrong key
