"""Extract one paper-ready running example from the current simulation code.

This script reuses the formal Experiment 2 workload generator, offline hard RTA,
and runtime soft-FPGA admission logic without changing any algorithm or
experiment parameter. It searches seeds starting from ``requested_seed`` until it
finds one workload that provides:

1. one representative hard path with a non-trivial path-level response-time bound;
2. one non-trivial soft FPGA admission decision observed during a real runtime
   simulation of the same task set.

The output includes both verbose debug information and a compact paper-style
summary suitable for building a tiny running example in the manuscript.
"""

from __future__ import annotations

import copy
import math
import sys
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.admission import (
    analyze_soft_fpga_batch_candidate_admission,
    generate_soft_cpu_action_candidates,
)
from src.baselines import SchedulingMethod, get_soft_fpga_candidate_provider
from src.experiments import experiment2
from src.hard_rta import HardRTAResult, PathAnalysisResult, TaskRTAResult, analyze_hard_task_set
from src.model import NodeType, PathId, Task
from src.policy import select_soft_schedule_actions
from src.runtime import RuntimeSimulator, _select_and_commit_soft_schedule_stage
from src.soft_schedule import SoftFPGABatchCandidate
from src.workload import ExperimentWorkload, generate_experiment_mixed_task_set


REQUESTED_SEED = 123
MAX_SEED_SEARCH = 200
SOFT_LOAD_INDEX = experiment2.SENSITIVITY_SOFT_LOAD_INDEX


@dataclass(slots=True, frozen=True)
class PathExample:
    task: Task
    task_result: TaskRTAResult
    path_result: PathAnalysisResult


@dataclass(slots=True, frozen=True)
class AdmissionExample:
    time: int
    candidate: SoftFPGABatchCandidate
    diagnostic: object


@dataclass(slots=True, frozen=True)
class RunningExampleBundle:
    requested_seed: int
    chosen_seed: int
    search_reason: str
    workload: ExperimentWorkload
    hard_rta_result: HardRTAResult
    path_example: PathExample
    admission_example: AdmissionExample


def _fmt(value: float) -> str:
    if math.isinf(value):
        return "inf"
    return f"{value:.6f}"


def _node_type_label(node_type: NodeType) -> str:
    return "CPU" if node_type is NodeType.CPU else "FPGA"


def _build_workload(seed: int) -> tuple[ExperimentWorkload, HardRTAResult]:
    platform = experiment2._build_platform()
    config = experiment2._build_config(
        soft_load_range=experiment2.SOFT_LOAD_RANGES[SOFT_LOAD_INDEX - 1],
        seed=seed,
    )
    workload = generate_experiment_mixed_task_set(
        config=config,
        platform=platform,
        hard_priority_generate=None,
    )
    hard_rta_result = analyze_hard_task_set(workload.task_set.hard_tasks())
    return workload, hard_rta_result


def _path_score(task: Task, path_result: PathAnalysisResult) -> tuple[int, int, float, float]:
    node_types = [task.nodes[node_id].node_type for node_id in path_result.path]
    mixed_cpu_fpga = int(NodeType.CPU in node_types and NodeType.FPGA in node_types)
    blocking_total = (
        path_result.hp_rec_blocking
        + path_result.self_rec_blocking
        + path_result.lp_blocking
    )
    has_self_or_blocking = int(path_result.self_interference > 0.0 or blocking_total > 0.0)
    nontrivial = int(
        any(
            value > 0.0
            for value in (
                path_result.hp_interference,
                path_result.self_interference,
                path_result.hp_rec_blocking,
                path_result.self_rec_blocking,
                path_result.lp_blocking,
            )
        )
    )
    interaction_total = (
        path_result.hp_interference
        + path_result.self_interference
        + blocking_total
    )
    return (
        has_self_or_blocking,
        mixed_cpu_fpga,
        nontrivial,
        interaction_total,
        path_result.path_length,
    )


