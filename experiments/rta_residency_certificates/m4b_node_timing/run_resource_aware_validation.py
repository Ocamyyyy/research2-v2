"""Formal ablation and trace validation for the resource-aware M4-B windows."""
from __future__ import annotations

import csv
import json
import tracemalloc
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path
from statistics import mean, median
from time import perf_counter

from experiments.budgeted_long_term_energy.evaluator import BudgetedEvaluator
from experiments.budgeted_long_term_energy.offline import exported_intervals
import experiments.budgeted_long_term_energy.research1_validation as r1
from experiments.hard_only_multi_job_trace.analytic_energy_bounds import calculate_analytic_power_bounds
from experiments.hard_only_multi_job_trace.energy_model import FPGAProfile, InitialRPState, PowerConfiguration
from experiments.rta_residency_certificates.certificates import (
    calculate_rp_gap_certificate_bounds,
    integer_response_bounds,
)
from scripts.inspection_utils import build_demo_platform
from src.model import Criticality, Node, NodeType, Task

from .node_timing import calculate_node_windows, release_is_dangerous
from .resource_aware_windows import (
    calculate_resource_aware_windows,
    calculate_variant_certificate,
    target_guard,
)
from .rta_window_audit import audit_task_windows


HERE = Path(__file__).resolve().parent
SAVED = HERE.parents[1] / "budgeted_long_term_energy" / "output" / "results.json"


def _saved_tasks(payload: list[dict]) -> list[Task]:
    tasks = []
    for raw in payload:
        successors = {node["id"]: set() for node in raw["nodes"]}
        for node in raw["nodes"]:
            for predecessor in node["pred"]:
                successors[predecessor].add(node["id"])
        nodes = {}
        for node in raw["nodes"]:
            nodes[node["id"]] = Node(
                raw["id"], node["id"], NodeType(node["type"]), node["e"],
                node["r"], node["bit"], node["map"], set(node["pred"]),
                successors[node["id"]])
        task = Task(raw["id"], Criticality.HARD, raw["T"], nodes,
                    deadline=raw["D"], phase=raw["O"], priority=raw["priority"])
        task.build_static_analysis(); tasks.append(task)
    return tasks


def _saved_power(raw: dict) -> PowerConfiguration:
    return PowerConfiguration(
        {key: float(value) for key, value in raw["cpu"].items()},
        {key: FPGAProfile(float(value["idle_power_mw"]),
                          float(value["dynamic_power_mw"]))
         for key, value in raw["fpga"].items()},
        {int(rp): InitialRPState(value["profile"], float(value["idle_power_mw"]))
         for rp, value in raw["initial"].items()},
        float(raw["unconfigured"]),
    )


def _responses(sample: dict) -> dict[int, int]:
    from math import ceil
    return {int(task_id): ceil(value["response"])
            for task_id, value in sample["rta_tasks"].items()}


def _base_windows(detailed):
    return {task_id: {node_id: window.as_base_window()
                      for node_id, window in windows.items()}
            for task_id, windows in detailed.items()}


def _certs(tasks, responses, windows, resource_guard):
    result = {}
    for task in tasks:
        if task.period <= responses[task.task_id]:
            continue
        for rp in sorted({window.rp_id for window in windows[task.task_id].values()}):
            result[(task.task_id, rp)] = calculate_variant_certificate(
                target=task, rp_id=rp, tasks=tasks, responses=responses,
                windows=windows, resource_guard=resource_guard)
    return result


def _percentile(values, p):
    if not values: return 0.0
    ordered = sorted(values); position = (len(ordered) - 1) * p
    lower = int(position); upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _failure_reason(cert, response):
    if cert is None: return "target_has_no_positive_RTA_slack"
    selected = cert.selected
    if selected.guaranteed_fraction > 0: return "nonzero"
    if selected.guard_start >= response: return "target_has_no_usable_isolation_interval"
    if any(risk.dangerous_fraction == 1 for risk in selected.interferers):
        return "foreign_configuration_or_RP_occupancy_possible_after_guard"
    if sum((risk.dangerous_fraction for risk in selected.interferers), Fraction(0)) >= 1:
        return "multi_task_union_bound_degenerate"
    return "resource_constraints_active_but_no_protection"


