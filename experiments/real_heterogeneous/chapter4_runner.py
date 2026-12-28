"""Explicit Chapter-4 input, frozen search, cycle and mixed-runtime entry."""
import argparse
import csv
from dataclasses import asdict
from functools import partial
import hashlib
import json
import pickle
from pathlib import Path
from time import perf_counter

from src.unified_runtime import UnifiedRuntimeSimulator
from src.runtime import HardSafetyValidationMode
from src.policy import SoftSchedulingPolicy
from experiments.joint_energy_mapping_optimization.qha_fixed_mapping import search_fixed_mapping
from .inputs import Chapter4Input
from .algorithm import evaluate_activity_mapping,exact_check,physical_cycle_result,runtime_handoff
from .soft_mapping import choose_soft_mapping
from .test_contracts import test_config

_active_output=None


def _main():
    global _active_output
    parser=argparse.ArgumentParser()
    parser.add_argument('--config',type=Path)
    parser.add_argument('--write-test-config',type=Path)
    parser.add_argument('--allow-test-parameters',action='store_true')
    parser.add_argument('--dry-run',action='store_true')
    parser.add_argument('--output',type=Path)
    parser.add_argument('--seed',type=int,default=91001)
    parser.add_argument('--candidates',type=int,default=384)
    parser.add_argument('--exact-boundaries',type=int,default=2000)
    parser.add_argument('--runtime-ticks',type=int,default=0)
    parser.add_argument('--resume',action='store_true')
    args=parser.parse_args()
    if args.write_test_config:
        args.write_test_config.parent.mkdir(parents=True,exist_ok=True)
        if args.write_test_config.exists(): raise FileExistsError(args.write_test_config)
        args.write_test_config.write_text(json.dumps(test_config(),indent=2,ensure_ascii=False),encoding='utf-8')
        return
    if args.config is None: parser.error('--config is required')
    model=Chapter4Input(args.config,allow_test=args.allow_test_parameters)
    tasks=model.hard_tasks; platform=model.platform
    caps={key:value for key,value in model.capabilities.items() if key[0]<len(tasks)}
    plan={'input_sha256':model.input_sha256,'parameter_status':model.config['parameter_status'],
          'hard_tasks':len(tasks),'soft_tasks':len(model.soft_tasks),
          'hard_nodes':sum(len(t.nodes) for t in tasks),'sources':model.sources,
          'search_seed':args.seed,'candidate_budget':args.candidates}
    root=Path(__file__).resolve().parents[2]
    files=sorted({str(path.relative_to(root)) for folder in (
        'src','experiments/real_heterogeneous','experiments/hard_only_multi_job_trace',
        'experiments/rta_residency_certificates','experiments/budgeted_long_term_energy')
        for path in (root/folder).rglob('*.py')} | {
        'experiments/joint_energy_mapping_optimization/qha_fixed_mapping.py',
        'experiments/joint_energy_mapping_optimization/optimizer.py'})
    plan['code_sha256']={name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in files}
    print(json.dumps(plan,ensure_ascii=False,indent=2),flush=True)
    if args.dry_run: return
    if args.output is None: parser.error('--output is required for execution')
    if args.resume and args.output.exists() and not (args.output/'manifest.json').exists():
        raise ValueError('Resume directory has no matching Chapter-4 manifest')
    plan['candidate_budget']=args.candidates
    if args.resume and (args.output/'manifest.json').exists():
        previous=json.loads((args.output/'manifest.json').read_text(encoding='utf-8'))
        if previous!=plan: raise ValueError('Resume input/search protocol mismatch')
    args.output.mkdir(parents=True,exist_ok=args.resume)
    (args.output/'manifest.json').write_text(json.dumps(plan,indent=2,ensure_ascii=False),encoding='utf-8')
    (args.output/'config_snapshot.json').write_text(json.dumps(model.config,indent=2,ensure_ascii=False),encoding='utf-8')
    _active_output=args.output
    power=model.search_power()
    mapping={(t.task_id,nid):n.mapped_resource for t in tasks for nid,n in t.nodes.items()}
    original_callback=partial(evaluate_activity_mapping,activity_builder=model.power_and_activities,
                              parameter_builder=model.parameter_builder)
    cache_path=args.output/'candidate_cache.pkl'
    cache=pickle.loads(cache_path.read_bytes()) if args.resume and cache_path.exists() else {}
    calls={'new_evaluations':0,'cache_hits':0}
    def log(event):
        with (args.output/'events.jsonl').open('a',encoding='utf-8') as stream:
            stream.write(json.dumps(event,default=str,ensure_ascii=False)+'\n')
    def callback(name,mapping,*arguments,**kwargs):
        key=tuple(sorted(mapping.items()))
        if key in cache:
            calls['cache_hits']+=1
            log({'event':'CANDIDATE_CACHE_HIT','candidate':name})
            return cache[key]
        started=perf_counter()
        record=original_callback(name,mapping,*arguments,**kwargs)
        log({'event':'CANDIDATE_EVALUATED','candidate':name,'status':record.status,
             'seconds':perf_counter()-started})
        calls['new_evaluations']+=1; cache[key]=record
        temporary=cache_path.with_suffix('.tmp'); temporary.write_bytes(pickle.dumps(cache))
        temporary.replace(cache_path)
        return record
    result=search_fixed_mapping(tasks,platform,caps,power,initial_mappings=[mapping],seed=args.seed,
         population_size=16,iterations=12,phase_iterations=1,elitism_ratio=.125,
         operator_names=('LLH1','LLH2','LLH4','LLH5'),operator_selection_mode='fixed',
         max_unique_evaluations=args.candidates,max_candidate_requests=args.candidates*100,
         candidate_evaluator=callback,candidate_score=lambda r:float('inf') if r.bounds is None else r.bounds.intersection.upper_mw,
         progress_callback=lambda s:print(f'Generation {s.generation+1} | Unique {s.cumulative_unique_candidates}/{args.candidates} | RTA {s.cumulative_rta_feasible_candidates} | Upper {s.historical_best_score}',flush=True))
    records=[r for r in result.records if r.bounds is not None]
    output={'plan':plan,'candidates':[r.payload() for r in result.records],
            'evaluation_calls':calls,
            'generations':[asdict(s) for s in result.generation_statistics]}
    if records:
        # min preserves first-observed ties, independent of external validation.
        winner=min(records,key=lambda r:r.bounds.intersection.upper_mw)
        checkpoint=args.output/'exact_checkpoint.pkl'
        evaluator,exact=exact_check(winner,platform,power,args.exact_boundaries,
                                    checkpoint_path=checkpoint if args.resume else None)
        evaluator.save(args.output/'exact_checkpoint.pkl')
        output['winner']=winner.candidate; output['cycle']=physical_cycle_result(exact,model.config['tick_ns'])
        soft_caps={key:value for key,value in model.capabilities.items() if key[0]>=len(tasks)}
        choice,alternatives=choose_soft_mapping(winner.mapped_tasks,model.soft_tasks,platform,soft_caps)
        output['soft_load_choices']=[{'id':row['id'],'loads':{k:str(v) for k,v in row['loads'].items()}} for row in alternatives]
        output['soft_choice']=choice['id']
        if args.runtime_ticks:
            runtime_path=args.output/'runtime_checkpoint.pkl'
            if args.resume and runtime_path.exists():
                saved=pickle.loads(runtime_path.read_bytes())
                if saved['winner']!=winner.candidate: raise ValueError('Runtime winner checkpoint mismatch')
                sim=saved['simulator'];completed_hard=saved['completed_hard'];completed_soft=saved['completed_soft']
            else:
                sim=UnifiedRuntimeSimulator(winner.mapped_tasks,choice['tasks'],platform,winner.rta_result,
                    policy=SoftSchedulingPolicy(1,1,.5,.5,.25,.25),
                    hard_safety_validation_mode=HardSafetyValidationMode.THEORY_FAIL_FAST)
                sim.initialize(); completed_hard=completed_soft=0
            if args.runtime_ticks<sim.state.time: raise ValueError('Runtime target cannot precede checkpoint')
            def save_runtime():
                temporary=runtime_path.with_suffix('.tmp')
                temporary.write_bytes(pickle.dumps({'winner':winner.candidate,'simulator':sim,
                    'completed_hard':completed_hard,'completed_soft':completed_soft}))
                temporary.replace(runtime_path)
            for _ in range(sim.state.time,args.runtime_ticks):
                event=sim.step(); completed_hard+=len(event.hard_job_completion_events)
                completed_soft+=len(event.soft_job_completion_events)
                if sim.state.time%1000==0:save_runtime()
            save_runtime()
            output['mixed_runtime']={'ticks':args.runtime_ticks,'completed_hard':completed_hard,
                'completed_soft':completed_soft,'ledger':sim.state.unified_admission_ledger,
                'npu_actions':sim.state.npu_action_history,
                'future_reservations':{str(k):v for k,v in sim.state.future_path_reservations.items()}}
        handoff=runtime_handoff(winner,platform,winner.energy_power,tick_ns=model.config['tick_ns'],
                 parameter_version=model.input_sha256,assumptions=model.config.get('assumptions',[]),
                 soft_tasks=choice['tasks'],capabilities=model.capabilities)
        handoff['soft_npu_admission']='UNIFIED_WAIT_WINDOW_RESERVATION_V1'
        handoff['schema']='chapter4-runtime-manager-v1'
        handoff['protocol']={'order':['completion','release','hard_dispatch','soft_fpga','soft_npu'],
            'budget':'current path deduction + future (task,release,path) reservation inherited on renewal',
            'replan':'preserve running CPU work and nonpreemptive FPGA/NPU occupancies'}
        handoff['soft_tasks']=[{'task_id':t.task_id,'period_ticks':t.period,'offset_ticks':t.phase,
            'nodes':[{'node_id':nid,'type':n.node_type.value,'resource':n.mapped_resource,
                      'execution_ticks':n.execution_time,'reconfiguration_ticks':n.reconfiguration_time,
                      'bitstream':n.bitstream,'predecessors':sorted(n.predecessors)} for nid,n in t.nodes.items()]} for t in choice['tasks']]
        handoff['parameter_status']=model.config['parameter_status']; handoff['sources']=model.sources
        handoff['model_version']=model.config['model_version']
        handoff['code_sha256']=plan['code_sha256']
        handoff['power']['source']='EXPLICIT_CHAPTER4_INPUT'
        handoff['long_term_energy']=output['cycle']
        for tid,value in winner.rta_result.task_results.items():
            handoff['hard_rta'][str(tid)]['paths']={str(pid):{
                'node_ids':list(row.path),'response_ticks':row.response_time,
                'initial_slack_ticks':row.slack,'npu_blocking_ticks':row.lp_npu_blocking}
                for pid,row in value.path_results.items()}
        handoff['task_contracts']=model.config['tasks']
        handoff['control_cpu']=model.config['resources'].get('control_cpu',[])
        handoff['resolved_execution_contracts']={f'{task.task_id}:{nid}':{
            'execution_upper':node.execution_time,'execution_lower':node.minimum_execution_time,
            'dpr_upper':node.reconfiguration_time,'dpr_lower':node.minimum_reconfiguration_time}
            for task in winner.mapped_tasks for nid,node in task.nodes.items()}
        handoff['activity_model']={key:asdict(value) for key,value in winner.activity_model.items()}
        handoff['external_node_ids']={f'{tid}:{nid}':value for (tid,nid),value in model.external_ids.items()}
        handoff.pop('input_sha256',None)
        normalized=json.loads(json.dumps(handoff,default=str))
        handoff['input_sha256']=hashlib.sha256(json.dumps(normalized,sort_keys=True).encode()).hexdigest()
        (args.output/'runtime_interface.json').write_text(json.dumps(handoff,indent=2,ensure_ascii=False),encoding='utf-8')
    (args.output/'summary.json').write_text(json.dumps(output,indent=2,ensure_ascii=False,default=str),encoding='utf-8')
    with (args.output/'candidates.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        fields=['candidate','status','rta_schedulable','lower_mw','upper_mw']
        writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader()
        for row in result.records:
            writer.writerow({'candidate':row.candidate,'status':row.status,'rta_schedulable':row.rta_schedulable,
                'lower_mw':None if row.bounds is None else row.bounds.intersection.lower_mw,
                'upper_mw':None if row.bounds is None else row.bounds.intersection.upper_mw})
    (args.output/'status.json').write_text(json.dumps({'state':'COMPLETE',
        'parameter_status':model.config['parameter_status'],'exact_status':output.get('cycle',{}).get('status'),
        'unique_candidates':len(result.records)},indent=2),encoding='utf-8')


def main():
    global _active_output
    _active_output=None
    try:
        return _main()
    except Exception as exc:
        if _active_output is not None:
            import traceback
            (_active_output/'status.json').write_text(json.dumps({'state':'ERROR',
                'error_type':type(exc).__name__,'error':str(exc)},indent=2),encoding='utf-8')
            (_active_output/'error.txt').write_text(traceback.format_exc(),encoding='utf-8')
        raise


if __name__=='__main__': main()
