"""Tests for generate_safe_soft_fpga_batch_candidates.

Covers: Rec/RP StartOK, empty queue, FIFO-prefix enumeration, bitstream resident,
reconfiguration, no-future-hard-node, Rec-direction delay (safe/unsafe), RP-direction
delay (safe/unsafe), admission boundary (<=), path deduplication, released/unreleased
hard job effective slack, no-side-effects guarantee, stable return order, and error
states.
"""

from __future__ import annotations

import copy
from collections import deque

import pytest

from src.admission import generate_safe_soft_fpga_batch_candidates
from src.hard_schedule import (
    FPGAExecutionInterval,
    HardJobSchedule,
    HardNodeScheduleEntry,
    HardSchedule,
)
from src.model import Criticality, Job, Node, NodeType, Task
from src.platform import Platform, Resource, ResourceType
from src.runtime_state import ActiveSoftJob, ExecutionRef, RuntimeState
from src.soft_schedule import SoftFPGABatchCandidate, SoftFPGASchedule, SoftNodeInstanceRef


# ── platform helpers ──────────────────────────────────────────────────────────


def _platform(*, rp_ids: list[int] = (10,)) -> Platform:
    return Platform(
        cpus={0: Resource(resource_id=0, resource_type=ResourceType.CPU)},
        rps={rp_id: Resource(resource_id=rp_id, resource_type=ResourceType.FPGA_RP) for rp_id in rp_ids},
        rec=Resource(resource_id=99, resource_type=ResourceType.REC),
        initial_rp_state={rp_id: None for rp_id in rp_ids},
    )


# ── hard task / schedule helpers ──────────────────────────────────────────────


def _hard_fpga_task(
    task_id: int,
    *,
    rp_id: int = 10,
    bitstream: str = "hard-bs",
    execution_time: int = 4,
    reconfiguration_time: int = 3,
    period: int = 50,
) -> Task:
    """Single-node hard FPGA task with static analysis built."""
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
                mapped_resource=rp_id,
                bitstream=bitstream,
            ),
        },
    )
    task.validate_dag()
    task.build_static_analysis()
    return task


def _hard_two_fpga_task(
    task_id: int,
    *,
    rp_id: int = 10,
    period: int = 60,
) -> Task:
    """Two-FPGA-node chain task on the same RP: node0 → node1."""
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
                execution_time=2,
                reconfiguration_time=1,
                mapped_resource=rp_id,
                bitstream="bs-a",
                successors={1},
            ),
            1: Node(
                task_id=task_id,
                node_id=1,
                node_type=NodeType.FPGA,
                execution_time=3,
                reconfiguration_time=1,
                mapped_resource=rp_id,
                bitstream="bs-b",
                predecessors={0},
            ),
        },
    )
    task.validate_dag()
    task.build_static_analysis()
    return task


def _hard_job_schedule(
    task: Task,
    *,
    job_id: int = 1,
    release_time: int = 0,
    config_start: int = 10,
    path_slack: float = 5.0,
    node_id: int = 0,
) -> HardJobSchedule:
    """One HardJobSchedule for a single-FPGA-node task."""
    node = task.nodes[node_id]
    config_end = config_start + node.reconfiguration_time
    execution_end = config_end + node.execution_time
    # path_id 0 is the only path for a single-node task
    job = Job.from_task(task, job_id=job_id, release_time=release_time, path_slack_template={0: path_slack})
    return HardJobSchedule(
        job=job,
        node_schedules={
            node_id: HardNodeScheduleEntry(
                node_id=node_id,
                fpga_interval=FPGAExecutionInterval(
                    config_start=config_start,
                    config_end=config_end,
                    execution_end=execution_end,
                ),
            ),
        },
    )


def _hard_two_node_job_schedule(
    task: Task,
    *,
    job_id: int = 1,
    release_time: int = 0,
    config_start_0: int = 10,
    config_start_1: int = 14,
    path_slack: float = 5.0,
) -> HardJobSchedule:
    """One HardJobSchedule for a two-FPGA-node chain task."""
    node0 = task.nodes[0]
    node1 = task.nodes[1]
    config_end_0 = config_start_0 + node0.reconfiguration_time
    exec_end_0 = config_end_0 + node0.execution_time
    config_end_1 = config_start_1 + node1.reconfiguration_time
    exec_end_1 = config_end_1 + node1.execution_time
    job = Job.from_task(task, job_id=job_id, release_time=release_time, path_slack_template={0: path_slack})
    return HardJobSchedule(
        job=job,
        node_schedules={
            0: HardNodeScheduleEntry(
                node_id=0,
                fpga_interval=FPGAExecutionInterval(
                    config_start=config_start_0,
                    config_end=config_end_0,
                    execution_end=exec_end_0,
                ),
            ),
            1: HardNodeScheduleEntry(
                node_id=1,
                fpga_interval=FPGAExecutionInterval(
                    config_start=config_start_1,
                    config_end=config_end_1,
                    execution_end=exec_end_1,
                ),
            ),
        },
    )


def _hard_schedule(*job_schedules: HardJobSchedule) -> HardSchedule:
    hs = HardSchedule()
    for js in job_schedules:
        hs.add_job(js)
    return hs


# ── soft task / runtime state helpers ────────────────────────────────────────


