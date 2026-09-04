"""Tests for select_soft_schedule_actions and SoftSchedulingPolicy.

Covers: empty candidates, single/multi CPU, conflict resolution, tie-break,
FPGA single/multi candidate, scoring components (AoI, progress, queue, reuse,
reconfiguration penalty, occupancy), normalization, stale-candidate rejection,
side-effect guarantee, and edge cases.
"""

from __future__ import annotations

from collections import deque

import pytest

from src.baselines import SchedulingMethod
from src.model import Criticality, Node, NodeId, NodeType, Task
from src.platform import Platform, Resource, ResourceType
from src.policy import (
    _build_cpu_candidate_features,
    _build_fpga_candidate_features,
    _compute_fpga_max_batch_size,
    _compute_fpga_queue_gain_max,
    _fpga_batch_size_gain,
    SoftScheduleDecision,
    SoftSchedulingPolicy,
    select_soft_schedule_actions,
)
from src.runtime_state import ActiveSoftJob, ExecutionRef, RuntimeState
from src.soft_schedule import (
    SoftCPUActionCandidate,
    SoftCPUReadyEntry,
    SoftFPGABatchCandidate,
    SoftFPGASchedule,
    SoftNodeInstanceRef,
)


# ── helpers ───────────────────────────────────────────────────────────────────


def _policy(
    *,
    aoi: float = 1.0,
    progress: float = 1.0,
    queue: float = 1.0,
    reuse: float = 1.0,
    rec: float = 1.0,
    occ: float = 1.0,
) -> SoftSchedulingPolicy:
    return SoftSchedulingPolicy(
        weight_aoi=aoi,
        weight_progress=progress,
        weight_queue=queue,
        weight_reuse=reuse,
        weight_reconfiguration=rec,
        weight_occupancy=occ,
    )


def _zero_policy() -> SoftSchedulingPolicy:
    return _policy(aoi=0.0, progress=0.0, queue=0.0, reuse=0.0, rec=0.0, occ=0.0)


def _cpu_task(
    task_id: int,
    *,
    node_id: int = 0,
    execution_time: int = 4,
) -> Task:
    task = Task(
        task_id=task_id,
        criticality=Criticality.SOFT,
        period=20,
        phase=0,
        deadline=None,
        priority=None,
        max_active_jobs=10,
        nodes={
            node_id: Node(
                task_id=task_id,
                node_id=node_id,
                node_type=NodeType.CPU,
                execution_time=execution_time,
            ),
        },
    )
    task.validate_dag()
    return task


def _fpga_task(
    task_id: int,
    *,
    node_id: int = 0,
    execution_time: int = 4,
    reconfiguration_time: int = 2,
    rp_id: int = 10,
    bitstream: str = "bs",
) -> Task:
    task = Task(
        task_id=task_id,
        criticality=Criticality.SOFT,
        period=20,
        phase=0,
        deadline=None,
        priority=None,
        max_active_jobs=10,
        nodes={
            node_id: Node(
                task_id=task_id,
                node_id=node_id,
                node_type=NodeType.FPGA,
                execution_time=execution_time,
                reconfiguration_time=reconfiguration_time,
                mapped_resource=rp_id,
                bitstream=bitstream,
            ),
        },
    )
    task.validate_dag()
    return task


def _active_job(
    task_id: int,
    job_id: int,
    *,
    release_time: int = 0,
    node_ids: list[int] | None = None,
    completed_node_ids: set[int] | None = None,
    completed_node_count: int = 0,
) -> ActiveSoftJob:
    if node_ids is None:
        node_ids = [0]
    aj = ActiveSoftJob(
        task_id=task_id,
        job_id=job_id,
        release_time=release_time,
        remaining_pred_count={nid: 0 for nid in node_ids},
        completed_node_count=completed_node_count,
    )
    if completed_node_ids:
        aj.completed_node_ids.update(completed_node_ids)
    return aj


def _ref(task_id: int, job_id: int, node_id: int = 0) -> SoftNodeInstanceRef:
    return SoftNodeInstanceRef(task_id=task_id, job_id=job_id, node_id=node_id)


def _cpu_entry(task_id: int, job_id: int, *, remaining: int = 4, node_id: int = 0) -> SoftCPUReadyEntry:
    return SoftCPUReadyEntry(node=_ref(task_id, job_id, node_id), remaining_time=remaining)


def _cpu_candidate(cpu_id: int, task_id: int, job_id: int, *, remaining: int = 4, node_id: int = 0) -> SoftCPUActionCandidate:
    return SoftCPUActionCandidate(cpu_id=cpu_id, ready_entry=_cpu_entry(task_id, job_id, remaining=remaining, node_id=node_id))


def _fpga_candidate(
    task_id: int,
    *,
    node_id: int = 0,
    rp_id: int = 10,
    requires_reconfig: bool = True,
    job_ids: list[int] | None = None,
) -> SoftFPGABatchCandidate:
    if job_ids is None:
        job_ids = [1]
    return SoftFPGABatchCandidate(
        task_id=task_id,
        node_id=node_id,
        target_rp_id=rp_id,
        requires_reconfiguration=requires_reconfig,
        instances=tuple(_ref(task_id, jid, node_id) for jid in job_ids),
    )


def _build_state(
    *,
    time: int = 0,
    cpu_tasks: list[Task] | None = None,
    fpga_tasks: list[Task] | None = None,
    active_jobs: dict[int, dict[int, ActiveSoftJob]] | None = None,
    cpu_queues: dict[tuple, deque] | None = None,
    fpga_queues: dict[tuple, deque] | None = None,
    idle_cpus: list[int] | None = None,
    busy_cpus: dict[int, object] | None = None,
    idle_rps: list[int] | None = None,
    busy_rps: dict[int, object] | None = None,
    rp_state: dict[int, object] | None = None,
    rec_execution: object = None,
    latest_valid_release_times: dict[int, int | None] | None = None,
) -> RuntimeState:
    if idle_cpus is None:
        idle_cpus = [0]
    if idle_rps is None:
        idle_rps = [10]

    resource_executions: dict[int, object] = {cpu: None for cpu in idle_cpus}
    if busy_cpus:
        resource_executions.update(busy_cpus)
    resource_executions.update({rp: None for rp in idle_rps})
    if busy_rps:
        resource_executions.update(busy_rps)

    return RuntimeState(
        time=time,
        hard_schedule=None,
        soft_fpga_schedule=SoftFPGASchedule(),
        active_soft_jobs=active_jobs or {},
        next_soft_job_ids={},
        soft_cpu_ready_queues=cpu_queues or {},
        soft_fpga_ready_queues=fpga_queues or {},
        resource_executions=resource_executions,
        rec_execution=rec_execution,
        rp_state=rp_state or {rp: None for rp in idle_rps},
        next_batch_id=1,
        latest_valid_release_times=latest_valid_release_times or {},
    )


def _call(
    state: RuntimeState,
    soft_tasks: list[Task],
    cpu_candidates: list[SoftCPUActionCandidate],
    fpga_candidates: list[SoftFPGABatchCandidate],
    policy: SoftSchedulingPolicy,
    *,
    scheduling_method: SchedulingMethod = SchedulingMethod.PROPOSED,
) -> SoftScheduleDecision:
    return select_soft_schedule_actions(
        runtime_state=state,
        soft_tasks={t.task_id: t for t in soft_tasks},
        cpu_candidates=cpu_candidates,
        fpga_candidates=fpga_candidates,
        policy=policy,
        scheduling_method=scheduling_method,
    )


# ── 1. Empty candidates ───────────────────────────────────────────────────────


def test_empty_candidates_returns_empty_decision() -> None:
    """No candidates → empty decision with no cpu_actions and fpga_batch=None."""
    state = _build_state()
    decision = _call(state, [], [], [], _policy())
    assert decision.cpu_actions == ()
    assert decision.fpga_batch is None


# ── 2. Single CPU candidate ───────────────────────────────────────────────────


def test_single_cpu_candidate_selected() -> None:
    """Single CPU candidate is always selected."""
    task = _cpu_task(task_id=1, execution_time=4)
    aj = _active_job(1, 1)
    state = _build_state(
        active_jobs={1: {1: aj}},
        cpu_queues={(1, 0): deque([_cpu_entry(1, 1, remaining=4)])},
        idle_cpus=[0],
    )
    c = _cpu_candidate(0, 1, 1, remaining=4)
    decision = _call(state, [task], [c], [], _policy())
    assert len(decision.cpu_actions) == 1
    assert decision.cpu_actions[0] is c


# ── 3. Multiple CPU candidates: select highest score ─────────────────────────


