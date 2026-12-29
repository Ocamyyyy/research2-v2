"""One saved QHA winner, one unchanged dual-Soft finite trace; no search/deployment."""
import argparse
from collections import Counter
from pathlib import Path

from .runner import DEFAULT_OUTPUT, CONFIG, read, sha, deployment_guard, validate_config
from experiments.real_heterogeneous.period_joint_screen.core import Chapter4Input, Evaluation, save, write_config
from experiments.real_heterogeneous.period_joint_screen.dual_soft_comparison import semantic_config
from experiments.real_heterogeneous.soft_mapping import choose_soft_mapping
from experiments.real_heterogeneous.pilot_validation import mixed_trace
from experiments.real_heterogeneous.eo_priority.runner import trace_metrics
from handoff.chapter4.formal_analysis.analysis import check_trace


def run(root=DEFAULT_OUTPUT, seed=91834):
    root=Path(root).resolve();c=read(root/'manifest.json')['config'];validate_config(c)
    frozen=deployment_guard(c)
    assert frozen==read(root/'manifest.json')['deployment_guard']
    runs=read(root/'summary.json')['runs']
    chosen=next(r for r in runs if r['method']=='QHA' and r['seed']==seed)
    assert chosen['run_status']=='COMPLETE' and chosen['search']['winner']['rta_pass']
    old_runs=read(Path(c['previous_output'])/'summary.json')
    old=next(r for r in old_runs if r['method']=='QHA' and r['seed']==91832)
    source=Path(old['mixed_folder'])
    old_model=Chapter4Input(source/'input.json')
    original=read(source/'mixed_runtime.json')
    target=original['requested_ticks']
    assert target==900001
    folder=root/'post_validation'/f'QHA_s{seed}_dual_soft'
    context=dict(search_summary_sha256=sha(Path(chosen['search']['folder'])/'summary.json'),
        original_mixed_input_sha256=sha(source/'input.json'),deployment_guard=frozen,
        runtime_ticks=target,soft_mapping_policy='balanced',deployment_updated=False)
    if folder.exists():
        if read(folder/'manifest.json')!=context:raise ValueError('Validation input changed')
        if (folder/'result.json').exists():
            result=read(folder/'result.json');print(result,flush=True);return result
    folder.mkdir(parents=True,exist_ok=True);save(folder/'manifest.json',context)
    write_config(folder/'input.json',semantic_config(old_model))
    model=Chapter4Input(folder/'input.json')
    assert semantic_config(model)==semantic_config(old_model)
    mapping={tuple(map(int,k.split(':'))):v for k,v in chosen['search']['winner']['mapping'].items()}
    record=Evaluation(model,folder/'evaluation')('NEW_QHA_FINAL_MAPPING',mapping)
    if not record.rta_schedulable:raise ValueError('Rebuilt winner lost RTA')
    caps={k:v for k,v in model.capabilities.items() if k[0]>=len(model.hard_tasks)}
    choice,_=choose_soft_mapping(record.mapped_tasks,model.soft_tasks,model.platform,caps)
    selection=[dict(task_id=t.task_id,node_id=n.node_id,type=n.node_type.value,
                    resource=n.mapped_resource,bitstream=n.bitstream)
               for t in choice['tasks'] for n in t.nodes.values()]
    save(folder/'soft_selection.json',dict(choice=choice['id'],nodes=selection))
    print(f'VALIDATION START | QHA {seed} | Soft choice {choice["id"]} | {target} ticks | unchanged window',flush=True)
    mixed_trace(record,model,folder,target,wall_seconds=1800,
        progress_callback=lambda e:print(f'VALIDATION | {e["ticks"]}/{e["target"]} | '
            f'Hard {e["hard_completed"]} Soft {e["soft_completed"]}',flush=True))
    metrics=trace_metrics(folder,model);trace=read(folder/'runtime_trace.json');check_trace(metrics,trace)
    if not metrics['horizon_complete']:raise RuntimeError('Finite trace did not reach original horizon; not a completed RM check')
    counts=metrics['rm_compute_instances_started']
    result=dict(status='FINITE_TRACE_VERIFIED',seed=seed,ticks=metrics['ticks'],seconds=metrics['seconds'],
        rm_compute_instances_started=counts,actual_rm_count=sum(v>0 for v in counts.values()),
        rm_switches=metrics['rm_switches_between_compute_instances'],soft_choice=metrics['soft_choice'],
        hard_completed=len(metrics['hard_completions']),hard_misses=len(metrics['hard_misses']),
        soft_completed=len(metrics['soft_completions']),
        soft_completed_by_task=dict(Counter(e['task_id'] for e in metrics['soft_completions'])),
        soft_releases=len(metrics['soft_release_attempts']),soft_drops=metrics['soft_dropped_jobs'],
        rec_operations=metrics['rec_operations_started'],soft_reuse_batches=metrics['soft_reuse_batches'],
        resource_utilization=metrics['resource_utilization'],
        long_term_energy_status=chosen['search']['status'],deployment_updated=False,
        scope='single finite mixed trace, not long-term EXACT or board measurement')
    if deployment_guard(c)!=frozen:raise ValueError('Frozen deployment changed')
    save(folder/'result.json',result);print(f'VALIDATION COMPLETE | {result}',flush=True)
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,default=DEFAULT_OUTPUT)
    p.add_argument('--seed',type=int,default=91834);a=p.parse_args();run(a.root,a.seed)
