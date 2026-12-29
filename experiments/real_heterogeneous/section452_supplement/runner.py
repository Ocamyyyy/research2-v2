"""User-run 24-search supplement; never modifies the frozen deployment."""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
from time import perf_counter
import traceback

from experiments.real_heterogeneous.period_joint_screen.core import (
    read,save,scene,write_config,code_hashes,Chapter4Input)
from experiments.real_heterogeneous.period_joint_screen.runner import name
from experiments.real_heterogeneous.period_joint_screen.dual_soft_comparison import (
    semantic_config,search_with_io_retry)
from experiments.real_heterogeneous.eo_priority.cases import parameter_signature

ROOT=Path(__file__).resolve().parents[3]
CONFIG=Path(__file__).with_name('config.json')
DEFAULT_OUTPUT=ROOT/'experiments/real_heterogeneous/output/section452_supplement_001'
METHODS=['QHA','RANDOM','LLH_ONLY']


def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def resolve(value):
    p=Path(value);return p.resolve() if p.is_absolute() else (ROOT/p).resolve()


def validate_config(c):
    if c['methods']!=METHODS or len(c['search_seeds'])!=10 or len(set(c['search_seeds']))!=10:
        raise ValueError('Exactly three methods and ten unique paired Search Seeds required')
    if c['reuse_seeds']!=[91831,91832] or not set(c['reuse_seeds'])<=set(c['search_seeds']):
        raise ValueError('Only the two completed paired seeds may be reused')
    if c['search_unique_budget']!=384 or c['local_candidate_cap']!=48 or c['exact_boundaries']!=10000:
        raise ValueError('Frozen candidate/preparation/energy budgets changed')
    if c['frozen_search']!=dict(population=16,iterations=12,phase_iterations=1,elitism_ratio=.125,
        operators=['LLH1','LLH2','LLH4','LLH5'],operator_selection='fixed_uniform'):
        raise ValueError('Frozen search algorithm changed')
    if c['scene']!=dict(eo_period_ms=15001,sar_period_ms=90001,eo_deadline_ms=15000,sar_deadline_ms=90000):
        raise ValueError('Frozen Hard release/deadline conditions changed')
    if c['soft_instances']!=[dict(period_ms=15000,offset_ms=7300),dict(period_ms=15000,offset_ms=14800)]:
        raise ValueError('Frozen dual-Soft workload changed')
    if c['activity_fraction_assumption']!=.5 or c['coverage_constraint'] is not False:
        raise ValueError('Activity assumptions or coverage constraints changed')
    if c['deployment_update_allowed'] is not False or c['new_mixed_windows']!=0:
        raise ValueError('This supplement cannot deploy mappings or run additional mixed windows')
    if c['font']!='Microsoft YaHei':raise ValueError('Microsoft YaHei is required for the paper figures')


def deployment_guard(c):
    p=resolve(c['deployment_package'])
    return {f:sha(p/f) for f in ('runtime_interface.json','frozen_scenario.json','manifest.json','SHA256SUMS')}


def audit_search(search,manifest,c,initials=None):
    if search['method'] not in METHODS or search['seed'] not in c['search_seeds']:
        raise ValueError('Unexpected method/seed')
    if search['search_unique']!=384 or not search.get('winner') or not search['winner']['rta_pass']:
        raise ValueError('Incomplete budget or no RTA-proven rankable final winner')
    if manifest['evaluation_context']['code_sha256']!=code_hashes():
        raise ValueError('Evaluation code differs; do not bypass version checks')
    if (manifest['population'],manifest['iterations'],manifest['phase_iterations'],manifest['elitism_ratio'])!=(16,12,1,.125):
        raise ValueError('Search parameters differ')
    if manifest['operators']!=c['frozen_search']['operators'] or manifest['operator_selection']!='fixed_uniform':
        raise ValueError('Operators differ')
    if manifest['budget']!=384 or manifest['local_candidate_cap']!=48 or manifest['coverage_constraint'] is not False:
        raise ValueError('Budgets/constraints differ')
    if initials is not None and manifest['initials']!=initials:
        raise ValueError('Initial candidate sets differ')
    return manifest['initials']


