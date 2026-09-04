"""Tests for runtime initialization and simulator stepping."""

from types import SimpleNamespace

import pytest

import src.runtime as runtime_module
from src.hard_rta import HardRTAResult, TaskRTAResult
from src.runtime import (
    HardJobCompletionEvent,
    RuntimeExecutionSnapshot,
    RuntimeSimulator,
    SoftScheduleCommitResult,
    create_active_soft_job,
    initialize_runtime,
)
from src.model import Criticality, Node, NodeType, Task
from src.platform import Platform, Resource, ResourceType
from src.policy import SoftScheduleDecision, SoftSchedulingPolicy
from src.soft_schedule import SoftFPGASchedule


def _build_platform() -> Platform:
    """Create a compact platform for runtime initialization tests."""

    return Platform(
        cpus={0: Resource(resource_id=0, resource_type=ResourceType.CPU)},
        rps={10: Resource(resource_id=10, resource_type=ResourceType.FPGA_RP)},
        rec=Resource(resource_id=99, resource_type=ResourceType.REC),
        initial_rp_state={10: "fft"},
    )


def _build_hard_task() -> Task:
    """Create one hard task with a nonzero release phase."""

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
    return task


def _build_soft_task() -> Task:
    """Create one soft task template for mixed runtime initialization tests."""

    task = Task(
        task_id=1,
        criticality=Criticality.SOFT,
        period=30,
        phase=3,
        priority=None,
        deadline=None,
        max_active_jobs=2,
        nodes={
            0: Node(
                task_id=1,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=2,
                mapped_resource=None,
                successors={1},
            ),
            1: Node(
                task_id=1,
                node_id=1,
                node_type=NodeType.FPGA,
                execution_time=4,
                reconfiguration_time=1,
                mapped_resource=10,
                predecessors={0},
            ),
        },
    )
    task.validate_dag()
    return task


def test_initialize_runtime_builds_first_hard_schedule_from_phase() -> None:
    """Verify runtime initialization creates the first hard jobs and schedule."""

    platform = _build_platform()
    hard_task = _build_hard_task()
    soft_task = _build_soft_task()
    delta_base = {0: 5.0}
    hard_rta_result = HardRTAResult(
        task_results={
            0: TaskRTAResult(
                task_id=0,
                deadline=hard_task.deadline,
                path_results={},
                worst_response_time=7.0,
                schedulable=True,
                delta_base=delta_base,
            )
        },
        schedulable=True,
    )

    runtime_state = initialize_runtime(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        hard_rta_result=hard_rta_result,
    )

    assert runtime_state.time == 0
    assert runtime_state.hard_schedule is not None
    assert isinstance(runtime_state.soft_fpga_schedule, SoftFPGASchedule)
    assert len(runtime_state.soft_fpga_schedule) == 0
    assert runtime_state.active_soft_jobs == {soft_task.task_id: {}}
    assert runtime_state.next_soft_job_ids == {soft_task.task_id: 1}
    assert list(runtime_state.soft_cpu_ready_queues) == [(soft_task.task_id, 0)]
    assert list(runtime_state.soft_fpga_ready_queues) == [(soft_task.task_id, 1)]
    assert len(runtime_state.soft_cpu_ready_queues[(soft_task.task_id, 0)]) == 0
    assert len(runtime_state.soft_fpga_ready_queues[(soft_task.task_id, 1)]) == 0
    assert runtime_state.resource_executions == {0: None, 10: None}
    assert runtime_state.rec_execution is None
    assert runtime_state.rp_state == {10: "fft"}
    assert runtime_state.next_batch_id == 1

    hard_schedule = runtime_state.hard_schedule
    job_schedule = hard_schedule.get_job(0, 1)

    assert job_schedule.job.release_time == hard_task.phase
    assert job_schedule.job.absolute_deadline == hard_task.phase + hard_task.deadline
    assert job_schedule.job.path_slack == delta_base
    assert job_schedule.job.path_slack is not delta_base

    cpu_entry = hard_schedule.get_node_entry(0, 1, 0)
    fpga_entry = hard_schedule.get_node_entry(0, 1, 1)
    assert [(it.start, it.end) for it in cpu_entry.cpu_intervals] == [(4, 7)]
    assert fpga_entry.fpga_interval is not None
    assert (
        fpga_entry.fpga_interval.config_start,
        fpga_entry.fpga_interval.config_end,
        fpga_entry.fpga_interval.execution_end,
    ) == (7, 8, 10)


