"""Small targeted reference expansion; formal evaluator remains the only score."""
from collections import defaultdict
from fractions import Fraction as F
from itertools import product

from .screen import OUT
from experiments.real_heterogeneous.period_joint_screen.core import read,save,Chapter4Input,Evaluation,facts,key
from experiments.real_heterogeneous.pilot_scenarios import reference_mapping
from experiments.real_heterogeneous.eo_priority.runner import csv_rows


def run():
    rows=[];cases=[]
    for path in sorted((OUT/'scene_screen').glob('*/input.json')):
        model=Chapter4Input(path);ev=Evaluation(model,path.parent/'eval');cpu=reference_mapping(model,'cpu_first')
        groups=defaultdict(list);gains={};cost={}
        for k,n in model.definitions.items():
            if model.task_names[k[0]]!='hard_sar' or '10' not in n['implementations']:continue
            i=n['implementations']['10']
            if i.get('rm')!='FFT':continue
            old=n['implementations'][str(cpu[k])]
            before=F(str(old['compute_power_mw']))*sum(b-a for a,b in old['activity']['compute_intervals'])
            after=F(str(model.config['rp_rm_power']['10']['FFT']['dynamic_increment_mw']))*sum(b-a for a,b in i['activity']['compute_intervals'])
            group=i['parameter_key'];groups[group].append(k);gains[k]=before-after;cost[k]=i['execution_upper']+i['dpr_upper']
        groups=[sorted(v) for _,v in sorted(groups.items())];task=next(t for t in model.hard_tasks if model.task_names[t.task_id]=='hard_sar')
        frontier=[]
        for counts in product(*(range(len(g)+1) for g in groups)):
            selected=[k for g,c in zip(groups,counts) for k in g[:c]]
            if sum(cost[k] for k in selected)>task.period:continue
            gain=sum((gains[k] for k in selected),F(0))/task.period
            delta=gain-F('42.301')
            if delta<=0:continue
            m=dict(cpu)
            for k in selected:m[k]=10
            if key(m) in ev.cache:continue
            frontier.append((delta,m,counts))
        for rank,(delta,m,counts) in enumerate(sorted(frontier,key=lambda z:(-z[0],z[2]))[:8],1):
            r=ev('MEASURED_ENERGY_FRONTIER_'+str(rank),m)
            rows.append(dict(case=path.parent.name,optimistic_fft_net_gain_mw=float(delta),group_counts=counts,
                **facts(r,model)))
        valid=[r for r in ev.cache.values() if r.rta_schedulable and r.bounds]
        winner=min(valid,key=lambda r:r.bounds.intersection.upper_mw)
        cases.append(dict(case=path.parent.name,optimistic_positive_patterns=len(frontier),
            additional_references=min(8,len(frontier)),best_after_targeted_expansion=facts(winner,model),
            completed_384_search=False,backend_deployment_certified=False))
        print('[R22 ENERGY FRONTIER]',path.parent.name,'additional',min(8,len(frontier)),
            'best',winner.bounds.intersection.upper_mw,flush=True)
    save(OUT/'targeted_frontier.json',dict(cases=cases,candidates=rows));csv_rows(OUT/'targeted_frontier.csv',rows)
    return cases


if __name__=='__main__':run()
