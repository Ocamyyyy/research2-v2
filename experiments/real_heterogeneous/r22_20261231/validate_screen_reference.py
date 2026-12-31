"""Validate the energy-minimal reference of a screened scene, without search."""
import argparse
from pathlib import Path
from .model_suite import load,prepare,protocol,trace
from .model_protocol import ModelEvaluator,gates
from experiments.real_heterogeneous.period_joint_screen.core import read,save,key


def validate(folder):
    c=load(folder/'config.json');model=prepare(c,folder)
    screen=read(folder/'screen.json')
    mapping={tuple(map(int,k.split(':'))):v for k,v in screen['reference_winner']['mapping'].items()}
    ev=ModelEvaluator(model,folder/'evaluations',protocol(c));r=ev.cache[key(mapping)]
    minimum=min(x.bounds.intersection.upper_mw for x in ev.cache.values() if x.rta_schedulable and x.bounds)
    if r.bounds.intersection.upper_mw!=minimum:raise ValueError('Reference winner identity changed')
    results={mode:trace(c,folder/'screen_trace'/mode,model,r,mode,'[SCENE REFERENCE]') for mode in c['runtime_modes']}
    screen.update(traces=results,formal_ready=all(q['qualified'] for q in results.values()))
    screen['status']='QUALIFIED_REFERENCE' if screen['formal_ready'] else 'REFERENCE_TRACE_UNQUALIFIED'
    save(folder/'screen.json',screen)
    save(folder/'gates.json',gates(parameter_complete=True,semantics_valid=True,reproducible=True,scenario_qualified=screen['formal_ready']))
    print('REFERENCE VALIDATION',screen['status'],flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--scene',type=Path,required=True);a=p.parse_args();validate(a.scene)
