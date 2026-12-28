"""Reproducible joint fixed-mapping optimization experiments."""
from __future__ import annotations

import csv
import json
import random
from dataclasses import asdict
from pathlib import Path
from statistics import mean
from time import perf_counter

from experiments.budgeted_long_term_energy.evaluator import EvaluationStatus
from experiments.budgeted_long_term_energy.research1_validation import _mapping, _power
from experiments.hard_only_multi_job_trace.energy_model import PowerConfiguration
from experiments.research1_hard_reconfiguration.research1_adapter import (
    adapt_case,
    load_experiment4_case,
)
from experiments.rta_residency_certificates.m4b_node_timing.run_resource_aware_validation import (
    _saved_power,
    _saved_tasks,
)
from scripts.inspection_utils import build_demo_platform
from src.model import NodeType
from src.static_mapping_adapter import (
    ExecutionParameters,
    NodeExecutionCapabilities,
)

from .optimizer import CandidateRecord, evaluate_candidate, run_budgeted_search


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
R1_SOURCE = ROOT / "experiments" / "research1_hard_reconfiguration" / "output" / "validation_results.json"
R1_EXACT = ROOT / "experiments" / "budgeted_long_term_energy" / "output" / "research1_results.json"
R2_SOURCE = ROOT / "experiments" / "budgeted_long_term_energy" / "output" / "results.json"
OUTPUT = HERE / "output"
CHECKPOINTS = OUTPUT / "checkpoints"
R1_STAGES = (25, 200)
R2_STAGES = (25, 75)
R2_CANDIDATES = 6


def _screen(records: list[CandidateRecord], field: str) -> dict:
    feasible = [row for row in records if row.rta_schedulable]
    intervals = [getattr(row.bounds, field) for row in feasible]
    best_upper = min(row.upper_mw for row in intervals)
    pruned = sum(row.lower_mw > best_upper + 1e-8 for row in intervals)
    nonoverlap = 0
    for index, left in enumerate(intervals):
        for right in intervals[index + 1:]:
            nonoverlap += left.upper_mw < right.lower_mw or right.upper_mw < left.lower_mw
    return {"best_upper_mw": best_upper, "strict_pruned_by_best_upper": pruned,
            "nonoverlap_pairs": nonoverlap,
            "average_width_mw": mean(row.width_mw for row in intervals)}


def _screens(records: list[CandidateRecord]) -> dict:
    return {name: _screen(records, name) for name in
            ("base", "transition_lp", "lp_m3", "lp_m4", "intersection")}


def _result_rows(records: list[CandidateRecord], cohort: str, sample: str) -> list[dict]:
    result = []
    for row in records:
        payload = row.payload(); payload["cohort"] = cohort; payload["sample"] = sample
        result.append(payload)
    return result


