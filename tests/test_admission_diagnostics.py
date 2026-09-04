from collections import deque

from src.admission import (
    SoftFPGAAdmissionCandidateDiagnostic,
    analyze_soft_fpga_batch_candidate_admission,
    generate_safe_soft_fpga_batch_candidates,
)
from src.hard_schedule import FPGAExecutionInterval, HardJobSchedule, HardNodeScheduleEntry, HardSchedule
from src.model import Criticality, Job, Node, NodeType, Task
from src.platform import Platform, Resource, ResourceType
from src.runtime_state import ActiveSoftJob, RuntimeState
from src.soft_schedule import SoftNodeInstanceRef


def _platform() -> Platform:
    return Platform(
        cpus={0: Resource(resource_id=0, resource_type=ResourceType.CPU)},
        rps={
            100: Resource(resource_id=100, resource_type=ResourceType.FPGA_RP),
            101: Resource(resource_id=101, resource_type=ResourceType.FPGA_RP),
        },
        rec=Resource(resource_id=999, resource_type=ResourceType.REC),
        initial_rp_state={100: None, 101: None},
    )


def _hard_task() -> tuple[Task, Job, HardSchedule]:
    node = Node(
        task_id=0,
        node_id=0,
        node_type=NodeType.FPGA,
        execution_time=5,
        reconfiguration_time=2,
        mapped_resource=100,
        bitstream="hard_bs",
    )
    task = Task(
        task_id=0,
        criticality=Criticality.HARD,
        period=50,
        deadline=30,
        phase=0,
        priority=0,
        nodes={0: node},
    )
    task.build_static_analysis()
    job = Job.from_task(task=task, job_id=1, release_time=5, path_slack_template={0: 8.0})
    schedule = HardSchedule(
        jobs={
            (0, 1): HardJobSchedule(
                job=job,
                node_schedules={
                    0: HardNodeScheduleEntry(
                        node_id=0,
                        fpga_interval=FPGAExecutionInterval(
                            config_start=10,
                            config_end=12,
                            execution_end=17,
                        ),
                    )
                },
            )
        }
    )
    return task, job, schedule


def _soft_task() -> Task:
    node = Node(
        task_id=1,
        node_id=0,
        node_type=NodeType.FPGA,
        execution_time=4,
        reconfiguration_time=3,
        mapped_resource=100,
        bitstream="soft_bs",
    )
    return Task(
        task_id=1,
        criticality=Criticality.SOFT,
        period=20,
        deadline=None,
        phase=0,
        priority=None,
        max_active_jobs=5,
        nodes={0: node},
    )


def test_admission_diagnostic_matches_formal_candidate_pass_and_is_pure() -> None:
    platform = _platform()
    hard_task, _job, hard_schedule = _hard_task()
    soft_task = _soft_task()
    runtime_state = RuntimeState(
        time=0,
        hard_schedule=hard_schedule,
        active_soft_jobs={1: {1: ActiveSoftJob(task_id=1, job_id=1, release_time=0, remaining_pred_count={0: 0})}},
        next_soft_job_ids={1: 2},
        soft_cpu_ready_queues={},
        soft_fpga_ready_queues={(1, 0): deque([SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0)])},
        resource_executions={0: None, 100: None, 101: None, 999: None},
        rec_execution=None,
        rp_state={100: None, 101: None},
        latest_valid_release_times={1: None},
    )
    candidates = generate_safe_soft_fpga_batch_candidates(
        runtime_state=runtime_state,
        hard_tasks={0: hard_task},
        soft_tasks={1: soft_task},
        platform=platform,
    )
    assert len(candidates) == 1
    diagnostic = analyze_soft_fpga_batch_candidate_admission(
        candidate=candidates[0],
        runtime_state=runtime_state,
        hard_tasks={0: hard_task},
        soft_tasks={1: soft_task},
        platform=platform,
    )
    assert isinstance(diagnostic, SoftFPGAAdmissionCandidateDiagnostic)
    assert diagnostic.rec_check_passed is True
    assert diagnostic.rp_check_passed is True
    assert len(diagnostic.affected_paths) == 1
    path = diagnostic.affected_paths[0]
    assert path.affected_by_rec is False
    assert path.affected_by_target_rp is True
    assert path.unreleased_margin == 5.0
    assert path.effective_path_slack == 13.0
    assert runtime_state.time == 0
    assert len(runtime_state.soft_fpga_ready_queues[(1, 0)]) == 1