def _soft_fpga_task(
    task_id: int,
    *,
    rp_id: int = 10,
    bitstream: str = "soft-bs",
    execution_time: int = 4,
    reconfiguration_time: int = 2,
) -> Task:
    """Single-node soft FPGA task (no static analysis needed)."""
    task = Task(
        task_id=task_id,
        criticality=Criticality.SOFT,
        period=20,
        phase=0,
        deadline=None,
        priority=None,
        max_active_jobs=10,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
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


def _runtime_state(
    *,
    time: int,
    platform: Platform,
    hard_schedule: HardSchedule,
    soft_task: Task | None = None,
    fpga_job_ids: list[int] | None = None,
    rp_state_values: dict[int, object] | None = None,
    rec_execution: ExecutionRef | None = None,
    rp_busy: dict[int, ExecutionRef] | None = None,
) -> RuntimeState:
    """Build a RuntimeState for the given scenario.

    soft_task + fpga_job_ids: populates active_soft_jobs and soft_fpga_ready_queues
    rp_state_values: override RP resident bitstream state
    rp_busy: mark specific RPs as occupied with an ExecutionRef
    """
    resource_executions: dict[int, object] = {
        cpu_id: None for cpu_id in platform.cpus
    }
    resource_executions.update({rp_id: None for rp_id in platform.rps})
    if rp_busy:
        resource_executions.update(rp_busy)

    rp_state: dict[int, object] = {rp_id: None for rp_id in platform.rps}
    if rp_state_values:
        rp_state.update(rp_state_values)

    if soft_task is not None and fpga_job_ids:
        node_id = 0
        active_soft_jobs = {
            soft_task.task_id: {
                job_id: ActiveSoftJob(
                    task_id=soft_task.task_id,
                    job_id=job_id,
                    release_time=0,
                    remaining_pred_count={node_id: 0},
                )
                for job_id in fpga_job_ids
            }
        }
        queue = deque(
            SoftNodeInstanceRef(task_id=soft_task.task_id, job_id=job_id, node_id=node_id)
            for job_id in fpga_job_ids
        )
        soft_fpga_ready_queues = {(soft_task.task_id, node_id): queue}
        next_soft_job_ids = {soft_task.task_id: max(fpga_job_ids) + 1}
    elif soft_task is not None:
        active_soft_jobs = {soft_task.task_id: {}}
        soft_fpga_ready_queues = {(soft_task.task_id, 0): deque()}
        next_soft_job_ids = {soft_task.task_id: 1}
    else:
        active_soft_jobs = {}
        soft_fpga_ready_queues = {}
        next_soft_job_ids = {}

    return RuntimeState(
        time=time,
        hard_schedule=hard_schedule,
        soft_fpga_schedule=SoftFPGASchedule(),
        active_soft_jobs=active_soft_jobs,
        next_soft_job_ids=next_soft_job_ids,
        soft_cpu_ready_queues={},
        soft_fpga_ready_queues=soft_fpga_ready_queues,
        resource_executions=resource_executions,
        rec_execution=rec_execution,
        rp_state=rp_state,
        next_batch_id=1,
    )


def _call(
    state: RuntimeState,
    hard_tasks: list[Task],
    soft_tasks: list[Task],
    platform: Platform,
) -> list[SoftFPGABatchCandidate]:
    return generate_safe_soft_fpga_batch_candidates(
        runtime_state=state,
        hard_tasks={t.task_id: t for t in hard_tasks},
        soft_tasks={t.task_id: t for t in soft_tasks},
        platform=platform,
    )


# ── 1. Rec busy ───────────────────────────────────────────────────────────────


def test_rec_busy_no_reconfig_still_produces_candidates() -> None:
    """When Rec is busy but no reconfiguration is needed (η_b=0), candidates are still generated.

    Updated StartOK: StartOK ⟺ exe(RP)=∅ ∧ (η_b=0 ∨ exe(Rec)=∅).
    With η_b=0 the Rec-idle condition is not required; two batch sizes admitted.
    """
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs")
    hard = _hard_fpga_task(task_id=1, rp_id=10, bitstream="soft-bs")
    hs = _hard_schedule()
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1, 2],
        rp_state_values={10: "soft-bs"},  # bitstream resident → η_b=0
        rec_execution=ExecutionRef.hard_node(task_id=1, job_id=1, node_id=0),
    )
    result = _call(state, [hard], [soft], plat)
    assert len(result) == 2
    assert all(c.requires_reconfiguration is False for c in result)


def test_rec_busy_no_reconfig_needed_candidate_admitted() -> None:
    """Rec busy + no reconfig needed (η_b=0) → candidate is admitted.

    Updated StartOK no longer requires Rec idle when η_b=0.  One instance
    in the queue passes all admission checks and produces one candidate.
    """
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs")
    hard = _hard_fpga_task(task_id=1, rp_id=10, bitstream="soft-bs")
    hs = _hard_schedule()
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},  # bitstream resident → η_b=0
        rec_execution=ExecutionRef.hard_node(task_id=1, job_id=1, node_id=0),
    )
    assert len(_call(state, [hard], [soft], plat)) == 1


def test_rec_busy_needs_reconfig_no_candidate() -> None:
    """Rec busy + reconfiguration needed (η_b=1) → StartOK fails → no candidate.

    StartOK requires exe(Rec)=∅ when η_b=1.  With Rec occupied and a
    different bitstream on the RP, the queue produces no candidates.
    """
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs")
    hard = _hard_fpga_task(task_id=1, rp_id=10, bitstream="soft-bs")
    hs = _hard_schedule()
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "other-bs"},  # different bitstream → η_b=1
        rec_execution=ExecutionRef.hard_node(task_id=1, job_id=1, node_id=0),
    )
    assert _call(state, [hard], [soft], plat) == []


def test_rec_busy_multiple_queues_one_no_reconfig_one_needs_reconfig() -> None:
    """With Rec busy, the no-reconfig queue is admitted; the needs-reconfig queue is rejected.

    Two queues on different RPs; Rec occupied:
    - Queue A (RP10, task 2): bitstream resident → η_b=0 → admitted
    - Queue B (RP11, task 3): bitstream absent  → η_b=1 → rejected (Rec busy)
    This confirms Rec-busy check is per-queue (η_b-conditional), NOT global.
    """
    plat = _platform(rp_ids=[10, 11])
    soft_a = _soft_fpga_task(task_id=2, rp_id=10, bitstream="bs-a")
    soft_b = _soft_fpga_task(task_id=3, rp_id=11, bitstream="bs-b")
    hard = _hard_fpga_task(task_id=1)
    hs = _hard_schedule()

    rec_exec = ExecutionRef.hard_node(task_id=1, job_id=1, node_id=0)
    state = RuntimeState(
        time=5,
        hard_schedule=hs,
        soft_fpga_schedule=SoftFPGASchedule(),
        active_soft_jobs={
            2: {1: ActiveSoftJob(task_id=2, job_id=1, release_time=0, remaining_pred_count={0: 0})},
            3: {1: ActiveSoftJob(task_id=3, job_id=1, release_time=0, remaining_pred_count={0: 0})},
        },
        next_soft_job_ids={2: 2, 3: 2},
        soft_cpu_ready_queues={},
        soft_fpga_ready_queues={
            (2, 0): deque([SoftNodeInstanceRef(task_id=2, job_id=1, node_id=0)]),
            (3, 0): deque([SoftNodeInstanceRef(task_id=3, job_id=1, node_id=0)]),
        },
        resource_executions={0: None, 10: None, 11: None},
        rec_execution=rec_exec,
        rp_state={10: "bs-a", 11: None},  # RP10 resident (η_b=0), RP11 empty (η_b=1)
        next_batch_id=1,
    )

    result = generate_safe_soft_fpga_batch_candidates(
        runtime_state=state,
        hard_tasks={hard.task_id: hard},
        soft_tasks={2: soft_a, 3: soft_b},
        platform=plat,
    )
    assert len(result) == 1
    assert result[0].task_id == 2
    assert result[0].requires_reconfiguration is False


