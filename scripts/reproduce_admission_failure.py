"""Reproduce and diagnose one soft-FPGA admission failure offline."""

from __future__ import annotations

import argparse
import copy
import csv
import json
import sys
from dataclasses import asdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.admission import generate_soft_cpu_action_candidates  # noqa: E402
from src.baselines import SchedulingMethod, get_soft_fpga_candidate_provider  # noqa: E402
from src.experiments.experiment1 import (  # noqa: E402
    HARD_PRIORITY_GENERATE,
    _build_config,
    _build_platform,
    _hash_payload,
    _serialize_workload,
    build_default_experiment1_policy,
)
from src.hard_rta import HardRTAResult, analyze_hard_task_set  # noqa: E402
from src.policy import (  # noqa: E402
    _compute_fpga_occupancy_max,
    _compute_fpga_queue_gain_max,
    _compute_reconfiguration_max,
    _score_fpga_candidate,
    select_soft_schedule_actions,
)
from src.runtime import (  # noqa: E402
    RuntimeSimulator,
    SLACK_TOLERANCE,
    _require_absolute_deadline,
    _require_hard_schedule,
)
from src.runtime_debug import run_soft_batch_counterfactual_validation  # noqa: E402
from src.workload import ExperimentWorkloadConfig, generate_experiment_mixed_task_set  # noqa: E402


def _atomic_write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    temp_path.replace(path)


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _serialize_candidate(candidate) -> dict[str, object]:
    return {
        "task_id": candidate.task_id,
        "node_id": candidate.node_id,
        "target_rp_id": candidate.target_rp_id,
        "requires_reconfiguration": candidate.requires_reconfiguration,
        "batch_size": candidate.batch_size,
        "instances": [asdict(instance) for instance in candidate.instances],
    }


def _candidate_identity(candidate) -> tuple[object, ...]:
    return (
        candidate.task_id,
        candidate.node_id,
        candidate.target_rp_id,
        candidate.requires_reconfiguration,
        candidate.batch_size,
        tuple((instance.task_id, instance.job_id, instance.node_id) for instance in candidate.instances),
    )


def _selected_candidate_matches_snapshot(attempt_dir: Path, candidate) -> bool | None:
    failure_snapshot_path = attempt_dir / "proposed" / "failure_snapshot.json"
    if not failure_snapshot_path.exists():
        return None
    payload = json.loads(failure_snapshot_path.read_text(encoding="utf-8"))
    snapshot_candidate = payload.get("candidate")
    if not isinstance(snapshot_candidate, dict):
        return None
    return (
        snapshot_candidate.get("soft_task_id") == candidate.task_id
        and snapshot_candidate.get("soft_node_id") == candidate.node_id
        and snapshot_candidate.get("soft_batch_size") == candidate.batch_size
        and snapshot_candidate.get("target_rp_id") == candidate.target_rp_id
        and snapshot_candidate.get("requires_reconfiguration") == candidate.requires_reconfiguration
    )


def _load_attempt_context(
    *,
    attempt_dir: Path | None,
    seed: int | None,
    soft_load_range: tuple[float, float] | None,
) -> tuple[ExperimentWorkloadConfig, int | None]:
    if attempt_dir is not None:
        workload_payload = json.loads((attempt_dir / "workload.json").read_text(encoding="utf-8"))
        return ExperimentWorkloadConfig(**workload_payload["config"]), workload_payload.get("simulation_horizon")
    if seed is None or soft_load_range is None:
        raise ValueError("Direct reproduction mode requires seed and soft load range.")
    return _build_config(soft_load_range=soft_load_range, seed=seed), None


def _regenerate_workload(
    *,
    config: ExperimentWorkloadConfig,
    expected_serialized_payload: dict[str, object] | None,
) -> tuple[object, str, bool]:
    platform = _build_platform()
    workload = generate_experiment_mixed_task_set(
        config=config,
        platform=platform,
        hard_priority_generate=HARD_PRIORITY_GENERATE,
    )
    serialized = _serialize_workload(
        workload,
        config=config,
        simulation_horizon=None if expected_serialized_payload is None else expected_serialized_payload.get("simulation_horizon"),
    )
    actual_hash = _hash_payload(serialized)
    if expected_serialized_payload is None:
        return workload, actual_hash, True
    expected_hash = expected_serialized_payload.get("workload_hash")
    if actual_hash != expected_hash:
        raise RuntimeError(
            f"Reproduced workload hash does not match attempt snapshot: expected={expected_hash}, actual={actual_hash}."
        )
    return workload, actual_hash, True


