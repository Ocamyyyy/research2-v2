"""Freeze the verified QHA/91834 evidence; no search or mixed simulation."""
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
import importlib.metadata
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from .build_freeze import ROOT, read, save, sha, csv_rows, clean_origin, relative_sources, derive_resident, completion_metrics

OLD=ROOT/'handoff/chapter4/formal_dual_soft_20261229'
PACKAGE=ROOT/'handoff/chapter4/formal_dual_soft_20261229_v2'
SOURCE=ROOT/'experiments/real_heterogeneous/output/section452_supplement_001'
TRACE=SOURCE/'post_validation/QHA_s91834_dual_soft'
TAG='chapter4-formal-dual-soft-20261229-v2'
BASE_COMMIT='51323ca00819b0d93b9d08925987faafca226166'
METHOD='QHA';SEED=91834


def seal(package=PACKAGE):
    files=[dict(path=p.relative_to(package).as_posix(),bytes=p.stat().st_size,sha256=sha(p))
        for p in sorted(package.rglob('*')) if p.is_file() and p.name not in ('manifest.json','SHA256SUMS')
        and '__pycache__' not in p.parts and p.suffix!='.pyc']
    save(package/'manifest.json',dict(schema='chapter4-formal-deployment-package-v2',release=TAG,
        source_commit=BASE_COMMIT,algorithm_source_commit='935d289f65eeee7122b74fe019c458a7202c3321',
        previous_release='chapter4-formal-dual-soft-20261229',previous_commit=BASE_COMMIT,
        candidate=dict(method=METHOD,seed=SEED,mapping_id=read(package/'candidate_identity.json')['mapping_id']),
        source_repository='https://github.com/Ocamyyyy/research2-v2',branch='chapter4-real-pilot-handoff-20261228',
        git_release_resolution=f'git rev-parse {TAG}^{{commit}}',files=files,
        hash_scope='all payload except manifest/SHA256SUMS; sums additionally cover manifest'))
    lines=[f'{f["sha256"]}  {f["path"]}' for f in files]+[f'{sha(package/"manifest.json")}  manifest.json']
    (package/'SHA256SUMS').write_bytes(('\n'.join(lines)+'\n').encode())


