"""Budgeted large-H evidence: no H expansion, no PARTIAL-as-EXACT shortcut."""
import argparse
from dataclasses import asdict
from math import gcd, lcm
from pathlib import Path
from time import perf_counter
import tracemalloc

from ..inputs import Chapter4Input
from ..pilot_scenarios import evaluate, save
from ..algorithm import exact_check
from .cases import fast_coverage_mapping, named_from_interface, named_mapping


def diagnose(config, output, budgets=(128,512,2048), *, resume=False, mapping_interface=None):
    if output.exists() and not resume: raise FileExistsError(output)
    if not budgets or any(b <= 0 for b in budgets) or list(budgets) != sorted(set(budgets)):
        raise ValueError('Cumulative budgets must be distinct, positive and increasing')
    model = Chapter4Input(config); periods = [t.period for t in model.hard_tasks]
    from ..pilot_scenarios import read
    mapping = (named_mapping(model,named_from_interface(read(mapping_interface))) if mapping_interface
               else fast_coverage_mapping(model))
    output.mkdir(parents=True, exist_ok=resume)
    manifest = {'input_sha256': model.input_sha256, 'scope': 'cumulative event-boundary budgets',
                'mapping': [[*key,rid] for key,rid in sorted(mapping.items())]}
    if resume and read_json_if_exists(output/'manifest.json') != manifest:
        raise ValueError('Large-H resume input mismatch')
    save(output/'manifest.json', manifest)
    record = evaluate(model, mapping, 'large_h_mapping_validation')
    if record.bounds is None: raise ValueError('No RTA-proven mapping with valid energy bounds')
    checkpoint = output/'exact_checkpoint.pkl'; completed = 0
    previous = read_json_if_exists(output/'large_h.json')
    rows = (previous['stages'] if previous else read_json_if_exists(output/'stages.json') or []) if resume else []
    tracemalloc.start()
    if resume and checkpoint.exists():
        from experiments.budgeted_long_term_energy.evaluator import BudgetedEvaluator
        engine = BudgetedEvaluator.load(checkpoint); result = engine.result(); completed = result.processed_boundaries
    for target in budgets:
        if target <= completed:
            print(f'LARGE H | SKIP budget {target} | saved boundaries {completed}', flush=True)
            continue
        started = perf_counter()
        engine, result = exact_check(record, model.platform, record.energy_power, target-completed,
                                     checkpoint_path=checkpoint if checkpoint.exists() else None)
        completed = result.processed_boundaries
        engine.save(checkpoint)
        row = {'cumulative_budget': target, 'status': result.status.value,
            'processed_boundaries': completed, 'processed_events': result.processed_events,
            'simulated_ticks': result.simulated_time_ms, 'seconds': perf_counter()-started,
            'lower_mw': record.bounds.intersection.lower_mw, 'upper_mw': record.bounds.intersection.upper_mw,
            'finite_window_mean_mw': result.finite_window_average_mw,
            'long_term_exact_mw': result.long_run_average_mw,
            'resident': engine.resident, 'arrival_mode': engine.arrival_mode,
            'jobs_created': len(engine.schedule.jobs), 'queued_events': len(engine.temporary.event_table),
            'snapshots': len(engine.states), 'peak_traced_python_bytes': tracemalloc.get_traced_memory()[1]}
        rows.append(row)
        save(output/'stages.json', rows)
        print(f'LARGE H | Budget {target} | {result.status.value} | events {result.processed_events} | '
              f'time {result.simulated_time_ms}/{lcm(*periods)} ticks | '
              f'Bounds [{row["lower_mw"]},{row["upper_mw"]}]', flush=True)
        if result.status.value == 'EXACT': break
    tracemalloc.stop()
    # Independent continuous-budget run verifies actual state continuation.
    continuous, truth = exact_check(record, model.platform, record.energy_power, completed)
    same = (engine.states[-1] == continuous.states[-1] and engine.totals == continuous.totals
            and engine.event_signatures == continuous.event_signatures
            and engine.next_job_ids == continuous.next_job_ids and engine.resident == continuous.resident
            and result.processed_events == truth.processed_events)
    if not same: raise RuntimeError('Segmented continuation differs from a continuous run')
    summary = {'config': str(config), 'input_sha256': model.input_sha256,
        'hard_periods_ticks': periods, 'gcd_ticks': gcd(*periods), 'H_ticks': lcm(*periods),
        'tick_ns': model.config['tick_ns'], 'jobs_per_H': sum(lcm(*periods)//p for p in periods),
        'nodes_per_H': sum(len(t.nodes)*(lcm(*periods)//t.period) for t in model.hard_tasks),
        'continuation_equal_to_continuous': same, 'stages': rows,
        'continuous_verification_boundaries': truth.processed_boundaries,
        'scope': 'FINITE_BUDGET_DIAGNOSTIC; finite mean never used to tighten safe bounds'}
    save(output/'large_h.json', summary)
    return summary


def read_json_if_exists(path):
    import json
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else None


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--config', type=Path, required=True); p.add_argument('--output', type=Path, required=True)
    p.add_argument('--budgets', type=int, nargs='+', default=[128,512,2048])
    p.add_argument('--resume', action='store_true')
    p.add_argument('--mapping-interface',type=Path)
    a = p.parse_args(); diagnose(a.config, a.output, tuple(a.budgets), resume=a.resume,
                               mapping_interface=a.mapping_interface)


if __name__ == '__main__': main()