def _build_fpga_candidate_table(
    *,
    simulator: RuntimeSimulator,
    fpga_candidates: list,
) -> list[dict[str, object]]:
    if not fpga_candidates:
        return []
    policy = simulator.policy
    soft_tasks = simulator.soft_task_by_id
    runtime_state = simulator.state
    if runtime_state is None:
        raise RuntimeError("Simulator state unexpectedly missing during candidate-table construction.")
    rec_max = _compute_reconfiguration_max(soft_tasks)
    fpga_occ_max = _compute_fpga_occupancy_max(fpga_candidates, soft_tasks)
    fpga_queue_max = _compute_fpga_queue_gain_max(
        runtime_state=runtime_state,
        fpga_candidates=fpga_candidates,
    )
    decision = select_soft_schedule_actions(
        runtime_state=runtime_state,
        soft_tasks=soft_tasks,
        cpu_candidates=[],
        fpga_candidates=fpga_candidates,
        policy=policy,
    )
    selected_identity = None if decision.fpga_batch is None else _candidate_identity(decision.fpga_batch)
    rows: list[dict[str, object]] = []
    for index, candidate in enumerate(fpga_candidates):
        task = soft_tasks[candidate.task_id]
        active_jobs = runtime_state.active_soft_jobs.get(candidate.task_id, {})
        latest_valid_release_time = runtime_state.latest_valid_release_times.get(candidate.task_id)
        score = _score_fpga_candidate(
            candidate,
            task=task,
            active_jobs=active_jobs,
            latest_valid_release_time=latest_valid_release_time,
            reconfiguration_max=rec_max,
            fpga_occupancy_max=fpga_occ_max,
            fpga_queue_gain_max=fpga_queue_max,
            policy=policy,
            runtime_state=runtime_state,
        )
        rows.append(
            {
                "candidate_index": index,
                "soft_task_id": candidate.task_id,
                "soft_node_id": candidate.node_id,
                "batch_size": candidate.batch_size,
                "target_rp_id": candidate.target_rp_id,
                "requires_reconfiguration": candidate.requires_reconfiguration,
                "policy_score": score,
                "selected": _candidate_identity(candidate) == selected_identity,
            }
        )
    return rows


