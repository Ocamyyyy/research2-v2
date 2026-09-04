"""Framework tests for soft_schedule_selection_stage.

These tests validate the *orchestration* layer introduced in §软实时调度选择阶段:
    - soft_schedule_selection_stage (the top-level coordinator)
    - RuntimeSimulator.soft_schedule_selection_stage
    - generate_soft_cpu_action_candidates (implemented; tested here end-to-end)
    - generate_safe_soft_fpga_batch_candidates raises NotImplementedError
    - select_soft_schedule_actions raises NotImplementedError
    - _apply_selected_soft_cpu_actions raises NotImplementedError
    - SoftCPUActionCandidate structure

The full scoring / greedy selection / queue-pop / FPGA-commit sub-steps are
pending and are exercised only through their expected NotImplementedError paths.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from src.admission import generate_soft_cpu_action_candidates
from src.hard_rta import HardRTAResult, TaskRTAResult
from src.model import Criticality, Node, NodeType, Task
from src.platform import Platform, Resource, ResourceType
from src.policy import SoftScheduleDecision, select_soft_schedule_actions
from src.runtime import (
    RuntimeSimulator,
    initialize_runtime,
    soft_job_arrival_stage,
    soft_schedule_selection_stage,
)
from src.runtime_state import RuntimeState
from src.soft_schedule import (
    SoftCPUActionCandidate,
    SoftCPUReadyEntry,
    SoftFPGABatchCandidate,
    SoftNodeInstanceRef,
)


# ── platform / task helpers ───────────────────────────────────────────────────


def _build_platform(*, n_cpus: int = 1, rp_id: int = 10) -> Platform:
    cpus = {i: Resource(resource_id=i, resource_type=ResourceType.CPU) for i in range(n_cpus)}
    return Platform(
        cpus=cpus,
        rps={rp_id: Resource(resource_id=rp_id, resource_type=ResourceType.FPGA_RP)},
        rec=Resource(resource_id=99, resource_type=ResourceType.REC),
        initial_rp_state={rp_id: None},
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
    max_active_jobs: int = 3,
    execution_time: int = 3,
) -> Task:
    """Soft task with a single CPU source node."""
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
    max_active_jobs: int = 3,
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
                execution_time=4,
                reconfiguration_time=2,
                mapped_resource=10,
            ),
        },
    )
    task.validate_dag()
    return task


def _initialized_runtime(
    soft_tasks: list[Task],
    *,
    time: int = 0,
    n_cpus: int = 1,
) -> RuntimeState:
    """Return a fully initialized RuntimeState at the given time."""
    platform = _build_platform(n_cpus=n_cpus)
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


def _initialized_simulator(
    soft_tasks: list[Task],
    *,
    time: int = 0,
    n_cpus: int = 1,
) -> RuntimeSimulator:
    """Return a fully initialized RuntimeSimulator."""
    platform = _build_platform(n_cpus=n_cpus)
    hard_task = _build_minimal_hard_task()
    hard_rta = _build_minimal_hard_rta(hard_task)
    sim = RuntimeSimulator(
        hard_tasks=[hard_task],
        soft_tasks=soft_tasks,
        platform=platform,
        hard_rta_result=hard_rta,
    )
    sim.initialize()
    sim.state.time = time  # type: ignore[union-attr]
    return sim


def _build_policy():
    from src.policy import SoftSchedulingPolicy

    return SoftSchedulingPolicy(
        weight_aoi=1.0,
        weight_progress=1.0,
        weight_queue=1.0,
        weight_reuse=1.0,
        weight_reconfiguration=1.0,
        weight_occupancy=1.0,
    )


# ── SoftCPUActionCandidate structure ─────────────────────────────────────────


def test_soft_cpu_action_candidate_is_frozen() -> None:
    """SoftCPUActionCandidate must be a frozen dataclass."""
    entry = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=1, job_id=0, node_id=0),
        remaining_time=3,
    )
    candidate = SoftCPUActionCandidate(cpu_id=0, ready_entry=entry)
    with pytest.raises((AttributeError, TypeError)):
        candidate.cpu_id = 99  # type: ignore[misc]


def test_soft_cpu_action_candidate_fields() -> None:
    """SoftCPUActionCandidate stores cpu_id and ready_entry."""
    entry = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=1, job_id=0, node_id=0),
        remaining_time=5,
    )
    candidate = SoftCPUActionCandidate(cpu_id=2, ready_entry=entry)
    assert candidate.cpu_id == 2
    assert candidate.ready_entry is entry


# ── generate_soft_cpu_action_candidates ──────────────────────────────────────


def test_cpu_candidates_empty_when_no_soft_tasks() -> None:
    """No soft tasks → no ready entries → empty candidate list."""
    state = _initialized_runtime([])
    platform = _build_platform()
    hard_task = _build_minimal_hard_task()
    candidates = generate_soft_cpu_action_candidates(
        runtime_state=state,
        soft_tasks={hard_task.task_id: hard_task},
        platform=platform,
    )
    assert candidates == []


def test_cpu_candidates_empty_when_queue_empty_but_cpu_idle() -> None:
    """Idle CPU but empty soft CPU queues → no candidates."""
    soft_task = _build_soft_cpu_task(task_id=1, period=20, phase=0)
    state = _initialized_runtime([soft_task], time=0)
    platform = _build_platform()
    candidates = generate_soft_cpu_action_candidates(
        runtime_state=state,
        soft_tasks={soft_task.task_id: soft_task},
        platform=platform,
    )
    assert candidates == []


def test_cpu_candidates_one_cpu_one_queue_head() -> None:
    """One idle CPU × one non-empty queue → one candidate."""
    soft_task = _build_soft_cpu_task(task_id=1, period=20, phase=0)
    state = _initialized_runtime([soft_task], time=0)
    # Trigger arrival to populate the queue.
    soft_job_arrival_stage(state, soft_tasks=[soft_task])
    platform = _build_platform()
    candidates = generate_soft_cpu_action_candidates(
        runtime_state=state,
        soft_tasks={soft_task.task_id: soft_task},
        platform=platform,
    )
    assert len(candidates) == 1
    assert candidates[0].cpu_id == 0
    assert candidates[0].ready_entry.node.task_id == 1


def test_cpu_candidates_two_cpus_one_queue_head() -> None:
    """Two idle CPUs × one queue head → two candidates (one per CPU)."""
    soft_task = _build_soft_cpu_task(task_id=1, period=20, phase=0)
    state = _initialized_runtime([soft_task], time=0, n_cpus=2)
    soft_job_arrival_stage(state, soft_tasks=[soft_task])
    platform = _build_platform(n_cpus=2)
    candidates = generate_soft_cpu_action_candidates(
        runtime_state=state,
        soft_tasks={soft_task.task_id: soft_task},
        platform=platform,
    )
    assert len(candidates) == 2
    cpu_ids = {c.cpu_id for c in candidates}
    assert cpu_ids == {0, 1}


def test_cpu_candidates_one_cpu_two_queue_heads() -> None:
    """One idle CPU × two queue heads → two candidates."""
    soft_task_a = _build_soft_cpu_task(task_id=1, period=20, phase=0)
    soft_task_b = _build_soft_cpu_task(task_id=2, period=20, phase=0)
    state = _initialized_runtime([soft_task_a, soft_task_b], time=0)
    soft_job_arrival_stage(state, soft_tasks=[soft_task_a, soft_task_b])
    platform = _build_platform()
    candidates = generate_soft_cpu_action_candidates(
        runtime_state=state,
        soft_tasks={soft_task_a.task_id: soft_task_a, soft_task_b.task_id: soft_task_b},
        platform=platform,
    )
    assert len(candidates) == 2
    assert all(c.cpu_id == 0 for c in candidates)


def test_cpu_candidates_does_not_modify_queues() -> None:
    """generate_soft_cpu_action_candidates must not pop from the ready queues."""
    soft_task = _build_soft_cpu_task(task_id=1, period=20, phase=0)
    state = _initialized_runtime([soft_task], time=0)
    soft_job_arrival_stage(state, soft_tasks=[soft_task])
    platform = _build_platform()
    queue_key = next(iter(state.soft_cpu_ready_queues))
    queue_len_before = len(state.soft_cpu_ready_queues[queue_key])
    generate_soft_cpu_action_candidates(
        runtime_state=state,
        soft_tasks={soft_task.task_id: soft_task},
        platform=platform,
    )
    assert len(state.soft_cpu_ready_queues[queue_key]) == queue_len_before


# ── generate_safe_soft_fpga_batch_candidates is implemented ──────────────────


def test_fpga_candidates_returns_list_when_queue_empty() -> None:
    """generate_safe_soft_fpga_batch_candidates returns [] when the soft FPGA queue is empty
    (no arrivals have been triggered yet, so no instances are in the queue)."""
    from src.admission import generate_safe_soft_fpga_batch_candidates

    soft_task = _build_soft_fpga_task(task_id=2, period=20, phase=0)
    state = _initialized_runtime([soft_task], time=0)
    hard_task = _build_minimal_hard_task()
    platform = _build_platform()
    # Soft queue is empty (no arrivals triggered) → no candidates, no exception.
    result = generate_safe_soft_fpga_batch_candidates(
        runtime_state=state,
        hard_tasks={hard_task.task_id: hard_task},
        soft_tasks={soft_task.task_id: soft_task},
        platform=platform,
    )
    assert result == []


# ── select_soft_schedule_actions raises NotImplementedError ───────────────────


def test_select_soft_schedule_actions_empty_candidates_returns_empty_decision() -> None:
    """select_soft_schedule_actions with empty candidates returns an empty decision."""
    from src.policy import SoftSchedulingPolicy
    state = _initialized_runtime([])
    policy = SoftSchedulingPolicy(
        weight_aoi=1.0,
        weight_progress=1.0,
        weight_queue=1.0,
        weight_reuse=1.0,
        weight_reconfiguration=1.0,
        weight_occupancy=1.0,
    )
    decision = select_soft_schedule_actions(
        runtime_state=state,
        soft_tasks={},
        cpu_candidates=[],
        fpga_candidates=[],
        policy=policy,
    )
    assert decision.cpu_actions == ()
    assert decision.fpga_batch is None


# ── soft_schedule_selection_stage end-to-end propagation ─────────────────────


def test_selection_stage_returns_same_state_when_no_actions_exist() -> None:
    """With no soft tasks and no candidates, the selection stage is a no-op."""
    state = _initialized_runtime([])
    platform = _build_platform()
    hard_task = _build_minimal_hard_task()
    result = soft_schedule_selection_stage(
        state,
        hard_tasks=[hard_task],
        soft_tasks=[],
        platform=platform,
        policy=_build_policy(),
    )
    assert result is state


def test_selection_stage_returns_same_state_when_soft_queues_are_empty() -> None:
    """With registered soft tasks but empty queues, the stage is still a no-op."""
    soft_task = _build_soft_cpu_task(task_id=1, period=20, phase=0)
    state = _initialized_runtime([soft_task], time=0)
    hard_task = _build_minimal_hard_task()
    platform = _build_platform()
    result = soft_schedule_selection_stage(
        state,
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        policy=_build_policy(),
    )
    assert result is state


def test_selection_stage_returns_same_state_object() -> None:
    """soft_schedule_selection_stage returns the same RuntimeState instance it received.

    Even though internal sub-steps raise NotImplementedError, if we stub them out
    via monkeypatching the return value must be the same object.
    """
    soft_task = _build_soft_cpu_task(task_id=1, period=20, phase=0)
    state = _initialized_runtime([soft_task], time=0)
    hard_task = _build_minimal_hard_task()
    platform = _build_platform()

    import src.admission as _admission
    import src.policy as _policy

    original_fpga = _admission.generate_safe_soft_fpga_batch_candidates
    original_select = _policy.select_soft_schedule_actions
    try:
        _admission.generate_safe_soft_fpga_batch_candidates = lambda **kw: []  # type: ignore[assignment]
        _policy.select_soft_schedule_actions = lambda **kw: SoftScheduleDecision(  # type: ignore[assignment]
            cpu_actions=(), fpga_batch=None
        )
        import src.runtime as _runtime

        original_apply = _runtime._apply_selected_soft_cpu_actions
        _runtime._apply_selected_soft_cpu_actions = lambda **kw: None  # type: ignore[assignment]
        try:
            result = soft_schedule_selection_stage(
                state,
                hard_tasks=[hard_task],
                soft_tasks=[soft_task],
                platform=platform,
                policy=_build_policy(),
            )
            assert result is state
        finally:
            _runtime._apply_selected_soft_cpu_actions = original_apply
    finally:
        _admission.generate_safe_soft_fpga_batch_candidates = original_fpga
        _policy.select_soft_schedule_actions = original_select


# ── RuntimeSimulator.soft_schedule_selection_stage ───────────────────────────


def test_simulator_selection_stage_raises_before_initialize() -> None:
    """RuntimeSimulator.soft_schedule_selection_stage raises before initialize()."""
    platform = _build_platform()
    hard_task = _build_minimal_hard_task()
    hard_rta = _build_minimal_hard_rta(hard_task)
    sim = RuntimeSimulator(
        hard_tasks=[hard_task],
        soft_tasks=[],
        platform=platform,
        hard_rta_result=hard_rta,
    )
    with pytest.raises(RuntimeError, match="initialized"):
        sim.soft_schedule_selection_stage(policy=None)


def test_simulator_selection_stage_runs_after_initialize() -> None:
    """RuntimeSimulator.soft_schedule_selection_stage returns the same runtime state."""
    sim = _initialized_simulator([])
    result = sim.soft_schedule_selection_stage(policy=_build_policy())
    assert result is sim.state


# ── SoftScheduleDecision structure ───────────────────────────────────────────


def test_soft_schedule_decision_no_fpga() -> None:
    """SoftScheduleDecision with empty cpu_actions and no FPGA batch is valid."""
    decision = SoftScheduleDecision(cpu_actions=(), fpga_batch=None)
    assert decision.cpu_actions == ()
    assert decision.fpga_batch is None


def test_soft_schedule_decision_with_cpu_actions() -> None:
    """SoftScheduleDecision stores multiple CPU actions."""
    entry = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=1, job_id=0, node_id=0),
        remaining_time=3,
    )
    action = SoftCPUActionCandidate(cpu_id=0, ready_entry=entry)
    decision = SoftScheduleDecision(cpu_actions=(action,), fpga_batch=None)
    assert len(decision.cpu_actions) == 1
    assert decision.cpu_actions[0].cpu_id == 0


def test_soft_schedule_decision_is_frozen() -> None:
    """SoftScheduleDecision must be immutable."""
    decision = SoftScheduleDecision(cpu_actions=(), fpga_batch=None)
    with pytest.raises((AttributeError, TypeError)):
        decision.cpu_actions = ()  # type: ignore[misc]


# ── list-vs-dict normalization in soft_schedule_selection_stage ───────────────


def test_selection_stage_accepts_hard_tasks_as_dict() -> None:
    """soft_schedule_selection_stage accepts hard_tasks as a pre-built dict."""
    soft_task = _build_soft_cpu_task(task_id=1, period=20, phase=0)
    state = _initialized_runtime([soft_task], time=0)
    hard_task = _build_minimal_hard_task()
    platform = _build_platform()
    result = soft_schedule_selection_stage(
        state,
        hard_tasks={hard_task.task_id: hard_task},
        soft_tasks={soft_task.task_id: soft_task},
        platform=platform,
        policy=_build_policy(),
    )
    assert result is state