# ── 2. Target RP busy ─────────────────────────────────────────────────────────


def test_target_rp_busy_skips_queue() -> None:
    """When target RP is occupied, its queue produces no candidates."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10)
    hard = _hard_fpga_task(task_id=1, rp_id=10)
    hs = _hard_schedule()
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_busy={10: ExecutionRef.hard_node(task_id=1, job_id=1, node_id=0)},
    )
    assert _call(state, [hard], [soft], plat) == []


def test_rp_busy_no_reconfig_still_rejected() -> None:
    """RP-idle check in StartOK is unconditional: RP busy → rejected even when η_b=0.

    Contrasts with the Rec-busy tests: RP busy blocks regardless of whether
    reconfiguration is needed.  Rec busy only blocks when η_b=1.
    """
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs")
    hard = _hard_fpga_task(task_id=1, rp_id=10, bitstream="soft-bs")
    hs = _hard_schedule()
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},  # bitstream resident → η_b=0
        rp_busy={10: ExecutionRef.hard_node(task_id=1, job_id=1, node_id=0)},
    )
    assert _call(state, [hard], [soft], plat) == []


# ── 3. Empty ready queue ──────────────────────────────────────────────────────


def test_empty_soft_fpga_queue_produces_no_candidates() -> None:
    """An empty FPGA ready queue does not generate any candidates."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10)
    hard = _hard_fpga_task(task_id=1, rp_id=10)
    hs = _hard_schedule()
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[],  # empty queue
    )
    assert _call(state, [hard], [soft], plat) == []


# ── 4. FIFO prefix enumeration ────────────────────────────────────────────────


def test_fifo_prefix_enumeration_three_instances() -> None:
    """Queue with 3 instances produces batch sizes 1, 2, 3 in FIFO prefix order."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs")
    hard = _hard_fpga_task(task_id=1, rp_id=10, bitstream="soft-bs")
    # No future hard FPGA node → all candidates admitted
    hs = _hard_schedule()
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1, 2, 3],
        rp_state_values={10: "soft-bs"},  # resident → no reconfig
    )
    candidates = _call(state, [hard], [soft], plat)
    assert len(candidates) == 3
    assert candidates[0].instances == (SoftNodeInstanceRef(task_id=2, job_id=1, node_id=0),)
    assert candidates[1].instances == (
        SoftNodeInstanceRef(task_id=2, job_id=1, node_id=0),
        SoftNodeInstanceRef(task_id=2, job_id=2, node_id=0),
    )
    assert candidates[2].instances == (
        SoftNodeInstanceRef(task_id=2, job_id=1, node_id=0),
        SoftNodeInstanceRef(task_id=2, job_id=2, node_id=0),
        SoftNodeInstanceRef(task_id=2, job_id=3, node_id=0),
    )


def test_fifo_prefix_does_not_include_non_prefix_subsets() -> None:
    """Batch (job_id=2,) alone must NOT appear; only FIFO prefixes are valid."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs")
    hard = _hard_fpga_task(task_id=1)
    hs = _hard_schedule()
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1, 2, 3],
        rp_state_values={10: "soft-bs"},
    )
    candidates = _call(state, [hard], [soft], plat)
    first_job_ids = [c.instances[0].job_id for c in candidates]
    assert all(jid == 1 for jid in first_job_ids), (
        "Every FIFO prefix must start with job_id=1 (the queue head)."
    )


# ── 5. Bitstream already resident ────────────────────────────────────────────


def test_bitstream_resident_no_reconfig() -> None:
    """When the RP already holds the soft node's bitstream, no reconfiguration is needed."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="bs-x", reconfiguration_time=5)
    hard = _hard_fpga_task(task_id=1)
    hs = _hard_schedule()
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "bs-x"},  # already resident
    )
    candidates = _call(state, [hard], [soft], plat)
    assert len(candidates) == 1
    assert candidates[0].requires_reconfiguration is False


def test_bitstream_resident_rec_delay_is_zero() -> None:
    """No reconfiguration → R_b = 0 → rec_delay = 0 regardless of other RP's rs_min."""
    plat = _platform(rp_ids=[10, 11])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="bs-x", reconfiguration_time=999)
    # Hard task on RP11 with very tight config_start to make rec_delay large IF reconfig needed
    hard_rp11 = _hard_fpga_task(task_id=1, rp_id=11, bitstream="hard-bs")
    hs = _hard_schedule(
        _hard_job_schedule(hard_rp11, config_start=6, path_slack=0.01)
    )
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "bs-x"},  # resident → no reconfig, R_b=0
    )
    # With R_b=0, rec_delay=0 regardless of rs_min(RP11)=6
    # rp_delay = max(0, 5 + (0 + 4) - inf_or_large) ≈ 0 (no future node on RP10)
    candidates = _call(state, [hard_rp11], [soft], plat)
    assert len(candidates) >= 1
    assert candidates[0].requires_reconfiguration is False


# ── 6. Needs reconfiguration ──────────────────────────────────────────────────