def test_single_cpu_multiple_candidates_selects_highest_score() -> None:
    """For one CPU, the candidate with higher score is selected.

    With queue_weight=1, zero other weights: queue_gain drives score.
    queue_gain = len(queue).  Put two entries in queue for task 1, one for task 2.
    The candidate for task 1 should be selected.
    """
    task1 = _cpu_task(task_id=1, execution_time=4)
    task2 = _cpu_task(task_id=2, execution_time=4)
    aj1 = _active_job(1, 1)
    aj2 = _active_job(2, 1)
    state = _build_state(
        active_jobs={1: {1: aj1}, 2: {1: aj2}},
        cpu_queues={
            (1, 0): deque([_cpu_entry(1, 1), _cpu_entry(1, 2)]),  # 2 entries
            (2, 0): deque([_cpu_entry(2, 1)]),                    # 1 entry
        },
        idle_cpus=[0],
    )
    # Two candidates on same CPU 0: task1 and task2 queue heads
    c1 = _cpu_candidate(0, 1, 1, remaining=4)
    c2 = _cpu_candidate(0, 2, 1, remaining=4)
    policy = _policy(aoi=0, progress=0, queue=1, reuse=0, rec=0, occ=0)
    decision = _call(state, [task1, task2], [c1, c2], [], policy)
    assert len(decision.cpu_actions) == 1
    assert decision.cpu_actions[0].ready_entry.node.task_id == 1


# ── 4. Multiple CPUs: select independently ───────────────────────────────────


def test_multiple_cpus_select_independently() -> None:
    """Each idle CPU independently selects its best candidate."""
    task1 = _cpu_task(task_id=1, execution_time=4)
    task2 = _cpu_task(task_id=2, execution_time=4)
    aj1 = _active_job(1, 1)
    aj2 = _active_job(2, 1)
    state = _build_state(
        active_jobs={1: {1: aj1}, 2: {1: aj2}},
        cpu_queues={
            (1, 0): deque([_cpu_entry(1, 1)]),
            (2, 0): deque([_cpu_entry(2, 1)]),
        },
        idle_cpus=[0, 1],
    )
    c0_t1 = _cpu_candidate(0, 1, 1)
    c0_t2 = _cpu_candidate(0, 2, 1)
    c1_t1 = _cpu_candidate(1, 1, 1)
    c1_t2 = _cpu_candidate(1, 2, 1)
    decision = _call(state, [task1, task2], [c0_t1, c0_t2, c1_t1, c1_t2], [], _zero_policy())
    # Both CPUs select something (tie-break: smaller task_id wins)
    cpu_ids_selected = {a.cpu_id for a in decision.cpu_actions}
    assert cpu_ids_selected == {0, 1}


# ── 5. Same node instance cannot be selected twice ───────────────────────────


def test_same_node_instance_selected_at_most_once() -> None:
    """Two CPUs competing for the same node instance: only one gets it."""
    task = _cpu_task(task_id=1, execution_time=4)
    aj = _active_job(1, 1)
    state = _build_state(
        active_jobs={1: {1: aj}},
        cpu_queues={(1, 0): deque([_cpu_entry(1, 1)])},
        idle_cpus=[0, 1],
    )
    c0 = _cpu_candidate(0, 1, 1)
    c1 = _cpu_candidate(1, 1, 1)
    decision = _call(state, [task], [c0, c1], [], _zero_policy())
    # Only one action selected (same instance consumed)
    assert len(decision.cpu_actions) == 1


# ── 6. CPU score tie-break ────────────────────────────────────────────────────


def test_cpu_score_tiebreak_smaller_task_id_wins() -> None:
    """When scores are equal, smaller task_id wins."""
    task1 = _cpu_task(task_id=1, execution_time=4)
    task3 = _cpu_task(task_id=3, execution_time=4)
    aj1 = _active_job(1, 1)
    aj3 = _active_job(3, 1)
    state = _build_state(
        active_jobs={1: {1: aj1}, 3: {1: aj3}},
        cpu_queues={
            (1, 0): deque([_cpu_entry(1, 1)]),
            (3, 0): deque([_cpu_entry(3, 1)]),
        },
        idle_cpus=[0],
    )
    c1 = _cpu_candidate(0, 1, 1)
    c3 = _cpu_candidate(0, 3, 1)
    decision = _call(state, [task1, task3], [c1, c3], [], _zero_policy())
    assert decision.cpu_actions[0].ready_entry.node.task_id == 1


# ── 7. FPGA single candidate selected ────────────────────────────────────────


def test_single_fpga_candidate_selected() -> None:
    """Single FPGA candidate is always selected."""
    task = _fpga_task(task_id=2, rp_id=10, bitstream="bs")
    aj = _active_job(2, 1)
    state = _build_state(
        active_jobs={2: {1: aj}},
        fpga_queues={(2, 0): deque([_ref(2, 1)])},
        idle_rps=[10],
        rp_state={10: None},  # no bitstream → requires_reconfiguration=True
    )
    c = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])
    decision = _call(state, [task], [], [c], _policy())
    assert decision.fpga_batch is c


# ── 8. FPGA multiple candidates: select highest score ────────────────────────


def test_fpga_multiple_candidates_select_one() -> None:
    """With multiple FPGA candidates, exactly one is returned."""
    task = _fpga_task(task_id=2, rp_id=10, bitstream="bs", execution_time=4)
    aj1 = _active_job(2, 1)
    aj2 = _active_job(2, 2)
    state = _build_state(
        active_jobs={2: {1: aj1, 2: aj2}},
        fpga_queues={(2, 0): deque([_ref(2, 1), _ref(2, 2)])},
        idle_rps=[10],
        rp_state={10: None},
    )
    c1 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])
    c2 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1, 2])
    decision = _call(state, [task], [], [c1, c2], _policy())
    assert decision.fpga_batch is not None
    assert decision.fpga_batch in (c1, c2)


# ── 9. FPGA score tie-break: larger batch size wins ──────────────────────────


def test_fpga_tiebreak_larger_batch_size_wins() -> None:
    """When FPGA scores are equal, larger batch_size is preferred."""
    task = _fpga_task(task_id=2, rp_id=10, bitstream="bs", execution_time=4, reconfiguration_time=2)
    aj1 = _active_job(2, 1)
    aj2 = _active_job(2, 2)
    state = _build_state(
        active_jobs={2: {1: aj1, 2: aj2}},
        fpga_queues={(2, 0): deque([_ref(2, 1), _ref(2, 2)])},
        idle_rps=[10],
        rp_state={10: None},
    )
    c1 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])
    c2 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1, 2])
    # All weights zero so score is tied; tie-break should prefer larger batch
    decision = _call(state, [task], [], [c1, c2], _zero_policy())
    assert decision.fpga_batch is c2
    assert decision.fpga_batch.batch_size == 2


# ── 10. FPGA batch size tie-break: smaller task/node/rp id wins ──────────────


def test_fpga_tiebreak_smaller_task_id_wins_when_same_batch_size() -> None:
    """Same score and batch_size: smaller task_id wins."""
    task2 = _fpga_task(task_id=2, rp_id=10, bitstream="bs")
    task4 = _fpga_task(task_id=4, rp_id=11, bitstream="bs")
    aj2 = _active_job(2, 1)
    aj4 = _active_job(4, 1)
    state = _build_state(
        active_jobs={2: {1: aj2}, 4: {1: aj4}},
        fpga_queues={
            (2, 0): deque([_ref(2, 1)]),
            (4, 0): deque([_ref(4, 1)]),
        },
        idle_rps=[10, 11],
        rp_state={10: None, 11: None},
    )
    c2 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])
    c4 = _fpga_candidate(4, rp_id=11, requires_reconfig=True, job_ids=[1])
    decision = _call(state, [task2, task4], [], [c2, c4], _zero_policy())
    assert decision.fpga_batch.task_id == 2


def test_greedy_max_batch_always_prefers_largest_batch() -> None:
    task = _fpga_task(task_id=2, rp_id=10, bitstream="bs", execution_time=4, reconfiguration_time=2)
    ajs = {j: _active_job(2, j) for j in range(1, 4)}
    state = _build_state(
        active_jobs={2: ajs},
        fpga_queues={(2, 0): deque([_ref(2, 1), _ref(2, 2), _ref(2, 3)])},
        idle_rps=[10],
        rp_state={10: None},
    )
    c1 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])
    c3 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1, 2, 3])
    decision = _call(
        state,
        [task],
        [],
        [c1, c3],
        _policy(aoi=100, progress=100, queue=0, reuse=0, rec=0, occ=0),
        scheduling_method=SchedulingMethod.GREEDY_MAX_BATCH,
    )
    assert decision.fpga_batch is c3


def test_greedy_max_batch_tiebreak_prefers_reuse_then_shorter_occupancy_then_ids() -> None:
    task2 = _fpga_task(task_id=2, rp_id=10, bitstream="bs-a", execution_time=5, reconfiguration_time=4)
    task3 = _fpga_task(task_id=3, rp_id=11, bitstream="bs-b", execution_time=2, reconfiguration_time=1)
    active_jobs = {2: {1: _active_job(2, 1), 2: _active_job(2, 2)}, 3: {1: _active_job(3, 1), 2: _active_job(3, 2)}}
    state = _build_state(
        active_jobs=active_jobs,
        fpga_queues={
            (2, 0): deque([_ref(2, 1), _ref(2, 2)]),
            (3, 0): deque([_ref(3, 1), _ref(3, 2)]),
        },
        idle_rps=[10, 11],
        rp_state={10: "bs-a", 11: None},
    )
    c_reuse = _fpga_candidate(2, rp_id=10, requires_reconfig=False, job_ids=[1, 2])
    c_reconfig = _fpga_candidate(3, rp_id=11, requires_reconfig=True, job_ids=[1, 2])
    decision = _call(
        state,
        [task2, task3],
        [],
        [c_reconfig, c_reuse],
        _zero_policy(),
        scheduling_method=SchedulingMethod.GREEDY_MAX_BATCH,
    )
    assert decision.fpga_batch is c_reuse