def _choose_path_example(
    workload: ExperimentWorkload,
    hard_rta_result: HardRTAResult,
) -> PathExample | None:
    best: PathExample | None = None
    best_score: tuple[int, int, float, float] | None = None
    for task in workload.task_set.hard_tasks():
        task_result = hard_rta_result.task_results[task.task_id]
        for path_id, path_result in sorted(task_result.path_results.items()):
            score = _path_score(task, path_result)
            if best_score is None or score > best_score:
                best = PathExample(task=task, task_result=task_result, path_result=path_result)
                best_score = score
    if best is None:
        return None
    if best_score is None:
        return None
    if best_score[0] == 0 and best_score[1] == 0:
        return None
    return best


def _find_admission_example(
    workload: ExperimentWorkload,
    hard_rta_result: HardRTAResult,
) -> AdmissionExample | None:
    platform = experiment2._build_platform()
    policy = experiment2.build_default_experiment1_policy()
    simulator = RuntimeSimulator(
        hard_tasks=[copy.deepcopy(task) for task in workload.task_set.hard_tasks()],
        soft_tasks=[copy.deepcopy(task) for task in workload.task_set.soft_tasks()],
        platform=platform,
        hard_rta_result=hard_rta_result,
        policy=policy,
        scheduling_method=SchedulingMethod.PROPOSED,
    )
    simulator.initialize()
    horizon = experiment2._compute_simulation_horizon(workload.task_set)

    soft_fpga_candidate_provider = get_soft_fpga_candidate_provider(SchedulingMethod.PROPOSED)

    while simulator.state is not None and simulator.state.time < horizon:
        simulator.advance_schedule_stage()
        simulator.renew_hard_jobs_stage()
        simulator.soft_job_arrival_stage()

        fpga_candidates = soft_fpga_candidate_provider(
            runtime_state=simulator.state,
            hard_tasks=simulator.hard_task_by_id,
            soft_tasks=simulator.soft_task_by_id,
            platform=simulator.platform,
        )
        cpu_candidates = generate_soft_cpu_action_candidates(
            runtime_state=simulator.state,
            soft_tasks=simulator.soft_task_by_id,
            platform=simulator.platform,
        )
        decision = select_soft_schedule_actions(
            runtime_state=simulator.state,
            soft_tasks=simulator.soft_task_by_id,
            cpu_candidates=cpu_candidates,
            fpga_candidates=fpga_candidates,
            policy=policy,
            scheduling_method=SchedulingMethod.PROPOSED,
        )

        selected = decision.fpga_batch
        if selected is not None:
            diagnostic = analyze_soft_fpga_batch_candidate_admission(
                candidate=selected,
                runtime_state=simulator.state,
                hard_tasks=simulator.hard_task_by_id,
                soft_tasks=simulator.soft_task_by_id,
                platform=simulator.platform,
            )
            nontrivial = (
                diagnostic.predicted_rec_delay > 0.0
                or diagnostic.predicted_rp_delay > 0.0
            )
            admitted = diagnostic.rec_check_passed and diagnostic.rp_check_passed
            if nontrivial and admitted:
                probe = copy.deepcopy(simulator)
                probe_result = _select_and_commit_soft_schedule_stage(
                    runtime_state=probe.state,
                    hard_tasks=probe.hard_tasks,
                    soft_tasks=probe.soft_tasks,
                    platform=probe.platform,
                    policy=probe.policy,
                    scheduling_method=probe.scheduling_method,
                    path_slack_update_history=probe.path_slack_update_history,
                    hard_safety_validation_mode=probe.hard_safety_validation_mode,
                    charge_ledger=probe.hard_job_soft_delay_charge_ledger,
                )
                if probe_result.submitted_batch is None:
                    raise RuntimeError("Selected non-trivial admitted batch did not commit in probe run.")
                return AdmissionExample(
                    time=simulator.state.time,
                    candidate=selected,
                    diagnostic=diagnostic,
                )

        _select_and_commit_soft_schedule_stage(
            runtime_state=simulator.state,
            hard_tasks=simulator.hard_tasks,
            soft_tasks=simulator.soft_tasks,
            platform=simulator.platform,
            policy=simulator.policy,
            scheduling_method=simulator.scheduling_method,
            path_slack_update_history=simulator.path_slack_update_history,
            hard_safety_validation_mode=simulator.hard_safety_validation_mode,
            charge_ledger=simulator.hard_job_soft_delay_charge_ledger,
        )
        simulator.soft_cpu_progress_stage()

    return None


