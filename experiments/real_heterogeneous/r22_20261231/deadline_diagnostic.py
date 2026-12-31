"""Reevaluate the existing nominally eligible pool; no new mapping search."""
import argparse
import pickle
from pathlib import Path
from .parameters import sha
from .model_suite import clean
from experiments.real_heterogeneous.inputs import Chapter4Input
from experiments.real_heterogeneous.pilot_scenarios import evaluate,write_config,read,save
from experiments.real_heterogeneous.period_joint_screen.core import facts
from experiments.real_heterogeneous.period_joint_screen.dual_soft_comparison import semantic_config
from experiments.real_heterogeneous.eo_priority.runner import csv_rows


def run(source,output):
    output.mkdir(parents=True,exist_ok=False)
    model=Chapter4Input(source/'input.json')
    cache=source/'search/QHA_s92511_b384/evaluations/experiment_cache.pkl'
    records=pickle.loads(cache.read_bytes())['records']
    pool=[r for r in records.values() if r.experiment_qualification['qualified']]
    save(output/'manifest.json',dict(source=str(source),source_input_sha256=sha(source/'input.json'),
        pool_sha256=sha(cache),original_candidates=len(records),nominal_eligible=len(pool),
        deadlines=[120000,90000],only_sar_deadline_changed=True,no_new_mapping_search=True))
    summaries=[]
    for deadline in (120000,90000):
        folder=output/f'd{deadline}';folder.mkdir()
        config=semantic_config(model)
        for t in config['tasks']:
            if t['name']=='hard_sar':t['deadline_ticks']=deadline
        config['scenario']['tasks']['hard_sar']['deadline_ticks']=deadline
        write_config(folder/'input.json',config)
        adapted=Chapter4Input(folder/'input.json');rows=[];best=None
        for i,old in enumerate(pool,1):
            r=evaluate(adapted,old.mapping,f'POOL_{i}')
            row=facts(r,adapted);row['nominal_functions']=old.experiment_qualification['nominal_functions']
            rows.append(row)
            if r.rta_schedulable and r.bounds and (best is None or r.bounds.intersection.upper_mw<best[0].bounds.intersection.upper_mw):best=(r,row)
            if i%10==0 or i==len(pool):print('DEADLINE',deadline,'evaluated',i,'/',len(pool),'best',None if best is None else best[0].bounds.intersection.upper_mw,flush=True)
        csv_rows(folder/'candidates.csv',rows)
        valid=[r for r in rows if r['rta_pass'] and r['upper_mw'] is not None]
        m2=[r for r in valid if 'M2' in r['nominal_functions']]
        summary=dict(deadline=deadline,evaluated=len(rows),rta_pass=len(valid),m2_feasible=len(m2),
            pool_winner=None if best is None else best[1],not_a_new_384_search_winner=True,
            actual_mixed_trace_not_run=True,EXACT=None)
        save(folder/'summary.json',clean(summary));summaries.append(summary)
    save(output/'summary.json',clean(summaries))
    print('DIAGNOSTIC COMPLETE',output,flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,default=Path('experiments/real_heterogeneous/output/r22_model_004'))
    p.add_argument('--output',type=Path,default=Path('experiments/real_heterogeneous/output/r22_sar_deadline_diagnostic_001'))
    a=p.parse_args();run(a.source,a.output)