def _research2(saved):
    samples = [sample for sample in saved["samples"]
               if sample["cohort"] == "paper_experiment" and sample["rta"]]
    node_rows = []; cert_rows = []; sample_rows = []
    for sample in samples:
        tasks = _saved_tasks(sample["tasks"]); platform = build_demo_platform(4, 2)
        responses = _responses(sample); power = _saved_power(sample["power"])
        old_windows = {task.task_id: calculate_node_windows(task, responses[task.task_id])
                       for task in tasks}
        tracemalloc.start(); started = perf_counter()
        detailed = {task.task_id: calculate_resource_aware_windows(
            task, responses[task.task_id], platform) for task in tasks}
        new_windows = _base_windows(detailed)
        variants = {
            "baseline": _certs(tasks, responses, old_windows, False),
            "A_windows": _certs(tasks, responses, new_windows, False),
            "B_guard": _certs(tasks, responses, old_windows, True),
            "C_both": _certs(tasks, responses, new_windows, True),
        }
        elapsed = perf_counter() - started; _, peak = tracemalloc.get_traced_memory(); tracemalloc.stop()

        old_bounds = calculate_analytic_power_bounds(tasks, power)
        structural = set()
        for rp_bound in old_bounds.rp_bounds:
            bound = calculate_rp_gap_certificate_bounds(tasks, responses, power, rp_bound)
            for certificate in bound.certificates:
                if certificate.selected.beta == 0 and any(
                        safe == 0 for _, safe in certificate.selected.interferer_safe_fractions):
                    structural.add((certificate.task_id, rp_bound.resource_id))

        audit = {task.task_id: {row["node_id"]: row for row in audit_task_windows(
            task, responses[task.task_id])} for task in tasks}
        for task in tasks:
            for node_id, window in detailed[task.task_id].items():
                old_width = window.old_latest - window.old_earliest
                new_width = window.new_latest - window.new_earliest
                node_rows.append({
                    "seed": sample["seed"], "task_id": task.task_id, "node_id": node_id,
                    "rp_id": window.rp_id, "response": responses[task.task_id],
                    "deadline": task.deadline, "E_old": window.old_earliest,
                    "E_new": window.new_earliest, "L_old": window.old_latest,
                    "L_new": window.new_latest, "old_width": old_width,
                    "new_width": new_width, "width_reduction": old_width - new_width,
                    "ancestor_rec": window.ancestor_work.rec,
                    "ancestor_rp": window.ancestor_work.rp_max,
                    "ancestor_cpu": window.ancestor_work.cpu_bound,
                    "descendant_rec": window.descendant_work.rec,
                    "descendant_rp": window.descendant_work.rp_max,
                    "descendant_cpu": window.descendant_work.cpu_bound,
                    "earliest_driver": window.earliest_driver,
                    "suffix_driver": window.suffix_driver,
                    "formal_deadline_lst": audit[task.task_id][node_id]["formal_static"]["lst"],
                    "lp_carry_occupancy_start": audit[task.task_id][node_id]["lp_instance_1"]["occupancy_start"],
                    "lp_carry_occupancy_end": audit[task.task_id][node_id]["lp_instance_1"]["occupancy_end"],
                })
        keys = sorted(set().union(*(set(value) for value in variants.values())))
        for key in keys:
            row = {"seed": sample["seed"], "task_id": key[0], "rp_id": key[1],
                   "m1_structural_zero": key in structural}
            for name, values in variants.items():
                cert = values.get(key)
                row[f"{name}_ell"] = None if cert is None else cert.selected.ell
                row[f"{name}_guard"] = None if cert is None else cert.selected.guard_start
                row[f"{name}_safe_fraction"] = None if cert is None else float(cert.selected.safe_fraction)
                row[f"{name}_guaranteed_fraction"] = None if cert is None else float(cert.selected.guaranteed_fraction)
            row["strict_new_A"] = row["baseline_guaranteed_fraction"] == 0 and row["A_windows_guaranteed_fraction"] > 0
            row["strict_new_B"] = row["baseline_guaranteed_fraction"] == 0 and row["B_guard_guaranteed_fraction"] > 0
            row["strict_new_C"] = row["baseline_guaranteed_fraction"] == 0 and row["C_both_guaranteed_fraction"] > 0
            row["failure_reason_C"] = _failure_reason(variants["C_both"].get(key), responses[key[0]])
            cert_rows.append(row)
        sample_cert_rows = [row for row in cert_rows if row["seed"] == sample["seed"]]
        sample_node_rows = [row for row in node_rows if row["seed"] == sample["seed"]]
        sample_rows.append({
            "seed": sample["seed"], "hyperperiod_ms": next(row["hyperperiod_ms"] for row in saved["rows"] if row["seed"] == sample["seed"] and row["cohort"] == "paper_experiment"),
            "nodes": len(sample_node_rows), "strictly_tightened_nodes": sum(row["width_reduction"] > 0 for row in sample_node_rows),
            "old_width_mean": mean(row["old_width"] for row in sample_node_rows),
            "new_width_mean": mean(row["new_width"] for row in sample_node_rows),
            "baseline_nonzero": sum(row["baseline_guaranteed_fraction"] > 0 for row in sample_cert_rows),
            "A_nonzero": sum(row["A_windows_guaranteed_fraction"] > 0 for row in sample_cert_rows),
            "B_nonzero": sum(row["B_guard_guaranteed_fraction"] > 0 for row in sample_cert_rows),
            "C_nonzero": sum(row["C_both_guaranteed_fraction"] > 0 for row in sample_cert_rows),
            "baseline_coverage": sum(row["baseline_guaranteed_fraction"] for row in sample_cert_rows),
            "A_coverage": sum(row["A_windows_guaranteed_fraction"] for row in sample_cert_rows),
            "B_coverage": sum(row["B_guard_guaranteed_fraction"] for row in sample_cert_rows),
            "C_coverage": sum(row["C_both_guaranteed_fraction"] for row in sample_cert_rows),
            "structural_zero": len(structural),
            "structural_recovered_C": sum(row["m1_structural_zero"] and row["C_both_guaranteed_fraction"] > 0 for row in sample_cert_rows),
            "elapsed_seconds": elapsed, "peak_memory_bytes": peak,
            "expanded_hyperperiod_jobs": 0,
        })
    return node_rows, cert_rows, sample_rows


