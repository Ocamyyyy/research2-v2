from collections import deque

from src.admission import (
    generate_no_batch_safe_soft_fpga_batch_candidates,
    generate_safe_soft_fpga_batch_candidates,
    generate_static_window_soft_fpga_batch_candidates,
)
from src.baselines import SchedulingMethod, get_soft_fpga_candidate_provider, method_uses_hard_replanning
from src.hard_schedule import FPGAExecutionInterval, HardJobSchedule, HardNodeScheduleEntry, HardSchedule
from src.model import Criticality, Job, Node, NodeType, Task
from src.platform import Platform, Resource, ResourceType
from src.runtime_state import RuntimeState
from src.soft_schedule import SoftNodeInstanceRef


def _platform() -> Platform:
    return Platform(
        cpus={0: Resource(resource_id=0, resource_type=ResourceType.CPU)},
        rps={100: Resource(resource_id=100, resource_type=ResourceType.FPGA_RP)},
        rec=Resource(resource_id=999, resource_type=ResourceType.REC),
        initial_rp_state={100: None},
    )


def _soft_task(*, bitstream: str = "soft_bs", reconfiguration_time: int = 3, execution_time: int = 4) -> Task:
    node0 = Node(task_id=1, node_id=0, node_type=NodeType.FPGA, execution_time=execution_time)
    node1 = Node(
        task_id=1,
        node_id=1,
        node_type=NodeType.FPGA,
        execution_time=execution_time,
        reconfiguration_time=reconfiguration_time,
        bitstream=bitstream,
        mapped_resource=100,
    )
    node0.successors.add(1)
    node1.predecessors.add(0)
    return Task(
        task_id=1,
        criticality=Criticality.SOFT,
        period=20,
        deadline=None,
        phase=0,
        priority=None,
        max_active_jobs=5,
        nodes={0: node0, 1: node1},
    )


def _hard_task(
    *,
    config_start: int,
    config_end: int,
    execution_end: int,
    bitstream: str = "hard_bs",
) -> Task:
    node = Node(
        task_id=0,
        node_id=0,
        node_type=NodeType.FPGA,
        execution_time=execution_end - config_end,
        reconfiguration_time=config_end - config_start,
        bitstream=bitstream,
        mapped_resource=100,
    )
    task = Task(
        task_id=0,
        criticality=Criticality.HARD,
        period=50,
        deadline=40,
        phase=0,
        priority=0,
        nodes={0: node},
    )
    task.build_static_analysis()
    job = Job.from_task(task=task, job_id=1, release_time=0, path_slack_template={0: 10.0})
    return task, HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(
                job=job,
                node_schedules={
                    0: HardNodeScheduleEntry(
                        node_id=0,
                        fpga_interval=FPGAExecutionInterval(
                            config_start=config_start,
                            config_end=config_end,
                            execution_end=execution_end,
                        ),
                    )
                },
            )
        }
    )


def _runtime_state(*, rp_bitstream=None, hard_schedule=None, rec_busy=False) -> RuntimeState:
    return RuntimeState(
        time=0,
        hard_schedule=hard_schedule or HardSchedule(),
        active_soft_jobs={1: {}},
        next_soft_job_ids={1: 2},
        soft_cpu_ready_queues={},
        soft_fpga_ready_queues={(1, 1): deque([SoftNodeInstanceRef(task_id=1, job_id=1, node_id=1)])},
        resource_executions={0: None, 100: None, 999: None},
        rec_execution=("busy" if rec_busy else None),  # type: ignore[arg-type]
        rp_state={100: rp_bitstream},
        latest_valid_release_times={1: None},
    )


def test_baseline_provider_maps_methods() -> None:
    assert get_soft_fpga_candidate_provider(SchedulingMethod.PROPOSED) is generate_safe_soft_fpga_batch_candidates
    assert get_soft_fpga_candidate_provider(SchedulingMethod.NO_BATCH_SAFE) is generate_no_batch_safe_soft_fpga_batch_candidates
    assert get_soft_fpga_candidate_provider(SchedulingMethod.GREEDY_MAX_BATCH) is generate_safe_soft_fpga_batch_candidates
    assert get_soft_fpga_candidate_provider(SchedulingMethod.STATIC_WINDOW) is generate_static_window_soft_fpga_batch_candidates


