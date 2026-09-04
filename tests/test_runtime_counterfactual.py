from types import SimpleNamespace

import src.runtime_debug as runtime_debug
from src.admission import SoftFPGAAdmissionCandidateDiagnostic
from src.model import Criticality, Node, NodeType, Task
from src.platform import Platform, Resource, ResourceType
from src.policy import SoftSchedulingPolicy
from src.runtime import HardPathSlackFailureDiagnostics, HardPathSlackReplanError, RuntimeState
from src.soft_schedule import SoftFPGABatchCandidate, SoftNodeInstanceRef


def _platform() -> Platform:
    return Platform(
        cpus={0: Resource(resource_id=0, resource_type=ResourceType.CPU)},
        rps={100: Resource(resource_id=100, resource_type=ResourceType.FPGA_RP)},
        rec=Resource(resource_id=999, resource_type=ResourceType.REC),
        initial_rp_state={100: None},
    )


def _policy() -> SoftSchedulingPolicy:
    return SoftSchedulingPolicy(1.0, 1.0, 0.5, 0.5, 0.25, 0.25)


def test_counterfactual_result_keeps_delta_identity(monkeypatch) -> None:
    runtime_state = RuntimeState(time=10)
    hard_task = Task(
        task_id=0,
        criticality=Criticality.HARD,
        period=20,
        deadline=10,
        phase=0,
        priority=0,
        nodes={0: Node(task_id=0, node_id=0, node_type=NodeType.CPU, execution_time=1, mapped_resource=0)},
    )
    hard_task.build_static_analysis()
    soft_task = Task(
        task_id=1,
        criticality=Criticality.SOFT,
        period=20,
        deadline=None,
        phase=0,
        priority=None,
        max_active_jobs=5,
        nodes={0: Node(task_id=1, node_id=0, node_type=NodeType.FPGA, execution_time=1, reconfiguration_time=1, mapped_resource=100, bitstream="bs")},
    )
    candidate = SoftFPGABatchCandidate(
        task_id=1,
        node_id=0,
        target_rp_id=100,
        requires_reconfiguration=True,
        instances=(SoftNodeInstanceRef(task_id=1, job_id=1, node_id=0),),
    )

    monkeypatch.setattr(
        runtime_debug,
        "collect_predicted_hard_path_finish_times",
        lambda *, runtime_state, hard_tasks: {
            (0, 1, 0): 100
            if runtime_state.time == 10
            else 103
            if runtime_state.time == 11
            else 111
        },
    )
    monkeypatch.setattr(
        runtime_debug,
        "_debug_replan_hard_schedule_without_slack_update",
        lambda *, runtime_state, hard_task_by_id, platform: setattr(
            runtime_state,
            "time",
            11 if runtime_state.time == 10 else runtime_state.time,
        ),
    )
    monkeypatch.setattr(
        runtime_debug,
        "_debug_apply_soft_fpga_batch_without_hard_slack_update",
        lambda *, runtime_state, candidate, hard_task_by_id, soft_task_by_id, platform: setattr(runtime_state, "time", 12) or SimpleNamespace(),
    )
    monkeypatch.setattr(
        runtime_debug,
        "_commit_soft_fpga_batch_and_replan_hard_schedule",
        lambda **kwargs: (_ for _ in ()).throw(
            HardPathSlackReplanError(
                "boom",
                diagnostics=HardPathSlackFailureDiagnostics(
                    current_time=10,
                    hard_task_id=0,
                    hard_job_id=1,
                    path_id=0,
                    old_finish=100,
                    new_finish=111,
                    measured_delay=11,
                    old_slack=5.0,
                    hard_job_release_time=0,
                    hard_job_absolute_deadline=10,
                    soft_task_id=1,
                    soft_node_id=0,
                    soft_batch_size=1,
                    target_rp_id=100,
                    requires_reconfiguration=True,
                    configuration_time=1,
                    execution_time=1,
                    occupancy_time=2,
                    candidate_config_start=10,
                    candidate_config_end=11,
                    candidate_execution_end=12,
                ),
            )
        ),
    )
    monkeypatch.setattr(
        runtime_debug,
        "analyze_soft_fpga_batch_candidate_admission",
        lambda **kwargs: SoftFPGAAdmissionCandidateDiagnostic(
            current_time=10,
            soft_task_id=1,
            soft_node_id=0,
            batch_size=1,
            target_rp_id=100,
            requires_reconfiguration=True,
            configuration_time=1,
            execution_time=1,
            occupancy_time=2,
            target_rp_earliest_hard_config_start=20.0,
            predicted_rec_delay=2.0,
            predicted_rp_delay=6.0,
            min_rec_effective_slack=10.0,
            min_rp_effective_slack=10.0,
            rec_check_passed=True,
            rp_check_passed=True,
            affected_paths=(),
        ),
    )
    monkeypatch.setattr(
        runtime_debug,
        "render_hard_schedule_text",
        lambda runtime_state: f"time={runtime_state.time}\n",
    )

    result = runtime_debug.run_soft_batch_counterfactual_validation(
        runtime_state=runtime_state,
        candidate=candidate,
        hard_tasks={0: hard_task},
        soft_tasks={1: soft_task},
        platform=_platform(),
        policy=_policy(),
    )
    comparison = result.path_comparisons[0]
    assert comparison.replan_only_delta == 3
    assert comparison.soft_only_delta == 8
    assert comparison.total_delta == 11
    assert comparison.total_delta == comparison.replan_only_delta + comparison.soft_only_delta
    assert result.original_failure_reproduced is True