def _verify_research1():
    adapted = r1.adapt_case(r1.load_experiment4_case())
    raw = json.loads(r1.SOURCE.read_text(encoding="utf-8")); power = r1._power(adapted)
    rows = []; violations = []
    for name, mapping in raw["mappings"].items():
        analysis = r1.analyze_static_mapping(adapted.base_tasks, adapted.platform,
                                             r1._mapping(mapping), adapted.capabilities)
        tasks = analysis.mapped_tasks; by_id = {task.task_id: task for task in tasks}
        responses = integer_response_bounds(analysis.rta_result)
        old = {task.task_id: calculate_node_windows(task, responses[task.task_id]) for task in tasks}
        detailed = {task.task_id: calculate_resource_aware_windows(task, responses[task.task_id], adapted.platform) for task in tasks}
        new = _base_windows(detailed); certs = _certs(tasks, responses, new, True)
        evaluator = BudgetedEvaluator.create(tasks, adapted.platform, power); exact = evaluator.run(10000)
        trace = exported_intervals(evaluator); checked_nodes = checked_guards = checked_certs = 0
        for job in evaluator.schedule.jobs.values():
            task = by_id[job.job.task_id]; release = job.job.release_time
            if not (exact.cycle_start_ms <= release and release + responses[task.task_id] <= exact.cycle_start_ms + exact.cycle_length_ms):
                continue
            for node_id, window in detailed[task.task_id].items():
                actual = job.node_schedules[node_id].fpga_interval.config_start - release
                checked_nodes += 1
                if not window.new_earliest <= actual <= window.new_latest:
                    violations.append({"candidate": name, "kind": "node_window", "task_id": task.task_id, "node_id": node_id, "release": release, "actual": actual, "window": asdict(window)})
            for rp in {window.rp_id for window in new[task.task_id].values()}:
                guard, _, _ = target_guard(task, rp, new[task.task_id], resource_guard=True)
                actual_last = max(job.node_schedules[node_id].fpga_interval.config_end - release for node_id, window in new[task.task_id].items() if window.rp_id == rp)
                checked_guards += 1
                if actual_last < guard:
                    violations.append({"candidate": name, "kind": "guard", "task_id": task.task_id, "rp_id": rp, "release": release, "actual_last": actual_last, "guard": guard})
        for key, cert in certs.items():
            if cert.selected.guaranteed_fraction == 0: continue
            target = by_id[key[0]]; rp_rows = [x for x in trace if x.resource_kind == "rp" and x.resource_id == key[1]]
            configs = [x for x in rp_rows if x.event_type == "fpga_configuration"]
            for job in evaluator.schedule.jobs.values():
                if job.job.task_id != target.task_id: continue
                release = job.job.release_time; start = release + responses[target.task_id]; end = start + cert.selected.ell; guard = release + cert.selected.guard_start
                if not (exact.cycle_start_ms <= guard and end <= exact.cycle_start_ms + exact.cycle_length_ms): continue
                if any(release_is_dangerous(target_release=release, target=target, other=by_id[risk.task_id], risk=risk) for risk in cert.selected.interferers): continue
                checked_certs += 1; reasons = []
                if any(x.start < end and x.end > start for x in rp_rows): reasons.append("RP_not_idle")
                if any(x.task_id != target.task_id and x.start < end and x.end > guard for x in configs): reasons.append("foreign_config")
                resident = max((x for x in configs if x.end <= start), key=lambda x: x.end, default=None)
                if resident is None or resident.task_id != target.task_id: reasons.append("resident")
                if reasons: violations.append({"candidate": name, "kind": "certificate", "task_id": key[0], "rp_id": key[1], "release": release, "reasons": reasons})
        rows.append({"candidate": name, "checked_nodes": checked_nodes, "checked_guards": checked_guards, "checked_certificates": checked_certs, "violations": sum(v["candidate"] == name for v in violations)})
    return rows, violations