def verify_evidence():
    from .verify_bundle import verify
    from experiments.real_heterogeneous.section452_supplement.runner import validate_config, deployment_guard, load_previous, audit_search
    from experiments.real_heterogeneous.period_joint_screen.core import Chapter4Input, Evaluation, key
    from experiments.real_heterogeneous.period_joint_screen.dual_soft_comparison_analysis import build_interface
    from experiments.real_heterogeneous.soft_mapping import choose_soft_mapping
    from experiments.real_heterogeneous.eo_priority.metrics import components
    from handoff.chapter4.formal_analysis.analysis import check_trace
    verify(OLD)
    meta=read(SOURCE/'manifest.json');c=meta['config'];validate_config(c)
    _,baseline,hashes,initials,_=load_previous(c)
    if hashes!=meta['reused_input_sha256'] or deployment_guard(c)!=meta['deployment_guard']:
        raise ValueError('Frozen inputs or previous deployment changed')
    runs=read(SOURCE/'summary.json')['runs']
    qha=[r for r in runs if r['method']=='QHA']
    if len(qha)!=10 or any(r['run_status']!='COMPLETE' for r in qha):raise ValueError('Incomplete QHA repeats')
    chosen=next(r for r in qha if r['seed']==SEED);s=chosen['search'];folder=Path(s['folder'])
    if s['winner']['upper_mw']!=min(r['search']['winner']['upper_mw'] for r in qha):
        raise ValueError('Registered candidate is not the lowest evaluated QHA upper')
    if read(folder/'summary.json')!=s:raise ValueError('Search source identity mismatch')
    audit_search(s,read(folder/'manifest.json'),c,initials)
    trace_meta=read(TRACE/'manifest.json')
    if trace_meta['search_summary_sha256']!=sha(folder/'summary.json'):raise ValueError('Trace belongs to another winner')
    model=Chapter4Input(TRACE/'input.json')
    mapping={tuple(map(int,k.split(':'))):v for k,v in s['winner']['mapping'].items()}
    record=Evaluation(model,TRACE/'evaluation').cache[key(mapping)]
    if not record.rta_schedulable or record.mapping!=mapping:raise ValueError('Cached mapping/RTA mismatch')
    if record.bounds.intersection.upper_mw!=s['winner']['upper_mw']:raise ValueError('Cached energy mismatch')
    caps={k:v for k,v in model.capabilities.items() if k[0]>=2}
    choice,_=choose_soft_mapping(record.mapped_tasks,model.soft_tasks,model.platform,caps)
    if choice['id']!=read(TRACE/'soft_selection.json')['choice']:raise ValueError('Soft mapping differs')
    interface=build_interface(record,model,choice,s)
    mixed=read(TRACE/'mixed_runtime.json');trace=read(TRACE/'runtime_trace.json');check_trace(mixed,trace)
    counts=Counter();seen=set()
    for row in trace:
        label=row['label']
        if label and label[0]=='fpga':
            ident=(row['resource'],*label[1:4])
            if ident not in seen:seen.add(ident);counts[label[4]]+=1
        if label:
            node=next(t for t in [*record.mapped_tasks,*choice['tasks']] if t.task_id==label[1]).nodes[label[3]]
            if label[0] in ('fpga','config','npu') and row['resource']!=node.mapped_resource:
                raise ValueError('Trace node resource differs from selected mapping')
            if label[0]=='cpu' and label[1]<2 and row['resource']!=node.mapped_resource:
                raise ValueError('Hard CPU trace differs from selected mapping')
    expected={'FFT':60,'NMS':60,'ImageMake':119}
    if dict(counts)!=expected or mixed['rm_compute_instances_started']!=expected:raise ValueError('RM counts mismatch')
    if (mixed['ticks'],len(mixed['hard_completions']),len(mixed['soft_completions']),len(mixed['soft_release_attempts']),
        mixed['soft_dropped_jobs'],mixed['rec_operations_started'],mixed['soft_reuse_batches'])!=(900001,70,119,120,0,121,118):
        raise ValueError('Mixed acceptance counters mismatch')
    if mixed['hard_misses'] or mixed['rm_switches_between_compute_instances']!={'10':60}:raise ValueError('Hard miss/switch mismatch')
    if {k:v.worst_response_time for k,v in record.rta_result.task_results.items()}!={0:11949,1:88384}:
        raise ValueError('New candidate has unexpected RTA')
    for e in mixed['hard_completions']:
        if e['completion_time']>e['absolute_deadline'] or e['completion_time']-e['release_time']>record.rta_result.task_results[e['task_id']].worst_response_time:
            raise ValueError('Hard completion violates recorded bound')
    details=components(record)
    if details!=read(folder/'energy_components.json'):
        # Timing measurements in the bound stack may differ, numerical model terms must not.
        for field in ('cpu_dynamic_mw','npu_pl_resident_and_activity_mw','fpga_dynamic_increment_mw','rp'):
            if details[field]!=read(folder/'energy_components.json')[field]:raise ValueError('Energy components changed')
    return model,record,choice,interface,s,mixed,trace,details,baseline,folder,qha