def test_create_active_soft_job_builds_lightweight_state_only() -> None:
    """Verify soft job creation uses lightweight runtime state instead of full Job."""

    soft_task = _build_soft_task()
    active_job = create_active_soft_job(soft_task, job_id=2, release_time=9)

    assert active_job.task_id == soft_task.task_id
    assert active_job.job_id == 2
    assert active_job.release_time == 9
    assert active_job.remaining_pred_count == {0: 0, 1: 1}


def _build_policy() -> SoftSchedulingPolicy:
    return SoftSchedulingPolicy(
        weight_aoi=1.0,
        weight_progress=1.0,
        weight_queue=1.0,
        weight_reuse=1.0,
        weight_reconfiguration=1.0,
        weight_occupancy=1.0,
    )


def test_runtime_simulator_step_raises_before_initialize() -> None:
    platform = _build_platform()
    hard_task = _build_hard_task()
    simulator = RuntimeSimulator(
        hard_tasks=[hard_task],
        soft_tasks=[],
        platform=platform,
        hard_rta_result=HardRTAResult(
            task_results={
                0: TaskRTAResult(
                    task_id=0,
                    deadline=hard_task.deadline,
                    path_results={},
                    worst_response_time=1.0,
                    schedulable=True,
                    delta_base={0: 1.0},
                )
            },
            schedulable=True,
        ),
    )

    with pytest.raises(RuntimeError, match="initialized before step"):
        simulator.step()


def test_runtime_simulator_step_requires_policy_when_soft_tasks_exist() -> None:
    platform = _build_platform()
    hard_task = _build_hard_task()
    soft_task = _build_soft_task()
    simulator = RuntimeSimulator(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        hard_rta_result=HardRTAResult(
            task_results={
                0: TaskRTAResult(
                    task_id=0,
                    deadline=hard_task.deadline,
                    path_results={},
                    worst_response_time=1.0,
                    schedulable=True,
                    delta_base={0: 1.0},
                )
            },
            schedulable=True,
        ),
    )
    simulator.initialize()

    with pytest.raises(RuntimeError, match="requires a non-None policy"):
        simulator.step()


def test_runtime_simulator_step_calls_stages_in_order_and_advances_time_once(monkeypatch) -> None:
    platform = _build_platform()
    hard_task = _build_hard_task()
    soft_task = _build_soft_task()
    simulator = RuntimeSimulator(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        hard_rta_result=HardRTAResult(
            task_results={
                0: TaskRTAResult(
                    task_id=0,
                    deadline=hard_task.deadline,
                    path_results={},
                    worst_response_time=1.0,
                    schedulable=True,
                    delta_base={0: 1.0},
                )
            },
            schedulable=True,
        ),
        policy=_build_policy(),
    )
    simulator.initialize()
    simulator.state.time = 5  # type: ignore[union-attr]
    call_order: list[str] = []

    def fake_advance(self):
        call_order.append("advance")
        return self.state

    def fake_renew(self):
        call_order.append("renew")
        return self.state

    def fake_arrival(self):
        call_order.append("arrival")
        return self.state

    def fake_progress(self):
        call_order.append("progress")
        self.state.time += 1
        return self.state

    monkeypatch.setattr(RuntimeSimulator, "advance_schedule_stage", fake_advance)
    monkeypatch.setattr(RuntimeSimulator, "renew_hard_jobs_stage", fake_renew)
    monkeypatch.setattr(RuntimeSimulator, "soft_job_arrival_stage", fake_arrival)
    monkeypatch.setattr(RuntimeSimulator, "soft_cpu_progress_stage", fake_progress)
    monkeypatch.setattr(runtime_module, "_has_completed_hard_job", lambda state: True)
    monkeypatch.setattr(
        runtime_module,
        "_capture_execution_snapshot",
        lambda state, *, start, end: RuntimeExecutionSnapshot(
            start=start,
            end=end,
            resource_executions=dict(state.resource_executions),
            rec_execution=state.rec_execution,
            active_batches={},
        ),
    )
    monkeypatch.setattr(
        runtime_module,
        "_select_and_commit_soft_schedule_stage",
        lambda **kwargs: (
            call_order.append("selection")
            or SoftScheduleCommitResult(
                decision=SoftScheduleDecision(cpu_actions=(), fpga_batch=None),
                submitted_batch=None,
            )
        ),
    )

    result = simulator.step()

    assert call_order == ["advance", "renew", "arrival", "selection", "progress"]
    assert result.time == 5
    assert result.next_time == 6
    assert simulator.state.time == 6  # type: ignore[union-attr]
    assert result.hard_renew_fired is True