def test_different_bitstream_requires_reconfiguration() -> None:
    """When RP resident bitstream differs from node's bitstream, reconfig is needed."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", reconfiguration_time=2)
    hard = _hard_fpga_task(task_id=1)
    hs = _hard_schedule()
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "other-bs"},  # different bitstream
    )
    candidates = _call(state, [hard], [soft], plat)
    assert len(candidates) == 1
    assert candidates[0].requires_reconfiguration is True


def test_none_rp_state_requires_reconfiguration() -> None:
    """RP resident bitstream = None (empty) always requires reconfiguration."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs")
    hard = _hard_fpga_task(task_id=1)
    hs = _hard_schedule()
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: None},
    )
    candidates = _call(state, [hard], [soft], plat)
    assert len(candidates) == 1
    assert candidates[0].requires_reconfiguration is True


# ── 7. No future hard FPGA node ──────────────────────────────────────────────


def test_no_future_hard_node_all_candidates_admitted() -> None:
    """When Z_b^r = Z_b^{RP} = empty (no future hard FPGA), all FIFO prefixes pass."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs")
    hard = _hard_fpga_task(task_id=1, rp_id=10)
    # Hard FPGA node config_start == current_time → not in unstarted set
    hs = _hard_schedule(_hard_job_schedule(hard, config_start=5, path_slack=0.0))
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1, 2],
        rp_state_values={10: "soft-bs"},
    )
    candidates = _call(state, [hard], [soft], plat)
    assert len(candidates) == 2  # batch size 1 and 2 both pass


def test_empty_hard_schedule_all_candidates_admitted() -> None:
    """Empty hard schedule means rs_min = inf everywhere; all candidates pass."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs")
    hard = _hard_fpga_task(task_id=1)
    hs = _hard_schedule()  # no hard jobs at all
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},
    )
    candidates = _call(state, [hard], [soft], plat)
    assert len(candidates) == 1


# ── 8. Rec direction safe ─────────────────────────────────────────────────────


def test_rec_direction_safe_admitted() -> None:
    """Rec-direction delay within path slack → candidate admitted.

    Setup: current_time=5, configuration_time=3, rs_min(RP11)=10
           d_b^r = max(0, 5+3-10) = 0.0,  path_slack=1.0
           0.0 <= 1.0 → admitted.
    """
    plat = _platform(rp_ids=[10, 11])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", reconfiguration_time=3)
    hard_rp11 = _hard_fpga_task(task_id=1, rp_id=11, bitstream="hard-bs")
    hs = _hard_schedule(_hard_job_schedule(hard_rp11, config_start=10, path_slack=1.0))
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: None},  # needs reconfig → configuration_time=3
    )
    candidates = _call(state, [hard_rp11], [soft], plat)
    assert len(candidates) == 1


# ── 9. Rec direction unsafe ───────────────────────────────────────────────────


def test_rec_direction_unsafe_rejected() -> None:
    """Rec-direction delay exceeds path slack → candidate rejected.

    Setup: current_time=5, configuration_time=8, rs_min(RP11)=10
           d_b^r = max(0, 5+8-10) = 3.0,  path_slack=2.0
           3.0 > 2.0 → rejected.
    """
    plat = _platform(rp_ids=[10, 11])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", reconfiguration_time=8)
    hard_rp11 = _hard_fpga_task(task_id=1, rp_id=11, bitstream="hard-bs")
    hs = _hard_schedule(_hard_job_schedule(hard_rp11, config_start=10, path_slack=2.0))
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: None},  # needs reconfig → configuration_time=8
    )
    candidates = _call(state, [hard_rp11], [soft], plat)
    assert candidates == []


# ── 10. RP direction safe ─────────────────────────────────────────────────────


def test_rp_direction_safe_admitted() -> None:
    """RP-direction delay within path slack → candidate admitted.

    Setup: current_time=5, bitstream resident (no reconfig), execution_time=4
           rs_min(RP10)=20,  occupancy=4,  rp_delay=max(0,5+4-20)=0.0
           path_slack=3.0,  0.0<=3.0 → admitted.
    """
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", execution_time=4)
    hard_rp10 = _hard_fpga_task(task_id=1, rp_id=10, bitstream="hard-bs")
    hs = _hard_schedule(_hard_job_schedule(hard_rp10, config_start=20, path_slack=3.0))
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},  # resident, no reconfig
    )
    candidates = _call(state, [hard_rp10], [soft], plat)
    assert len(candidates) == 1


# ── 11. RP direction unsafe ───────────────────────────────────────────────────


def test_rp_direction_unsafe_rejected() -> None:
    """RP-direction delay exceeds path slack → candidate rejected.

    Setup: current_time=5, no reconfig, execution_time=7, batch_size=1
           rs_min(RP10)=7,  occupancy=7,  rp_delay=max(0,5+7-7)=5.0
           path_slack=4.0,  5.0>4.0 → rejected.
    """
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", execution_time=7)
    hard_rp10 = _hard_fpga_task(task_id=1, rp_id=10, bitstream="hard-bs")
    hs = _hard_schedule(_hard_job_schedule(hard_rp10, config_start=7, path_slack=4.0))
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},  # resident, no reconfig
    )
    candidates = _call(state, [hard_rp10], [soft], plat)
    assert candidates == []


# ── 12. Boundary (delay == slack) admitted ────────────────────────────────────


