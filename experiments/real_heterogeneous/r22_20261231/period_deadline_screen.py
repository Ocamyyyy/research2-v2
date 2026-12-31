"""Fixed, small scene matrix. Coverage selects scenes, never inferior mappings."""
import argparse
from copy import deepcopy
import pickle
from pathlib import Path

from .model_suite import DEFAULT,load,prepare,protocol,clean
from .model_protocol import ModelEvaluator
from .parameters import sha
from .screen import references
from experiments.real_heterogeneous.period_joint_screen.core import read,save,key,facts,identity
from experiments.real_heterogeneous.eo_priority.runner import csv_rows
from experiments.real_heterogeneous.eo_priority.metrics import components
from experiments.real_heterogeneous.pilot_scenarios import reference_mapping


MATRIX=((75001,70000),(75001,75000),(90001,80000),(90001,90000),
        (105001,90000),(105001,105000),(120001,105000),(120001,120000),
        (150001,130000),(150001,150000))


def evaluate_scenes(source,output,resume=False):
    output.mkdir(parents=True,exist_ok=True)
    cache=source/'search/QHA_s92511_b384/evaluations/experiment_cache.pkl'
    old=pickle.loads(cache.read_bytes())['records']
    historical=[r for r in old.values() if r.experiment_qualification['qualified']]
    manifest=dict(source_input_sha256=sha(source/'input.json'),source_pool_sha256=sha(cache),
        matrix=MATRIX,hard_eo=(60001,60000),soft_periods=(15000,60000),soft_offsets=(7300,14800),
        old_nominal_candidates=len(historical),keep_all_resource_eligibility=True,
        optimization_objective='UNCHANGED_BOUND_UPPER',scene_acceptance=['FFT','ImageMake','NMS'],
        no_m2_filter_on_mapping_evaluation=True,not_a_complete_mapping_search=True)
    manifest=clean(manifest)
    if (output/'manifest.json').exists() and read(output/'manifest.json')!=manifest:
        raise ValueError('Scene screening source/matrix changed')
    save(output/'manifest.json',manifest)
    rows=[]
    for index,(period,deadline) in enumerate(MATRIX,1):
        folder=output/f's{period}_d{deadline}'
        if resume and (folder/'screen_result.json').exists():
            rows.append(read(folder/'screen_result.json'));print('SCENE SKIP',index,'/',len(MATRIX),folder.name,flush=True);continue
        c=deepcopy(load(DEFAULT));c.update(sar_period=period,sar_deadline=deadline)
        model=prepare(c,folder);save(folder/'config.json',c)
        ev=ModelEvaluator(model,folder/'evaluations',protocol(c))
        reference_pool=list(references(model));reference_keys={key(m) for name,m in reference_pool}
        pool=[*reference_pool,*[(f'PRIOR_{identity(r.mapping)}',r.mapping) for r in historical]]
        seen=set();records=[]
        for name,mapping in pool:
            if key(mapping) in seen:continue
            seen.add(key(mapping));r=ev(name,mapping);records.append(r)
            if len(records)%40==0:print(f'[SCENE {index:02}/{len(MATRIX):02}] {folder.name} | Evaluated {len(records)}',flush=True)
        valid=[r for r in records if r.rta_schedulable and r.bounds]
        baseline_pool=[r for r in valid if key(r.mapping) in reference_keys]
        baseline=min(baseline_pool,key=lambda r:(sum(n.occupancy_time() for t in r.mapped_tasks for n in t.nodes.values()),repr(key(r.mapping)))) if baseline_pool else None
        winner=min(valid,key=lambda r:r.bounds.intersection.upper_mw) if valid else None
        def detail(r):
            return None if r is None else dict(**facts(r,model),nominal=r.experiment_qualification)
        result=dict(case=folder.name,sar_period=period,sar_deadline=deadline,evaluated=len(records),
            rta_pass=len(valid),pool_winner=detail(winner),public_reference_baseline=detail(baseline),
            source='REFERENCE_POOL_MINIMUM_NOT_SEARCH_WINNER',actual_trace_verified=False)
        if winner and baseline:
            margin=min((t.deadline-winner.rta_result.task_results[t.task_id].worst_response_time)/t.deadline for t in winner.mapped_tasks)
            functions=set(winner.experiment_qualification['nominal_functions'])
            result.update(minimum_hard_margin_ratio=margin,
                desired_nominal_functions=functions=={'FFT','ImageMake','NMS'},
                winner_has_m2='M2' in functions,
                gain_lower_percent=100*(1-winner.bounds.intersection.upper_mw/baseline.bounds.intersection.lower_mw),
                gain_upper_percent=100*(1-winner.bounds.intersection.lower_mw/baseline.bounds.intersection.upper_mw))
            result['promising_for_trace']=result['desired_nominal_functions'] and margin>=.05
            # Same public reference initial condition for all later algorithms.
            save(folder/'screen_baseline_components.json',components(baseline))
            save(folder/'screen.json',dict(status='TRACE_NOT_YET_RUN',formal_ready=False,
                reference_winner=detail(winner),time_first_feasible_baseline=detail(baseline),
                raw_time_first_mapping={f'{k[0]}:{k[1]}':v for k,v in reference_mapping(model,'time_first').items()},
                not_a_completed_search_winner=True,coverage_is_constraint_not_secondary_objective=True))
        csv_rows(folder/'screen_candidates.csv',[detail(r) for r in records])
        save(folder/'screen_result.json',clean(result));rows.append(clean(result))
        save(output/'summary.json',rows);csv_rows(output/'scenes.csv',rows)
        print(f'[SCENE {index:02}/{len(MATRIX):02}] COMPLETE {folder.name} | RTA {len(valid)}/{len(records)} | Upper {None if winner is None else winner.bounds.intersection.upper_mw} | Desired {result.get("desired_nominal_functions")} | Gain {result.get("gain_lower_percent")}',flush=True)
    return rows


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,default=Path('experiments/real_heterogeneous/output/r22_model_004'))
    p.add_argument('--output',type=Path,default=Path('experiments/real_heterogeneous/output/r22_joint_period_screen_001'))
    p.add_argument('--resume',action='store_true');a=p.parse_args();evaluate_scenes(a.source,a.output,a.resume)