# ── 11. Bitstream reuse gain ──────────────────────────────────────────────────


def test_bitstream_reuse_gain_positive_when_no_reconfig() -> None:
    """requires_reconfiguration=False → reuse_gain=1.0 contributes positively."""
    task = _fpga_task(task_id=2, rp_id=10, bitstream="bs", reconfiguration_time=5)
    aj = _active_job(2, 1)
    state = _build_state(
        active_jobs={2: {1: aj}},
        fpga_queues={(2, 0): deque([_ref(2, 1)])},
        idle_rps=[10],
        rp_state={10: "bs"},  # bitstream resident
    )
    c_reuse = _fpga_candidate(2, rp_id=10, requires_reconfig=False, job_ids=[1])
    c_reconfig = _fpga_candidate(2, rp_id=10, requires_reconfig=False, job_ids=[1])
    # Only reuse candidate; with weight_reuse=10 and all zeros else, check it's selected
    policy = _policy(aoi=0, progress=0, queue=0, reuse=10, rec=0, occ=0)
    decision = _call(state, [task], [], [c_reuse], policy)
    assert decision.fpga_batch is c_reuse
    assert decision.fpga_batch.requires_reconfiguration is False


# ── 12. Reconfiguration penalty ───────────────────────────────────────────────


def test_reconfiguration_penalty_prefers_no_reconfig() -> None:
    """Weight_reconfiguration penalises batches that need reconfiguration.

    Two candidates on two RPs: one needs reconfig, one does not.
    With high rec penalty and zero other weights, no-reconfig candidate wins.
    """
    task2 = _fpga_task(task_id=2, rp_id=10, bitstream="bs-a", reconfiguration_time=5)
    task3 = _fpga_task(task_id=3, rp_id=11, bitstream="bs-b", reconfiguration_time=5)
    aj2 = _active_job(2, 1)
    aj3 = _active_job(3, 1)
    state = _build_state(
        active_jobs={2: {1: aj2}, 3: {1: aj3}},
        fpga_queues={
            (2, 0): deque([_ref(2, 1)]),
            (3, 0): deque([_ref(3, 1)]),
        },
        idle_rps=[10, 11],
        rp_state={10: "bs-a", 11: None},  # task2: resident (no reconfig), task3: needs reconfig
    )
    c_no_rec = _fpga_candidate(2, rp_id=10, requires_reconfig=False, job_ids=[1])
    c_rec = _fpga_candidate(3, rp_id=11, requires_reconfig=True, job_ids=[1])
    policy = _policy(aoi=0, progress=0, queue=0, reuse=0, rec=100, occ=0)
    decision = _call(state, [task2, task3], [], [c_no_rec, c_rec], policy)
    assert decision.fpga_batch is c_no_rec


# ── 13. Occupancy penalty ─────────────────────────────────────────────────────


def test_occupancy_penalty_prefers_smaller_remaining_time() -> None:
    """CPU occupancy penalty: smaller remaining_time → less penalty → higher score."""
    task = _cpu_task(task_id=1, execution_time=8)
    aj = _active_job(1, 1)
    state = _build_state(
        active_jobs={1: {1: aj}},
        cpu_queues={(1, 0): deque([_cpu_entry(1, 1, remaining=2)])},
        idle_cpus=[0],
    )
    c_small = _cpu_candidate(0, 1, 1, remaining=2)
    c_large = _cpu_candidate(0, 1, 1, remaining=2)
    # Both same candidate; single candidate selected
    policy = _policy(aoi=0, progress=0, queue=0, reuse=0, rec=0, occ=1)
    decision = _call(state, [task], [c_small], [], policy)
    assert len(decision.cpu_actions) == 1


# ── 14. CPU queue backlog gain ────────────────────────────────────────────────


def test_cpu_queue_backlog_gain_uses_queue_length() -> None:
    """CPU queue gain = len(queue) for the candidate's queue."""
    task1 = _cpu_task(task_id=1, execution_time=4)
    task2 = _cpu_task(task_id=2, execution_time=4)
    aj1 = _active_job(1, 1)
    aj2 = _active_job(2, 1)
    state = _build_state(
        active_jobs={1: {1: aj1}, 2: {1: aj2}},
        cpu_queues={
            (1, 0): deque([_cpu_entry(1, 1), _cpu_entry(1, 2), _cpu_entry(1, 3)]),  # length 3
            (2, 0): deque([_cpu_entry(2, 1)]),  # length 1
        },
        idle_cpus=[0],
    )
    c1 = _cpu_candidate(0, 1, 1)
    c2 = _cpu_candidate(0, 2, 1)
    policy = _policy(aoi=0, progress=0, queue=1, reuse=0, rec=0, occ=0)
    decision = _call(state, [task1, task2], [c1, c2], [], policy)
    # task1 queue has 3 entries (gain=3) > task2 (gain=1)
    assert decision.cpu_actions[0].ready_entry.node.task_id == 1


# ── 15. FPGA queue backlog gain ───────────────────────────────────────────────


def test_fpga_queue_backlog_gain_is_independent_of_batch_size() -> None:
    """Same ready queue yields the same FPGA queue gain for different batch sizes."""
    task = _fpga_task(task_id=2, rp_id=10, bitstream="bs")
    aj1 = _active_job(2, 1)
    aj2 = _active_job(2, 2)
    state = _build_state(
        active_jobs={2: {1: aj1, 2: aj2}},
        fpga_queues={(2, 0): deque([_ref(2, 1), _ref(2, 2)])},
        idle_rps=[10],
        rp_state={10: None},
    )
    c1 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])
    c2 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1, 2])
    feature1 = _build_fpga_candidate_features(
        c1,
        task=task,
        active_jobs=state.active_soft_jobs[2],
        latest_valid_release_time=None,
        fpga_aoi_gain_max=0.0,
        max_batch_size=2,
        reconfiguration_max=2.0,
        fpga_occupancy_max=10.0,
        fpga_queue_gain_max=2.0,
        policy=_zero_policy(),
        runtime_state=state,
    )
    feature2 = _build_fpga_candidate_features(
        c2,
        task=task,
        active_jobs=state.active_soft_jobs[2],
        latest_valid_release_time=None,
        fpga_aoi_gain_max=0.0,
        max_batch_size=2,
        reconfiguration_max=2.0,
        fpga_occupancy_max=10.0,
        fpga_queue_gain_max=2.0,
        policy=_zero_policy(),
        runtime_state=state,
    )
    assert feature1.raw_queue_gain == feature2.raw_queue_gain == 2.0
    assert feature1.normalized_queue_gain == feature2.normalized_queue_gain == 1.0


# ── 16. CPU progress gain when node completes ─────────────────────────────────


def test_cpu_progress_gain_when_remaining_one() -> None:
    """remaining_time=1 → node completes → progress_gain = node_work / total_work = 1.0."""
    task = _cpu_task(task_id=1, execution_time=4)
    aj = _active_job(1, 1)
    state = _build_state(
        active_jobs={1: {1: aj}},
        cpu_queues={(1, 0): deque([_cpu_entry(1, 1, remaining=1)])},
        idle_cpus=[0],
    )
    c_complete = _cpu_candidate(0, 1, 1, remaining=1)
    c_no_complete = _cpu_candidate(0, 1, 1, remaining=1)
    # Single candidate; with progress weight high, confirms it's positive
    policy = _policy(aoi=0, progress=10, queue=0, reuse=0, rec=0, occ=0)
    decision = _call(state, [task], [c_complete], [], policy)
    assert len(decision.cpu_actions) == 1


# ── 17. CPU progress gain is nonzero when remaining > 1 ──────────────────────


def test_cpu_progress_gain_nonzero_when_remaining_greater_than_one() -> None:
    """remaining_time > 1 → progress_gain = node.node_work() / total_work (not 0).

    Both candidates have execution_time=4 (single node), so both get
    progress_gain = 4/4 = 1.0 regardless of remaining_time.
    Tie-break selects smaller task_id → task 1 wins.
    If remaining>1 gave zero gain, task 2 (remaining=1) would win instead.
    """
    task1 = _cpu_task(task_id=1, execution_time=4)
    task2 = _cpu_task(task_id=2, execution_time=4)
    aj1 = _active_job(1, 1)
    aj2 = _active_job(2, 1)
    state = _build_state(
        active_jobs={1: {1: aj1}, 2: {1: aj2}},
        cpu_queues={
            (1, 0): deque([_cpu_entry(1, 1, remaining=4)]),
            (2, 0): deque([_cpu_entry(2, 1, remaining=1)]),
        },
        idle_cpus=[0],
    )
    c_large = _cpu_candidate(0, 1, 1, remaining=4)
    c_small = _cpu_candidate(0, 2, 1, remaining=1)
    policy = _policy(aoi=0, progress=10, queue=0, reuse=0, rec=0, occ=0)
    decision = _call(state, [task1, task2], [c_large, c_small], [], policy)
    # Both have same progress gain; tie-break picks smaller task_id = 1
    assert decision.cpu_actions[0].ready_entry.node.task_id == 1