def _research1() -> tuple[dict, list[dict], dict]:
    adapted = adapt_case(load_experiment4_case())
    source = json.loads(R1_SOURCE.read_text(encoding="utf-8"))
    power = _power(adapted)
    records = [evaluate_candidate(name, _mapping(raw), adapted.base_tasks,
        adapted.platform, adapted.capabilities, adapted.power,
        cpu_dynamic_power_mw=adapted.cpu_dynamic_power_mw)
        for name, raw in source["mappings"].items()]
    screens = _screens(records)
    search = run_budgeted_search(records, adapted.platform, power,
        CHECKPOINTS / "research1", R1_STAGES)

    # Offline truth is loaded only after the search has completed.
    exact_source = json.loads(R1_EXACT.read_text(encoding="utf-8"))
    truth = {row["candidate"]: row["exact_mw"] for row in exact_source["rows"]}
    optimum = min(truth, key=lambda name: (truth[name], name))
    baseline = "fastest_type_balanced"
    selected = search["exact_incumbent"]
    validation = {
        "offline_true_optimum": optimum, "offline_true_optimum_mw": truth[optimum],
        "search_selected": selected,
        "search_missed_better_evaluated_candidate": selected != optimum,
        "load_balanced_baseline": baseline, "load_balanced_baseline_mw": truth[baseline],
        "selected_saving_ratio": None if selected is None else
            (truth[baseline] - truth[selected]) / truth[baseline],
        "all_interval_cover_exact": all(
            row.bounds.intersection.lower_mw-1e-7 <= truth[row.candidate] <=
            row.bounds.intersection.upper_mw+1e-7 for row in records),
        "stored_exact_loaded_after_search": True,
    }
    feasible = [row for row in records if row.rta_schedulable]
    strategies = {
        "load_balanced_baseline": baseline,
        "energy_aware_fixed_mapping": min(records,
            key=lambda row: (float("inf") if row.bounds is None else row.bounds.base.upper_mw,
                             row.candidate)).candidate,
        "energy_aware_plus_rta": min(feasible,
            key=lambda row: (row.bounds.base.upper_mw, row.candidate)).candidate,
        "joint_bounds_plus_budget_exact": selected,
    }
    summary = {"candidates": len(records),
        "rta_feasible": sum(row.rta_schedulable for row in records),
        "screens": screens, "strategies": strategies,
        "budgeted_search": search, "offline_validation": validation,
        "calls": {"adapter_rta": len(records), "base_bounds": len(records),
                  "transition_lp": len(records), "m3": len(records), "m4": len(records),
                  "budget_opened": sum(not row.safe_pruned for row in records)},
        "seconds": {"rta": sum(row.rta_seconds for row in records),
            "base": sum(row.bounds.base_seconds for row in records),
            "lp": sum(row.bounds.lp_seconds for row in records),
            "m3": sum(row.bounds.m3_seconds for row in records),
            "m4": sum(row.bounds.m4_seconds for row in records),
            "budget": sum(row.evaluation_seconds for row in records)}}
    selected_record = next(row for row in records if row.candidate == selected)
    runtime = _runtime_payload("research1", selected_record, adapted.platform)
    return summary, _result_rows(records, "research1", "experiment4"), runtime


def _homogeneous_capabilities(tasks) -> dict:
    result = {}
    for task in tasks:
        for node_id, node in task.nodes.items():
            params = ExecutionParameters(node.execution_time, node.reconfiguration_time,
                node.bitstream)
            result[(task.task_id, node_id)] = NodeExecutionCapabilities(
                frozenset({node.node_type}), {node.node_type: params})
    return result


def _mapping_signature(mapping) -> tuple:
    return tuple(mapping[key] for key in sorted(mapping))


def _balanced_mapping(tasks, platform) -> dict:
    loads = {resource: 0.0 for resource in platform.cpus | platform.rps}
    mapping = {}
    for task in sorted(tasks, key=lambda row: row.task_id):
        for node_id, node in sorted(task.nodes.items()):
            resources = platform.cpu_ids() if node.is_cpu() else platform.rp_ids()
            chosen = min(resources, key=lambda resource: (loads[resource], resource))
            mapping[(task.task_id, node_id)] = chosen
            loads[chosen] += node.occupancy_time() / task.period
    return mapping