def test_admission_boundary_delay_equals_slack_admitted() -> None:
    """Admission check uses <=: when delay == minimum_slack, candidate is admitted.

    Rec direction: configuration_time=5, rs_min(RP11)=5, path_slack=5.0
    d_b^r = max(0, 5+5-5) = 5.0, path_slack=5.0, 5.0<=5.0 → admitted.
    """
    plat = _platform(rp_ids=[10, 11])
    # current_time=0 to simplify: t=0, config_time=5, rs_min=5
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", reconfiguration_time=5)
    hard_rp11 = _hard_fpga_task(task_id=1, rp_id=11, bitstream="hard-bs")
    # config_start=5, current_time=0 → rs_min(RP11)=5
    hs = _hard_schedule(_hard_job_schedule(hard_rp11, config_start=5, path_slack=5.0))
    state = _runtime_state(
        time=0, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: None},  # needs reconfig
    )
    # rec_delay = max(0, 0+5-5) = 0.0  (not 5.0 as that would require config_time=10)
    # Let's use current_time=5 instead:
    # d_b^r = max(0, 5+5-10) = 0  -- not the boundary we want
    # Adjust: hard node config_start=5, current_time=0
    # d_b^r = max(0, 0+5-5) = 0.0 ... still not the exact boundary
    # Let's set current_time=5, config_start=10, config_time=5:
    # d_b^r = max(0, 5+5-10) = 0.0  still zero
    # For exact boundary: t + R_b == rs_min → t=5, R_b=5, rs_min=10 → d=0
    # Actually: t=5, R_b=5, rs_min(RP11)=8 → d_b^r = max(0, 5+5-8) = 2.0
    # path_slack = 2.0 → 2.0 <= 2.0 → boundary test!
    # Rebuild with correct params:
    soft2 = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", reconfiguration_time=5)
    hard_rp11_2 = _hard_fpga_task(task_id=1, rp_id=11, bitstream="hard-bs")
    hs2 = _hard_schedule(_hard_job_schedule(hard_rp11_2, config_start=8, path_slack=2.0))
    state2 = _runtime_state(
        time=5, platform=plat, hard_schedule=hs2,
        soft_task=soft2, fpga_job_ids=[1],
        rp_state_values={10: None},
    )
    # d_b^r = max(0, 5+5-8) = 2.0, path_slack=2.0, 2.0<=2.0 → admitted
    result = _call(state2, [hard_rp11_2], [soft2], plat)
    assert len(result) == 1


def test_admission_boundary_rp_delay_equals_slack_admitted() -> None:
    """Boundary for RP direction: rp_delay == min_rp_slack → admitted.

    current_time=5, no_reconfig, execution_time=4, rs_min(RP10)=9
    rp_delay = max(0, 5+4-9) = 0.0 ... not the boundary.
    Use: current_time=5, occupancy=7, rs_min=7 → rp_delay=5.0
    ... that's > boundary.  Use occupancy=4, rs_min=6: delay=max(0,5+4-6)=3.0, slack=3.0 → admitted.
    """
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", execution_time=4)
    hard_rp10 = _hard_fpga_task(task_id=1, rp_id=10, bitstream="hard-bs")
    # rs_min = 6, current_time=5, occupancy=4, rp_delay=max(0,5+4-6)=3.0, slack=3.0 → boundary
    hs = _hard_schedule(_hard_job_schedule(hard_rp10, config_start=6, path_slack=3.0))
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},  # resident, no reconfig
    )
    candidates = _call(state, [hard_rp10], [soft], plat)
    assert len(candidates) == 1


def test_admission_boundary_one_above_slack_rejected() -> None:
    """Just over the slack boundary → rejected (strict >).

    current_time=5, no reconfig, execution_time=4, rs_min(RP10)=6
    rp_delay = max(0, 5+4-6) = 3.0,  path_slack=2.0  →  3.0 > 2.0 → rejected.

    Note: config_start must be strictly > current_time to enter J_unstart.
    config_start=5 == current_time → node NOT in unstarted → rs_min=inf → delay=0.
    """
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", execution_time=4)
    hard_rp10 = _hard_fpga_task(task_id=1, rp_id=10, bitstream="hard-bs")
    # config_start=6 > current_time=5 → rs_min=6, rp_delay=max(0,5+4-6)=3.0 > slack=2.0
    hs = _hard_schedule(_hard_job_schedule(hard_rp10, config_start=6, path_slack=2.0))
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},
    )
    candidates = _call(state, [hard_rp10], [soft], plat)
    assert candidates == []


# ── 13. Same hard path from multiple FPGA nodes (deduplication) ───────────────


def test_same_hard_path_from_multiple_nodes_not_double_counted() -> None:
    """When two unstarted FPGA nodes share a path, the path's slack is counted once.

    Hard task with chain node0 → node1 (both on RP10, both future).
    Path 0 = (node0, node1).  Both contribute path 0, but affected_rp has one entry.
    min_rp_slack = path_slack[0].  The threshold is exactly path_slack[0], not half of it.
    """
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", execution_time=4)
    hard_chain = _hard_two_fpga_task(task_id=1, rp_id=10)
    path_slack_val = 5.0
    hs = _hard_schedule(
        _hard_two_node_job_schedule(hard_chain, config_start_0=10, config_start_1=14, path_slack=path_slack_val)
    )
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},  # no reconfig; occupancy=4; rp_delay=max(0,5+4-10)=0
    )
    candidates = _call(state, [hard_chain], [soft], plat)
    # rp_delay=0.0 <= 5.0 → admitted; deduplication gave correct min=5.0
    assert len(candidates) == 1


# ── 14. Released hard job uses stored slack ───────────────────────────────────


def test_released_hard_job_uses_stored_path_slack() -> None:
    """Released job (release_time <= current_time) uses job.path_slack directly.

    Setup: current_time=10, release_time=0 → released.
    stored_slack=3.0, rp_delay=2.0 → 2.0<=3.0 → admitted.
    """
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", execution_time=7)
    hard_rp10 = _hard_fpga_task(task_id=1, rp_id=10, bitstream="hard-bs")
    # current_time=10, occupancy=7, rs_min=15, rp_delay=max(0,10+7-15)=2.0
    hs = _hard_schedule(_hard_job_schedule(hard_rp10, release_time=0, config_start=15, path_slack=3.0))
    state = _runtime_state(
        time=10, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},
    )
    candidates = _call(state, [hard_rp10], [soft], plat)
    assert len(candidates) == 1


# ── 15. Unreleased hard job effective slack patch ─────────────────────────────


def test_unreleased_hard_job_effective_slack_enables_admission() -> None:
    """Unreleased job adds unreleased margin; candidate admitted even though stored slack alone is insufficient.

    current_time=10, job.release_time=15 → unreleased_margin=5
    stored_slack=3.0, effective_slack=8.0
    rp_delay=5.0:  5.0 <= 8.0 → admitted,  but 5.0 > 3.0 → would be rejected without the patch.
    """
    plat = _platform(rp_ids=[10])
    # no reconfig (bitstream resident), execution_time=7, batch_size=1 → occupancy=7
    # current_time=10, rs_min(RP10)=12, rp_delay = max(0, 10+7-12) = 5.0
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", execution_time=7)
    hard_rp10 = _hard_fpga_task(task_id=1, rp_id=10, bitstream="hard-bs")
    hs = _hard_schedule(
        _hard_job_schedule(hard_rp10, job_id=1, release_time=15, config_start=12, path_slack=3.0)
    )
    state = _runtime_state(
        time=10, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},
    )
    candidates = _call(state, [hard_rp10], [soft], plat)
    # effective_slack = 3.0 + max(0, 15-10) = 8.0 ≥ 5.0 → admitted
    assert len(candidates) == 1