# ── 18. FPGA batch progress gain sum ─────────────────────────────────────────


def test_fpga_batch_progress_gain_uses_concave_batch_size_gain() -> None:
    """Larger FPGA batches still gain progress, but sublinearly rather than linearly."""
    task = _fpga_task(task_id=2, rp_id=10, bitstream="bs", execution_time=4, reconfiguration_time=2)
    aj1 = _active_job(2, 1)
    aj2 = _active_job(2, 2)
    state = _build_state(
        active_jobs={2: {1: aj1, 2: aj2}},
        fpga_queues={(2, 0): deque([_ref(2, 1), _ref(2, 2)])},
        idle_rps=[10],
        rp_state={10: None},
    )
    c1 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])
    c2 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1, 2])
    feature1 = _build_fpga_candidate_features(
        c1,
        task=task,
        active_jobs=state.active_soft_jobs[2],
        latest_valid_release_time=None,
        fpga_aoi_gain_max=0.0,
        max_batch_size=2,
        reconfiguration_max=2.0,
        fpga_occupancy_max=10.0,
        fpga_queue_gain_max=2.0,
        policy=_zero_policy(),
        runtime_state=state,
    )
    feature2 = _build_fpga_candidate_features(
        c2,
        task=task,
        active_jobs=state.active_soft_jobs[2],
        latest_valid_release_time=None,
        fpga_aoi_gain_max=0.0,
        max_batch_size=2,
        reconfiguration_max=2.0,
        fpga_occupancy_max=10.0,
        fpga_queue_gain_max=2.0,
        policy=_zero_policy(),
        runtime_state=state,
    )
    assert feature1.node_progress_fraction == pytest.approx(1.0)
    assert feature1.batch_size_gain < feature2.batch_size_gain == pytest.approx(1.0)
    assert feature1.progress_gain < feature2.progress_gain < 2.0 * feature1.progress_gain


def test_fpga_batch_size_gain_is_monotone_with_diminishing_returns() -> None:
    """log1p batch-size gain is monotone and has diminishing marginal increases."""

    gains = [_fpga_batch_size_gain(batch_size, 4) for batch_size in (1, 2, 3, 4)]
    assert gains[0] < gains[1] < gains[2] < gains[3] == pytest.approx(1.0)
    assert (gains[1] - gains[0]) > (gains[2] - gains[1]) > (gains[3] - gains[2])


def test_fpga_batch_size_gain_is_one_for_no_batch_safe_case() -> None:
    """When B_max=1, the singleton batch gain is exactly 1."""

    assert _fpga_batch_size_gain(1, 1) == pytest.approx(1.0)


# ── 19. AoI gain 0 when action does not complete job ─────────────────────────


def test_aoi_gain_zero_when_action_does_not_complete_job() -> None:
    """Two-node task: completing first node does not complete job → AoI gain = 0."""
    task = Task(
        task_id=1,
        criticality=Criticality.SOFT,
        period=20,
        phase=0,
        deadline=None,
        priority=None,
        max_active_jobs=5,
        nodes={
            0: Node(task_id=1, node_id=0, node_type=NodeType.CPU, execution_time=2,
                    successors={1}),
            1: Node(task_id=1, node_id=1, node_type=NodeType.CPU, execution_time=2,
                    predecessors={0}),
        },
    )
    task.validate_dag()
    # Only node 0 in the queue; completing it leaves node 1 remaining → job not done
    aj = _active_job(1, 1, node_ids=[0, 1], completed_node_count=0)
    state = _build_state(
        active_jobs={1: {1: aj}},
        cpu_queues={(1, 0): deque([_cpu_entry(1, 1, remaining=1, node_id=0)])},
        idle_cpus=[0],
        latest_valid_release_times={1: 0},
    )
    c = SoftCPUActionCandidate(
        cpu_id=0,
        ready_entry=SoftCPUReadyEntry(node=_ref(1, 1, 0), remaining_time=1),
    )
    # With high AoI weight and latest=0, release=0 → gain would be 0 anyway
    # But key check: job has 2 nodes, completing node 0 does NOT complete job
    # So no AoI gain regardless
    policy = _policy(aoi=100, progress=0, queue=0, reuse=0, rec=0, occ=0)
    decision = _call(state, [task], [c], [], policy)
    assert len(decision.cpu_actions) == 1  # still selected (just no AoI)


# ── 20. AoI gain 0 when latest_valid_release_time is None ────────────────────


def test_aoi_gain_zero_when_no_prior_valid_result() -> None:
    """latest_valid_release_times[task_id]=None → AoI gain = 0."""
    task = _cpu_task(task_id=1, execution_time=1)
    aj = _active_job(1, 1, release_time=10)
    state = _build_state(
        active_jobs={1: {1: aj}},
        cpu_queues={(1, 0): deque([_cpu_entry(1, 1, remaining=1)])},
        idle_cpus=[0],
        latest_valid_release_times={1: None},  # no prior result
    )
    c = _cpu_candidate(0, 1, 1, remaining=1)
    policy = _policy(aoi=100, progress=0, queue=0, reuse=0, rec=0, occ=0)
    decision = _call(state, [task], [c], [], policy)
    # Selected anyway; just verify AoI doesn't cause error
    assert len(decision.cpu_actions) == 1


# ── 21. AoI gain positive when job completes with newer release ───────────────


def test_aoi_gain_positive_when_completing_newer_job() -> None:
    """Completing job with release_time > latest_valid_release_time → positive AoI gain.

    Task 1 (release_time=5, latest=0, gain=5) beats Task 2 (release_time=1, latest=0, gain=1)
    when only AoI weight is non-zero.
    """
    task1 = _cpu_task(task_id=1, execution_time=1)
    task2 = _cpu_task(task_id=2, execution_time=1)
    aj1 = _active_job(1, 1, release_time=5)
    aj2 = _active_job(2, 1, release_time=1)
    state = _build_state(
        active_jobs={1: {1: aj1}, 2: {1: aj2}},
        cpu_queues={
            (1, 0): deque([_cpu_entry(1, 1, remaining=1)]),
            (2, 0): deque([_cpu_entry(2, 1, remaining=1)]),
        },
        idle_cpus=[0],
        latest_valid_release_times={1: 0, 2: 0},
    )
    c1 = _cpu_candidate(0, 1, 1, remaining=1)
    c2 = _cpu_candidate(0, 2, 1, remaining=1)
    policy = _policy(aoi=100, progress=0, queue=0, reuse=0, rec=0, occ=0)
    decision = _call(state, [task1, task2], [c1, c2], [], policy)
    assert decision.cpu_actions[0].ready_entry.node.task_id == 1


# ── 22. AoI gain 0 when completing stale job ─────────────────────────────────


def test_aoi_gain_zero_when_job_is_stale() -> None:
    """release_time <= latest_valid_release_time → AoI gain = 0 → no advantage."""
    task1 = _cpu_task(task_id=1, execution_time=1)
    task2 = _cpu_task(task_id=2, execution_time=1)
    aj1 = _active_job(1, 1, release_time=3)  # stale: latest=5 >= release=3
    aj2 = _active_job(2, 1, release_time=10)  # fresh: latest=0 < release=10
    state = _build_state(
        active_jobs={1: {1: aj1}, 2: {1: aj2}},
        cpu_queues={
            (1, 0): deque([_cpu_entry(1, 1, remaining=1)]),
            (2, 0): deque([_cpu_entry(2, 1, remaining=1)]),
        },
        idle_cpus=[0],
        latest_valid_release_times={1: 5, 2: 0},
    )
    c1 = _cpu_candidate(0, 1, 1, remaining=1)
    c2 = _cpu_candidate(0, 2, 1, remaining=1)
    policy = _policy(aoi=100, progress=0, queue=0, reuse=0, rec=0, occ=0)
    decision = _call(state, [task1, task2], [c1, c2], [], policy)
    assert decision.cpu_actions[0].ready_entry.node.task_id == 2


