"""Tests for hard-only and mixed runtime-initialization inspection scripts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from scripts import (
    inspect_experiment_full_runtime,
    inspect_full_runtime,
    inspect_hard_runtime_inital,
    inspect_runtime_initial,
    inspect_schedule_advancement,
)
from src.hard_rta import HardRTAResult, TaskRTAResult
from src.hard_schedule import CPUExecutionInterval, HardNodeScheduleEntry, HardSchedule
from src.model import Node, NodeType
from src.runtime import RuntimeExecutionSnapshot, RuntimeStepResult
from src.runtime_state import ActiveSoftJob, RuntimeState
from src.soft_schedule import SoftCPUReadyEntry, SoftFPGASchedule, SoftNodeInstanceRef


@dataclass
class _FakeTask:
    task_id: int


class _FakeHardOnlyTaskSet:
    """Minimal hard-only task-set stub for inspection loop tests."""

    def __init__(self) -> None:
        self.tasks = [_FakeTask(task_id=0)]

    def visualize(self, output_dir: Path, show: bool = False) -> None:
        del show
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "task_0_dag.png").write_bytes(b"dag")

    def hard_tasks(self) -> list[_FakeTask]:
        return self.tasks


class _FakeMixedTaskSet(_FakeHardOnlyTaskSet):
    """Minimal mixed task-set stub for inspection loop tests."""

    def __init__(self) -> None:
        super().__init__()
        self.tasks = [_FakeTask(task_id=0), _FakeTask(task_id=1)]

    def soft_tasks(self) -> list[_FakeTask]:
        return [self.tasks[1]]


class _FakeHardSchedule(HardSchedule):
    """Minimal schedule stub with only the visualization hook."""

    def visualize(self, tasks, platform, output_path: Path, show: bool = False) -> None:
        del tasks, platform, show
        output_path.write_bytes(b"png")


class _FakeAdvancementHardSchedule(_FakeHardSchedule):
    """Schedule stub carrying one real interval range for per-time advancement tests."""

    def __init__(self) -> None:
        super().__init__()
        self.jobs = {
            (0, 1): SimpleNamespace(
                job=SimpleNamespace(task_id=0, job_id=1),
                node_schedules={
                    0: HardNodeScheduleEntry(
                        node_id=0,
                        cpu_intervals=[CPUExecutionInterval(start=2, end=4)],
                    )
                },
            )
        }


@dataclass
class _FakeHardOnlyRuntimeState:
    hard_schedule: _FakeHardSchedule
    time: int = 0
    resource_executions: dict[int, None] | None = None
    rec_execution: None = None
    rp_state: dict[int, None] | None = None


@dataclass
class _FakeMixedRuntimeState(_FakeHardOnlyRuntimeState):
    soft_fpga_schedule: SoftFPGASchedule | None = None
    active_soft_jobs: dict[int, dict[int, object]] | None = None
    next_soft_job_ids: dict[int, int] | None = None
    soft_cpu_ready_queues: dict[tuple[int, int], list[object]] | None = None
    soft_fpga_ready_queues: dict[tuple[int, int], list[object]] | None = None
    next_batch_id: int = 1


@dataclass
class _FakeTaskResult:
    schedulable: bool


@dataclass
class _FakeRTAResult:
    schedulable: bool
    task_results: dict[int, _FakeTaskResult]


def test_inspect_hard_runtime_inital_stops_after_first_success(monkeypatch, tmp_path: Path) -> None:
    """Verify the hard-only inspection loop stops immediately after the first success."""

    build_calls: list[int] = []
    analyze_calls: list[int] = []

    monkeypatch.setattr(inspect_hard_runtime_inital, "RESULTS_ROOT", tmp_path)
    monkeypatch.setattr(inspect_hard_runtime_inital, "MAX_TASK_SET_ATTEMPTS", 3)

    def fake_build_task_set(seed: int, platform) -> _FakeHardOnlyTaskSet:
        del platform
        build_calls.append(seed)
        return _FakeHardOnlyTaskSet()

    def fake_run_rta_for_attempt(*, attempt_dir: Path, task_set: _FakeHardOnlyTaskSet) -> _FakeRTAResult:
        del task_set
        analyze_calls.append(int(attempt_dir.name.split("_")[1]))
        (attempt_dir / "hard_rta_report.txt").write_text("rta", encoding="utf-8")
        if len(analyze_calls) == 1:
            return _FakeRTAResult(schedulable=False, task_results={0: _FakeTaskResult(schedulable=False)})
        return _FakeRTAResult(schedulable=True, task_results={0: _FakeTaskResult(schedulable=True)})

    def fake_initialize_runtime(hard_tasks, soft_tasks, platform, hard_rta_result) -> _FakeHardOnlyRuntimeState:
        del hard_tasks, soft_tasks, platform, hard_rta_result
        return _FakeHardOnlyRuntimeState(
            hard_schedule=_FakeHardSchedule(),
            resource_executions={0: None, 100: None},
            rp_state={100: None},
        )

    def fake_write_runtime_initial_report(**kwargs) -> None:
        output_path = kwargs["output_path"]
        output_path.write_text("[HARD RUNTIME INITIALIZATION COMPLETE]\n", encoding="utf-8")

    monkeypatch.setattr(inspect_hard_runtime_inital, "build_task_set", fake_build_task_set)
    monkeypatch.setattr(inspect_hard_runtime_inital, "run_rta_for_attempt", fake_run_rta_for_attempt)
    monkeypatch.setattr(inspect_hard_runtime_inital, "initialize_runtime", fake_initialize_runtime)
    monkeypatch.setattr(inspect_hard_runtime_inital, "write_runtime_initial_report", fake_write_runtime_initial_report)

    inspect_hard_runtime_inital.main()

    experiment_dir = tmp_path / "experiment_1"
    summary_text = (experiment_dir / "summary.txt").read_text(encoding="utf-8")
    assert build_calls == [inspect_hard_runtime_inital.RANDOM_SEED, inspect_hard_runtime_inital.RANDOM_SEED + 1]
    assert analyze_calls == [1, 2]
    assert "attempt_1 seed=123 fully_schedulable=false" in summary_text
    assert "attempt_2 seed=124 fully_schedulable=true runtime_initialized=true" in summary_text


def test_inspect_runtime_initial_uses_mixed_initialization(monkeypatch, tmp_path: Path) -> None:
    """Verify the mixed inspection script passes soft tasks into runtime initialization."""

    initialize_calls: list[int] = []

    monkeypatch.setattr(inspect_runtime_initial, "RESULTS_ROOT", tmp_path)
    monkeypatch.setattr(inspect_runtime_initial, "MAX_TASK_SET_ATTEMPTS", 1)
    monkeypatch.setattr(inspect_runtime_initial, "HARD_TASK_COUNT", 1)
    monkeypatch.setattr(inspect_runtime_initial, "SOFT_TASK_COUNT", 1)

    def fake_build_task_set(seed: int, platform) -> _FakeMixedTaskSet:
        del seed, platform
        return _FakeMixedTaskSet()

    def fake_run_rta_for_attempt(*, attempt_dir: Path, task_set: _FakeMixedTaskSet) -> _FakeRTAResult:
        del task_set
        (attempt_dir / "hard_rta_report.txt").write_text("rta", encoding="utf-8")
        return _FakeRTAResult(schedulable=True, task_results={0: _FakeTaskResult(schedulable=True)})

    def fake_initialize_runtime(hard_tasks, soft_tasks, platform, hard_rta_result) -> _FakeMixedRuntimeState:
        del platform, hard_rta_result
        initialize_calls.append(len(soft_tasks))
        return _FakeMixedRuntimeState(
            hard_schedule=_FakeHardSchedule(),
            resource_executions={0: None, 100: None},
            rp_state={100: None},
            soft_fpga_schedule=SoftFPGASchedule(),
            active_soft_jobs={soft_tasks[0].task_id: {}},
            next_soft_job_ids={soft_tasks[0].task_id: 1},
            soft_cpu_ready_queues={(soft_tasks[0].task_id, 0): []},
            soft_fpga_ready_queues={(soft_tasks[0].task_id, 1): []},
            next_batch_id=1,
        )

    def fake_write_runtime_initial_report(**kwargs) -> None:
        output_path = kwargs["output_path"]
        output_path.write_text(
            "[MIXED RUNTIME INITIALIZATION COMPLETE]\n"
            "soft_fpga_schedule_batch_count=0\n"
            "active_soft_job_count=0\n"
            "soft_cpu_ready_entry_count=0\n"
            "soft_fpga_ready_ref_count=0\n"
            "next_batch_id=1\n"
            "[SOFT TASK TEMPLATE]\n"
            "[SOFT CPU READY QUEUE]\n"
            "[SOFT FPGA READY QUEUE]\n",
            encoding="utf-8",
        )

    monkeypatch.setattr(inspect_runtime_initial, "build_task_set", fake_build_task_set)
    monkeypatch.setattr(inspect_runtime_initial, "run_rta_for_attempt", fake_run_rta_for_attempt)
    monkeypatch.setattr(inspect_runtime_initial, "initialize_runtime", fake_initialize_runtime)
    monkeypatch.setattr(inspect_runtime_initial, "write_runtime_initial_report", fake_write_runtime_initial_report)

    inspect_runtime_initial.main()

    experiment_dir = tmp_path / "experiment_1"
    summary_text = (experiment_dir / "summary.txt").read_text(encoding="utf-8")
    report_text = (experiment_dir / "attempt_1" / "runtime_initial_report.txt").read_text(encoding="utf-8")
    assert initialize_calls == [1]
    assert "hard_fully_schedulable=true" in summary_text
    assert "runtime_initialized=true" in summary_text
    assert "soft_task_count=1" in summary_text
    assert "[MIXED RUNTIME INITIALIZATION COMPLETE]" in report_text
    assert "[SOFT TASK TEMPLATE]" in report_text
    assert "[SOFT CPU READY QUEUE]" in report_text
    assert "[SOFT FPGA READY QUEUE]" in report_text


def test_inspect_schedule_advancement_records_each_time_step(monkeypatch, tmp_path: Path) -> None:
    """Verify schedule advancement inspection replays every time unit on a hard-only runtime."""

    initialize_soft_task_counts: list[int] = []
    advanced_times: list[int] = []

    monkeypatch.setattr(inspect_schedule_advancement, "RESULTS_ROOT", tmp_path)
    monkeypatch.setattr(inspect_schedule_advancement, "MAX_TASK_SET_ATTEMPTS", 1)
    monkeypatch.setattr(inspect_schedule_advancement, "HARD_TASK_COUNT", 1)
    monkeypatch.setattr(inspect_schedule_advancement, "SOFT_TASK_COUNT", 0)

    class _FakeHardOnlyTaskSetForAdvancement(_FakeHardOnlyTaskSet):
        def __init__(self) -> None:
            self.tasks = [
                SimpleNamespace(
                    task_id=0,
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
            ]

        def soft_tasks(self) -> list[_FakeTask]:
            return []

    def fake_build_task_set(seed: int, platform) -> _FakeHardOnlyTaskSetForAdvancement:
        del seed, platform
        return _FakeHardOnlyTaskSetForAdvancement()

    def fake_run_rta_for_attempt(*, attempt_dir: Path, task_set: _FakeHardOnlyTaskSetForAdvancement) -> _FakeRTAResult:
        del task_set
        (attempt_dir / "hard_rta_report.txt").write_text("rta", encoding="utf-8")
        return _FakeRTAResult(schedulable=True, task_results={0: _FakeTaskResult(schedulable=True)})

    def fake_initialize_runtime(hard_tasks, soft_tasks, platform, hard_rta_result) -> _FakeMixedRuntimeState:
        del hard_tasks, platform, hard_rta_result
        initialize_soft_task_counts.append(len(soft_tasks))
        return _FakeMixedRuntimeState(
            hard_schedule=_FakeAdvancementHardSchedule(),
            resource_executions={0: None, 100: None},
            rp_state={100: None},
            soft_fpga_schedule=SoftFPGASchedule(),
            active_soft_jobs={},
            next_soft_job_ids={},
            soft_cpu_ready_queues={},
            soft_fpga_ready_queues={},
            next_batch_id=1,
        )

    def fake_write_runtime_initial_report(**kwargs) -> None:
        output_path = kwargs["output_path"]
        output_path.write_text("[RUNTIME INITIALIZATION COMPLETE]\n", encoding="utf-8")

    def fake_advance_schedule_stage(runtime_state, *, hard_tasks, soft_tasks, platform):
        del hard_tasks, soft_tasks, platform
        advanced_times.append(runtime_state.time)
        runtime_state.resource_executions[0] = f"tick-{runtime_state.time}"
        return runtime_state

    monkeypatch.setattr(inspect_schedule_advancement, "build_task_set", fake_build_task_set)
    monkeypatch.setattr(inspect_schedule_advancement, "run_rta_for_attempt", fake_run_rta_for_attempt)
    monkeypatch.setattr(inspect_schedule_advancement, "initialize_runtime", fake_initialize_runtime)
    monkeypatch.setattr(inspect_schedule_advancement, "write_runtime_initial_report", fake_write_runtime_initial_report)
    monkeypatch.setattr(inspect_schedule_advancement, "advance_schedule_stage", fake_advance_schedule_stage)

    inspect_schedule_advancement.main()

    experiment_dir = tmp_path / "experiment_1"
    summary_text = (experiment_dir / "summary.txt").read_text(encoding="utf-8")
    runtime_record_text = (experiment_dir / "attempt_1" / "runtime_record.txt").read_text(encoding="utf-8")

    assert initialize_soft_task_counts == [0]
    assert advanced_times == [2, 3, 4]
    assert "runtime_record=attempt_1/runtime_record.txt" in summary_text
    assert "[TIME 2]" in runtime_record_text
    assert "[TIME 3]" in runtime_record_text
    assert "[TIME 4]" in runtime_record_text
    assert "[HARD SCHEDULE STATE]" in runtime_record_text
    assert "job=(0, 1) remaining_node_count=1" in runtime_record_text
    assert "cpu_node=0 resource=0 remaining_intervals=[(2, 4)]" in runtime_record_text
    assert "resource_executions={0: 'tick-4', 100: None}" in runtime_record_text


def test_inspect_schedule_advancement_build_task_set_uses_hard_only_generator_when_soft_count_zero(
    monkeypatch,
) -> None:
    """Verify zero-soft schedule-advancement inspection does not call mixed workload generation."""

    hard_only_calls: list[int] = []
    mixed_calls: list[int] = []

    monkeypatch.setattr(inspect_schedule_advancement, "SOFT_TASK_COUNT", 0)

    def fake_generate_random_hard_task_set(*, config, platform, priority_generate):
        del config, platform, priority_generate
        hard_only_calls.append(1)
        return _FakeHardOnlyTaskSet()

    def fake_generate_random_mixed_task_set(*, hard_config, soft_config, platform, hard_priority_generate):
        del hard_config, soft_config, platform, hard_priority_generate
        mixed_calls.append(1)
        return _FakeMixedTaskSet()

    monkeypatch.setattr(
        inspect_schedule_advancement,
        "generate_random_hard_task_set",
        fake_generate_random_hard_task_set,
    )
    monkeypatch.setattr(
        inspect_schedule_advancement,
        "generate_random_mixed_task_set",
        fake_generate_random_mixed_task_set,
    )

    task_set = inspect_schedule_advancement.build_task_set(seed=123, platform=object())

    assert isinstance(task_set, _FakeHardOnlyTaskSet)
    assert hard_only_calls == [1]
    assert mixed_calls == []


def test_inspect_full_runtime_generates_trace_and_stops_after_two_completed_hard_jobs(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """Verify full-runtime inspection records a mixed run through two hard-job completions."""

    monkeypatch.setattr(inspect_full_runtime, "RESULTS_ROOT", tmp_path)
    monkeypatch.setattr(inspect_full_runtime, "MAX_TASK_SET_ATTEMPTS", 1)
    monkeypatch.setattr(inspect_full_runtime, "MAX_RUNTIME_STEPS", 4)

    class _FakeFullRuntimeTaskSet(_FakeMixedTaskSet):
        def __init__(self) -> None:
            self.tasks = [
                SimpleNamespace(
                    task_id=0,
                    deadline=10,
                    nodes={
                        0: Node(
                            task_id=0,
                            node_id=0,
                            node_type=NodeType.CPU,
                            execution_time=1,
                            mapped_resource=0,
                        )
                    },
                ),
                SimpleNamespace(
                    task_id=1,
                    deadline=None,
                    nodes={},
                    cpu_nodes=lambda: [SimpleNamespace(node_id=0)],
                    fpga_nodes=lambda: [SimpleNamespace(node_id=1)],
                ),
            ]

        def hard_tasks(self):
            return [self.tasks[0]]

        def soft_tasks(self):
            return [self.tasks[1]]

    class _FakeSimulator:
        def __init__(self, *, hard_tasks, soft_tasks, platform, hard_rta_result, policy):
            del hard_tasks, soft_tasks, hard_rta_result, policy
            self.platform = platform
            hard_schedule = _FakeHardSchedule()
            hard_schedule.jobs = {
                (0, 1): SimpleNamespace(
                    job=SimpleNamespace(task_id=0, job_id=1),
                    node_schedules={
                        0: HardNodeScheduleEntry(
                            node_id=0,
                            cpu_intervals=[CPUExecutionInterval(start=0, end=1)],
                        )
                    },
                ),
            }
            self.state = RuntimeState(
                time=0,
                hard_schedule=hard_schedule,
                soft_fpga_schedule=SoftFPGASchedule(),
                active_soft_jobs={
                    1: {
                        1: ActiveSoftJob(
                            task_id=1,
                            job_id=1,
                            release_time=0,
                            remaining_pred_count={0: 0, 1: 0},
                        )
                    }
                },
                next_soft_job_ids={1: 2},
                soft_cpu_ready_queues={
                    (1, 0): [
                        SoftCPUReadyEntry(
                            node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
                            remaining_time=2,
                        )
                    ]
                },
                soft_fpga_ready_queues={(1, 1): []},
                resource_executions={0: None, 1: None, 100: None, 101: None, 999: None},
                rec_execution=None,
                rp_state={100: None, 101: None},
                latest_valid_release_times={1: None},
            )
            self._step_index = 0

        def initialize(self):
            return self.state

        def step(self):
            snapshot = RuntimeExecutionSnapshot(
                start=self._step_index,
                end=self._step_index + 1,
                resource_executions={
                    0: SoftCPUReadyEntry(
                        node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
                        remaining_time=2,
                    ),
                    1: None,
                    100: None,
                    101: None,
                    999: None,
                },
                rec_execution=None,
                active_batches={},
            )
            if self._step_index == 1:
                self.state.hard_schedule.jobs = {
                    (0, 2): SimpleNamespace(
                        job=SimpleNamespace(task_id=0, job_id=2),
                        node_schedules={
                            0: HardNodeScheduleEntry(
                                node_id=0,
                                cpu_intervals=[CPUExecutionInterval(start=1, end=2)],
                            )
                        },
                    ),
                }
            elif self._step_index == 2:
                self.state.hard_schedule.jobs = {
                    (0, 3): SimpleNamespace(
                        job=SimpleNamespace(task_id=0, job_id=3),
                        node_schedules={
                            0: HardNodeScheduleEntry(
                                node_id=0,
                                cpu_intervals=[CPUExecutionInterval(start=2, end=3)],
                            )
                        },
                    ),
                }
            result = RuntimeStepResult(
                time=self._step_index,
                next_time=self._step_index + 1,
                hard_renew_fired=self._step_index in {1, 2},
                soft_cpu_actions=(
                    SimpleNamespace(
                        cpu_id=0,
                        ready_entry=SoftCPUReadyEntry(
                            node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
                            remaining_time=2,
                        ),
                    ),
                ) if self._step_index == 0 else (),
                soft_fpga_batch=None,
                submitted_fpga_batch=None,
                execution_snapshot=snapshot,
            )
            self._step_index += 1
            self.state.time = self._step_index
            return result

    def fake_build_task_set(seed: int, platform) -> _FakeFullRuntimeTaskSet:
        del seed, platform
        return _FakeFullRuntimeTaskSet()

    def fake_run_rta_for_attempt(*, attempt_dir: Path, task_set: _FakeFullRuntimeTaskSet):
        del task_set
        (attempt_dir / "hard_rta_report.txt").write_text("rta", encoding="utf-8")
        return HardRTAResult(
            task_results={
                0: TaskRTAResult(
                    task_id=0,
                    deadline=10,
                    path_results={},
                    worst_response_time=1.0,
                    schedulable=True,
                    delta_base={0: 1.0},
                )
            },
            schedulable=True,
        )

    def fake_write_runtime_initial_report(**kwargs) -> None:
        kwargs["output_path"].write_text("[MIXED RUNTIME INITIALIZATION COMPLETE]\n", encoding="utf-8")

    monkeypatch.setattr(inspect_full_runtime, "build_task_set", fake_build_task_set)
    monkeypatch.setattr(inspect_full_runtime, "run_rta_for_attempt", fake_run_rta_for_attempt)
    monkeypatch.setattr(inspect_full_runtime, "write_runtime_initial_report", fake_write_runtime_initial_report)
    monkeypatch.setattr(inspect_full_runtime, "RuntimeSimulator", _FakeSimulator)

    inspect_full_runtime.main()

    experiment_dir = tmp_path / "experiment_1"
    summary_text = (experiment_dir / "summary.txt").read_text(encoding="utf-8")
    runtime_record_text = (experiment_dir / "attempt_1" / "runtime_record.txt").read_text(encoding="utf-8")

    assert "success=true" in summary_text
    assert "completed_hard_job_count=2" in summary_text
    assert "runtime_timeline=attempt_1/runtime_execution_timeline.png" in summary_text
    assert "[SOFT DECISION]" in runtime_record_text
    assert "[RESOURCE EXECUTION FOR [0,1)]" in runtime_record_text
    assert (experiment_dir / "attempt_1" / "runtime_execution_timeline.png").exists()
    assert (experiment_dir / "attempt_1" / "renewed_hard_schedule.png").exists()


def test_inspect_experiment_full_runtime_stops_after_target_completed_hard_jobs(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """Verify experiment full-runtime inspection stops after the configured hard-job target."""

    monkeypatch.setattr(inspect_experiment_full_runtime, "RESULTS_ROOT", tmp_path)
    monkeypatch.setattr(inspect_experiment_full_runtime, "MAX_TASK_SET_ATTEMPTS", 1)
    monkeypatch.setattr(inspect_experiment_full_runtime, "MAX_RUNTIME_STEPS", 5)
    monkeypatch.setattr(inspect_experiment_full_runtime, "TARGET_COMPLETED_HARD_JOBS", 3)

    class _FakeExperimentRuntimeTaskSet(_FakeMixedTaskSet):
        def __init__(self) -> None:
            self.tasks = [
                SimpleNamespace(
                    task_id=0,
                    deadline=10,
                    nodes={
                        0: Node(
                            task_id=0,
                            node_id=0,
                            node_type=NodeType.CPU,
                            execution_time=1,
                            mapped_resource=0,
                        )
                    },
                ),
                SimpleNamespace(
                    task_id=1,
                    deadline=None,
                    nodes={},
                    cpu_nodes=lambda: [SimpleNamespace(node_id=0)],
                    fpga_nodes=lambda: [SimpleNamespace(node_id=1)],
                ),
            ]

        def hard_tasks(self):
            return [self.tasks[0]]

        def soft_tasks(self):
            return [self.tasks[1]]

    class _FakeExperimentWorkload:
        def __init__(self) -> None:
            self.task_set = _FakeExperimentRuntimeTaskSet()
            self.metadata = SimpleNamespace(seed=123)

    class _FakeSimulator:
        def __init__(self, *, hard_tasks, soft_tasks, platform, hard_rta_result, policy):
            del hard_tasks, soft_tasks, hard_rta_result, policy
            self.platform = platform
            hard_schedule = _FakeHardSchedule()
            hard_schedule.jobs = {
                (0, 1): SimpleNamespace(
                    job=SimpleNamespace(task_id=0, job_id=1),
                    node_schedules={
                        0: HardNodeScheduleEntry(
                            node_id=0,
                            cpu_intervals=[CPUExecutionInterval(start=0, end=1)],
                        )
                    },
                ),
            }
            self.state = RuntimeState(
                time=0,
                hard_schedule=hard_schedule,
                soft_fpga_schedule=SoftFPGASchedule(),
                active_soft_jobs={
                    1: {
                        1: ActiveSoftJob(
                            task_id=1,
                            job_id=1,
                            release_time=0,
                            remaining_pred_count={0: 0, 1: 0},
                        )
                    }
                },
                next_soft_job_ids={1: 2},
                soft_cpu_ready_queues={
                    (1, 0): [
                        SoftCPUReadyEntry(
                            node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
                            remaining_time=2,
                        )
                    ]
                },
                soft_fpga_ready_queues={(1, 1): []},
                resource_executions={0: None, 1: None, 2: None, 3: None, 100: None, 101: None, 999: None},
                rec_execution=None,
                rp_state={100: None, 101: None},
                latest_valid_release_times={1: None},
            )
            self._step_index = 0

        def initialize(self):
            return self.state

        def step(self):
            snapshot = RuntimeExecutionSnapshot(
                start=self._step_index,
                end=self._step_index + 1,
                resource_executions={
                    0: SoftCPUReadyEntry(
                        node=SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),
                        remaining_time=2,
                    ),
                    1: None,
                    2: None,
                    3: None,
                    100: None,
                    101: None,
                    999: None,
                },
                rec_execution=None,
                active_batches={},
            )
            self.state.hard_schedule.jobs = {
                (0, self._step_index + 2): SimpleNamespace(
                    job=SimpleNamespace(task_id=0, job_id=self._step_index + 2),
                    node_schedules={
                        0: HardNodeScheduleEntry(
                            node_id=0,
                            cpu_intervals=[CPUExecutionInterval(start=self._step_index + 1, end=self._step_index + 2)],
                        )
                    },
                ),
            }
            result = RuntimeStepResult(
                time=self._step_index,
                next_time=self._step_index + 1,
                hard_renew_fired=True,
                soft_cpu_actions=(),
                soft_fpga_batch=None,
                submitted_fpga_batch=None,
                execution_snapshot=snapshot,
            )
            self._step_index += 1
            self.state.time = self._step_index
            return result

    def fake_build_workload(seed: int, platform):
        del seed, platform
        return _FakeExperimentWorkload()

    def fake_write_workload_report(output_path: Path, workload, platform) -> None:
        del workload, platform
        output_path.write_text("[CONFIG]\nseed=123\n", encoding="utf-8")

    def fake_run_rta_for_attempt(*, attempt_dir: Path, task_set):
        del task_set
        (attempt_dir / "hard_rta_report.txt").write_text("rta", encoding="utf-8")
        return HardRTAResult(
            task_results={
                0: TaskRTAResult(
                    task_id=0,
                    deadline=10,
                    path_results={},
                    worst_response_time=1.0,
                    schedulable=True,
                    delta_base={0: 1.0},
                )
            },
            schedulable=True,
        )

    def fake_write_runtime_initial_report(**kwargs) -> None:
        kwargs["output_path"].write_text("[MIXED RUNTIME INITIALIZATION COMPLETE]\n", encoding="utf-8")

    monkeypatch.setattr(inspect_experiment_full_runtime, "build_workload", fake_build_workload)
    monkeypatch.setattr(inspect_experiment_full_runtime, "_write_workload_report", fake_write_workload_report)
    monkeypatch.setattr(inspect_experiment_full_runtime, "run_rta_for_attempt", fake_run_rta_for_attempt)
    monkeypatch.setattr(inspect_experiment_full_runtime, "write_runtime_initial_report", fake_write_runtime_initial_report)
    monkeypatch.setattr(inspect_experiment_full_runtime, "RuntimeSimulator", _FakeSimulator)

    inspect_experiment_full_runtime.main()

    experiment_dir = tmp_path / "experiment_1"
    summary_text = (experiment_dir / "summary.txt").read_text(encoding="utf-8")
    runtime_record_text = (experiment_dir / "attempt_1" / "runtime_record.txt").read_text(encoding="utf-8")

    assert "success=true" in summary_text
    assert "target_completed_hard_jobs=3" in summary_text
    assert "completed_hard_job_count=3" in summary_text
    assert "runtime_until_target_hard_job_completions=3" in summary_text
    assert "workload_report=attempt_1/workload_report.txt" in summary_text
    assert "[SOFT DECISION]" in runtime_record_text
    assert "[RESOURCE EXECUTION FOR [0,1)]" in runtime_record_text
    assert (experiment_dir / "attempt_1" / "runtime_execution_timeline.png").exists()
    assert (experiment_dir / "attempt_1" / "renewed_hard_schedule.png").exists()