def _search_running_example(requested_seed: int) -> RunningExampleBundle:
    reasons: list[str] = []
    for offset in range(MAX_SEED_SEARCH):
        seed = requested_seed + offset
        workload, hard_rta_result = _build_workload(seed)
        if not hard_rta_result.schedulable:
            reasons.append(f"seed={seed}: offline hard RTA unschedulable")
            continue

        path_example = _choose_path_example(workload, hard_rta_result)
        if path_example is None:
            reasons.append(f"seed={seed}: no representative hard path with mixed/non-trivial structure")
            continue

        admission_example = _find_admission_example(workload, hard_rta_result)
        if admission_example is None:
            reasons.append(f"seed={seed}: no non-trivial ADMITTED soft FPGA decision found within horizon")
            continue

        search_reason = (
            "requested seed already contains both examples"
            if seed == requested_seed
            else "requested seed lacked a usable path or non-trivial admitted FPGA decision; searched forward by seed"
        )
        return RunningExampleBundle(
            requested_seed=requested_seed,
            chosen_seed=seed,
            search_reason=search_reason,
            workload=workload,
            hard_rta_result=hard_rta_result,
            path_example=path_example,
            admission_example=admission_example,
        )

    raise RuntimeError(
        "Failed to find a running example bundle. Search trace:\n- " + "\n- ".join(reasons)
    )


def _print_path_debug(path_example: PathExample) -> None:
    task = path_example.task
    path_result = path_example.path_result
    blocking_total = (
        path_result.hp_rec_blocking
        + path_result.self_rec_blocking
        + path_result.lp_blocking
    )
    recomputed_response = (
        path_result.path_length
        + path_result.hp_interference
        + path_result.self_interference
        + blocking_total
    )
    recomputed_delta = float(task.deadline) - path_result.response_time

    print("[Path-level RTA Debug]")
    print(f"task_id={task.task_id}")
    print(f"path_id={path_result.path_id}")
    print(f"path_nodes={list(path_result.path)}")
    print(f"deadline_D={task.deadline}")
    print(f"period_T={task.period}")
    print(f"hard_priority={task.priority}")
    print("path_node_details:")
    for node_id in path_result.path:
        node = task.nodes[node_id]
        print(
            "  "
            f"node_id={node_id} "
            f"type={_node_type_label(node.node_type)} "
            f"mapped_resource={node.mapped_resource} "
            f"execution_time={node.execution_time} "
            f"reconfiguration_time={node.reconfiguration_time} "
            f"c(v)={_fmt(node.node_work())}"
        )
    print(f"len_i(p)={_fmt(path_result.path_length)}")
    print(f"I_i^H(p,D_i^H)={_fmt(path_result.hp_interference)}")
    print(f"I_i^self(p)={_fmt(path_result.self_interference)}")
    print(f"B_i^H(p,D_i^H)={_fmt(path_result.hp_rec_blocking)}")
    print(f"B_i^self(p)={_fmt(path_result.self_rec_blocking)}")
    print(f"B_i^L(p,D_i^H)={_fmt(path_result.lp_blocking)}")
    print(f"B_i(p,D_i^H)={_fmt(blocking_total)}")
    print(f"Rhat_i^H(p)={_fmt(path_result.response_time)}")
    print(f"Delta_i^base(p)={_fmt(path_result.slack)}")
    print(f"recomputed_Rhat={_fmt(recomputed_response)}")
    print(f"recomputed_Delta={_fmt(recomputed_delta)}")
    if not math.isclose(recomputed_response, path_result.response_time, rel_tol=0.0, abs_tol=1e-9):
        raise AssertionError("Path response-time decomposition check failed.")
    if not math.isclose(recomputed_delta, path_result.slack, rel_tol=0.0, abs_tol=1e-9):
        raise AssertionError("Path slack decomposition check failed.")
    print("checks: Rhat = len + I_hp + I_self + B  [OK]")
    print("checks: Delta_base = D - Rhat          [OK]")
    print()