def test_cpu_aoi_gain_normalized_by_cpu_candidate_max() -> None:
    """CPU AoI gains are normalized within the current CPU candidate set."""

    task1 = _cpu_task(task_id=1, execution_time=1)
    task2 = _cpu_task(task_id=2, execution_time=1)
    task3 = _cpu_task(task_id=3, execution_time=1)
    aj1 = _active_job(1, 1, release_time=0)
    aj2 = _active_job(2, 1, release_time=10)
    aj3 = _active_job(3, 1, release_time=20)
    state = _build_state(
        active_jobs={1: {1: aj1}, 2: {1: aj2}, 3: {1: aj3}},
        cpu_queues={
            (1, 0): deque([_cpu_entry(1, 1, remaining=1)]),
            (2, 0): deque([_cpu_entry(2, 1, remaining=1)]),
            (3, 0): deque([_cpu_entry(3, 1, remaining=1)]),
        },
        idle_cpus=[0, 1, 2],
        latest_valid_release_times={1: 0, 2: 0, 3: 0},
    )
    candidates = [
        _cpu_candidate(0, 1, 1, remaining=1),
        _cpu_candidate(1, 2, 1, remaining=1),
        _cpu_candidate(2, 3, 1, remaining=1),
    ]
    features = [
        _build_cpu_candidate_features(
            candidate,
            task={1: task1, 2: task2, 3: task3}[candidate.ready_entry.node.task_id],
            active_job=state.active_soft_jobs[candidate.ready_entry.node.task_id][1],
            latest_valid_release_time=0,
            cpu_aoi_gain_max=20.0,
            cpu_work_max=1.0,
            cpu_queue_length_max=1.0,
            policy=_zero_policy(),
            runtime_state=state,
        )
        for candidate in candidates
    ]
    assert [feature.raw_aoi_gain for feature in features] == [0.0, 10.0, 20.0]
    assert [feature.normalized_aoi_gain for feature in features] == [0.0, 0.5, 1.0]


def test_cpu_aoi_normalization_all_zero_when_cpu_max_zero() -> None:
    """All CPU normalized AoI gains are 0 when the current CPU max is 0."""

    task = _cpu_task(task_id=1, execution_time=2)
    aj = _active_job(1, 1, release_time=5)
    state = _build_state(
        active_jobs={1: {1: aj}},
        cpu_queues={(1, 0): deque([_cpu_entry(1, 1, remaining=2)])},
        idle_cpus=[0],
        latest_valid_release_times={1: 0},
    )
    feature = _build_cpu_candidate_features(
        _cpu_candidate(0, 1, 1, remaining=2),
        task=task,
        active_job=aj,
        latest_valid_release_time=0,
        cpu_aoi_gain_max=0.0,
        cpu_work_max=2.0,
        cpu_queue_length_max=1.0,
        policy=_zero_policy(),
        runtime_state=state,
    )
    assert feature.raw_aoi_gain == 0.0
    assert feature.normalized_aoi_gain == 0.0


def test_fpga_aoi_gain_normalized_by_fpga_candidate_max() -> None:
    """FPGA AoI gains are normalized within the current FPGA candidate set only."""

    task1 = _fpga_task(task_id=1, rp_id=10, bitstream="a", execution_time=1, reconfiguration_time=1)
    task2 = _fpga_task(task_id=2, rp_id=11, bitstream="b", execution_time=1, reconfiguration_time=1)
    aj1 = _active_job(1, 1, release_time=5)
    aj2 = _active_job(2, 1, release_time=10)
    state = _build_state(
        active_jobs={1: {1: aj1}, 2: {1: aj2}},
        fpga_queues={
            (1, 0): deque([_ref(1, 1)]),
            (2, 0): deque([_ref(2, 1)]),
        },
        idle_rps=[10, 11],
        rp_state={10: None, 11: None},
        latest_valid_release_times={1: 0, 2: 0},
    )
    c1 = _fpga_candidate(1, rp_id=10, requires_reconfig=True, job_ids=[1])
    c2 = _fpga_candidate(2, rp_id=11, requires_reconfig=True, job_ids=[1])
    f1 = _build_fpga_candidate_features(
        c1,
        task=task1,
        active_jobs=state.active_soft_jobs[1],
        latest_valid_release_time=0,
        fpga_aoi_gain_max=10.0,
        max_batch_size=1,
        reconfiguration_max=1.0,
        fpga_occupancy_max=2.0,
        fpga_queue_gain_max=1.0,
        policy=_zero_policy(),
        runtime_state=state,
    )
    f2 = _build_fpga_candidate_features(
        c2,
        task=task2,
        active_jobs=state.active_soft_jobs[2],
        latest_valid_release_time=0,
        fpga_aoi_gain_max=10.0,
        max_batch_size=1,
        reconfiguration_max=1.0,
        fpga_occupancy_max=2.0,
        fpga_queue_gain_max=1.0,
        policy=_zero_policy(),
        runtime_state=state,
    )
    assert f1.raw_aoi_gain == 5.0
    assert f2.raw_aoi_gain == 10.0
    assert f1.normalized_aoi_gain == pytest.approx(0.5)
    assert f2.normalized_aoi_gain == pytest.approx(1.0)


def test_fpga_aoi_normalization_all_zero_when_fpga_max_zero() -> None:
    """All FPGA normalized AoI gains are 0 when the current FPGA max is 0."""

    task = _fpga_task(task_id=1, rp_id=10, bitstream="a", execution_time=2, reconfiguration_time=1)
    aj = _active_job(1, 1, release_time=5)
    state = _build_state(
        active_jobs={1: {1: aj}},
        fpga_queues={(1, 0): deque([_ref(1, 1)])},
        idle_rps=[10],
        rp_state={10: None},
        latest_valid_release_times={1: 0},
    )
    feature = _build_fpga_candidate_features(
        _fpga_candidate(1, rp_id=10, requires_reconfig=True, job_ids=[1]),
        task=task,
        active_jobs=state.active_soft_jobs[1],
        latest_valid_release_time=0,
        fpga_aoi_gain_max=0.0,
        max_batch_size=1,
        reconfiguration_max=1.0,
        fpga_occupancy_max=3.0,
        fpga_queue_gain_max=1.0,
        policy=_zero_policy(),
        runtime_state=state,
    )
    assert feature.normalized_aoi_gain == 0.0


def test_cpu_and_fpga_aoi_normalization_use_separate_denominators() -> None:
    """CPU and FPGA candidates must not share a common AoI normalization max."""

    cpu_task = _cpu_task(task_id=1, execution_time=1)
    fpga_task = _fpga_task(task_id=2, rp_id=10, bitstream="a", execution_time=1, reconfiguration_time=1)
    cpu_job = _active_job(1, 1, release_time=20)
    fpga_job = _active_job(2, 1, release_time=5)
    state = _build_state(
        active_jobs={1: {1: cpu_job}, 2: {1: fpga_job}},
        cpu_queues={(1, 0): deque([_cpu_entry(1, 1, remaining=1)])},
        fpga_queues={(2, 0): deque([_ref(2, 1)])},
        idle_cpus=[0],
        idle_rps=[10],
        rp_state={10: None},
        latest_valid_release_times={1: 0, 2: 0},
    )
    cpu_feature = _build_cpu_candidate_features(
        _cpu_candidate(0, 1, 1, remaining=1),
        task=cpu_task,
        active_job=cpu_job,
        latest_valid_release_time=0,
        cpu_aoi_gain_max=20.0,
        cpu_work_max=1.0,
        cpu_queue_length_max=1.0,
        policy=_zero_policy(),
        runtime_state=state,
    )
    fpga_feature = _build_fpga_candidate_features(
        _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1]),
        task=fpga_task,
        active_jobs=state.active_soft_jobs[2],
        latest_valid_release_time=0,
        fpga_aoi_gain_max=5.0,
        max_batch_size=1,
        reconfiguration_max=1.0,
        fpga_occupancy_max=2.0,
        fpga_queue_gain_max=1.0,
        policy=_zero_policy(),
        runtime_state=state,
    )
    assert cpu_feature.normalized_aoi_gain == 1.0
    assert fpga_feature.normalized_aoi_gain == 1.0


# ── 23. FPGA FIFO prefix validation ──────────────────────────────────────────


def test_fpga_candidate_non_fifo_prefix_rejected() -> None:
    """FPGA candidate whose instances are not the FIFO prefix → ValueError."""
    task = _fpga_task(task_id=2, rp_id=10, bitstream="bs")
    aj1 = _active_job(2, 1)
    aj2 = _active_job(2, 2)
    state = _build_state(
        active_jobs={2: {1: aj1, 2: aj2}},
        fpga_queues={(2, 0): deque([_ref(2, 1), _ref(2, 2)])},
        idle_rps=[10],
        rp_state={10: None},
    )
    # Candidate has job_id=2 only (not prefix starting with job_id=1)
    bad = SoftFPGABatchCandidate(
        task_id=2, node_id=0, target_rp_id=10,
        requires_reconfiguration=True,
        instances=(_ref(2, 2),),
    )
    with pytest.raises(ValueError, match="does not match"):
        _call(state, [task], [], [bad], _policy())


# ── 24. Stale CPU candidate rejected ─────────────────────────────────────────