def test_runtime_simulator_step_returns_soft_decision_and_snapshot(monkeypatch) -> None:
    platform = _build_platform()
    hard_task = _build_hard_task()
    soft_task = _build_soft_task()
    simulator = RuntimeSimulator(
        hard_tasks=[hard_task],
        soft_tasks=[soft_task],
        platform=platform,
        hard_rta_result=HardRTAResult(
            task_results={
                0: TaskRTAResult(
                    task_id=0,
                    deadline=hard_task.deadline,
                    path_results={},
                    worst_response_time=1.0,
                    schedulable=True,
                    delta_base={0: 1.0},
                )
            },
            schedulable=True,
        ),
        policy=_build_policy(),
    )
    simulator.initialize()
    simulator.state.time = 3  # type: ignore[union-attr]
    action = SimpleNamespace()

    monkeypatch.setattr(RuntimeSimulator, "advance_schedule_stage", lambda self: self.state)
    monkeypatch.setattr(RuntimeSimulator, "renew_hard_jobs_stage", lambda self: self.state)
    monkeypatch.setattr(RuntimeSimulator, "soft_job_arrival_stage", lambda self: self.state)
    monkeypatch.setattr(RuntimeSimulator, "soft_cpu_progress_stage", lambda self: (setattr(self.state, "time", self.state.time + 1) or self.state))
    monkeypatch.setattr(runtime_module, "_has_completed_hard_job", lambda state: False)
    monkeypatch.setattr(
        runtime_module,
        "_capture_execution_snapshot",
        lambda state, *, start, end: RuntimeExecutionSnapshot(
            start=start,
            end=end,
            resource_executions=dict(state.resource_executions),
            rec_execution=state.rec_execution,
            active_batches={},
        ),
    )
    monkeypatch.setattr(
        runtime_module,
        "_copy_cpu_actions_for_step_result",
        lambda cpu_actions: cpu_actions,
    )
    monkeypatch.setattr(
        runtime_module,
        "_select_and_commit_soft_schedule_stage",
        lambda **kwargs: SoftScheduleCommitResult(
            decision=SoftScheduleDecision(cpu_actions=(action,), fpga_batch="candidate"),
            submitted_batch="batch",
        ),
    )

    result = simulator.step()

    assert result.soft_cpu_actions == (action,)
    assert result.soft_fpga_batch == "candidate"
    assert result.submitted_fpga_batch == "batch"
    assert result.execution_snapshot.start == 3
    assert result.execution_snapshot.end == 4


def test_runtime_simulator_step_exposes_tuple_hard_completion_events(monkeypatch) -> None:
    platform = _build_platform()
    hard_task = _build_hard_task()
    simulator = RuntimeSimulator(
        hard_tasks=[hard_task],
        soft_tasks=[],
        platform=platform,
        hard_rta_result=HardRTAResult(
            task_results={
                0: TaskRTAResult(
                    task_id=0,
                    deadline=hard_task.deadline,
                    path_results={},
                    worst_response_time=1.0,
                    schedulable=True,
                    delta_base={0: 1.0},
                )
            },
            schedulable=True,
        ),
        policy=None,
    )
    simulator.initialize()
    simulator.state.time = 9  # type: ignore[union-attr]

    monkeypatch.setattr(RuntimeSimulator, "advance_schedule_stage", lambda self: self.state)
    monkeypatch.setattr(RuntimeSimulator, "soft_job_arrival_stage", lambda self: self.state)
    monkeypatch.setattr(RuntimeSimulator, "soft_cpu_progress_stage", lambda self: (setattr(self.state, "time", self.state.time + 1) or self.state))
    monkeypatch.setattr(runtime_module, "_has_completed_hard_job", lambda state: True)
    monkeypatch.setattr(
        RuntimeSimulator,
        "renew_hard_jobs_stage",
        lambda self: (
            setattr(
                self,
                "_last_hard_job_completion_events",
                (
                    HardJobCompletionEvent(
                        task_id=0,
                        job_id=1,
                        release_time=4,
                        completion_time=9,
                        absolute_deadline=16,
                    ),
                ),
            )
            or self.state
        ),
    )
    monkeypatch.setattr(
        runtime_module,
        "_capture_execution_snapshot",
        lambda state, *, start, end: RuntimeExecutionSnapshot(
            start=start,
            end=end,
            resource_executions=dict(state.resource_executions),
            rec_execution=state.rec_execution,
            active_batches={},
        ),
    )

    result = simulator.step()

    assert isinstance(result.hard_job_completion_events, tuple)
    assert result.hard_job_completion_events[0].task_id == 0