def _candidate_pool(tasks, platform, power: PowerConfiguration, seed: int,
                    count: int = R2_CANDIDATES) -> list[tuple[str, dict]]:
    baseline = {(task.task_id, node_id): int(node.mapped_resource)
                for task in tasks for node_id, node in task.nodes.items()}
    result = [("paper_baseline", baseline), ("load_balanced", _balanced_mapping(tasks, platform))]
    seen = {_mapping_signature(mapping) for _, mapping in result}
    cpu_keys = sorted((task.task_id, node_id) for task in tasks for node_id, node in task.nodes.items() if node.is_cpu())
    fpga_keys = sorted((task.task_id, node_id) for task in tasks for node_id, node in task.nodes.items() if node.is_fpga())
    balanced = _balanced_mapping(tasks, platform)
    ordered = sorted(fpga_keys, key=lambda key: (power.fpga_profiles[f"{key[0]}:{key[1]}"].idle_power_mw, key))
    for mode in ("energy_clustered", "energy_striped"):
        mapping = dict(balanced)
        for index, key in enumerate(ordered):
            if mode == "energy_clustered":
                slot = min(index * len(platform.rps) // max(1, len(ordered)), len(platform.rps)-1)
            else:
                slot = index % len(platform.rps)
            mapping[key] = platform.rp_ids()[slot]
        signature = _mapping_signature(mapping)
        if signature not in seen:
            seen.add(signature); result.append((mode, mapping))
    rng = random.Random(seed + 730_001); attempt = 0
    while len(result) < count and attempt < 100:
        mapping = {}
        for key in cpu_keys:
            mapping[key] = rng.choice(platform.cpu_ids())
        for key in fpga_keys:
            mapping[key] = rng.choice(platform.rp_ids())
        signature = _mapping_signature(mapping)
        if signature not in seen:
            seen.add(signature); result.append((f"random_{attempt:02d}", mapping))
        attempt += 1
    return result[:count]


def _runtime_payload(cohort: str, record: CandidateRecord, platform) -> dict:
    return {"cohort": cohort, "candidate": record.candidate,
        "mapping": record.payload()["mapping"],
        "rta_schedulable": record.rta_schedulable,
        "rta_tasks": record.payload().get("rta_tasks", {}),
        "platform": {"cpu_ids": platform.cpu_ids(), "rp_ids": platform.rp_ids(),
                     "rec_id": platform.rec.resource_id},
        "hard_safe_ready": bool(record.rta_schedulable and record.mapped_tasks),
        "contract": "template-level fixed mapping; every-job reconfiguration; formal RTA",
    }


def _research2() -> tuple[dict, list[dict], list[dict]]:
    saved = json.loads(R2_SOURCE.read_text(encoding="utf-8"))
    samples = [sample for sample in saved["samples"]
               if sample["cohort"] == "paper_experiment" and sample["rta"]]
    all_rows = []; all_records = []; sample_summaries = []; runtime = []
    for sample in samples:
        tasks = _saved_tasks(sample["tasks"]); power = _saved_power(sample["power"])
        platform = build_demo_platform(4, 2); capabilities = _homogeneous_capabilities(tasks)
        records = [evaluate_candidate(name, mapping, tasks, platform, capabilities, power)
                   for name, mapping in _candidate_pool(tasks, platform, power, sample["seed"])]
        screens = _screens(records) if any(row.rta_schedulable for row in records) else {}
        search = run_budgeted_search(records, platform, power,
            CHECKPOINTS / f"research2_{sample['seed']}", R2_STAGES)
        selected = search["exact_incumbent"]
        if selected is None:
            feasible = [row for row in records if row.rta_schedulable]
            selected_record = min(feasible,
                key=lambda row: (row.bounds.intersection.upper_mw, row.candidate)) if feasible else None
            selection_basis = "smallest_proof_upper_no_exact"
        else:
            selected_record = next(row for row in records if row.candidate == selected)
            selection_basis = "exact_incumbent"
        if selected_record is not None:
            runtime.append(_runtime_payload(f"research2_{sample['seed']}", selected_record, platform))
        feasible_records = [row for row in records if row.rta_schedulable]
        energy_named = next((row for row in records if row.candidate == "energy_clustered"), None)
        strategies = {
            "load_balanced_baseline": "load_balanced",
            "energy_aware_fixed_mapping": None if energy_named is None else energy_named.candidate,
            "energy_aware_fixed_mapping_rta": None if energy_named is None else energy_named.rta_schedulable,
            "energy_aware_plus_rta": None if not feasible_records else min(feasible_records,
                key=lambda row: (row.bounds.base.upper_mw, row.candidate)).candidate,
            "joint_bounds_plus_budget_exact": None if selected_record is None else selected_record.candidate,
            "joint_selection_basis": selection_basis,
        }
        sample_summaries.append({"seed": sample["seed"], "candidates": len(records),
            "rta_feasible": sum(row.rta_schedulable for row in records),
            "screens": screens, "budgeted_search": search,
            "strategies": strategies,
            "selected": None if selected_record is None else selected_record.candidate,
            "selection_basis": selection_basis,
            "rta_seconds": sum(row.rta_seconds for row in records),
            "bound_seconds": sum(0 if row.bounds is None else
                row.bounds.base_seconds+row.bounds.lp_seconds+row.bounds.m3_seconds+row.bounds.m4_seconds
                for row in records),
            "budget_seconds": sum(row.evaluation_seconds for row in records)})
        all_rows.extend(_result_rows(records, "research2", str(sample["seed"])))
        all_records.extend(records)
    feasible_count = sum(row["rta_schedulable"] for row in all_rows)
    summary = {"samples": len(samples), "candidates": len(all_rows),
        "rta_feasible": feasible_count,
        "rta_feasible_ratio": feasible_count/len(all_rows),
        "exact": sum(row["budget_status"] == EvaluationStatus.EXACT.value for row in all_rows),
        "partial": sum(row["budget_status"] == EvaluationStatus.PARTIAL.value for row in all_rows),
        "checkpoint_resumed": sum(row["checkpoint_resumed"] for row in all_rows),
        "safe_pruned": sum(row["safe_pruned"] for row in all_rows),
        "aggregate_average_width_mw": {
            field: mean(getattr(row.bounds, field).width_mw
                        for row in all_records if row.rta_schedulable)
            for field in ("base", "transition_lp", "lp_m3", "lp_m4", "intersection")},
        "cross_task_set_dominance_comparisons_performed": False,
        "sample_summaries": sample_summaries,
        "no_partial_used_as_truth_or_pruning_incumbent": True}
    return summary, all_rows, runtime


def _write_csv(path: Path, rows: list[dict]) -> None:
    scalar = []
    for row in rows:
        flattened = dict(row)
        bounds = flattened.pop("bounds", None)
        if bounds:
            for name, value in bounds.items():
                if isinstance(value, dict):
                    for metric, number in value.items():
                        flattened[f"{name}_{metric}"] = number
                elif not isinstance(value, (list, tuple, dict)):
                    flattened[f"bounds_{name}"] = value
        scalar.append({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value
                       for key, value in flattened.items()})
    fields = sorted({key for row in scalar for key in row})
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields); writer.writeheader(); writer.writerows(scalar)


def run() -> dict:
    OUTPUT.mkdir(exist_ok=True); started = perf_counter()
    r1_summary, r1_rows, r1_runtime = _research1()
    r2_summary, r2_rows, r2_runtime = _research2()
    summary = {"config": {"research1_stages": R1_STAGES,
        "research2_stages": R2_STAGES, "research2_candidates_per_sample": R2_CANDIDATES,
        "tie_policy": "lower >= exact incumbent prunes; incumbent retained",
        "partial_policy": "diagnostic only; never incumbent or proof pruning"},
        "research1": r1_summary, "research2": r2_summary,
        "elapsed_seconds": perf_counter()-started}
    (OUTPUT / "validation.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (OUTPUT / "runtime_ready_mappings.json").write_text(json.dumps(
        {"research1": r1_runtime, "research2": r2_runtime}, indent=2), encoding="utf-8")
    _write_csv(OUTPUT / "research1_candidates.csv", r1_rows)
    _write_csv(OUTPUT / "research2_candidates.csv", r2_rows)
    (OUTPUT / "candidate_records.json").write_text(json.dumps(
        {"research1": r1_rows, "research2": r2_rows}, indent=2), encoding="utf-8")
    return summary


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