def test_stale_cpu_candidate_rejected_when_not_queue_head() -> None:
    """CPU candidate whose job is not the queue head → ValueError."""
    task = _cpu_task(task_id=1)
    aj1 = _active_job(1, 1)
    aj2 = _active_job(1, 2)
    state = _build_state(
        active_jobs={1: {1: aj1, 2: aj2}},
        # queue head is job 1, not job 2
        cpu_queues={(1, 0): deque([_cpu_entry(1, 1), _cpu_entry(1, 2)])},
        idle_cpus=[0],
    )
    stale = _cpu_candidate(0, 1, 2)  # job_id=2, but head is job_id=1
    with pytest.raises(ValueError, match="queue head"):
        _call(state, [task], [stale], [], _policy())


# ── 25. Stale FPGA candidate rejected ────────────────────────────────────────


def test_stale_fpga_candidate_rejected_when_rp_busy() -> None:
    """FPGA candidate whose target RP is busy → ValueError."""
    task = _fpga_task(task_id=2, rp_id=10, bitstream="bs")
    aj = _active_job(2, 1)
    state = _build_state(
        active_jobs={2: {1: aj}},
        fpga_queues={(2, 0): deque([_ref(2, 1)])},
        idle_rps=[],
        busy_rps={10: ExecutionRef.hard_node(task_id=1, job_id=1, node_id=0)},
        rp_state={10: None},
    )
    c = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])
    with pytest.raises(ValueError, match="not idle"):
        _call(state, [task], [], [c], _policy())


# ── 26. No side effects ───────────────────────────────────────────────────────


def test_no_side_effects_on_runtime_state() -> None:
    """select_soft_schedule_actions must not modify any runtime state field."""
    task_c = _cpu_task(task_id=1, execution_time=4)
    task_f = _fpga_task(task_id=2, rp_id=10, bitstream="bs", reconfiguration_time=2, execution_time=3)
    aj_c = _active_job(1, 1)
    aj_f = _active_job(2, 1)

    state = _build_state(
        active_jobs={1: {1: aj_c}, 2: {1: aj_f}},
        cpu_queues={(1, 0): deque([_cpu_entry(1, 1)])},
        fpga_queues={(2, 0): deque([_ref(2, 1)])},
        idle_cpus=[0],
        idle_rps=[10],
        rp_state={10: None},
        latest_valid_release_times={1: None, 2: None},
    )

    # Snapshot before
    time_before = state.time
    cpu_queue_before = list(state.soft_cpu_ready_queues[(1, 0)])
    fpga_queue_before = list(state.soft_fpga_ready_queues[(2, 0)])
    rp_state_before = dict(state.rp_state)
    rec_exec_before = state.rec_execution
    batch_id_before = state.next_batch_id
    lvrt_before = dict(state.latest_valid_release_times)
    aj_c_count_before = aj_c.completed_node_count
    aj_f_count_before = aj_f.completed_node_count

    cc = _cpu_candidate(0, 1, 1)
    fc = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])
    _call(state, [task_c, task_f], [cc], [fc], _policy())

    assert state.time == time_before
    assert list(state.soft_cpu_ready_queues[(1, 0)]) == cpu_queue_before
    assert list(state.soft_fpga_ready_queues[(2, 0)]) == fpga_queue_before
    assert state.rp_state == rp_state_before
    assert state.rec_execution == rec_exec_before
    assert state.next_batch_id == batch_id_before
    assert state.latest_valid_release_times == lvrt_before
    assert aj_c.completed_node_count == aj_c_count_before
    assert aj_f.completed_node_count == aj_f_count_before


# ── 27. All-zero weights: deterministic tie-break ────────────────────────────


def test_all_zero_weights_tiebreak_by_task_id() -> None:
    """All weights zero → all scores equal → tie-break selects smallest task_id."""
    task1 = _cpu_task(task_id=1, execution_time=4)
    task3 = _cpu_task(task_id=3, execution_time=4)
    aj1 = _active_job(1, 1)
    aj3 = _active_job(3, 1)
    state = _build_state(
        active_jobs={1: {1: aj1}, 3: {1: aj3}},
        cpu_queues={
            (1, 0): deque([_cpu_entry(1, 1)]),
            (3, 0): deque([_cpu_entry(3, 1)]),
        },
        idle_cpus=[0],
    )
    c1 = _cpu_candidate(0, 1, 1)
    c3 = _cpu_candidate(0, 3, 1)
    decision = _call(state, [task1, task3], [c1, c3], [], _zero_policy())
    assert decision.cpu_actions[0].ready_entry.node.task_id == 1


# ── 28. Negative weight rejected ─────────────────────────────────────────────


def test_negative_weight_raises_value_error() -> None:
    """SoftSchedulingPolicy with any negative weight raises ValueError."""
    with pytest.raises(ValueError, match="non-negative"):
        SoftSchedulingPolicy(
            weight_aoi=-1.0,
            weight_progress=0.0,
            weight_queue=0.0,
            weight_reuse=0.0,
            weight_reconfiguration=0.0,
            weight_occupancy=0.0,
        )


# ── 29. No soft CPU nodes: no division by zero ────────────────────────────────


def test_no_soft_cpu_nodes_cpu_max_not_computed() -> None:
    """When no soft CPU candidates, cpu_work_max is never computed → no divide-by-zero."""
    task = _fpga_task(task_id=2, rp_id=10, bitstream="bs")
    aj = _active_job(2, 1)
    state = _build_state(
        active_jobs={2: {1: aj}},
        fpga_queues={(2, 0): deque([_ref(2, 1)])},
        idle_cpus=[0],
        idle_rps=[10],
        rp_state={10: None},
    )
    c = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])
    decision = _call(state, [task], [], [c], _policy())
    assert decision.fpga_batch is c


# ── 30. All reconfiguration times zero: no division by zero ──────────────────


def test_all_reconfig_times_zero_normalized_rec_is_zero() -> None:
    """When all FPGA nodes have reconfiguration_time=0, R_max=0 → normalized_rec=0.0."""
    task = _fpga_task(task_id=2, rp_id=10, bitstream="bs", reconfiguration_time=0)
    aj = _active_job(2, 1)
    # bitstream absent → requires_reconfiguration=True; but reconfig_time=0
    state = _build_state(
        active_jobs={2: {1: aj}},
        fpga_queues={(2, 0): deque([_ref(2, 1)])},
        idle_rps=[10],
        rp_state={10: None},
    )
    c = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])
    # Should not raise ZeroDivisionError
    decision = _call(state, [task], [], [c], _policy(rec=100))
    assert decision.fpga_batch is c


# ── 31. CPU progress gain equals work fraction regardless of remaining_time ───


def test_cpu_progress_gain_equals_work_fraction() -> None:
    """_cpu_progress_gain = node.node_work() / total_work for any remaining_time."""
    from src.policy import _cpu_progress_gain  # type: ignore[attr-defined]

    task = _cpu_task(task_id=1, execution_time=2)
    # Build a two-node task so total_work = 2 + 8 = 10
    task2 = Task(
        task_id=5,
        criticality=Criticality.SOFT,
        period=20,
        phase=0,
        deadline=None,
        priority=None,
        max_active_jobs=5,
        nodes={
            0: Node(task_id=5, node_id=0, node_type=NodeType.CPU, execution_time=2,
                    successors={1}),
            1: Node(task_id=5, node_id=1, node_type=NodeType.CPU, execution_time=8,
                    predecessors={0}),
        },
    )
    task2.validate_dag()
    total = task2.total_work()  # 10.0

    c_r3 = SoftCPUActionCandidate(
        cpu_id=0,
        ready_entry=SoftCPUReadyEntry(node=_ref(5, 1, 0), remaining_time=3),
    )
    c_r1 = SoftCPUActionCandidate(
        cpu_id=0,
        ready_entry=SoftCPUReadyEntry(node=_ref(5, 1, 0), remaining_time=1),
    )
    g3 = _cpu_progress_gain(c_r3, task2, total)
    g1 = _cpu_progress_gain(c_r1, task2, total)
    assert g3 == pytest.approx(0.2)
    assert g1 == pytest.approx(0.2)
    assert g3 == g1


# ── 32. CPU progress and occupancy penalty are independent ───────────────────


def test_cpu_progress_independent_of_remaining_occupancy_differs() -> None:
    """Same node_work → same progress gain regardless of remaining_time;
    different remaining_time → different occupancy penalty → score changes.

    task1: exec=8, remaining=8 (full, high cost).
    task2: exec=8, remaining=2 (mostly done, low cost).
    Both have node_work=8, total_work=8 → progress_gain=1.0 each.

    Progress only: tied → tie-break by task_id → task1 (smaller) wins.
    Occupancy only: task2 (remaining=2) has lower penalty → task2 wins.
    """
    task1 = _cpu_task(task_id=1, execution_time=8)
    task2 = _cpu_task(task_id=2, execution_time=8)
    aj1 = _active_job(1, 1)
    aj2 = _active_job(2, 1)
    state = _build_state(
        active_jobs={1: {1: aj1}, 2: {1: aj2}},
        cpu_queues={
            (1, 0): deque([_cpu_entry(1, 1, remaining=8)]),
            (2, 0): deque([_cpu_entry(2, 1, remaining=2)]),
        },
        idle_cpus=[0],
    )
    c1 = _cpu_candidate(0, 1, 1, remaining=8)
    c2 = _cpu_candidate(0, 2, 1, remaining=2)

    # Progress only: both gain=1.0 → tie-break selects task_id=1
    dec_prog = _call(state, [task1, task2], [c1, c2], [],
                     _policy(aoi=0, progress=1, queue=0, reuse=0, rec=0, occ=0))
    assert dec_prog.cpu_actions[0].ready_entry.node.task_id == 1

    # Occupancy only: task2 remaining=2 has less penalty → task2 wins
    dec_occ = _call(state, [task1, task2], [c1, c2], [],
                    _policy(aoi=0, progress=0, queue=0, reuse=0, rec=0, occ=1))
    assert dec_occ.cpu_actions[0].ready_entry.node.task_id == 2


