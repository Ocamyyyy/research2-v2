"""Run the budgeted evaluator on all 24 formal research-1 mappings."""
from __future__ import annotations
import csv,json
from pathlib import Path
from time import perf_counter
from experiments.hard_only_multi_job_trace.energy_model import FPGAProfile,InitialRPState,PowerConfiguration
from experiments.research1_hard_reconfiguration.research1_adapter import adapt_case,load_experiment4_case
from src.static_mapping_adapter import analyze_static_mapping
from .evaluator import BudgetedEvaluator

HERE=Path(__file__).resolve().parent
SOURCE=HERE.parent/'research1_hard_reconfiguration'/'output'/'validation_results.json'

def _mapping(raw):return {(int(x['task_id']),int(x['node_id'])):int(x['resource_id']) for x in raw}
def _power(adapted):
    return PowerConfiguration(adapted.cpu_dynamic_power_mw,
        {k:FPGAProfile(v.idle_power_mw,v.dynamic_power_mw) for k,v in adapted.power.profiles.items()},
        {rp:InitialRPState(profile,adapted.power.unconfigured_idle_power_mw if profile is None else adapted.power.profiles[profile].idle_power_mw) for rp,profile in adapted.power.initial_rp_states.items()},
        adapted.power.unconfigured_idle_power_mw)

def main():
    adapted=adapt_case(load_experiment4_case()); raw=json.loads(SOURCE.read_text(encoding='utf-8')); power=_power(adapted)
    rows=[]
    for candidate,items in raw['mappings'].items():
        analysis=analyze_static_mapping(adapted.base_tasks,adapted.platform,_mapping(items),adapted.capabilities)
        row={'candidate':candidate,'rta':analysis.schedulable}
        if analysis.schedulable:
            short=BudgetedEvaluator.create(analysis.mapped_tasks,adapted.platform,power).run(25)
            evaluator=BudgetedEvaluator.create(analysis.mapped_tasks,adapted.platform,power)
            started=perf_counter(); result=evaluator.run(10000); elapsed=perf_counter()-started
            row.update(status=result.status.value,hyperperiod_ms=evaluator.hyperperiod,cycle_start_ms=result.cycle_start_ms,
                cycle_length_ms=result.cycle_length_ms,cycle_k_h=result.cycle_k_h,exact_mw=result.long_run_average_mw,
                boundaries=result.processed_boundaries,events=result.processed_events,elapsed_seconds=elapsed,
                validation_cycles=len(evaluator.validation_cycle_ends),short_25_boundary_mw=short.finite_window_average_mw)
        rows.append(row)
    representative=next(x for x in rows if x['candidate']=='sample_016_p40')
    reference=3644.682591
    exact_rows=[x for x in rows if x.get('status')=='EXACT']; comparable=inversions=0
    for i,left in enumerate(exact_rows):
        for right in exact_rows[i+1:]:
            short_delta=left['short_25_boundary_mw']-right['short_25_boundary_mw']; exact_delta=left['exact_mw']-right['exact_mw']
            if abs(short_delta)<1e-9 or abs(exact_delta)<1e-9:continue
            comparable+=1; inversions+=short_delta*exact_delta<0
    summary={'candidates':len(rows),'rta_feasible':sum(x['rta'] for x in rows),
        'exact':sum(x.get('status')=='EXACT' for x in rows),'sample_016_p40':representative,
        'reference_mw':reference,'reference_absolute_error_mw':abs(representative['exact_mw']-reference),
        'short_window_comparable_pairs':comparable,'short_window_inversions':inversions,
        'short_window_inversion_ratio':None if not comparable else inversions/comparable}
    out=HERE/'output';out.mkdir(exist_ok=True)
    (out/'research1_results.json').write_text(json.dumps({'summary':summary,'rows':rows},indent=2),encoding='utf-8')
    with (out/'research1_results.csv').open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=sorted({k for row in rows for k in row}));w.writeheader();w.writerows(rows)
    print(json.dumps(summary))
if __name__=='__main__':main()