def test_method_uses_hard_replanning_matches_capability_matrix() -> None:
    assert method_uses_hard_replanning(SchedulingMethod.NO_BATCH_SAFE) is True
    assert method_uses_hard_replanning(SchedulingMethod.GREEDY_MAX_BATCH) is True
    assert method_uses_hard_replanning(SchedulingMethod.PROPOSED) is True
    assert method_uses_hard_replanning(SchedulingMethod.STATIC_WINDOW) is False


def test_static_window_accepts_candidate_inside_empty_window() -> None:
    platform = _platform()
    soft_task = _soft_task()
    runtime_state = _runtime_state(hard_schedule=HardSchedule())
    runtime_state.active_soft_jobs[1][1] = object()  # type: ignore[assignment]
    candidates = generate_static_window_soft_fpga_batch_candidates(
        runtime_state=runtime_state,
        hard_tasks={},
        soft_tasks={1: soft_task},
        platform=platform,
    )
    assert len(candidates) == 1
    assert candidates[0].target_rp_id == 100


def test_no_batch_safe_provider_only_returns_singleton_candidates() -> None:
    platform = _platform()
    soft_task = _soft_task()
    runtime_state = _runtime_state(hard_schedule=HardSchedule())
    runtime_state.soft_fpga_ready_queues[(1, 1)].append(SoftNodeInstanceRef(task_id=1, job_id=2, node_id=1))
    runtime_state.active_soft_jobs[1][1] = object()  # type: ignore[assignment]
    runtime_state.active_soft_jobs[1][2] = object()  # type: ignore[assignment]
    candidates = generate_no_batch_safe_soft_fpga_batch_candidates(
        runtime_state=runtime_state,
        hard_tasks={},
        soft_tasks={1: soft_task},
        platform=platform,
    )
    assert candidates
    assert all(candidate.batch_size == 1 for candidate in candidates)


def test_static_window_rejects_rp_overlap_with_future_hard_interval() -> None:
    platform = _platform()
    hard_task, hard_schedule = _hard_task(config_start=5, config_end=7, execution_end=10)
    soft_task = _soft_task(reconfiguration_time=3, execution_time=4)
    runtime_state = _runtime_state(hard_schedule=hard_schedule)
    runtime_state.active_soft_jobs[1][1] = object()  # type: ignore[assignment]
    candidates = generate_static_window_soft_fpga_batch_candidates(
        runtime_state=runtime_state,
        hard_tasks={0: hard_task},
        soft_tasks={1: soft_task},
        platform=platform,
    )
    assert candidates == []


def test_static_window_rejects_rec_overlap_when_reconfiguration_needed() -> None:
    platform = _platform()
    hard_task, hard_schedule = _hard_task(config_start=1, config_end=4, execution_end=8)
    soft_task = _soft_task(reconfiguration_time=3, execution_time=1)
    runtime_state = _runtime_state(hard_schedule=hard_schedule, rp_bitstream=None)
    runtime_state.active_soft_jobs[1][1] = object()  # type: ignore[assignment]
    candidates = generate_static_window_soft_fpga_batch_candidates(
        runtime_state=runtime_state,
        hard_tasks={0: hard_task},
        soft_tasks={1: soft_task},
        platform=platform,
    )
    assert candidates == []


def test_static_window_bitstream_reuse_only_checks_rp_window() -> None:
    platform = _platform()
    hard_task, hard_schedule = _hard_task(config_start=1, config_end=4, execution_end=8)
    soft_task = _soft_task(bitstream="reuse_bs", reconfiguration_time=3, execution_time=1)
    runtime_state = _runtime_state(hard_schedule=hard_schedule, rp_bitstream="reuse_bs")
    runtime_state.active_soft_jobs[1][1] = object()  # type: ignore[assignment]
    candidates = generate_static_window_soft_fpga_batch_candidates(
        runtime_state=runtime_state,
        hard_tasks={0: hard_task},
        soft_tasks={1: soft_task},
        platform=platform,
    )
    assert len(candidates) == 1
    assert candidates[0].requires_reconfiguration is False


def test_static_window_does_not_require_path_slack() -> None:
    platform = _platform()
    soft_task = _soft_task()
    runtime_state = _runtime_state(hard_schedule=HardSchedule())
    runtime_state.active_soft_jobs[1][1] = object()  # type: ignore[assignment]
    candidates = generate_static_window_soft_fpga_batch_candidates(
        runtime_state=runtime_state,
        hard_tasks={},
        soft_tasks={1: soft_task},
        platform=platform,
    )
    assert len(candidates) == 1