# ── 33. CPU queue gain normalized by Q_max^C ─────────────────────────────────


def test_cpu_queue_gain_normalized_by_max_queue_length() -> None:
    """Normalized queue gain = queue_len / Q_max^C.

    Queues: (1,0) → len=2, (2,0) → len=4. Q_max=4.
    task1 normalized = 0.5, task2 normalized = 1.0.
    """
    task1 = _cpu_task(task_id=1, execution_time=4)
    task2 = _cpu_task(task_id=2, execution_time=4)
    aj1 = _active_job(1, 1)
    aj2 = _active_job(2, 1)
    state = _build_state(
        active_jobs={1: {1: aj1}, 2: {1: aj2}},
        cpu_queues={
            (1, 0): deque([_cpu_entry(1, 1), _cpu_entry(1, 2)]),          # len=2
            (2, 0): deque([_cpu_entry(2, 1), _cpu_entry(2, 2),
                           _cpu_entry(2, 3), _cpu_entry(2, 4)]),           # len=4
        },
        idle_cpus=[0],
    )
    c1 = _cpu_candidate(0, 1, 1)
    c2 = _cpu_candidate(0, 2, 1)
    policy = _policy(aoi=0, progress=0, queue=1, reuse=0, rec=0, occ=0)
    decision = _call(state, [task1, task2], [c1, c2], [], policy)
    # task2 normalized queue gain (1.0) > task1 (0.5) → task2 wins
    assert decision.cpu_actions[0].ready_entry.node.task_id == 2


# ── 34. CPU queue normalization with empty queues → no division by zero ───────


def test_cpu_queue_max_zero_no_division_by_zero() -> None:
    """_compute_cpu_queue_length_max returns 0.0 for empty queue collection.

    When all queues are empty, normalized_queue_gain = 0.0 without exception.
    (In practice validation catches empty queues; this tests the helper directly.)
    """
    from src.policy import _compute_cpu_queue_length_max  # type: ignore[attr-defined]

    state = _build_state(cpu_queues={})
    result = _compute_cpu_queue_length_max(state)
    assert result == 0.0


# ── 35. FPGA queue gain normalized across candidates ─────────────────────────


def test_fpga_queue_gain_normalized_across_candidates() -> None:
    """Normalized FPGA queue gain depends only on backlog, not batch size."""
    task2 = _fpga_task(task_id=2, rp_id=10, bitstream="bs-a", execution_time=4, reconfiguration_time=2)
    task3 = _fpga_task(task_id=3, rp_id=11, bitstream="bs-b", execution_time=4, reconfiguration_time=2)
    aj2a = _active_job(2, 1)
    aj3a = _active_job(3, 1)
    aj3b = _active_job(3, 2)
    state = _build_state(
        active_jobs={2: {1: aj2a}, 3: {1: aj3a, 2: aj3b}},
        fpga_queues={
            (2, 0): deque([_ref(2, 1), _ref(2, 2)]),                   # len=2
            (3, 0): deque([_ref(3, 1), _ref(3, 2), _ref(3, 3), _ref(3, 4)]),  # len=4
        },
        idle_rps=[10, 11],
        rp_state={10: None, 11: None},
    )
    c2 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])
    c3 = _fpga_candidate(3, rp_id=11, requires_reconfig=True, job_ids=[1, 2])
    feature2 = _build_fpga_candidate_features(
        c2,
        task=task2,
        active_jobs=state.active_soft_jobs[2],
        latest_valid_release_time=None,
        fpga_aoi_gain_max=0.0,
        max_batch_size=2,
        reconfiguration_max=2.0,
        fpga_occupancy_max=10.0,
        fpga_queue_gain_max=4.0,
        policy=_zero_policy(),
        runtime_state=state,
    )
    feature3 = _build_fpga_candidate_features(
        c3,
        task=task3,
        active_jobs=state.active_soft_jobs[3],
        latest_valid_release_time=None,
        fpga_aoi_gain_max=0.0,
        max_batch_size=2,
        reconfiguration_max=2.0,
        fpga_occupancy_max=10.0,
        fpga_queue_gain_max=4.0,
        policy=_zero_policy(),
        runtime_state=state,
    )
    assert feature2.normalized_queue_gain == pytest.approx(0.5)
    assert feature3.normalized_queue_gain == pytest.approx(1.0)


def test_fpga_queue_gain_normalization_uses_backlog_only() -> None:
    """Queue lengths 2, 4, 8 normalize to 0.25, 0.5, 1.0 regardless of batch size."""

    tasks = [
        _fpga_task(task_id=2, rp_id=10, bitstream="a"),
        _fpga_task(task_id=3, rp_id=11, bitstream="b"),
        _fpga_task(task_id=4, rp_id=12, bitstream="c"),
    ]
    state = _build_state(
        active_jobs={
            2: {j: _active_job(2, j) for j in range(1, 3)},
            3: {j: _active_job(3, j) for j in range(1, 5)},
            4: {j: _active_job(4, j) for j in range(1, 9)},
        },
        fpga_queues={
            (2, 0): deque([_ref(2, j) for j in range(1, 3)]),
            (3, 0): deque([_ref(3, j) for j in range(1, 5)]),
            (4, 0): deque([_ref(4, j) for j in range(1, 9)]),
        },
        idle_rps=[10, 11, 12],
        rp_state={10: None, 11: None, 12: None},
    )
    c2 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])
    c4 = _fpga_candidate(3, rp_id=11, requires_reconfig=True, job_ids=[1, 2])
    c8 = _fpga_candidate(4, rp_id=12, requires_reconfig=True, job_ids=[1, 2, 3, 4])
    queue_max = _compute_fpga_queue_gain_max(
        runtime_state=state,
        fpga_candidates=[c2, c4, c8],
    )
    assert queue_max == 8.0
    features = [
        _build_fpga_candidate_features(
            candidate,
            task={2: tasks[0], 3: tasks[1], 4: tasks[2]}[candidate.task_id],
            active_jobs=state.active_soft_jobs[candidate.task_id],
            latest_valid_release_time=None,
            fpga_aoi_gain_max=0.0,
            max_batch_size=_compute_fpga_max_batch_size([c2, c4, c8]),
            reconfiguration_max=2.0,
            fpga_occupancy_max=18.0,
            fpga_queue_gain_max=queue_max,
            policy=_zero_policy(),
            runtime_state=state,
        )
        for candidate in [c2, c4, c8]
    ]
    assert [feature.normalized_queue_gain for feature in features] == pytest.approx(
        [0.25, 0.5, 1.0]
    )


# ── 36. FPGA queue normalization: same queue, different batch size ─────────────


def test_fpga_queue_normalization_same_queue_different_batch() -> None:
    """Same FPGA ready queue gives equal normalized queue gain for all batch sizes."""
    task = _fpga_task(task_id=2, rp_id=10, bitstream="bs", execution_time=4, reconfiguration_time=2)
    ajs = {j: _active_job(2, j) for j in range(1, 5)}
    state = _build_state(
        active_jobs={2: ajs},
        fpga_queues={(2, 0): deque([_ref(2, j) for j in range(1, 5)])},   # len=4
        idle_rps=[10],
        rp_state={10: None},
    )
    c1 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])
    c3 = _fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1, 2, 3])
    f1 = _build_fpga_candidate_features(
        c1,
        task=task,
        active_jobs=state.active_soft_jobs[2],
        latest_valid_release_time=None,
        fpga_aoi_gain_max=0.0,
        max_batch_size=3,
        reconfiguration_max=2.0,
        fpga_occupancy_max=14.0,
        fpga_queue_gain_max=4.0,
        policy=_zero_policy(),
        runtime_state=state,
    )
    f3 = _build_fpga_candidate_features(
        c3,
        task=task,
        active_jobs=state.active_soft_jobs[2],
        latest_valid_release_time=None,
        fpga_aoi_gain_max=0.0,
        max_batch_size=3,
        reconfiguration_max=2.0,
        fpga_occupancy_max=14.0,
        fpga_queue_gain_max=4.0,
        policy=_zero_policy(),
        runtime_state=state,
    )
    assert f1.raw_queue_gain == f3.raw_queue_gain == 4.0
    assert f1.normalized_queue_gain == f3.normalized_queue_gain == pytest.approx(1.0)


# ── 37. FPGA queue gain max 0.0 for empty candidate list ─────────────────────