def _write_candidate_table(path: Path, rows: list[dict[str, object]]) -> None:
    fieldnames = [
        "candidate_index",
        "soft_task_id",
        "soft_node_id",
        "batch_size",
        "target_rp_id",
        "requires_reconfiguration",
        "policy_score",
        "selected",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _read_path_slack_history(method_dir: Path) -> list[dict[str, object]]:
    history_path = method_dir / "path_slack_history.csv"
    if not history_path.exists():
        return []
    with history_path.open("r", encoding="utf-8", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def _copy_path_slack_history(output_dir: Path, history_rows: list[dict[str, object]]) -> None:
    if not history_rows:
        return
    path = output_dir / "path_slack_history.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(history_rows[0].keys()))
        writer.writeheader()
        for row in history_rows:
            writer.writerow(row)


def _prepare_soft_selection_view(simulator: RuntimeSimulator) -> RuntimeSimulator:
    """Return a copied simulator advanced to the failing step's soft-selection point."""

    prepared = copy.deepcopy(simulator)
    prepared.advance_schedule_stage()
    prepared.renew_hard_jobs_stage()
    prepared.soft_job_arrival_stage()
    return prepared


def _reconstruct_path_slack(
    *,
    history_rows: list[dict[str, object]],
    failing_key: tuple[int, int, int],
    hard_rta_result: HardRTAResult,
) -> dict[str, object]:
    task_id, job_id, path_id = failing_key
    del job_id
    try:
        initial_delta_base = float(hard_rta_result.task_results[task_id].delta_base[path_id])
    except KeyError as exc:
        raise RuntimeError(f"Missing initial delta_base for failing path {failing_key}.") from exc
    previous_rows = [
        row
        for row in history_rows
        if int(row["task_id"]) == task_id
        and int(row["path_id"]) == path_id
    ]
    cumulative_deductions = sum(float(row["deducted_delay"]) for row in previous_rows)
    reconstructed_current_slack = initial_delta_base - cumulative_deductions
    last_recorded_new_slack = None
    if previous_rows:
        last_recorded_new_slack = float(previous_rows[-1]["new_slack"])
    return {
        "initial_delta_base": initial_delta_base,
        "previous_cumulative_deductions": cumulative_deductions,
        "reconstructed_current_slack": reconstructed_current_slack,
        "last_recorded_new_slack": last_recorded_new_slack,
    }


def _classify_failure(
    *,
    counterfactual,
    failing_key: tuple[int, int, int],
    ledger: dict[str, object] | None,
) -> tuple[str, dict[str, object]]:
    if not counterfactual.original_failure_reproduced:
        return "REPRODUCTION_MISMATCH", {}

    comparison = next(
        item
        for item in counterfactual.path_comparisons
        if (item.task_id, item.job_id, item.path_id) == failing_key
    )
    path_diag = next(
        item
        for item in counterfactual.admission.affected_paths
        if (item.task_id, item.job_id, item.path_id) == failing_key
    )
    admitted_only_due_to_unreleased_margin = (
        path_diag.unreleased_margin > 0.0
        and comparison.soft_only_delta > path_diag.stored_path_slack
        and comparison.soft_only_delta <= path_diag.effective_path_slack
    )
    ledger_inconsistent = False
    if ledger is not None:
        ledger_inconsistent = abs(
            float(ledger["reconstructed_current_slack"]) - path_diag.stored_path_slack
        ) > 1e-9
    if counterfactual.changed_path_count > 0 or comparison.replan_only_delta != 0:
        return "REPLAN_NOT_SCHEDULE_PRESERVING", {
            "admitted_only_due_to_unreleased_margin": admitted_only_due_to_unreleased_margin,
            "ledger_inconsistent": ledger_inconsistent,
        }
    if ledger_inconsistent:
        return "PATH_SLACK_UPDATE_INCONSISTENT", {
            "admitted_only_due_to_unreleased_margin": admitted_only_due_to_unreleased_margin,
            "ledger_inconsistent": ledger_inconsistent,
        }
    if (
        path_diag.affected_by_rec
        and path_diag.affected_by_target_rp
        and comparison.soft_only_delta > max(path_diag.predicted_rec_delay, path_diag.predicted_rp_delay)
        and comparison.soft_only_delta <= path_diag.predicted_sum_delay
    ):
        return "JOINT_REC_RP_DELAY_UNDERMODELED", {
            "admitted_only_due_to_unreleased_margin": admitted_only_due_to_unreleased_margin,
            "ledger_inconsistent": ledger_inconsistent,
        }
    if comparison.soft_only_delta > path_diag.predicted_sum_delay:
        return "ANALYTICAL_DELAY_BOUND_UNSAFE", {
            "admitted_only_due_to_unreleased_margin": admitted_only_due_to_unreleased_margin,
            "ledger_inconsistent": ledger_inconsistent,
        }
    if admitted_only_due_to_unreleased_margin:
        return "UNRELEASED_MARGIN_OVER_ADMISSION", {
            "admitted_only_due_to_unreleased_margin": admitted_only_due_to_unreleased_margin,
            "ledger_inconsistent": ledger_inconsistent,
        }
    return "UNCLASSIFIED", {
        "admitted_only_due_to_unreleased_margin": admitted_only_due_to_unreleased_margin,
        "ledger_inconsistent": ledger_inconsistent,
    }


def run_reproduction(
    *,
    attempt_dir: Path | None,
    seed: int | None,
    soft_load_range: tuple[float, float] | None,
    method: str,
    failure_time: int,
    hard_task_id: int,
    hard_job_id: int,
    path_id: int,
    output_dir: Path,
) -> None:
    if method != SchedulingMethod.PROPOSED.value:
        raise ValueError("The current diagnosis script only supports method=proposed.")

    expected_payload = None
    if attempt_dir is not None:
        expected_payload = json.loads((attempt_dir / "workload.json").read_text(encoding="utf-8"))
    config, simulation_horizon = _load_attempt_context(
        attempt_dir=attempt_dir,
        seed=seed,
        soft_load_range=soft_load_range,
    )
    workload, actual_hash, same_workload_hash = _regenerate_workload(
        config=config,
        expected_serialized_payload=expected_payload,
    )
    platform = _build_platform()
    hard_rta_result = analyze_hard_task_set(workload.task_set.hard_tasks())
    simulator = RuntimeSimulator(
        hard_tasks=workload.task_set.hard_tasks(),
        soft_tasks=workload.task_set.soft_tasks(),
        platform=platform,
        hard_rta_result=hard_rta_result,
        policy=build_default_experiment1_policy(),
        scheduling_method=SchedulingMethod.PROPOSED,
    )
    simulator.initialize()
    while simulator.state is not None and simulator.state.time < failure_time:
        simulator.step()
    if simulator.state is None or simulator.state.time != failure_time:
        raise RuntimeError(f"Failed to reach failure time {failure_time}.")

    selection_simulator = _prepare_soft_selection_view(simulator)
    if selection_simulator.state is None:
        raise RuntimeError("Soft-selection preparation unexpectedly removed simulator state.")

    provider = get_soft_fpga_candidate_provider(SchedulingMethod.PROPOSED)
    cpu_candidates = generate_soft_cpu_action_candidates(
        runtime_state=selection_simulator.state,
        soft_tasks=selection_simulator.soft_task_by_id,
        platform=platform,
    )
    fpga_candidates = provider(
        runtime_state=selection_simulator.state,
        hard_tasks=selection_simulator.hard_task_by_id,
        soft_tasks=selection_simulator.soft_task_by_id,
        platform=platform,
    )
    candidate_rows = _build_fpga_candidate_table(
        simulator=selection_simulator,
        fpga_candidates=fpga_candidates,
    )
    decision = select_soft_schedule_actions(
        runtime_state=selection_simulator.state,
        soft_tasks=selection_simulator.soft_task_by_id,
        cpu_candidates=cpu_candidates,
        fpga_candidates=fpga_candidates,
        policy=selection_simulator.policy,
    )
    if decision.fpga_batch is None:
        queue_state = {
            f"{task_id}:{node_id}": len(queue)
            for (task_id, node_id), queue in sorted(selection_simulator.state.soft_fpga_ready_queues.items())
            if queue
        }
        raise RuntimeError(
            "No soft FPGA candidate was selected at the failing step's soft-selection point. "
            f"current_time={selection_simulator.state.time}, non_empty_soft_fpga_queues={queue_state}"
        )

    counterfactual = run_soft_batch_counterfactual_validation(
        runtime_state=selection_simulator.state,
        candidate=decision.fpga_batch,
        hard_tasks=selection_simulator.hard_task_by_id,
        soft_tasks=selection_simulator.soft_task_by_id,
        platform=platform,
        policy=selection_simulator.policy,
    )
    failing_key = (hard_task_id, hard_job_id, path_id)
    history_rows = [] if attempt_dir is None else _read_path_slack_history(attempt_dir / method)
    ledger = None if not history_rows else _reconstruct_path_slack(
        history_rows=history_rows,
        failing_key=failing_key,
        hard_rta_result=hard_rta_result,
    )
    classification, classification_details = _classify_failure(
        counterfactual=counterfactual,
        failing_key=failing_key,
        ledger=ledger,
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    if history_rows:
        _copy_path_slack_history(output_dir, history_rows)
    _write_candidate_table(output_dir / "candidate_table.csv", candidate_rows)
    _atomic_write_json(
        output_dir / "reproduction.json",
        {
            "same_workload_hash": same_workload_hash,
            "actual_workload_hash": actual_hash,
            "failure_time": failure_time,
            "method": method,
            "simulation_horizon": simulation_horizon,
            "selected_candidate": _serialize_candidate(decision.fpga_batch),
            "selected_count": sum(1 for row in candidate_rows if row["selected"]),
            "original_failure_reproduced": counterfactual.original_failure_reproduced,
            "reproduced_exception": counterfactual.reproduced_exception,
        },
    )
    _atomic_write_json(output_dir / "selected_candidate.json", _serialize_candidate(decision.fpga_batch))
    _atomic_write_json(output_dir / "admission_diagnostics.json", asdict(counterfactual.admission))
    if attempt_dir is not None and (attempt_dir / method / "failure_snapshot.json").exists():
        failure_snapshot = json.loads((attempt_dir / method / "failure_snapshot.json").read_text(encoding="utf-8"))
        _atomic_write_json(output_dir / "original_failure_snapshot.json", failure_snapshot)

    path_diag_by_key = {
        (item.task_id, item.job_id, item.path_id): item
        for item in counterfactual.admission.affected_paths
    }
    with (output_dir / "path_finish_comparison.csv").open("w", encoding="utf-8", newline="") as handle:
        fieldnames = [
            "task_id",
            "job_id",
            "path_id",
            "stored_slack",
            "release_time",
            "is_released",
            "unreleased_margin",
            "effective_path_slack",
            "affected_by_rec",
            "affected_by_target_rp",
            "jointly_affected",
            "predicted_rec_delay",
            "predicted_rp_delay",
            "predicted_sum_delay",
            "old_finish",
            "replan_only_finish",
            "soft_replan_finish",
            "replan_only_delta",
            "soft_only_delta",
            "total_delta",
            "stored_slack_safe",
            "effective_slack_safe",
            "sum_bound_holds",
        ]
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for comparison in counterfactual.path_comparisons:
            diag = path_diag_by_key.get((comparison.task_id, comparison.job_id, comparison.path_id))
            writer.writerow(
                {
                    "task_id": comparison.task_id,
                    "job_id": comparison.job_id,
                    "path_id": comparison.path_id,
                    "stored_slack": comparison.stored_slack,
                    "release_time": "" if diag is None else diag.release_time,
                    "is_released": "" if diag is None else diag.release_time <= counterfactual.current_time,
                    "unreleased_margin": "" if diag is None else diag.unreleased_margin,
                    "effective_path_slack": "" if diag is None else diag.effective_path_slack,
                    "affected_by_rec": "" if diag is None else diag.affected_by_rec,
                    "affected_by_target_rp": "" if diag is None else diag.affected_by_target_rp,
                    "jointly_affected": "" if diag is None else diag.jointly_affected,
                    "predicted_rec_delay": "" if diag is None else diag.predicted_rec_delay,
                    "predicted_rp_delay": "" if diag is None else diag.predicted_rp_delay,
                    "predicted_sum_delay": "" if diag is None else diag.predicted_sum_delay,
                    "old_finish": comparison.old_finish,
                    "replan_only_finish": comparison.replan_only_finish,
                    "soft_replan_finish": comparison.soft_replan_finish,
                    "replan_only_delta": comparison.replan_only_delta,
                    "soft_only_delta": comparison.soft_only_delta,
                    "total_delta": comparison.total_delta,
                    "stored_slack_safe": "" if diag is None else comparison.soft_only_delta <= diag.stored_path_slack,
                    "effective_slack_safe": "" if diag is None else comparison.soft_only_delta <= diag.effective_path_slack,
                    "sum_bound_holds": "" if diag is None else comparison.soft_only_delta <= diag.predicted_sum_delay,
                }
            )
    with (output_dir / "replan_only_changed_paths.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["task_id", "job_id", "path_id", "old_finish", "replan_only_finish", "delta"],
        )
        writer.writeheader()
        for comparison in counterfactual.path_comparisons:
            if comparison.replan_only_delta != 0:
                writer.writerow(
                    {
                        "task_id": comparison.task_id,
                        "job_id": comparison.job_id,
                        "path_id": comparison.path_id,
                        "old_finish": comparison.old_finish,
                        "replan_only_finish": comparison.replan_only_finish,
                        "delta": comparison.replan_only_delta,
                    }
                )
    with (output_dir / "affected_paths.csv").open("w", encoding="utf-8", newline="") as handle:
        fieldnames = [
            "task_id",
            "job_id",
            "path_id",
            "release_time",
            "stored_path_slack",
            "unreleased_margin",
            "effective_path_slack",
            "affected_by_rec",
            "affected_by_target_rp",
            "jointly_affected",
            "predicted_rec_delay",
            "predicted_rp_delay",
            "predicted_sum_delay",
        ]
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for item in counterfactual.admission.affected_paths:
            writer.writerow(asdict(item))

    _write_text(output_dir / "base_hard_schedule.txt", counterfactual.base_hard_schedule_text)
    _write_text(output_dir / "replan_only_hard_schedule.txt", counterfactual.replan_only_hard_schedule_text)
    _write_text(output_dir / "soft_replan_hard_schedule.txt", counterfactual.soft_replan_hard_schedule_text)

    failing_diag = next(
        item
        for item in counterfactual.admission.affected_paths
        if (item.task_id, item.job_id, item.path_id) == failing_key
    )
    failing_cmp = next(
        item
        for item in counterfactual.path_comparisons
        if (item.task_id, item.job_id, item.path_id) == failing_key
    )
    selected_match_snapshot = (
        None
        if attempt_dir is None
        else _selected_candidate_matches_snapshot(attempt_dir, decision.fpga_batch)
    )

    # --- THEORY_FAIL_FAST projection ---
    # Compute what the new min(analytical, observed) attribution formula would do,
    # using data already present in the counterfactual result.
    theory_projection: dict[str, object] | None = None
    hard_schedule_at_failure = _require_hard_schedule(selection_simulator.state)
    failing_job_entry = hard_schedule_at_failure.jobs.get((hard_task_id, hard_job_id))
    if failing_job_entry is not None:
        failing_job = failing_job_entry.job
        absolute_deadline = failing_job.absolute_deadline
        observed_delay = int(failing_cmp.soft_only_delta)
        analytical = max(
            failing_diag.predicted_rec_delay if failing_diag.affected_by_rec else 0.0,
            failing_diag.predicted_rp_delay if failing_diag.affected_by_target_rp else 0.0,
        )
        charged = min(analytical, float(observed_delay))
        new_slack = failing_cmp.stored_slack - charged
        slack_safe = new_slack >= -SLACK_TOLERANCE
        actual_new_finish = failing_cmp.soft_replan_finish
        finish_within_deadline = (
            actual_new_finish <= absolute_deadline
            if absolute_deadline is not None
            else None
        )
        theory_projection = {
            "analytical_soft_delay": analytical,
            "observed_delay": observed_delay,
            "charged_soft_delay": charged,
            "remaining_slack_after_charge": new_slack,
            "slack_safe": slack_safe,
            "absolute_deadline": absolute_deadline,
            "actual_new_sink_finish": actual_new_finish,
            "actual_finish_within_deadline": finish_within_deadline,
            "would_raise_hard_path_slack_error": not slack_safe,
            "would_raise_analytical_deadline_violation": (
                not finish_within_deadline if finish_within_deadline is not None else None
            ),
        }
        _atomic_write_json(output_dir / "theory_projection.json", theory_projection)

    summary_lines = [
        "[REPRODUCTION]",
        f"same_workload_hash={same_workload_hash}",
        "same_failure_time=true",
        f"same_selected_candidate={selected_match_snapshot if selected_match_snapshot is not None else 'unknown'}",
        f"selected_count={sum(1 for row in candidate_rows if row['selected'])}",
        f"original_failure_reproduced={counterfactual.original_failure_reproduced}",
        "[SELECTED CANDIDATE]",
        f"seed={config.seed}",
        f"soft_task_id={decision.fpga_batch.task_id}",
        f"soft_node_id={decision.fpga_batch.node_id}",
        f"batch_size={decision.fpga_batch.batch_size}",
        f"target_rp_id={decision.fpga_batch.target_rp_id}",
        f"requires_reconfiguration={decision.fpga_batch.requires_reconfiguration}",
        "[REPLAN ONLY]",
        f"changed_path_count={counterfactual.changed_path_count}",
        f"replan_is_schedule_preserving={counterfactual.replan_is_schedule_preserving}",
        f"failing_path_replan_only_delta={failing_cmp.replan_only_delta}",
        "[SOFT INCREMENT]",
        f"old_finish={failing_cmp.old_finish}",
        f"replan_only_finish={failing_cmp.replan_only_finish}",
        f"soft_replan_finish={failing_cmp.soft_replan_finish}",
        f"failing_path_soft_only_delta={failing_cmp.soft_only_delta}",
        f"failing_path_total_delta={failing_cmp.total_delta}",
        f"old_slack={failing_cmp.stored_slack}",
        "[ADMISSION]",
        f"predicted_rec_delay={failing_diag.predicted_rec_delay}",
        f"predicted_rp_delay={failing_diag.predicted_rp_delay}",
        f"predicted_sum_delay={failing_diag.predicted_sum_delay}",
        f"affected_by_rec={failing_diag.affected_by_rec}",
        f"affected_by_target_rp={failing_diag.affected_by_target_rp}",
        f"jointly_affected={failing_diag.jointly_affected}",
        "[UNRELEASED MARGIN]",
        f"release_time={failing_diag.release_time}",
        f"is_released={failing_diag.release_time <= counterfactual.current_time}",
        f"stored_path_slack={failing_diag.stored_path_slack}",
        f"unreleased_margin={failing_diag.unreleased_margin}",
        f"effective_path_slack={failing_diag.effective_path_slack}",
        f"admitted_only_due_to_unreleased_margin={classification_details.get('admitted_only_due_to_unreleased_margin', False)}",
    ]
    if ledger is not None:
        summary_lines.extend(
            [
                "[PATH SLACK LEDGER]",
                f"initial_delta_base={ledger['initial_delta_base']}",
                f"previous_cumulative_deductions={ledger['previous_cumulative_deductions']}",
                f"reconstructed_current_slack={ledger['reconstructed_current_slack']}",
                f"stored_current_slack={failing_diag.stored_path_slack}",
                f"ledger_inconsistent={classification_details.get('ledger_inconsistent', False)}",
            ]
        )
    if theory_projection is not None:
        summary_lines.extend(
            [
                "[THEORY ATTRIBUTION - FAIL_FAST PROJECTION]",
                f"analytical_soft_delay={theory_projection['analytical_soft_delay']}",
                f"observed_delay={theory_projection['observed_delay']}",
                f"charged_soft_delay={theory_projection['charged_soft_delay']}",
                f"remaining_slack_after_charge={theory_projection['remaining_slack_after_charge']}",
                f"slack_safe={theory_projection['slack_safe']}",
                f"absolute_deadline={theory_projection['absolute_deadline']}",
                f"actual_new_sink_finish={theory_projection['actual_new_sink_finish']}",
                f"actual_finish_within_deadline={theory_projection['actual_finish_within_deadline']}",
                f"would_raise_hard_path_slack_error={theory_projection['would_raise_hard_path_slack_error']}",
                f"would_raise_analytical_deadline_violation={theory_projection['would_raise_analytical_deadline_violation']}",
            ]
        )
    summary_lines.extend(
        [
            "[CONCLUSION]",
            f"classification={classification}",
        ]
    )
    _write_text(output_dir / "summary.txt", "\n".join(summary_lines) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--attempt-dir")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--soft-load-min", type=float)
    parser.add_argument("--soft-load-max", type=float)
    parser.add_argument("--method", default=SchedulingMethod.PROPOSED.value)
    parser.add_argument("--failure-time", required=True, type=int)
    parser.add_argument("--hard-task-id", required=True, type=int)
    parser.add_argument("--hard-job-id", required=True, type=int)
    parser.add_argument("--path-id", required=True, type=int)
    parser.add_argument("--output-dir", default=str(Path("results") / "debug" / "admission_failure"))
    args = parser.parse_args()

    direct_mode = args.attempt_dir is None
    if direct_mode and (args.seed is None or args.soft_load_min is None or args.soft_load_max is None):
        parser.error("Direct mode requires --seed, --soft-load-min, and --soft-load-max.")

    run_reproduction(
        attempt_dir=None if args.attempt_dir is None else Path(args.attempt_dir),
        seed=args.seed,
        soft_load_range=None
        if args.soft_load_min is None or args.soft_load_max is None
        else (args.soft_load_min, args.soft_load_max),
        method=args.method,
        failure_time=args.failure_time,
        hard_task_id=args.hard_task_id,
        hard_job_id=args.hard_job_id,
        path_id=args.path_id,
        output_dir=Path(args.output_dir),
    )


if __name__ == "__main__":
    main()