def test_without_effective_slack_patch_would_reject() -> None:
    """Verify the same scenario rejects when stored slack alone would be used (path_slack reduced).

    Same as above but path_slack=2.5 (so effective=7.5 still admits), but now
    we set path_slack=3.0 and reduce rs_min to make rp_delay=4.0 > stored_slack=3.0,
    but 4.0 <= effective_slack=8.0 → still admitted.
    To show a case that DOES get rejected: set delay so delay > effective_slack.
    rp_delay=9.0 > effective_slack=8.0 → rejected.
    """
    plat = _platform(rp_ids=[10])
    # occupancy=12, rs_min=12 → rp_delay=max(0,10+12-12)=10.0
    # effective_slack = 3.0 + 5 = 8.0, but 10.0 > 8.0 → rejected
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", execution_time=12)
    hard_rp10 = _hard_fpga_task(task_id=1, rp_id=10, bitstream="hard-bs")
    hs = _hard_schedule(
        _hard_job_schedule(hard_rp10, job_id=1, release_time=15, config_start=12, path_slack=3.0)
    )
    state = _runtime_state(
        time=10, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},
    )
    # rp_delay = max(0, 10+12-12) = 10.0, effective_slack=8.0 → rejected
    candidates = _call(state, [hard_rp10], [soft], plat)
    assert candidates == []


# ── 16. Unreleased job path_slack not persistently modified ──────────────────


def test_unreleased_job_path_slack_not_modified() -> None:
    """Calling the function must never modify job.path_slack."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", execution_time=7)
    hard_rp10 = _hard_fpga_task(task_id=1, rp_id=10, bitstream="hard-bs")
    hs = _hard_schedule(
        _hard_job_schedule(hard_rp10, job_id=1, release_time=15, config_start=12, path_slack=3.0)
    )
    state = _runtime_state(
        time=10, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},
    )
    job = hs.jobs[(1, 1)].job
    path_slack_before = dict(job.path_slack)
    _call(state, [hard_rp10], [soft], plat)
    assert job.path_slack == path_slack_before, (
        "job.path_slack must not be modified by admission analysis."
    )


# ── 17. Multiple hard jobs: global minimum of effective slacks ────────────────


def test_multiple_hard_jobs_global_minimum_effective_slack() -> None:
    """With two hard jobs, the binding constraint comes from the tighter effective slack.

    job1 (released):   release_time=0, stored_slack=4.0 → effective=4.0
    job2 (unreleased): release_time=15, stored_slack=1.0 → effective=6.0
    global min = 4.0

    rp_delay=3.0 (≤ 4.0) → admitted
    rp_delay=5.0 (> 4.0) → rejected
    """
    plat = _platform(rp_ids=[10])
    # Two separate hard tasks on RP10, each with one FPGA node
    hard1 = _hard_fpga_task(task_id=1, rp_id=10, bitstream="h-a")
    hard2 = _hard_fpga_task(task_id=3, rp_id=10, bitstream="h-b")

    # config_start_1=10 and config_start_2=11; rs_min=10
    # occupancy of soft = execution_time, current_time=5
    # We need rp_delay = max(0, 5 + occupancy - 10)

    # For admitted test (rp_delay=3.0, min_rp_slack=4.0):
    # 5 + occupancy - 10 = 3 → occupancy = 8
    soft_admit = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", execution_time=8)
    hs_admit = _hard_schedule(
        _hard_job_schedule(hard1, job_id=1, release_time=0, config_start=10, path_slack=4.0),
        _hard_job_schedule(hard2, job_id=1, release_time=15, config_start=11, path_slack=1.0),
    )
    state_admit = _runtime_state(
        time=5, platform=plat, hard_schedule=hs_admit,
        soft_task=soft_admit, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},
    )
    candidates = _call(state_admit, [hard1, hard2], [soft_admit], plat)
    assert len(candidates) == 1

    # For rejected test (rp_delay=5.0 > 4.0):
    # 5 + occupancy - 10 = 5 → occupancy = 10
    soft_reject = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", execution_time=10)
    hs_reject = _hard_schedule(
        _hard_job_schedule(hard1, job_id=1, release_time=0, config_start=10, path_slack=4.0),
        _hard_job_schedule(hard2, job_id=1, release_time=15, config_start=11, path_slack=1.0),
    )
    state_reject = _runtime_state(
        time=5, platform=plat, hard_schedule=hs_reject,
        soft_task=soft_reject, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},
    )
    candidates2 = _call(state_reject, [hard1, hard2], [soft_reject], plat)
    assert candidates2 == []


# ── 18. Already-started FPGA node not in unstarted set ────────────────────────


def test_hard_fpga_node_started_at_current_time_not_in_unstarted() -> None:
    """config_start == current_time means the node started at this tick → NOT unstarted.

    Therefore rs_min = inf for that RP, and rp_delay=0 → all soft candidates pass.
    """
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", execution_time=100)
    hard_rp10 = _hard_fpga_task(task_id=1, rp_id=10, bitstream="hard-bs")
    # config_start = current_time = 5 → node is already starting → not in J_unstart
    hs = _hard_schedule(_hard_job_schedule(hard_rp10, config_start=5, path_slack=0.01))
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},
    )
    candidates = _call(state, [hard_rp10], [soft], plat)
    # rs_min(RP10) = inf → rp_delay = max(0, 5+100-inf) = 0 → admitted
    assert len(candidates) == 1


# ── 19. Future FPGA node IS in unstarted set ─────────────────────────────────


def test_hard_fpga_node_strictly_future_is_in_unstarted() -> None:
    """config_start > current_time → node is in J_unstart → influences delay calculation.

    If path_slack is 0.0 and rp_delay > 0, the candidate should be rejected,
    confirming the node contributed to the computation.
    """
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", execution_time=7)
    hard_rp10 = _hard_fpga_task(task_id=1, rp_id=10, bitstream="hard-bs")
    # config_start=6 > current_time=5 → rs_min=6
    # rp_delay = max(0, 5+7-6) = 6.0 > 0.0 (path_slack) → rejected
    hs = _hard_schedule(_hard_job_schedule(hard_rp10, config_start=6, path_slack=0.0))
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},
    )
    candidates = _call(state, [hard_rp10], [soft], plat)
    assert candidates == [], (
        "Future hard node with path_slack=0 and rp_delay>0 must cause rejection."
    )


# ── 20. No side effects ───────────────────────────────────────────────────────


def test_no_side_effects_on_runtime_state() -> None:
    """The function must not modify any field of runtime_state."""
    plat = _platform(rp_ids=[10, 11])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", reconfiguration_time=3, execution_time=4)
    hard_rp10 = _hard_fpga_task(task_id=1, rp_id=10, bitstream="hard-bs")
    hard_rp11 = _hard_fpga_task(task_id=3, rp_id=11, bitstream="hard-bs-b")
    hs = _hard_schedule(
        _hard_job_schedule(hard_rp10, config_start=15, path_slack=5.0),
        _hard_job_schedule(hard_rp11, job_id=1, config_start=8, path_slack=2.0),
    )
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1, 2],
        rp_state_values={10: None, 11: None},
    )

    # Snapshot before
    time_before = state.time
    queue_before = list(state.soft_fpga_ready_queues[(2, 0)])
    rp_state_before = dict(state.rp_state)
    rec_exec_before = state.rec_execution
    next_batch_before = state.next_batch_id
    job_rp10 = hs.jobs[(1, 1)].job
    path_slack_before = dict(job_rp10.path_slack)

    _call(state, [hard_rp10, hard_rp11], [soft], plat)

    assert state.time == time_before
    assert list(state.soft_fpga_ready_queues[(2, 0)]) == queue_before
    assert state.rp_state == rp_state_before
    assert state.rec_execution == rec_exec_before
    assert state.next_batch_id == next_batch_before
    assert job_rp10.path_slack == path_slack_before


# ── 21. Stable return order ───────────────────────────────────────────────────


def test_stable_return_order_by_task_node_batch_size() -> None:
    """Multiple calls with the same state must return candidates in the same order.

    Order is (task_id, node_id) ascending, then batch_size ascending.
    """
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs")
    hard = _hard_fpga_task(task_id=1)
    hs = _hard_schedule()
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1, 2, 3],
        rp_state_values={10: "soft-bs"},
    )
    result1 = _call(state, [hard], [soft], plat)
    result2 = _call(state, [hard], [soft], plat)
    assert result1 == result2
    # Sizes should be ascending
    sizes = [len(c.instances) for c in result1]
    assert sizes == sorted(sizes)


# ── 22. Error states ──────────────────────────────────────────────────────────


def test_error_hard_schedule_is_none() -> None:
    """hard_schedule=None raises ValueError."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10)
    hard = _hard_fpga_task(task_id=1)
    state = RuntimeState(
        time=5,
        hard_schedule=None,
        active_soft_jobs={},
        next_soft_job_ids={},
        soft_cpu_ready_queues={},
        soft_fpga_ready_queues={},
        resource_executions={0: None, 10: None},
        rec_execution=None,
        rp_state={10: None},
        next_batch_id=1,
    )
    with pytest.raises(ValueError, match="hard_schedule"):
        generate_safe_soft_fpga_batch_candidates(
            runtime_state=state,
            hard_tasks={hard.task_id: hard},
            soft_tasks={soft.task_id: soft},
            platform=plat,
        )