def load_previous(c):
    previous=resolve(c['previous_output']);rows=read(previous/'summary.json')
    reused=[];baseline=None;hashes={};initials=None;input_model=None
    for r in rows:
        if r['method']=='TIME_FIRST':
            if r['run_status']!='COMPLETE':raise ValueError('TIME_FIRST reference was not completed')
            baseline=deepcopy(r);baseline['mixed_folder']=str(resolve(r['mixed_folder']))
            continue
        if r['method'] not in METHODS or r['seed'] not in c['reuse_seeds']:continue
        if r['run_status']!='COMPLETE':raise ValueError('Requested reused run is not complete')
        s=deepcopy(r['search']);folder=resolve(s['folder']);s['folder']=str(folder)
        manifest=read(folder/'manifest.json');initials=audit_search(s,manifest,c,initials)
        case_input=folder.parents[2]/'cases'/s['scene']/'input.json'
        source_model=Chapter4Input(case_input)
        if source_model.input_sha256!=manifest['input_sha256']:
            raise ValueError('Original search input no longer matches its pinned evaluation context')
        if s['processed_boundaries']>c['exact_boundaries']:raise ValueError('Prior evaluation exceeded frozen budget')
        if input_model is None:
            # The old optimizer evaluates only Hard tasks. Its unused single-
            # Soft template is retained byte-semantically for cache compatibility;
            # the authoritative dual-Soft deployment is separately frozen below.
            input_model=Chapter4Input(previous/'cases'/s['scene']/'input.json')
        if parameter_signature(source_model.config)!=parameter_signature(input_model.config):
            raise ValueError('Prior methods used different capability/timing/power parameters')
        reused.append(dict(method=s['method'],seed=s['seed'],run_status='COMPLETE',reused=True,search=s))
        for f in ('summary.json','manifest.json','energy_components.json','incumbent.csv'):
            hashes[str(folder/f)]=sha(folder/f)
        hashes[str(case_input)]=sha(case_input)
    if len(reused)!=6 or len({(r['method'],r['seed']) for r in reused})!=6 or baseline is None:
        raise ValueError('Exactly six reused search runs plus TIME_FIRST are required')
    p=c['scene'];base=scene(p['eo_period_ms'],p['sar_period_ms'],eo_deadline=p['eo_deadline_ms'],sar_deadline=p['sar_deadline_ms'])
    if parameter_signature(input_model.config)!=parameter_signature(base):raise ValueError('Timing/power/capabilities changed')
    if [(t.period,t.deadline,t.phase,t.priority) for t in input_model.hard_tasks]!=[(15001,15000,0,0),(90001,90000,0,1)]:
        raise ValueError('Hard task periods/phases/priorities differ')
    deployment=read(resolve(c['deployment_package'])/'frozen_scenario.json')
    if [(x['period_ms'],x['offset_ms']) for x in deployment['task_instances'][2:]]!=[(15000,7300),(15000,14800)]:
        raise ValueError('Deployment Soft instances differ')
    baseline_folder=resolve(baseline['mixed_folder'])
    hashes[str(baseline_folder/'hard_energy_components.json')]=sha(baseline_folder/'hard_energy_components.json')
    return reused,baseline,hashes,initials,base


def plan(c):
    reused=sum(seed in c['reuse_seeds'] for _ in c['methods'] for seed in c['search_seeds'])
    total=len(c['methods'])*len(c['search_seeds'])
    return dict(total_searches=total,reused_searches=reused,new_searches=total-reused,
        unique_budget_per_search=384,new_search_unique_requests=(total-reused)*384,
        common_local_preparation_cap=48,new_mixed_windows=0,energy_boundaries_per_winner=10000)


