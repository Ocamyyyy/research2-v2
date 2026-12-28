"""Predeclared scenario screen: never constrain mapping RM coverage.

Winner selection is frozen BEFORE Soft mapping and trace validation. A failed
coverage assessment never replaces a search winner by a worse mapping.
"""
import argparse
from math import gcd,lcm
from pathlib import Path
import pickle

from ..inputs import Chapter4Input
from ..pilot_scenarios import save,write_config,read
from ..pilot_validation import mixed_trace
from ..soft_mapping import choose_soft_mapping
from .cases import derive_config
from .runner import one_run,trace_metrics
from .short_periods import rm_set

TARGET={(10,'FFT'),(10,'NMS'),(11,'M2'),(11,'ImageMake')}
NOMINALS=(10000,12000,15000,20000,30000,40000)


def run(output,budget=32,max_traces=2):
    if budget<1 or max_traces<0: raise ValueError('Invalid bounded screen budget')
    if output.exists(): raise FileExistsError(output)
    output.mkdir(parents=True);rows=[]
    protocol={'nominal_eo_periods_ms':NOMINALS,'actual_period_rule':'nominal+7 ms',
        'sar_period_ms':120011,'eo_deadline_rule':'nominal ms','budget':budget,'search_seed':91601,
        'coverage_constraint':False,'initial_policy':'TIME_FIRST','trace_limit':max_traces,
        'trace_ticks':130001,'trace_wall_seconds':45,
        'winner_rule':'lowest valid BOUND_UPPER BEFORE any trace; no replacement by coverage',
        'scenario_rule':'shortest EO period whose selected winner naturally passes workload coverage trace'}
    save(output/'protocol.json',protocol)
    for index,nominal in enumerate(NOMINALS,1):
        periods={'hard_eo':nominal+7,'hard_sar':120011}
        assert gcd(*periods.values())==1
        config=output/f'eo_{nominal+7}.json'
        write_config(config,derive_config(eo_deadline_ms=nominal,period_profile='CUSTOM_COPRIME',
                                        hard_periods_ms=periods))
        folder=output/f'search_{nominal+7}'
        result=one_run(config,folder,method='QHA',coverage=False,seed=91601,budget=budget,
            exact_budget=512,runtime_ticks=0,initial_policy='TIME_FIRST',label=f'[SCENE {index:02d}/{len(NOMINALS):02d}]')
        row={'eo_period_ms':nominal+7,'eo_deadline_ms':nominal,'sar_period_ms':120011,
            'hyperperiod_ms':lcm(*periods.values()),'config':str(config),'output':str(folder),
            'search_status':result['status'],'nominal_rm_set':[], 'trace_coverage':None}
        if 'winner' in result:
            model=Chapter4Input(config)
            cache=pickle.loads((folder/'candidate_cache.pkl').read_bytes())
            winner=next(r for r in cache.values() if r.candidate==result['winner']['candidate'])
            valid=[r for r in cache.values() if r.rta_schedulable and r.bounds is not None]
            assert winner.bounds.intersection.upper_mw == min(r.bounds.intersection.upper_mw for r in valid)
            choice,_=choose_soft_mapping(winner.mapped_tasks,model.soft_tasks,model.platform,
                                        {k:v for k,v in model.capabilities.items() if k[0]>=2})
            union=rm_set([*winner.mapped_tasks,*choice['tasks']])
            row.update(winner=winner.candidate,nominal_rm_set=sorted(union),
                nominal_four_rm=TARGET <= union,soft_choice=choice['id'],
                lower_mw=winner.bounds.intersection.lower_mw,upper_mw=winner.bounds.intersection.upper_mw)
        rows.append(row);save(output/'scenarios.json',rows)
    count=0
    for row in rows:
        if not row.get('nominal_four_rm') or count>=max_traces: continue
        count+=1
        model=Chapter4Input(row['config']);folder=Path(row['output']);target=folder/'natural_trace';target.mkdir()
        cache=pickle.loads((folder/'candidate_cache.pkl').read_bytes())
        winner=next(r for r in cache.values() if r.candidate==row['winner'])
        mixed_trace(winner,model,target,130001,wall_seconds=45,
            progress_callback=lambda e: print(f'NATURAL VALIDATION | EO T {row["eo_period_ms"]} | '
                f'Tick {e["ticks"]}/{e["target"]} | Hard {e["hard_completed"]} Soft {e["soft_completed"]}',flush=True))
        observed=trace_metrics(target,model)
        row['trace_coverage']=observed['coverage_validated']
        row['trace_acceptance']=(observed['coverage_validated'] and not observed['hard_misses']
            and len(observed['soft_completions'])>=2
            and all(observed['rm_switches_between_compute_instances'].get(str(r),0)>0 for r in (10,11)))
        save(output/'scenarios.json',rows)
        if row['trace_acceptance']: break
    selected=next((r for r in rows if r.get('trace_acceptance')),None)
    save(output/'recommendation.json',{'status':'NATURAL_FOUR_RM_FOUND' if selected else 'NOT_FOUND_WITHIN_SCREEN_BUDGET',
        'selected':selected,'claim':'budget-best BOUND_UPPER winner; not global optimum or long-run EXACT'})
    return rows


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True)
    p.add_argument('--budget',type=int,default=32);p.add_argument('--max-traces',type=int,default=2)
    a=p.parse_args();run(a.output,a.budget,a.max_traces)
