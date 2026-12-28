"""User-run paired formal comparison for one frozen screened period scene."""
import argparse
from itertools import product
from pathlib import Path
from time import perf_counter
import traceback
import hashlib

from experiments.real_heterogeneous.inputs import Chapter4Input
from experiments.real_heterogeneous.pilot_validation import mixed_trace
from experiments.real_heterogeneous.eo_priority.runner import trace_metrics,interface_for,csv_rows
from handoff.chapter4.formal_analysis.analysis import portable_interface
from .core import scene,read,save,write_config,Evaluation,key
from .runner import name,search_one


def run(config,output,*,dry_run=False,resume=False):
    c=read(config);output=Path(output)
    if c['coverage_constraint'] is not False or c['methods']!=['QHA','RANDOM','LLH_ONLY']:
        raise ValueError('Frozen unconstrained three-method protocol required')
    if c['frozen_search']!=dict(population=16,iterations=12,phase_iterations=1,elitism_ratio=.125,
                               operators=['LLH1','LLH2','LLH4','LLH5']) or c['operator_selection']!='fixed_uniform':
        raise ValueError('Frozen search protocol changed')
    p=c['scene'];candidate=scene(p['eo_period_ms'],p['sar_period_ms'],eo_deadline=p['eo_deadline_ms'],
        sar_deadline=p['sar_deadline_ms'],soft=c['soft_periods_ms'][0],offset=p['soft_offset_ms'])
    for source in [*candidate['sources'],*(t['graph_contract'] for t in candidate['tasks'])]:
        if hashlib.sha256(Path(source['path']).resolve().read_bytes()).hexdigest()!=source['sha256']:
            raise ValueError('Pinned input source SHA mismatch')
    matrix=list(product(c['methods'],c['search_seeds']))
    print(f'FORMAL PLAN | {len(matrix)} searches x {c["search_unique_budget"]} unique search candidates + '
          f'common deterministic local cap {c["local_candidate_cap"]} | '
          f'{len(matrix)*len(c["soft_periods_ms"])} mixed windows | no coverage filter',flush=True)
    if dry_run:return
    if output.exists():
        if not resume:raise FileExistsError(output)
        if read(output/'config.json')!=c:raise ValueError('Formal resume config changed')
    output.mkdir(parents=True,exist_ok=resume);save(output/'config.json',c)
    sid=name(p['eo_period_ms'],p['sar_period_ms'],p['eo_deadline_ms'],p['sar_deadline_ms'])
    case=output/'cases'/sid;case.mkdir(parents=True,exist_ok=True)
    if not (case/'input.json').exists():write_config(case/'input.json',candidate)
    rows=[]
    for i,(method,seed) in enumerate(matrix,1):
        label=f'[RUN {i:03d}/{len(matrix):03d}]';started=perf_counter()
        print(f'{label} START | {method} | SearchSeed {seed} | EO {p["eo_period_ms"]}/{p["eo_deadline_ms"]} '
              f'SAR {p["sar_period_ms"]}/{p["sar_deadline_ms"]}',flush=True)
        try:
            result=search_one(c,output,sid,method=method,seed=seed,run_label=label)
            folder=Path(result['folder']);window_results=[]
            if result['winner']:
                evaluation=Evaluation(Chapter4Input(case/'input.json'),folder/'evaluations')
                winner=evaluation.cache[key({tuple(map(int,k.split(':'))):v for k,v in result['winner']['mapping'].items()})]
                for j,period in enumerate(c['soft_periods_ms'],1):
                    target=folder/f'soft_{period}';target.mkdir(parents=True,exist_ok=True)
                    if (target/'mixed_runtime.json').exists() and read(target/'mixed_runtime.json')['ticks']>=c['runtime_ticks']:
                        m=read(target/'mixed_runtime.json');print(f'{label} [SKIP] VALIDATION {j}/{len(c["soft_periods_ms"])}',flush=True)
                    else:
                        print(f'{label} VALIDATION START {j}/{len(c["soft_periods_ms"])} | Soft T {period}',flush=True)
                        write_config(target/'input.json',scene(p['eo_period_ms'],p['sar_period_ms'],eo_deadline=p['eo_deadline_ms'],
                            sar_deadline=p['sar_deadline_ms'],soft=period,offset=p['soft_offset_ms']))
                        model=Chapter4Input(target/'input.json')
                        m,choice=mixed_trace(winner,model,target,c['runtime_ticks'],wall_seconds=c['runtime_wall_seconds'],
                            progress_callback=lambda e:print(f'{label} VALIDATION {j}/{len(c["soft_periods_ms"])} | '
                                f'Tick {e["ticks"]}/{e["target"]} | Hard {e["hard_completed"]} Soft {e["soft_completed"]}',flush=True))
                        m=trace_metrics(target,model)
                        save(target/'runtime_interface.json',portable_interface(interface_for(winner,model,choice,result['cycle'],
                            selection={'method':method,'search_seed':seed,'unique_budget':c['search_unique_budget'],
                                'common_local_cap':c['local_candidate_cap'],'objective':'BOUND_UPPER','coverage_constraint':False,
                                'winner_replaced_by_validation':False,'global_optimum_proven':False})))
                    window_results.append(dict(soft_period_ms=period,
                        status='COMPLETE' if m['ticks']>=c['runtime_ticks'] else 'INCOMPLETE_WALL_BUDGET',
                        ticks=m['ticks'],hard_misses=len(m['hard_misses']),hard_completed=len(m['hard_completions']),
                        soft_completed=len(m['soft_completions']),soft_requests=len(m['soft_release_attempts']),
                        rm_starts=m['rm_compute_instances_started'],rm_switches=m['rm_switches_between_compute_instances'],
                        rec_count=m['rec_operations_started'],soft_reuse=m['soft_reuse_batches'],
                        resource_utilization=m['resource_utilization'],seconds=m['seconds']))
                    print(f'{label} VALIDATION COMPLETE {j}/{len(c["soft_periods_ms"])} | {window_results[-1]["status"]}',flush=True)
            result={**result,'mixed':window_results,'invocation_seconds':perf_counter()-started}
        except Exception as exc:
            errors=output/'errors';errors.mkdir(exist_ok=True)
            (errors/f'{method}_{seed}.log').write_text(traceback.format_exc(),encoding='utf-8')
            result=dict(method=method,seed=seed,status='ERROR',error=f'{type(exc).__name__}: {exc}')
            print(f'{label} ERROR | {result["error"]}',flush=True)
        rows.append(result);save(output/'summary.json',rows)
        csv_rows(output/'runs.csv',[{k:v for k,v in r.items() if k not in ('winner','mixed','best_m2','best_without_m2')} for r in rows])
        print(f'{label} GLOBAL FINISHED {i}/{len(matrix)}',flush=True)
    return rows


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--dry-run',action='store_true');p.add_argument('--resume',action='store_true')
    a=p.parse_args();run(a.config,a.output,dry_run=a.dry_run,resume=a.resume)


if __name__=='__main__':main()
