"""RTA-guided EO arrival-rate screen, preserving measured node parameters."""
import argparse
from math import gcd,lcm
from pathlib import Path
from ..inputs import Chapter4Input
from ..pilot_scenarios import write_config,read,save,evaluate,describe
from ..soft_mapping import choose_soft_mapping
from .cases import ROOT,derive_config,fast_coverage_mapping,three_rm_reference,named_mapping,named_from_interface


def rm_set(tasks):
    return {(n.mapped_resource,n.bitstream) for t in tasks for n in t.nodes.values() if n.is_fpga()}


def screen(output):
    if output.exists(): raise FileExistsError(output)
    output.mkdir(parents=True);rows=[]
    for nominal in (10000,15000,20000,30000,40000):
        periods={'hard_eo':nominal+7,'hard_sar':120011}
        assert gcd(*periods.values())==1
        path=output/f'eo_{nominal+7}_sar120011.json'
        write_config(path,derive_config(eo_first=True,eo_deadline_ms=nominal,
                    period_profile='CUSTOM_COPRIME',hard_periods_ms=periods))
        model=Chapter4Input(path)
        for label,mapping in [('hard_four_rm',fast_coverage_mapping(model)),
                              ('hard_three_rm_soft_balanced',three_rm_reference(model)),
                              ('previous_free_winner',named_mapping(model,named_from_interface(
                                  read(ROOT.parent/'pilot_20261227/results/restricted_unconstrained/runtime_interface.json'))))]:
            record=evaluate(model,mapping,label);row=describe(record,model)
            row.update(periods_ms=periods,eo_deadline_ms=nominal,hyperperiod_ms=lcm(*periods.values()),
                       config=str(path),soft_choice=None,workload_rm_coverage=None)
            if record.rta_schedulable:
                choice,_=choose_soft_mapping(record.mapped_tasks,model.soft_tasks,model.platform,
                    {k:v for k,v in model.capabilities.items() if k[0]>=2})
                union=rm_set([*record.mapped_tasks,*choice['tasks']])
                row['soft_choice']=choice['id'];row['workload_rm_coverage']=sorted(union)
                row['four_rm_workload']= {(10,'FFT'),(10,'NMS'),(11,'M2'),(11,'ImageMake')} <= union
            rows.append(row);save(output/'screen.json',rows)
            print(f'EO T={nominal+7} D={nominal} | {label} | RTA {record.rta_schedulable} | '
                  f'RM coverage {row.get("four_rm_workload")}',flush=True)
    return rows


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);a=p.parse_args();screen(a.output)