def build():
    if PACKAGE.exists():raise FileExistsError('Never overwrite an existing release package')
    old_digest=sha(OLD/'SHA256SUMS')
    model,record,choice,data,search,mixed,trace,details,baseline,search_folder,qha=verify_evidence()
    # Contracts and algorithm source remain byte-identical. Every mapping-derived
    # payload is regenerated below; the old release itself is never written.
    shutil.copytree(OLD,PACKAGE,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    for name in ('manifest.json','SHA256SUMS','validation.json'):(PACKAGE/name).unlink()
    ev=PACKAGE/'evidence';ev.mkdir()
    original_sha=data['input_sha256'];data=relative_sources(deepcopy(data));data.pop('input_sha256')
    data.update(package_version=TAG,source_interface_sha256=original_sha,
        deployment_status='FROZEN_MODEL_SCENARIO_REQUIRES_BACKEND_QUALIFICATION',
        candidate_identity=dict(method=METHOD,seed=SEED,mapping_id=search['winner']['mapping_id']))
    data['input_sha256']=hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()
    save(PACKAGE/'runtime_interface.json',data)
    deployment=relative_sources(deepcopy(model.config));deployment['priority_study']=deepcopy(data['priority_study'])
    deployment['joint_period_study'].update(soft_period_ms=15000,soft_offsets_ms=[7300,14800])
    save(PACKAGE/'deployment_input.json',deployment)
    scenario=read(OLD/'frozen_scenario.json')
    scenario.update(release=TAG,source_commit=BASE_COMMIT,
        selection=dict(method=METHOD,seed=SEED,mapping_id=search['winner']['mapping_id'],budget=384,
            objective='BOUND_UPPER',qha_repeats=10,coverage_constraint=False,global_optimum_proven=False))
    save(PACKAGE/'frozen_scenario.json',scenario)
    adaptation=read(OLD/'runtime_adaptation_contract.json');adaptation['package_version']=TAG
    save(PACKAGE/'runtime_adaptation_contract.json',adaptation)
    save(PACKAGE/'environment.json',dict(package_version=TAG,python=sys.version,platform=platform.platform(),
        installed={n:importlib.metadata.version(n) for n in ('numpy','scipy','pytest')},
        claim='v2 software-check environment; not a board qualification or cross-platform bit-exact promise'))
    save(PACKAGE/'parameters/hard_rta_full.json',asdict(record.rta_result))
    resources=read(OLD/'parameters/resources_and_compatibility.json')
    resources['runtime_energy_configuration']=data['power'];save(PACKAGE/'parameters/resources_and_compatibility.json',resources)
    save(PACKAGE/'parameters/capabilities_and_activity.json',dict(capabilities=data['capabilities'],activity=data['activity_model'],
        resolved_implementation_tables=[dict(name=t['name'],nodes=t['nodes']) for t in deployment['tasks']]))
    mappings=[]
    old_map={(t['id'],n['id']):n['map'] for t in read(OLD/'runtime_interface.json')['hard_tasks'] for n in t['nodes']}
    changes=[]
    for t in [*record.mapped_tasks,*choice['tasks']]:
        for nid,n in t.nodes.items():
            row=dict(run=f'QHA_s{SEED}',method=METHOD,seed=SEED,task=model.task_names[t.task_id],task_id=t.task_id,node_id=nid,
                node=model.external_ids[(t.task_id,nid)],type=n.node_type.value,resource=n.mapped_resource,bitstream=n.bitstream,
                execution_ms=n.execution_time,reconfiguration_ms=n.reconfiguration_time)
            mappings.append(row)
            if t.task_id<2 and old_map[(t.task_id,nid)]!=n.mapped_resource:
                changes.append(dict(task=row['task'],task_id=t.task_id,node_id=nid,node=row['node'],
                    old_resource=old_map[(t.task_id,nid)],new_resource=n.mapped_resource,new_type=n.node_type.value,new_rm=n.bitstream))
    csv_rows(PACKAGE/'parameters/final_mapping.csv',mappings)
    csv_rows(PACKAGE/'parameters/mapping_changes.csv',changes)
    groups=[]
    for task in model.task_names.values():
        pool=[m for m in mappings if m['task']==task]
        for kind,rid,bit in sorted({(m['type'],m['resource'],m['bitstream']) for m in pool},key=str):
            groups.append(dict(task=task,type=kind,resource=rid if rid is not None else 'CPU_ONLINE',rm=bit,
                nodes=[m['node'] for m in pool if (m['type'],m['resource'],m['bitstream'])==(kind,rid,bit)]))
    save(PACKAGE/'parameters/grouped_mapping.json',groups)
    rta=[];paths=[]
    for tid,tr in record.rta_result.task_results.items():
        rta.append(dict(run=f'QHA_s{SEED}',task_id=tid,task=model.task_names[tid],response_bound_ms=tr.worst_response_time,
            deadline_ms=tr.deadline,margin_ms=tr.deadline-tr.worst_response_time))
        for pid,p in tr.path_results.items():
            if p.slack!=tr.delta_base[pid]:raise ValueError('RTA path slack/delta mismatch')
            paths.append(dict(run=f'QHA_s{SEED}',task_id=tid,path_id=pid,path=list(p.path),response_bound_ms=p.response_time,initial_slack_ms=p.slack))
    csv_rows(PACKAGE/'parameters/hard_rta.csv',rta);csv_rows(PACKAGE/'parameters/path_slack.csv',paths)
    comp=dict(CPU=(details['cpu_dynamic_mw'],)*2,NPU_PL=(details['npu_pl_resident_and_activity_mw'],)*2,
        RM_DYNAMIC=(details['fpga_dynamic_increment_mw'],)*2,
        RM_RESIDENT=tuple(sum(r['resident_baseline_'+b+'_mw'] for r in details['rp']) for b in ('lower','upper')),
        FPGA_REC=tuple(sum(r['reconfiguration_lp_'+b+'_mw'] for r in details['rp']) for b in ('lower','upper')))
    csv_rows(PACKAGE/'parameters/hard_energy_components.csv',[dict(component=k,lower_mw=l,upper_mw=u) for k,(l,u) in comp.items()])
    w=search['winner'];base=baseline['search']['winner']
    energy=dict(status=search['status'],processed_boundaries=search['processed_boundaries'],
        lower_mw=w['lower_mw'],upper_mw=w['upper_mw'],components_mw={k:dict(lower=l,upper=u) for k,(l,u) in comp.items()},
        time_first_bounds_mw=dict(lower=base['lower_mw'],upper=base['upper_mw']),
        savings_vs_time_first_percent=dict(lower=100*(1-w['upper_mw']/base['lower_mw']),upper=100*(1-w['lower_mw']/base['upper_mw'])),
        old_qha_bounds_mw=read(OLD/'runtime_interface.json')['bounds_mw'],scope='HARD_ONLY_DESIGN_MODEL_NOT_MIXED_TOTAL_OR_BOARD_POWER',
        activity_fraction=.5,exact_average_power_mw=None)
    save(PACKAGE/'parameters/energy_summary.json',energy)
    save(PACKAGE/'benchmark/hard_energy_components.json',details)
    for src,dest in [('mixed_runtime.json','mixed_runtime.json'),('runtime_trace.json','resource_trace.json')]:
        shutil.copyfile(TRACE/src,PACKAGE/'benchmark'/dest)
    hard,soft,utility=completion_metrics(mixed,data)
    csv_rows(PACKAGE/'benchmark/hard_jobs.csv',hard);csv_rows(PACKAGE/'benchmark/soft_jobs.csv',soft)
    save(PACKAGE/'benchmark/soft_utility.json',dict(policy_weights=scenario['soft_policy'],metrics=utility,
        limitation='realized AoI metrics; unavailable original action scores remain N/A'))
    csv_rows(PACKAGE/'parameters/task_response_summary.csv',[dict(task_id=tid,task=model.task_names[tid],
        completed=len(g),response_mean_ms=sum(x['response_ms'] for x in g)/len(g),response_max_ms=max(x['response_ms'] for x in g))
        for tid in range(4) if (g:=[r for r in [*hard,*soft] if r['task_id']==tid])])
    changes_rec,segments=derive_resident(trace,data,mixed['ticks'])
    csv_rows(PACKAGE/'benchmark/configuration_events.csv',changes_rec)
    csv_rows(PACKAGE/'benchmark/rp_resident_segments.csv',segments)
    csv_rows(PACKAGE/'benchmark/resource_intervals.csv',[dict(resource=r['resource'],start_ms=r['start'],end_ms=r['end'],
        kind=r['label'][0] if r['label'] else 'idle',task_id=r['label'][1] if r['label'] else None,
        job_ids=r['label'][2] if r['label'] else None,node_id=r['label'][3] if r['label'] else None,rm=r['label'][4] if r['label'] else None) for r in trace])
    csv_rows(PACKAGE/'benchmark/soft_batches.csv',mixed['soft_batches'])
    csv_rows(PACKAGE/'benchmark/admission_ledger.csv',mixed['ledger'])
    charge=defaultdict(float)
    for e in mixed['ledger']:charge[(e['task_id'],e['release'],e['path_id'])]+=e['charge']
    budget=[]
    for (tid,release,pid),debit in sorted(charge.items()):
        slack=record.rta_result.task_results[tid].delta_base[pid]
        if debit>slack+1e-8:raise ValueError('Shared path budget exceeded')
        budget.append(dict(task_id=tid,release_ms=release,path_id=pid,base_slack_ms=slack,charged_ms=debit,
            remaining_conservative_ms=slack-debit,scope='ledger-derived historical budget, not a live state'))
    csv_rows(PACKAGE/'benchmark/path_budget_audit.csv',budget)
    save(PACKAGE/'benchmark/future_reservations.json',mixed['future_path_reservations'])
    summary=dict(scope='FINITE_MODEL_TRACE_NOT_BOARD_RESULT',candidate=dict(method=METHOD,seed=SEED,mapping_id=w['mapping_id']),
        window_ms=mixed['ticks'],hard_completed=len(hard),hard_misses=len(mixed['hard_misses']),soft_completed=len(soft),
        soft_requests=len(mixed['soft_release_attempts']),soft_dropped=mixed['soft_dropped_jobs'],soft_in_flight=1,
        rm_starts=mixed['rm_compute_instances_started'],switches_between_compute_instances=mixed['rm_switches_between_compute_instances'],
        dpr_events=len(changes_rec),same_rm_reloads=sum(e['same_rm_reload'] for e in changes_rec),
        resident_function_changes_excluding_bypass=sum(e['functional_switch'] for e in changes_rec),
        initial_loads=sum(e['initial_load'] for e in changes_rec),soft_reuse_batches=mixed['soft_reuse_batches'],
        resource_utilization=mixed['resource_utilization'],energy_status=search['status'],bounds_mw=data['bounds_mw'],long_term_cycle=search['cycle'])
    save(PACKAGE/'benchmark/summary.json',summary)
    save(PACKAGE/'candidate_identity.json',dict(method=METHOD,search_seed=SEED,mapping_id=w['mapping_id'],
        complete_mapping=w['mapping'],qha_repeat_count=10,selected_as_lowest_qha_upper=True,
        search_unique=384,coverage_constraint=False,source_search_summary_sha256=sha(search_folder/'summary.json'),
        source_mixed_input_sha256=sha(TRACE/'input.json'),source_trace_sha256=sha(TRACE/'runtime_trace.json'),
        source_mixed_runtime_sha256=sha(TRACE/'mixed_runtime.json'),runtime_interface_canonical_sha256=data['input_sha256'],
        previous_candidate=dict(seed=91832,mapping_id='da9f213e710ba211'),global_optimum_proven=False))
    for src,dest in [(search_folder/'summary.json','selected_search_summary.json'),(search_folder/'manifest.json','selected_search_manifest.json'),
                     (SOURCE/'analysis/summary.json','supplement_statistics.json'),(TRACE/'manifest.json','mixed_validation_manifest.json')]:
        save(ev/dest,clean_origin(read(src)))
    save(ev/'qha_repeat_winners.json',[dict(seed=r['seed'],status=r['search']['status'],mapping_id=r['search']['winner']['mapping_id'],
        lower_mw=r['search']['winner']['lower_mw'],upper_mw=r['search']['winner']['upper_mw']) for r in qha])
    for src,dest in [(search_folder/'incumbent.csv','selected_incumbent.csv'),(SOURCE/'analysis/statistics.csv','supplement_statistics.csv')]:
        shutil.copyfile(src,ev/dest)
    shutil.copyfile(SOURCE/'analysis/statistics.csv',PACKAGE/'parameters/methods.csv')
    source_files=[]
    for old_entry in read(OLD/'source_manifest.json')['files']:
        entry=dict(old_entry);entry['sha256']=sha(PACKAGE/entry['package_path']);source_files.append(entry)
    evidence=[dict(repository_path=p.relative_to(ROOT).as_posix(),sha256=sha(p)) for p in
        [SOURCE/'manifest.json',SOURCE/'summary.json',search_folder/'manifest.json',search_folder/'summary.json',search_folder/'incumbent.csv',
         TRACE/'input.json',TRACE/'manifest.json',TRACE/'mixed_runtime.json',TRACE/'runtime_trace.json']]
    save(PACKAGE/'source_manifest.json',dict(build_base_commit=BASE_COMMIT,release_tag=TAG,source_run=f'QHA_s{SEED}',
        files=source_files,pinned_experiment_evidence=evidence,source_policy='repository-relative provenance; copied evidence is sufficient for offline checks',
        previous_package_sha256=old_digest,source_experiments_read_only=True))
    for mode,max_count in [('single_job',1),('periodic',None)]:
        save(PACKAGE/f'{mode}_release_plan.json',dict(schema='chapter4-backend-release-plan-v1',package_version=TAG,
            mode=mode,runtime_interface='runtime_interface.json',analysis_periods_and_path_budgets_unchanged=True,
            tasks=[dict(task_id=t['task_id'],period_ms=t['period_ms'],offset_ms=t['offset_ms'],max_releases=max_count) for t in scenario['task_instances']],
            total_compute_nodes=51 if max_count==1 else None,stop_ms=None if max_count==1 else 900001,
            backend_release_gate_required=True,model_entry_does_not_emulate_backend_release_cap=True))
    for filename in ('README_V2.md','RUNTIME_ADAPTATION_V2.md'):
        shutil.copyfile(Path(__file__).with_name(filename),PACKAGE/('README.md' if filename=='README_V2.md' else 'RUNTIME_ADAPTATION.md'))
    shutil.copyfile(Path(__file__).with_name('verify_bundle_v2.py'),PACKAGE/'scripts/verify_bundle.py')
    save(PACKAGE/'validation.json',dict(status='BUILD_CROSS_CHECKS_PASSED',formal_search_rerun=False,mixed_simulation_rerun=False,
        candidate_identity_verified=True,rta_paths_regenerated=True,finite_trace_counts_verified=True,
        independent_loader_test='PENDING_SOFTWARE_TESTS',old_release_unchanged=sha(OLD/'SHA256SUMS')==old_digest))
    if sha(OLD/'SHA256SUMS')!=old_digest:raise ValueError('Old release changed')
    seal()
    print('BUILT',PACKAGE,'payloads',len(read(PACKAGE/'manifest.json')['files']))


if __name__=='__main__':build()