def _print_admission_debug(bundle: RunningExampleBundle) -> None:
    diagnostic = bundle.admission_example.diagnostic
    candidate = bundle.admission_example.candidate
    hard_tasks = {task.task_id: task for task in bundle.workload.task_set.hard_tasks()}
    admitted = diagnostic.rec_check_passed and diagnostic.rp_check_passed

    print("[Admission Debug]")
    print(f"t={bundle.admission_example.time}")
    print(f"soft_task_id={candidate.task_id}")
    print(f"soft_node_id={candidate.node_id}")
    print(f"target_RP={candidate.target_rp_id}")
    print(f"batch_instances={[instance.job_id for instance in candidate.instances]}")
    print(f"ell_b={candidate.batch_size}")
    print(f"eta_b={1 if candidate.requires_reconfiguration else 0}")
    print(f"R_b={diagnostic.configuration_time}")
    print(f"C_b={diagnostic.occupancy_time}")
    print(f"d_b^Rec(t)={_fmt(diagnostic.predicted_rec_delay)}")
    print(f"d_b^RP(t)={_fmt(diagnostic.predicted_rp_delay)}")
    print("affected_hard_paths:")
    for entry in diagnostic.affected_paths:
        task = hard_tasks[entry.task_id]
        path_nodes = list(task.path_analysis(entry.path_id).nodes)
        print(
            "  "
            f"hard_task_id={entry.task_id} "
            f"hard_job_id={entry.job_id} "
            f"path_id={entry.path_id} "
            f"path_nodes={path_nodes} "
            f"Delta_i^h(p,t)={_fmt(entry.stored_path_slack)} "
            f"unreleased_margin={_fmt(entry.unreleased_margin)} "
            f"effective_slack={_fmt(entry.effective_path_slack)} "
            f"in_P_b_i^Rec={entry.affected_by_rec} "
            f"in_P_b_i^RP={entry.affected_by_target_rp}"
        )
    print(f"Delta_b^Rec(t)={_fmt(diagnostic.min_rec_effective_slack)}")
    print(f"Delta_b^RP(t)={_fmt(diagnostic.min_rp_effective_slack)}")
    print(
        "check_rec: "
        f"{_fmt(diagnostic.predicted_rec_delay)} <= {_fmt(diagnostic.min_rec_effective_slack)} "
        f"-> {diagnostic.rec_check_passed}"
    )
    print(
        "check_rp:  "
        f"{_fmt(diagnostic.predicted_rp_delay)} <= {_fmt(diagnostic.min_rp_effective_slack)} "
        f"-> {diagnostic.rp_check_passed}"
    )
    print(f"ADMITTED={admitted}")
    print()


def _print_compact_summary(bundle: RunningExampleBundle) -> None:
    path_result = bundle.path_example.path_result
    task = bundle.path_example.task
    diagnostic = bundle.admission_example.diagnostic
    candidate = bundle.admission_example.candidate
    blocking_total = (
        path_result.hp_rec_blocking
        + path_result.self_rec_blocking
        + path_result.lp_blocking
    )

    print("[Path-level RTA Example]")
    print(f"Task {task.task_id}, path {path_result.path_id}, nodes={list(path_result.path)}")
    print(f"len = {_fmt(path_result.path_length)}")
    print(f"I_hp = {_fmt(path_result.hp_interference)}")
    print(f"I_self = {_fmt(path_result.self_interference)}")
    print(f"B = {_fmt(blocking_total)}")
    print(f"Rhat = {_fmt(path_result.response_time)}")
    print(f"D = {task.deadline}")
    print(f"Delta_base = {_fmt(path_result.slack)}")
    print()

    print("[Admission Example]")
    print(
        f"t = {bundle.admission_example.time}, "
        f"batch = (task {candidate.task_id}, node {candidate.node_id}, RP {candidate.target_rp_id}, "
        f"ell={candidate.batch_size}, eta={1 if candidate.requires_reconfiguration else 0})"
    )
    print(f"dRec = {_fmt(diagnostic.predicted_rec_delay)}")
    print(f"DeltaRec = {_fmt(diagnostic.min_rec_effective_slack)}")
    print(f"dRP = {_fmt(diagnostic.predicted_rp_delay)}")
    print(f"DeltaRP = {_fmt(diagnostic.min_rp_effective_slack)}")
    print(f"decision = {'ADMITTED' if diagnostic.rec_check_passed and diagnostic.rp_check_passed else 'REJECTED'}")
    print()