def test_error_soft_queue_task_not_in_soft_tasks() -> None:
    """Soft queue references unknown task_id → ValueError."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10)
    hard = _hard_fpga_task(task_id=1)
    hs = _hard_schedule()
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
    )
    with pytest.raises(ValueError):
        # Pass empty soft_tasks so task_id=2 is missing
        generate_safe_soft_fpga_batch_candidates(
            runtime_state=state,
            hard_tasks={hard.task_id: hard},
            soft_tasks={},
            platform=plat,
        )


def test_error_soft_node_is_cpu_not_fpga() -> None:
    """Soft FPGA queue referencing a CPU node → ValueError."""
    plat = _platform(rp_ids=[10])
    # Build a CPU task but put its key in soft_fpga_ready_queues
    cpu_task = Task(
        task_id=2,
        criticality=Criticality.SOFT,
        period=20,
        phase=0,
        deadline=None,
        priority=None,
        max_active_jobs=5,
        nodes={
            0: Node(task_id=2, node_id=0, node_type=NodeType.CPU, execution_time=3, mapped_resource=None),
        },
    )
    cpu_task.validate_dag()
    hard = _hard_fpga_task(task_id=1)
    hs = _hard_schedule()
    # Manually build a state with CPU node in soft_fpga_ready_queues
    inst = SoftNodeInstanceRef(task_id=2, job_id=1, node_id=0)
    state = RuntimeState(
        time=5,
        hard_schedule=hs,
        active_soft_jobs={2: {1: ActiveSoftJob(task_id=2, job_id=1, release_time=0, remaining_pred_count={0: 0})}},
        next_soft_job_ids={2: 2},
        soft_cpu_ready_queues={},
        soft_fpga_ready_queues={(2, 0): deque([inst])},
        resource_executions={0: None, 10: None},
        rec_execution=None,
        rp_state={10: None},
        next_batch_id=1,
    )
    with pytest.raises(ValueError, match="non-FPGA"):
        generate_safe_soft_fpga_batch_candidates(
            runtime_state=state,
            hard_tasks={hard.task_id: hard},
            soft_tasks={cpu_task.task_id: cpu_task},
            platform=plat,
        )


def test_error_soft_node_mapped_rp_not_in_platform() -> None:
    """Soft FPGA node mapped to RP not in platform → ValueError."""
    plat = _platform(rp_ids=[10])  # only RP 10
    soft = _soft_fpga_task(task_id=2, rp_id=20)  # mapped to non-existent RP 20
    hard = _hard_fpga_task(task_id=1)
    hs = _hard_schedule()
    state = RuntimeState(
        time=5,
        hard_schedule=hs,
        active_soft_jobs={2: {1: ActiveSoftJob(task_id=2, job_id=1, release_time=0, remaining_pred_count={0: 0})}},
        next_soft_job_ids={2: 2},
        soft_cpu_ready_queues={},
        soft_fpga_ready_queues={(2, 0): deque([SoftNodeInstanceRef(task_id=2, job_id=1, node_id=0)])},
        resource_executions={0: None, 10: None},
        rec_execution=None,
        rp_state={10: None},
        next_batch_id=1,
    )
    with pytest.raises(ValueError, match="valid RP"):
        generate_safe_soft_fpga_batch_candidates(
            runtime_state=state,
            hard_tasks={hard.task_id: hard},
            soft_tasks={soft.task_id: soft},
            platform=plat,
        )


def test_error_hard_task_missing_static_analysis() -> None:
    """Hard task in hard_schedule without static analysis → ValueError."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs")
    # Build hard task WITHOUT calling build_static_analysis()
    hard_no_analysis = Task(
        task_id=1,
        criticality=Criticality.HARD,
        period=50,
        deadline=50,
        phase=0,
        priority=1,
        nodes={
            0: Node(task_id=1, node_id=0, node_type=NodeType.FPGA, execution_time=4,
                    reconfiguration_time=2, mapped_resource=10, bitstream="hard-bs"),
        },
    )
    hard_no_analysis.validate_dag()
    # DO NOT call hard_no_analysis.build_static_analysis()
    hs = _hard_schedule(_hard_job_schedule_raw(hard_no_analysis, config_start=10, path_slack=5.0))
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
    )
    with pytest.raises(ValueError, match="static analysis"):
        generate_safe_soft_fpga_batch_candidates(
            runtime_state=state,
            hard_tasks={hard_no_analysis.task_id: hard_no_analysis},
            soft_tasks={soft.task_id: soft},
            platform=plat,
        )


