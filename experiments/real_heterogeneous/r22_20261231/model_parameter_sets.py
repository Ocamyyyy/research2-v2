"""Materialize separately pinned A and historical B; never alter either source."""
import argparse
from copy import deepcopy
from pathlib import Path
from .parameters import ROOT,OUT as SOURCE,rows,valid,sha,r4
from .model_suite import DEFAULT,load
from experiments.real_heterogeneous.period_joint_screen.core import Chapter4Input,read,save,write_config
from experiments.real_heterogeneous.period_joint_screen.dual_soft_comparison import semantic_config


def run(output):
    output=Path(output);folder=output/'parameter_sets'
    if folder.exists():raise FileExistsError('Separate frozen parameter sets already exist')
    folder.mkdir(parents=True)
    c=load(DEFAULT);original=Chapter4Input(ROOT/c['parameter_input']);a=semantic_config(original)
    b=deepcopy(a);historical=read(SOURCE.parent/'r22_preparation_003/r22_parameter_review/historical_conservative_budget.json')
    budget={x['parameter_key']:x for x in historical['parameters']};raw=rows('raw_dpr_samples.csv')
    for t in b['tasks']:
        for n in t['nodes']:
            for i in n['implementations'].values():
                p=budget[i['parameter_key']];physical=r4.ceil_ticks(p['historical_max_ns'])
                i.update(execution_upper=r4.ceil_ticks(p['reservation_ns']),effective_reserved_ns=p['reservation_ns'],
                    proposed_scheduling_demand_ns=p['reservation_ns'],observed_max_ns=p['historical_max_ns'],
                    execution_lower=0,activity=dict(api_ticks=physical,compute_intervals=[[0,physical if i['kind']=='cpu' else (physical+1)//2]]),
                    bound_basis='HISTORICAL_B_SEPARATE_INPUT',activity_basis='historical max service/API; fixed 50% device activity, not reserve')
                if i['kind']=='fpga':
                    p=budget[i['dpr_parameter_key']];d=r4.ceil_ticks(p['historical_max_ns'])
                    witness=max((x for x in raw if x['parameter_key']==i['dpr_parameter_key'] and valid(x)),key=lambda x:int(x['demand_ns']))
                    load_ns=int(witness.get('load_envelope_us') or -1)*1000;restore_ns=int(witness.get('restore_us') or -1)*1000
                    if min(load_ns,restore_ns)<0:raise ValueError('Historical B phase evidence missing; no guessed zeros')
                    lt=min(d,r4.ceil_ticks(load_ns));rt=min(d-lt,r4.ceil_ticks(restore_ns))
                    i['activity'].update(prepare=d-lt-rt,transition=lt,restore=rt)
                    i.update(dpr_upper=r4.ceil_ticks(p['reservation_ns']),dpr_lower=0)
            cpu=[i for i in n['implementations'].values() if i['kind']=='cpu']
            if t['criticality']=='soft' and cpu:
                reserve=max(x['execution_upper'] for x in cpu);physical=max(x['activity']['api_ticks'] for x in cpu)
                for x in cpu:x['execution_upper']=reserve;x['activity']=dict(api_ticks=physical,compute_intervals=[[0,physical]])
    a['parameter_set_identity']='A_R22_MATCHED_MODE'
    b['parameter_set_identity']='B_HISTORICAL_2X3X'
    b['model_version']='r22-historical-B-independent-v1'
    write_config(folder/'input_A.json',a);write_config(folder/'input_B.json',b)
    save(folder/'manifest.json',dict(A_sha256=sha(folder/'input_A.json'),B_sha256=sha(folder/'input_B.json'),
        source_A_sha256=c['parameter_input_sha256'],source_B_budget_sha256=sha(SOURCE.parent/'r22_preparation_003/r22_parameter_review/historical_conservative_budget.json'),
        power_equal=a['rp_rm_power']==b['rp_rm_power'],device_activity_fraction='1/2',cache_inputs_distinct=True))
    # These are explicit independent experiment configs, not automatic B runs.
    for name in ('A','B'):
        alternate=deepcopy(c);alternate['parameter_input']=str((folder/f'input_{name}.json').resolve().relative_to(ROOT)).replace('\\','/')
        alternate['parameter_input_sha256']=sha(folder/f'input_{name}.json')
        save(folder/f'model_config_{name}.json',alternate)
    print('Independent A/B parameter sets pinned',folder,flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,default=ROOT/'experiments/real_heterogeneous/output/r22_model_003');a=p.parse_args();run(a.output)