def _print_metadata(bundle: RunningExampleBundle) -> None:
    print("[Search Metadata]")
    print(f"requested_seed={bundle.requested_seed}")
    print(f"chosen_seed={bundle.chosen_seed}")
    print(f"search_reason={bundle.search_reason}")
    print(f"soft_load_index={SOFT_LOAD_INDEX}")
    print(f"soft_load_range={experiment2.SOFT_LOAD_RANGES[SOFT_LOAD_INDEX - 1]}")
    print(
        f"hard_task_count={len(bundle.workload.task_set.hard_tasks())} "
        f"soft_task_count={len(bundle.workload.task_set.soft_tasks())}"
    )
    print()


def _print_paper_draft(bundle: RunningExampleBundle) -> None:
    path_result = bundle.path_example.path_result
    task = bundle.path_example.task
    diagnostic = bundle.admission_example.diagnostic
    candidate = bundle.admission_example.candidate
    print("[English Draft]")
    print(
        f"For a concrete running example, consider the schedulable workload generated with seed "
        f"{bundle.chosen_seed}. For hard task {task.task_id}, path {path_result.path_id} = "
        f"{list(path_result.path)} has path length {_fmt(path_result.path_length)}, higher-priority "
        f"interference {_fmt(path_result.hp_interference)}, self-interference "
        f"{_fmt(path_result.self_interference)}, and total blocking "
        f"{_fmt(path_result.hp_rec_blocking + path_result.self_rec_blocking + path_result.lp_blocking)}, "
        f"which gives the response-time bound Rhat = {_fmt(path_result.response_time)} under deadline "
        f"D = {task.deadline} and base slack Delta_base = {_fmt(path_result.slack)}."
    )
    print(
        f"During the runtime simulation of the same task set, at time t = {bundle.admission_example.time}, "
        f"the policy selects a soft FPGA batch from task {candidate.task_id}, node {candidate.node_id}, "
        f"mapped to RP {candidate.target_rp_id}, with eta_b = {1 if candidate.requires_reconfiguration else 0} "
        f"and ell_b = {candidate.batch_size}. The corresponding admission delays are "
        f"d_b^Rec(t) = {_fmt(diagnostic.predicted_rec_delay)} and d_b^RP(t) = "
        f"{_fmt(diagnostic.predicted_rp_delay)}, while the available safety margins are "
        f"Delta_b^Rec(t) = {_fmt(diagnostic.min_rec_effective_slack)} and "
        f"Delta_b^RP(t) = {_fmt(diagnostic.min_rp_effective_slack)}."
    )
    print(
        f"Since both inequalities d_b^Rec(t) <= Delta_b^Rec(t) and d_b^RP(t) <= Delta_b^RP(t) hold, "
        f"the batch is admitted. This example illustrates how the offline path-level bound is turned into "
        f"online residual slack and then queried directly by the soft-FPGA admission test."
    )
    print()


def main() -> None:
    bundle = _search_running_example(REQUESTED_SEED)
    _print_metadata(bundle)
    _print_path_debug(bundle.path_example)
    _print_admission_debug(bundle)
    _print_compact_summary(bundle)
    _print_paper_draft(bundle)


if __name__ == "__main__":
    main()
