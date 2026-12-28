"""Read-only frozen-input/trace audit. Optional single RTA; no simulation/search."""
import argparse
import hashlib
import json
from pathlib import Path

from experiments.real_heterogeneous.inputs import Chapter4Input
from experiments.real_heterogeneous.eo_priority.cases import named_mapping, named_from_interface
from experiments.real_heterogeneous.eo_priority.deployment_assessment import assess
from experiments.real_heterogeneous.pilot_scenarios import read, evaluate, describe

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT/'experiments/real_heterogeneous/eo_priority'
ARCHIVE = BASE/'results/studies/natural_eo15_search64'


def check(*, check_rta=False):
    model = Chapter4Input(BASE/'configs/short_eo15_unconstrained.json')
    interface_path = ARCHIVE/'soft_60000/runtime_interface.json'
    interface = read(interface_path)
    mapping = named_mapping(model, named_from_interface(interface))
    assert len(mapping) == 39
    assert all(r in model.capabilities[k].allowed_resources for k, r in mapping.items())
    assert [len(t.nodes) for t in model.tasks] == [8, 31, 6]
    assert model.task_names == {0: 'hard_eo', 1: 'hard_sar', 2: 'soft_eo'}
    assert [(t.period, t.deadline, t.phase) for t in model.hard_tasks] == [
        (15007, 15000, 0), (120011, 120000, 0)]
    assert model.soft_tasks[0].period == 60000 and model.soft_tasks[0].phase == 7300
    summary = read(ARCHIVE/'summary.json')
    mixed_path = ARCHIVE/'unconstrained_trace/mixed_runtime.json'
    trace_path = ARCHIVE/'unconstrained_trace/runtime_trace.json'
    mixed, trace = read(mixed_path), read(trace_path)
    record = evaluate(model, mapping, 'handoff_frozen_winner') if check_rta else None
    proven = record.rta_schedulable if record is not None else summary['winner']['rta_feasible']
    files = [BASE/'configs/short_eo15_unconstrained.json',
             BASE/'configs/natural_eo15_formal.json', interface_path, mixed_path, trace_path]
    return {
        'schema': 'chapter4-main-scene-handoff-v1',
        'input_sha256': model.input_sha256,
        'sources_validated_by_input_loader': model.sources,
        'sha256': {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
        'assessment': assess(mixed, trace, rta_proven=proven),
        'rta_recomputed': check_rta,
        'rta_and_bounds': describe(record, model) if record is not None else summary['winner'],
        'long_term_status': summary['status'],
        'long_term_exact_mw': summary['cycle'].get('average_power_mw') if summary['status']=='EXACT' else None,
        'trace_ticks': mixed['ticks'], 'hard_jobs_completed': len(mixed['hard_completions']),
        'soft_jobs_completed': len(mixed['soft_completions']),
        'rm_compute_instances_started': mixed['rm_compute_instances_started'],
        'rm_switches_between_compute_instances': mixed['rm_switches_between_compute_instances'],
        'soft_reuse_batches_observed': mixed['soft_reuse_batches'],
        'candidate_only_not_final_formal_optimization': True,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--check-rta', action='store_true')
    p.add_argument('--output', type=Path)
    a = p.parse_args()
    value = check(check_rta=a.check_rta)
    text = json.dumps(value, ensure_ascii=False, indent=2)
    if a.output:
        if a.output.exists(): raise FileExistsError(a.output)
        a.output.parent.mkdir(parents=True, exist_ok=True)
        a.output.write_text(text+'\n', encoding='utf-8')
    print(json.dumps({k: value[k] for k in ('assessment','rta_recomputed','long_term_status',
        'trace_ticks','hard_jobs_completed','soft_jobs_completed')}, ensure_ascii=False, indent=2))
    return 0 if value['assessment']['finite_model_evidence_pass'] else 1


if __name__ == '__main__': raise SystemExit(main())