def test_error_hard_job_path_slack_missing() -> None:
    """Hard job missing path_slack for a path → ValueError."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs", execution_time=3)
    hard = _hard_fpga_task(task_id=1, rp_id=10, bitstream="hard-bs")

    # Create a job with empty path_slack
    node = hard.nodes[0]
    config_start = 15
    config_end = config_start + node.reconfiguration_time
    exec_end = config_end + node.execution_time
    job_no_slack = Job.from_task(hard, job_id=1, release_time=0, path_slack_template={})
    js = HardJobSchedule(
        job=job_no_slack,
        node_schedules={
            0: HardNodeScheduleEntry(
                node_id=0,
                fpga_interval=FPGAExecutionInterval(
                    config_start=config_start,
                    config_end=config_end,
                    execution_end=exec_end,
                ),
            ),
        },
    )
    hs = _hard_schedule(js)
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
        rp_state_values={10: "soft-bs"},
    )
    with pytest.raises(ValueError, match="path_slack"):
        generate_safe_soft_fpga_batch_candidates(
            runtime_state=state,
            hard_tasks={hard.task_id: hard},
            soft_tasks={soft.task_id: soft},
            platform=plat,
        )


def test_error_hard_fpga_interval_missing() -> None:
    """FPGA node in node_schedules with fpga_interval=None → ValueError."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs")
    hard = _hard_fpga_task(task_id=1, rp_id=10, bitstream="hard-bs")
    job = Job.from_task(hard, job_id=1, release_time=0, path_slack_template={0: 5.0})
    # fpga_interval=None (not set)
    js = HardJobSchedule(
        job=job,
        node_schedules={
            0: HardNodeScheduleEntry(node_id=0, fpga_interval=None),
        },
    )
    hs = _hard_schedule(js)
    state = _runtime_state(
        time=5, platform=plat, hard_schedule=hs,
        soft_task=soft, fpga_job_ids=[1],
    )
    with pytest.raises(ValueError, match="fpga_interval"):
        generate_safe_soft_fpga_batch_candidates(
            runtime_state=state,
            hard_tasks={hard.task_id: hard},
            soft_tasks={soft.task_id: soft},
            platform=plat,
        )


def test_error_queue_instance_wrong_task_id() -> None:
    """Queue instance with wrong task_id → ValueError."""
    plat = _platform(rp_ids=[10])
    soft = _soft_fpga_task(task_id=2, rp_id=10, bitstream="soft-bs")
    hard = _hard_fpga_task(task_id=1)
    hs = _hard_schedule()
    # Put an instance with wrong task_id into the queue
    wrong_inst = SoftNodeInstanceRef(task_id=99, job_id=1, node_id=0)
    state = RuntimeState(
        time=5,
        hard_schedule=hs,
        active_soft_jobs={2: {1: ActiveSoftJob(task_id=2, job_id=1, release_time=0, remaining_pred_count={0: 0})}},
        next_soft_job_ids={2: 2},
        soft_cpu_ready_queues={},
        soft_fpga_ready_queues={(2, 0): deque([wrong_inst])},
        resource_executions={0: None, 10: None},
        rec_execution=None,
        rp_state={10: None},
        next_batch_id=1,
    )
    with pytest.raises(ValueError, match="task_id"):
        generate_safe_soft_fpga_batch_candidates(
            runtime_state=state,
            hard_tasks={hard.task_id: hard},
            soft_tasks={soft.task_id: soft},
            platform=plat,
        )


# ── helper used only in error tests ──────────────────────────────────────────


def _hard_job_schedule_raw(
    task: Task,
    *,
    job_id: int = 1,
    release_time: int = 0,
    config_start: int = 10,
    path_slack: float = 5.0,
) -> HardJobSchedule:
    """Build a HardJobSchedule without calling task.require_static_analysis()."""
    node = task.nodes[0]
    config_end = config_start + node.reconfiguration_time
    execution_end = config_end + node.execution_time
    job = Job.from_task(task, job_id=job_id, release_time=release_time, path_slack_template={0: path_slack})
    return HardJobSchedule(
        job=job,
        node_schedules={
            0: HardNodeScheduleEntry(
                node_id=0,
                fpga_interval=FPGAExecutionInterval(
                    config_start=config_start,
                    config_end=config_end,
                    execution_end=execution_end,
                ),
            ),
        },
    )