def run(config_path,output,*,resume=False,dry_run=False):
    c=read(config_path);validate_config(c)
    existing,baseline,hashes,initials,base=load_previous(c)
    frozen=deployment_guard(c)
    print('PLAN | '+json.dumps(plan(c),ensure_ascii=False),flush=True)
    if dry_run:return plan(c)
    output=resolve(output)
    old=resolve(c['previous_output']);package=resolve(c['deployment_package'])
    if output==old or old in output.parents or output==package or package in output.parents:
        raise ValueError('Use a new independent output directory')
    context=dict(config=c,reused_input_sha256=hashes,deployment_guard=frozen,evaluation_code_sha256=code_hashes(),
        runner_sha256=sha(__file__),git_commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip())
    # Git HEAD is provenance, not a cache invalidator if all pinned code/inputs
    # remain identical (e.g. a documentation-only commit).
    if output.exists():
        if not resume:raise FileExistsError('Existing output requires --resume')
        before=read(output/'manifest.json');left={k:v for k,v in before.items() if k!='git_commit'}
        right={k:v for k,v in context.items() if k!='git_commit'}
        if left!=right:raise ValueError('Resume inputs/configuration/code changed')
    output.mkdir(parents=True,exist_ok=True)
    if not (output/'manifest.json').exists():save(output/'manifest.json',context)
    save(output/'baseline.json',baseline)
    p=c['scene'];sid=name(p['eo_period_ms'],p['sar_period_ms'],p['eo_deadline_ms'],p['sar_deadline_ms'])
    case=output/'cases'/sid;case.mkdir(parents=True,exist_ok=True)
    if not (case/'input.json').exists():write_config(case/'input.json',base)
    if parameter_signature(Chapter4Input(case/'input.json').config)!=parameter_signature(base):raise ValueError('Cached training input changed')
    results=[]
    for index,(method,seed) in enumerate((m,s) for m in c['methods'] for s in c['search_seeds']):
        label=f'[RUN {index+1:03d}/030]';path=output/'results'/f'{method}_{seed}.json'
        reused=next((r for r in existing if (r['method'],r['seed'])==(method,seed)),None)
        if reused:
            result=reused;save(path,result);print(f'{label} REUSE | {method} Seed {seed} | complete384',flush=True)
        elif path.exists() and read(path)['run_status']=='COMPLETE':
            result=read(path);print(f'{label} SKIP | {method} Seed {seed}',flush=True)
        else:
            print(f'{label} START | {method} Seed {seed} | budget384 | no RM constraint',flush=True)
            started=perf_counter()
            cache_preexisted=(output/'search'/sid/f'{method}_s{seed}_b384'/'evaluations/candidate_cache.pkl').exists()
            try:
                s=search_with_io_retry(c,output,sid,method,seed,label)
                audit_search(s,read(Path(s['folder'])/'manifest.json'),c,initials)
                io_replayed=any((output/'errors').glob(f'{method}_{seed}_io_attempt*.log'))
                result=dict(method=method,seed=seed,run_status='COMPLETE',reused=False,search=s,
                    current_invocation_seconds=perf_counter()-started,
                    search_cost_status='COMPLETE_UNINTERRUPTED_PASS' if not cache_preexisted and not io_replayed
                        else 'N/A_INTERRUPTED_CONTROL_REPLAY_TOTAL_NOT_MEASURED')
            except Exception as exc:
                errors=output/'errors';errors.mkdir(exist_ok=True)
                (errors/f'{method}_{seed}.log').write_text(traceback.format_exc(),encoding='utf-8')
                result=dict(method=method,seed=seed,run_status='ERROR',reused=False,error=f'{type(exc).__name__}: {exc}')
                print(f'{label} ERROR | {result["error"]}',flush=True)
            save(path,result)
        results.append(result);save(output/'summary.json',dict(plan=plan(c),runs=results,
            complete=sum(r['run_status']=='COMPLETE' for r in results)))
        if deployment_guard(c)!=frozen:raise ValueError('Frozen deployment changed during supplement')
        print(f'{label} FINISHED | {result["run_status"]} | Recorded {len(results)}/30',flush=True)
    from .analysis import analyze
    analyze(results,baseline,c,output/'analysis',allow_incomplete=any(r['run_status']!='COMPLETE' for r in results))
    return results


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',type=Path,default=CONFIG);p.add_argument('--output',type=Path)
    p.add_argument('--dry-run',action='store_true');p.add_argument('--resume',action='store_true')
    p.add_argument('--mode',choices=['run','analyze','preview'],default='run')
    p.add_argument('--allow-incomplete',action='store_true');a=p.parse_args()
    output=a.output or (ROOT/'experiments/real_heterogeneous/output/section452_preview_2of10' if a.mode=='preview' else DEFAULT_OUTPUT)
    if a.dry_run:run(a.config,output,dry_run=True);return
    if a.mode=='run':run(a.config,output,resume=a.resume)
    else:
        from .analysis import analyze
        c=read(a.config);validate_config(c)
        frozen=deployment_guard(c)
        if a.mode=='preview':
            runs,baseline,*_=load_previous(c)
            analyze(runs,baseline,c,resolve(output),allow_incomplete=True)
        else:
            root=resolve(output)
            if read(root/'manifest.json')['config']!=c:raise ValueError('Analysis config differs from run snapshot')
            runs=read(root/'summary.json')['runs'];baseline=read(root/'baseline.json')
            analyze(runs,baseline,c,root/'analysis',allow_incomplete=a.allow_incomplete)
        if deployment_guard(c)!=frozen:raise ValueError('Frozen deployment changed during analysis')


if __name__=='__main__':main()