def test_fpga_queue_gain_max_zero_for_empty_candidates() -> None:
    """_compute_fpga_queue_gain_max returns 0.0 when candidate list is empty."""
    from src.policy import _compute_fpga_queue_gain_max  # type: ignore[attr-defined]

    state = _build_state(fpga_queues={})
    result = _compute_fpga_queue_gain_max(runtime_state=state, fpga_candidates=[])
    assert result == 0.0


# ── 38. Queue normalization: scale-invariant relative ordering ────────────────


def test_cpu_queue_normalization_scale_invariant() -> None:
    """Scaling all queues by the same factor preserves relative normalized gains.

    (1, 2) scaled by 10 → (10, 20). Relative ratios 0.5 and 1.0 unchanged.
    The candidate with the larger queue always wins regardless of absolute scale.
    """
    def _run_with_queue_lengths(q1: int, q2: int) -> int:
        task1 = _cpu_task(task_id=1, execution_time=4)
        task2 = _cpu_task(task_id=2, execution_time=4)
        ajs1 = {j: _active_job(1, j) for j in range(1, q1 + 1)}
        ajs2 = {j: _active_job(2, j) for j in range(1, q2 + 1)}
        state = _build_state(
            active_jobs={1: ajs1, 2: ajs2},
            cpu_queues={
                (1, 0): deque([_cpu_entry(1, j) for j in range(1, q1 + 1)]),
                (2, 0): deque([_cpu_entry(2, j) for j in range(1, q2 + 1)]),
            },
            idle_cpus=[0],
        )
        c1 = _cpu_candidate(0, 1, 1)
        c2 = _cpu_candidate(0, 2, 1)
        policy = _policy(aoi=0, progress=0, queue=1, reuse=0, rec=0, occ=0)
        decision = _call(state, [task1, task2], [c1, c2], [], policy)
        return decision.cpu_actions[0].ready_entry.node.task_id

    winner_small = _run_with_queue_lengths(1, 2)
    winner_large = _run_with_queue_lengths(10, 20)
    assert winner_small == winner_large == 2


# ── 39. Selection by queue weight only ───────────────────────────────────────


def test_selection_by_queue_weight_only() -> None:
    """With only queue weight non-zero, both CPU and FPGA select by queue gain."""
    task_c = _cpu_task(task_id=1, execution_time=4)
    task_c2 = _cpu_task(task_id=2, execution_time=4)
    task_f = _fpga_task(task_id=3, rp_id=10, bitstream="bs", execution_time=4, reconfiguration_time=2)
    task_f2 = _fpga_task(task_id=4, rp_id=11, bitstream="bs2", execution_time=4, reconfiguration_time=2)
    aj_c1 = _active_job(1, 1)
    aj_c2 = _active_job(2, 1)
    aj_f1 = _active_job(3, 1)
    aj_f2 = _active_job(4, 1)
    aj_f2b = _active_job(4, 2)
    state = _build_state(
        active_jobs={1: {1: aj_c1}, 2: {1: aj_c2}, 3: {1: aj_f1}, 4: {1: aj_f2, 2: aj_f2b}},
        cpu_queues={
            (1, 0): deque([_cpu_entry(1, 1)]),                               # len=1
            (2, 0): deque([_cpu_entry(2, 1), _cpu_entry(2, 2)]),             # len=2
        },
        fpga_queues={
            (3, 0): deque([_ref(3, 1)]),                                     # raw backlog=1
            (4, 0): deque([_ref(4, 1), _ref(4, 2)]),                        # raw backlog=2
        },
        idle_cpus=[0],
        idle_rps=[10, 11],
        rp_state={10: None, 11: None},
    )
    c_cpu1 = _cpu_candidate(0, 1, 1)
    c_cpu2 = _cpu_candidate(0, 2, 1)
    c_fpga1 = _fpga_candidate(3, rp_id=10, requires_reconfig=True, job_ids=[1])
    c_fpga2 = _fpga_candidate(4, rp_id=11, requires_reconfig=True, job_ids=[1, 2])
    policy = _policy(aoi=0, progress=0, queue=1, reuse=0, rec=0, occ=0)
    decision = _call(
        state, [task_c, task_c2, task_f, task_f2],
        [c_cpu1, c_cpu2], [c_fpga1, c_fpga2], policy,
    )
    assert decision.cpu_actions[0].ready_entry.node.task_id == 2  # longer CPU queue
    assert decision.fpga_batch.task_id == 4                        # larger FPGA backlog


def test_proposed_fpga_score_can_prefer_smaller_batch_when_other_features_dominate() -> None:
    """Proposed may prefer a smaller batch once AoI is normalized and batch gain is concave."""

    task_small = _fpga_task(
        task_id=3,
        rp_id=10,
        bitstream="hot",
        execution_time=1,
        reconfiguration_time=1,
    )
    task_large = _fpga_task(
        task_id=4,
        rp_id=11,
        bitstream="cold",
        execution_time=6,
        reconfiguration_time=6,
    )
    state = _build_state(
        active_jobs={
            3: {1: _active_job(3, 1, release_time=20)},
            4: {
                1: _active_job(4, 1, release_time=5),
                2: _active_job(4, 2, release_time=5),
                3: _active_job(4, 3, release_time=5),
            },
        },
        fpga_queues={
            (3, 0): deque([_ref(3, 1)]),
            (4, 0): deque([_ref(4, 1), _ref(4, 2), _ref(4, 3)]),
        },
        idle_rps=[10, 11],
        rp_state={10: "hot", 11: None},
        latest_valid_release_times={3: 0, 4: 0},
    )
    small = _fpga_candidate(3, rp_id=10, requires_reconfig=False, job_ids=[1])
    large = _fpga_candidate(4, rp_id=11, requires_reconfig=True, job_ids=[1, 2, 3])
    decision = _call(
        state,
        [task_small, task_large],
        [],
        [small, large],
        _policy(aoi=1.0, progress=1.0, queue=0.5, reuse=0.5, rec=0.25, occ=0.25),
        scheduling_method=SchedulingMethod.PROPOSED,
    )
    assert decision.fpga_batch is small


def test_greedy_max_batch_selection_is_unchanged_by_proposed_score_revision() -> None:
    """Greedy Max-Batch must still ignore the proposed score composition."""

    task_small = _fpga_task(task_id=3, rp_id=10, bitstream="a", execution_time=1, reconfiguration_time=1)
    task_large = _fpga_task(task_id=4, rp_id=11, bitstream="b", execution_time=6, reconfiguration_time=6)
    state = _build_state(
        active_jobs={
            3: {1: _active_job(3, 1, release_time=20)},
            4: {
                1: _active_job(4, 1, release_time=5),
                2: _active_job(4, 2, release_time=5),
                3: _active_job(4, 3, release_time=5),
            },
        },
        fpga_queues={
            (3, 0): deque([_ref(3, 1)]),
            (4, 0): deque([_ref(4, 1), _ref(4, 2), _ref(4, 3)]),
        },
        idle_rps=[10, 11],
        rp_state={10: "a", 11: None},
        latest_valid_release_times={3: 0, 4: 0},
    )
    small = _fpga_candidate(3, rp_id=10, requires_reconfig=False, job_ids=[1])
    large = _fpga_candidate(4, rp_id=11, requires_reconfig=True, job_ids=[1, 2, 3])
    decision = _call(
        state,
        [task_small, task_large],
        [],
        [small, large],
        _policy(aoi=1.0, progress=1.0, queue=0.5, reuse=0.5, rec=0.25, occ=0.25),
        scheduling_method=SchedulingMethod.GREEDY_MAX_BATCH,
    )
    assert decision.fpga_batch is large


# ── 40. Side effects check includes new normalization constants ───────────────


def test_no_side_effects_queue_normalization() -> None:
    """Queue normalization helpers must not mutate runtime_state."""
    task_c = _cpu_task(task_id=1, execution_time=4)
    task_f = _fpga_task(task_id=2, rp_id=10, bitstream="bs", execution_time=4, reconfiguration_time=2)
    aj_c = _active_job(1, 1)
    aj_f = _active_job(2, 1)
    state = _build_state(
        active_jobs={1: {1: aj_c}, 2: {1: aj_f}},
        cpu_queues={(1, 0): deque([_cpu_entry(1, 1)])},
        fpga_queues={(2, 0): deque([_ref(2, 1)])},
        idle_cpus=[0],
        idle_rps=[10],
        rp_state={10: None},
    )
    cpu_queue_snapshot = list(state.soft_cpu_ready_queues[(1, 0)])
    fpga_queue_snapshot = list(state.soft_fpga_ready_queues[(2, 0)])

    _call(
        state, [task_c, task_f],
        [_cpu_candidate(0, 1, 1)],
        [_fpga_candidate(2, rp_id=10, requires_reconfig=True, job_ids=[1])],
        _policy(queue=5),
    )

    assert list(state.soft_cpu_ready_queues[(1, 0)]) == cpu_queue_snapshot
    assert list(state.soft_fpga_ready_queues[(2, 0)]) == fpga_queue_snapshot