def _write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)


def run():
    saved = json.loads(SAVED.read_text(encoding="utf-8"))
    nodes, certs, samples = _research2(saved)
    research1, violations = _verify_research1()
    reductions = [row["width_reduction"] for row in nodes]
    from collections import Counter
    failure_reasons = Counter(row["failure_reason_C"] for row in certs)
    structural_failure_reasons = Counter(
        row["failure_reason_C"] for row in certs if row["m1_structural_zero"])
    summary = {
        "research2_samples": len(samples), "research2_nodes": len(nodes),
        "strictly_tightened_nodes": sum(value > 0 for value in reductions),
        "old_width_mean": mean(row["old_width"] for row in nodes),
        "new_width_mean": mean(row["new_width"] for row in nodes),
        "old_width_mean_of_sample_means": mean(row["old_width_mean"] for row in samples),
        "new_width_mean_of_sample_means": mean(row["new_width_mean"] for row in samples),
        "width_reduction_mean": mean(reductions), "width_reduction_median": median(reductions),
        "width_reduction_p75": _percentile(reductions, .75),
        "width_reduction_p90": _percentile(reductions, .90),
        "width_reduction_max": max(reductions),
        "strict_E_improvements": sum(row["E_new"] > row["E_old"] for row in nodes),
        "strict_L_improvements": sum(row["L_new"] < row["L_old"] for row in nodes),
        "earliest_driver_counts": dict(Counter(row["earliest_driver"] for row in nodes)),
        "suffix_driver_counts": dict(Counter(row["suffix_driver"] for row in nodes)),
        "strict_guard_improvements": sum((row["B_guard_guard"] or 0) > (row["baseline_guard"] or 0) for row in certs),
        "max_guard_improvement": max((row["B_guard_guard"] or 0) - (row["baseline_guard"] or 0) for row in certs),
        "baseline_nonzero": sum(row["baseline_guaranteed_fraction"] > 0 for row in certs),
        "A_nonzero": sum(row["A_windows_guaranteed_fraction"] > 0 for row in certs),
        "B_nonzero": sum(row["B_guard_guaranteed_fraction"] > 0 for row in certs),
        "C_nonzero": sum(row["C_both_guaranteed_fraction"] > 0 for row in certs),
        "baseline_coverage": sum(row["baseline_guaranteed_fraction"] for row in certs),
        "A_coverage": sum(row["A_windows_guaranteed_fraction"] for row in certs),
        "B_coverage": sum(row["B_guard_guaranteed_fraction"] for row in certs),
        "C_coverage": sum(row["C_both_guaranteed_fraction"] for row in certs),
        "m1_structural_zero": sum(row["m1_structural_zero"] for row in certs),
        "m1_structural_recovered_C": sum(row["m1_structural_zero"] and row["C_both_guaranteed_fraction"] > 0 for row in certs),
        "strict_new_A": sum(row["strict_new_A"] for row in certs),
        "strict_new_B": sum(row["strict_new_B"] for row in certs),
        "strict_new_C": sum(row["strict_new_C"] for row in certs),
        "failure_reason_counts": dict(failure_reasons),
        "structural_zero_failure_reason_counts": dict(structural_failure_reasons),
        "average_seconds": mean(row["elapsed_seconds"] for row in samples),
        "max_peak_memory_bytes": max(row["peak_memory_bytes"] for row in samples),
        "expanded_hyperperiod_jobs": 0,
        "research1_mappings": len(research1),
        "research1_checked_nodes": sum(row["checked_nodes"] for row in research1),
        "research1_checked_guards": sum(row["checked_guards"] for row in research1),
        "research1_checked_certificates": sum(row["checked_certificates"] for row in research1),
        "research1_violations": len(violations),
    }
    out = HERE / "output" / "resource_aware"; out.mkdir(parents=True, exist_ok=True)
    data = {"summary": summary, "samples": samples, "nodes": nodes,
            "certificates": certs, "research1": research1, "violations": violations}
    (out / "validation.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    _write_csv(out / "nodes.csv", nodes); _write_csv(out / "certificates.csv", certs)
    _write_csv(out / "samples.csv", samples); _write_csv(out / "research1.csv", research1)
    return summary


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
