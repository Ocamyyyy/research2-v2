"""Build a portable deployment contract from immutable completed QHA evidence."""
import ast
from collections import Counter,defaultdict
from copy import deepcopy
from dataclasses import asdict
import hashlib
import importlib.metadata
import json
from pathlib import Path,PureWindowsPath
import platform as host_platform
import re
import shutil
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[3]
SOURCE_COMMIT='935d289f65eeee7122b74fe019c458a7202c3321'
PACKAGE=ROOT/'handoff/chapter4/formal_dual_soft_20261229'
SOURCE=ROOT/'experiments/real_heterogeneous/output/dual_soft_comparison_001'


def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def read(path):return json.loads(Path(path).read_text(encoding='utf-8'))
def save(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes((json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode('utf-8'))
def csv_rows(path,rows):
    from experiments.real_heterogeneous.eo_priority.runner import csv_rows as write
    write(path,rows)


def clean_origin(value):
    if isinstance(value,dict):return {k:clean_origin(v) for k,v in value.items()}
    if isinstance(value,list):return [clean_origin(v) for v in value]
    if isinstance(value,str) and re.match(r'^[A-Za-z]:[\\/]',value):
        return 'ORIGIN_ONLY_NOT_RUNTIME_DEPENDENCY:'+PureWindowsPath(value).name
    return value


def relative_sources(data):
    for item in [*data.get('sources',[]),*(t['graph_contract'] for t in data['tasks' if 'tasks' in data else 'task_contracts'])]:
        parts=PureWindowsPath(item['path']).parts if '\\' in item['path'] else Path(item['path']).parts
        tail=Path(*parts[parts.index('contracts')+1:]).as_posix()
        item['path']='contracts/'+tail;item['path_base']='PACKAGE_ROOT'
    return clean_origin(data)


def derive_resident(trace,interface,horizon):
    node_rp={(t['id'],n['id']):n['map'] for t in interface['hard_tasks'] for n in t['nodes']}
    node_rp.update({(t['task_id'],n['node_id']):n['resource'] for t in interface['soft_tasks'] for n in t['nodes']})
    resident={int(k):v for k,v in interface['initial_rp_state'].items()}
    changes=[];segments=[];last={r:0 for r in resident}
    rec=interface['resources']['rec']
    for row in sorted((r for r in trace if r['resource']==rec and r['label']),key=lambda r:(r['start'],r['end'])):
        kind,tid,job,nid,target=row['label']
        if kind!='rec':raise ValueError('Unexpected Rec trace kind')
        rp=node_rp[(tid,nid)];old=resident[rp]
        segments.append(dict(rp=rp,start_ms=last[rp],end_ms=row['end'],resident=old,
            scope='logical resident; configuration ramp is separately identified in resource_trace'))
        changes.append(dict(start_ms=row['start'],config_end_ms=row['end'],rp=rp,task_id=tid,
            job_ids=list(ast.literal_eval(job)) if isinstance(ast.literal_eval(job),tuple) else [ast.literal_eval(job)],
            node_id=nid,old_rm=old,new_rm=target,same_rm_reload=old==target,
            functional_switch=old not in (None,'Bypass') and old!=target,
            initial_load=old in (None,'Bypass')))
        resident[rp]=target;last[rp]=row['end']
    for rp in resident:segments.append(dict(rp=rp,start_ms=last[rp],end_ms=horizon,resident=resident[rp],
        scope='logical resident; not a constant-power certificate'))
    return changes,segments


def completion_metrics(mixed,interface):
    hard=[];soft=[];utility=[]
    hard_tasks={t['id']:t for t in interface['hard_tasks']}
    for e in mixed['hard_completions']:
        r=e['completion_time']-e['release_time'];tid=e['task_id']
        hard.append(dict(**e,response_ms=r,deadline_met=e['completion_time']<=e['absolute_deadline'],
            rta_bound_ms=interface['hard_rta'][str(tid)]['response_ticks'],
            deadline_margin_ms=e['absolute_deadline']-e['completion_time']))
    for e in mixed['soft_completions']:soft.append(dict(**e,response_ms=e['completion_time']-e['release_time']))
    for t in interface['soft_tasks']:
        tid=t['task_id'];events=sorted((e for e in mixed['soft_completions'] if e['task_id']==tid),key=lambda e:(e['completion_time'],e['job_id']))
        previous=None;gain=0;area=0.;valid_start=events[0]['completion_time'] if events else None
        for i,e in enumerate(events):
            gain+=0 if previous is None else max(0,e['release_time']-previous)
            previous=e['release_time'] if previous is None else max(previous,e['release_time'])
            left=e['completion_time'];right=events[i+1]['completion_time'] if i+1<len(events) else mixed['ticks']
            area+=((right-previous)**2-(left-previous)**2)/2
        requests=sum(e['task_id']==tid for e in mixed['soft_release_attempts'])
        dropped=sum(e['task_id']==tid and e['dropped'] for e in mixed['soft_release_attempts'])
        utility.append(dict(task_id=tid,requests=requests,completed=len(events),dropped=dropped,
            in_flight=requests-len(events)-dropped,window_completion_ratio=len(events)/requests if requests else None,
            throughput_jobs_per_second=len(events)/(mixed['ticks']/1000),
            realized_aoi_completion_gain_ms=gain,
            aoi_mean_after_first_valid_result_ms=area/(mixed['ticks']-valid_start) if valid_start is not None else None,
            aoi_area_ms_squared=area,aoi_valid_start_ms=valid_start,
            initial_aoi='undefined before first completion; no invented initial timestamp',
            per_action_policy_score=None,policy_score_status='N/A_NOT_SAVED_IN_ORIGINAL_TRACE'))
    return hard,soft,utility


def seal(package):
    files=[]
    for p in sorted(package.rglob('*')):
        if p.is_file() and p.name not in ('manifest.json','SHA256SUMS') and '__pycache__' not in p.parts and p.suffix!='.pyc':
            files.append(dict(path=p.relative_to(package).as_posix(),bytes=p.stat().st_size,sha256=sha(p)))
    save(package/'manifest.json',dict(schema='chapter4-formal-deployment-package-v1',
        release='chapter4-formal-dual-soft-20261229',source_commit=SOURCE_COMMIT,
        source_repository='https://github.com/Ocamyyyy/research2-v2',
        branch='chapter4-real-pilot-handoff-20261228',
        git_release_resolution='git rev-parse chapter4-formal-dual-soft-20261229^{commit}',
        files=files,hash_scope='all payload except this manifest/SHA256SUMS; SHA256SUMS additionally covers manifest'))
    lines=[f'{item["sha256"]}  {item["path"]}' for item in files]
    lines.append(f'{sha(package/"manifest.json")}  manifest.json')
    (package/'SHA256SUMS').write_bytes(('\n'.join(lines)+'\n').encode())


def build():
    from experiments.real_heterogeneous.inputs import Chapter4Input
    from experiments.real_heterogeneous.period_joint_screen.core import Evaluation,key
    selected=SOURCE/'runs/QHA_s91832';model=Chapter4Input(selected/'input.json')
    result=read(selected/'result.json');search=result['search']
    if result['run_status']!='COMPLETE' or search['search_unique']!=384 or search['seed']!=91832:
        raise ValueError('The registered completed QHA deployment winner changed')
    mapping={tuple(map(int,k.split(':'))):v for k,v in search['winner']['mapping'].items()}
    record=Evaluation(model,selected/'evaluation').cache[key(mapping)]
    data=read(selected/'runtime_interface.json');mixed=read(selected/'mixed_runtime.json');trace=read(selected/'runtime_trace.json')
    if mixed['ticks']!=900001 or mixed['hard_misses'] or mixed['rm_compute_instances_started']!={'NMS':60,'ImageMake':119,'FFT':60}:
        raise ValueError('Frozen finite reference did not match selected evidence')
    PACKAGE.mkdir(parents=True,exist_ok=True)
    for rel in ('contracts','parameters','benchmark','scripts','runtime_code/src'):(PACKAGE/rel).mkdir(parents=True,exist_ok=True)
    source_contracts=ROOT/'experiments/real_heterogeneous/pilot_20261227/contracts'
    source_files=[]
    for p in sorted(source_contracts.rglob('*.json')):
        dest=PACKAGE/'contracts'/p.relative_to(source_contracts);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,dest)
        source_files.append(dict(package_path=dest.relative_to(PACKAGE).as_posix(),
            source_git_path=p.relative_to(ROOT).as_posix(),source_commit=SOURCE_COMMIT,sha256=sha(p)))
    for p in sorted((ROOT/'src').glob('*.py')):
        original=subprocess.check_output(['git','show',SOURCE_COMMIT+':'+p.relative_to(ROOT).as_posix()],cwd=ROOT)
        if original.replace(b'\r\n',b'\n')!=p.read_bytes().replace(b'\r\n',b'\n'):
            raise ValueError('Runtime source differs from frozen source commit: '+p.name)
        dest=PACKAGE/'runtime_code/src'/p.name;shutil.copyfile(p,dest)
        source_files.append(dict(package_path=dest.relative_to(PACKAGE).as_posix(),source_git_path='src/'+p.name,
            source_commit=SOURCE_COMMIT,sha256=sha(p)))
    evidence=[]
    pinned=ROOT/'experiments/real_heterogeneous/period_joint_screen/dual_soft_evidence'
    for filename in ('runtime_interface.json','runtime_trace.json','mixed_runtime.json'):
        if sha(pinned/filename)!=sha(selected/filename):raise ValueError('Selected reference differs from 935 pinned evidence')
        evidence.append(dict(source_git_path=(pinned/filename).relative_to(ROOT).as_posix(),sha256=sha(pinned/filename),
            source_commit=SOURCE_COMMIT))
    original_interface_sha=data['input_sha256'];data=relative_sources(deepcopy(data));data.pop('input_sha256')
    data['package_version']='chapter4-formal-dual-soft-20261229'
    data['source_interface_sha256']=original_interface_sha
    data['deployment_status']='FROZEN_MODEL_SCENARIO_REQUIRES_BACKEND_QUALIFICATION'
    data['input_sha256']=hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()
    save(PACKAGE/'runtime_interface.json',data)
    shutil.copyfile(ROOT/'experiments/real_heterogeneous/interfaces/runtime_manager_v1.schema.json',PACKAGE/'runtime_interface.schema.json')
    deployment=relative_sources(deepcopy(model.config));deployment['priority_study']=deepcopy(data['priority_study'])
    deployment['joint_period_study'].update(soft_period_ms=15000,soft_offsets_ms=[7300,14800])
    save(PACKAGE/'deployment_input.json',deployment)
    raw=model.config['tasks'];by_name={t['name']:t for t in raw}
    names={0:'hard_eo',1:'hard_sar',2:'soft_eo_1',3:'soft_eo_2'}
    instances=[dict(task_id=tid,name=n,contract='soft_eo' if tid>=2 else n,
        criticality=by_name[n]['criticality'],period_ms=by_name[n]['period_ticks'],deadline_ms=by_name[n]['deadline_ticks'],
        offset_ms=by_name[n]['offset_ticks'],priority=tid if tid<2 else None,
        max_active_jobs=by_name[n]['max_active_jobs'],buffer_namespace=f'task/{tid}/job/<job_id>',
        soft_service_requirement='best effort under Hard-Safe admission; no guaranteed per-job deadline' if tid>=2 else None)
        for tid,n in names.items()]
    scenario=dict(schema='chapter4-frozen-dual-soft-scenario-v1',release='chapter4-formal-dual-soft-20261229',
        source_commit=SOURCE_COMMIT,selection=dict(method='QHA',seed=91832,budget=384,objective='BOUND_UPPER',
            coverage_constraint=False,global_optimum_proven=False),
        analysis_mode='FIXED_DETERMINISTIC_ENGINEERING_BUDGET',task_instances=instances,
        experiment_window=dict(start_ms=0,end_ms=900001,semantics='half-open [0,900001); not a steady-state certificate'),
        initial_rp=deployment['initial_rp'],soft_policy=dict(weight_aoi=1,weight_progress=1,weight_queue=.5,
            weight_reuse=.5,weight_reconfiguration=.25,weight_occupancy=.25),
        hard_reconfiguration='EVERY_JOB_EVERY_FPGA_NODE',soft_reconfiguration='RESIDENT_REUSE_WITH_ADMISSION',
        early_real_completion_callback_enabled=False,hard_resident_dpr_skip_enabled=False,
        empirical_timing_not_proven_wcet=True,shared_resource_assumptions=deployment['assumptions'])
    save(PACKAGE/'frozen_scenario.json',scenario)
    save(PACKAGE/'runtime_adaptation_contract.json',dict(schema='chapter4-runtime-adaptation-status-v1',
        status='FROZEN_MODEL_PROTOCOL_WITH_EXPLICIT_BACKEND_GAPS',
        features=dict(unified_fpga_npu_admission='IMPLEMENTED_MODEL_PROTOCOL',
            event_replanning='IMPLEMENTED_MODEL_PROTOCOL',soft_resident_dpr_skip='IMPLEMENTED_MODEL_PROTOCOL',
            backend_early_api_completion_callback='NOT_IMPLEMENTED_IN_FROZEN_MODEL',
            automatic_early_completion_slack_credit='NOT_IMPLEMENTED',hard_resident_dpr_skip='DISABLED'),
        budget_rule='Soft reuse charges rec=0 prospectively; never refund the same omitted DPR twice',
        backend_event_proposal=dict(status='PROPOSAL_NOT_AN_EXECUTABLE_CALLBACK_API',
            required_fields=['event_id','task_id','job_id','node_id','resource_id','monotonic_time_ns',
                'full_api_finished','transfers_finished','buffer_ownership_released','state_version','success'],
            event_kinds=['NODE_API_COMPLETE','DPR_API_END','DEVICE_FAILURE_OR_RESET'],
            quantization='ceil(actual monotonic elapsed ns / tick_ns); never free before actual API completion'),
        timing_gate='Actual early completion requires valid lower bounds and re-audited variable-duration windows; upper is not lower',
        dpr_end_gate='full DPR API including prepare/restore; raw bitstream transport-complete is insufficient',
        shared_device_gate='resolve DEVICE_IO_LOCK/DDR/CDMA/model-switch/Buffer assumptions before claiming board timing',
        npu_session_forbids_dpr=False))
    save(PACKAGE/'parameters/hard_rta_full.json',asdict(record.rta_result))
    save(PACKAGE/'parameters/resources_and_compatibility.json',dict(resources=data['resources'],control_cpu=data['control_cpu'],
        logical_labels={'0':'CPU0','1':'CPU1','10':'RP0','11':'RP1','20':'NPU','99':'Rec'},
        rp_rm_power=deployment['rp_rm_power'],runtime_energy_configuration=data['power'],
        physical_measurement_environment='contracts/workload_and_environment_contract.json',
        physical_core_binding='measurement CPU_workers=0,1; control=2; Backend must explicitly verify physical affinity',
        npu_session_forbids_dpr=False,resource_mutex_and_ddr='not certified by model; see deployment boundaries'))
    params=read(source_contracts/'optimizer_parameters.json')
    save(PACKAGE/'parameters/timing_registry.json',dict(version=params['version'],unit=params['unit'],
        selected_value_field=params['selected_value_field'],parameter_classes=params['parameter_classes'],DPR=params['DPR'],
        proven_WCET=False,role='original full statistics including mean; no external execution_parameters file required'))
    save(PACKAGE/'parameters/capabilities_and_activity.json',dict(capabilities=data['capabilities'],activity=data['activity_model'],
        resolved_implementation_tables=[dict(name=t['name'],nodes=t['nodes']) for t in deployment['tasks']]))
    # Derived tables only: source experiment JSON/CSV/checkpoints remain untouched.
    for f in ('resource_trace.json','mixed_runtime.json'):
        shutil.copyfile(selected/('runtime_trace.json' if f=='resource_trace.json' else f),PACKAGE/'benchmark'/f)
    hard,soft,utility=completion_metrics(mixed,data)
    csv_rows(PACKAGE/'benchmark/hard_jobs.csv',hard);csv_rows(PACKAGE/'benchmark/soft_jobs.csv',soft)
    save(PACKAGE/'benchmark/soft_utility.json',dict(policy_weights=scenario['soft_policy'],metrics=utility,
        limitation='realized AoI completion gain only; missing historical per-action scores remain N/A'))
    changes,segments=derive_resident(trace,data,mixed['ticks'])
    if len(changes)!=mixed['rec_operations_started']:raise ValueError('Reconstructed DPR count differs')
    csv_rows(PACKAGE/'benchmark/configuration_events.csv',changes)
    csv_rows(PACKAGE/'benchmark/rp_resident_segments.csv',segments)
    csv_rows(PACKAGE/'benchmark/resource_intervals.csv',[dict(resource=r['resource'],start_ms=r['start'],end_ms=r['end'],
        kind=r['label'][0] if r['label'] else 'idle',task_id=r['label'][1] if r['label'] else None,
        job_ids=r['label'][2] if r['label'] else None,node_id=r['label'][3] if r['label'] else None,
        rm=r['label'][4] if r['label'] else None) for r in trace])
    csv_rows(PACKAGE/'benchmark/soft_batches.csv',mixed['soft_batches'])
    csv_rows(PACKAGE/'benchmark/admission_ledger.csv',mixed['ledger'])
    charges=defaultdict(float)
    for x in mixed['ledger']:charges[(x['task_id'],x['release'],x['path_id'])]+=x['charge']
    budget=[]
    for (tid,release,pid),charge in sorted(charges.items()):
        base=record.rta_result.task_results[tid].delta_base[pid]
        if charge>base+1e-8:raise ValueError('Ledger-derived debit exceeds base slack')
        budget.append(dict(task_id=tid,release_ms=release,path_id=pid,base_slack_ms=base,charged_ms=charge,
            remaining_conservative_ms=base-charge,scope='historical ledger-derived; not a live state snapshot'))
    csv_rows(PACKAGE/'benchmark/path_budget_audit.csv',budget)
    save(PACKAGE/'benchmark/future_reservations.json',mixed['future_path_reservations'])
    save(PACKAGE/'benchmark/summary.json',dict(scope='FINITE_MODEL_TRACE_NOT_BOARD_RESULT',window_ms=mixed['ticks'],
        hard_completed=len(hard),hard_misses=len(mixed['hard_misses']),soft_completed=len(soft),soft_requests=len(mixed['soft_release_attempts']),
        soft_dropped=mixed['soft_dropped_jobs'],soft_in_flight=1,rm_starts=mixed['rm_compute_instances_started'],
        switches_between_compute_instances=mixed['rm_switches_between_compute_instances'],dpr_events=len(changes),
        resident_function_changes_excluding_bypass=sum(e['functional_switch'] for e in changes),
        same_rm_reloads=sum(e['same_rm_reload'] for e in changes),initial_loads=sum(e['initial_load'] for e in changes),
        soft_reuse_batches=mixed['soft_reuse_batches'],resource_utilization=mixed['resource_utilization'],
        energy_scope='Hard-only long-term design estimate; no mixed total average claimed',
        energy_status=search['status'],bounds_mw=data['bounds_mw'],long_term_cycle=search['cycle']))
    for f in ('hard_energy_components.json',):shutil.copyfile(selected/f,PACKAGE/'benchmark'/f)
    for f in ('hard_rta.csv','path_slack.csv','final_mapping.csv','hard_energy_components.csv','jobs.csv','methods.csv'):
        rows=list(__import__('csv').DictReader((SOURCE/'analysis'/f).open(encoding='utf-8-sig')))
        if rows and 'run' in rows[0]:rows=[r for r in rows if r['run']=='QHA_s91832']
        csv_rows(PACKAGE/'parameters'/(f if f!='jobs.csv' else 'task_response_summary.csv'),rows)
    for f in ('runtime_entry.py','verify_bundle.py'):shutil.copyfile(Path(__file__).with_name(f),PACKAGE/'scripts'/f)
    for f in ('README_DEPLOYMENT.md','RUNTIME_ADAPTATION.md'):
        shutil.copyfile(Path(__file__).with_name(f),PACKAGE/('README.md' if f=='README_DEPLOYMENT.md' else f))
    (PACKAGE/'requirements-offline-check.txt').write_bytes(b'numpy\nscipy\npytest\n')
    (PACKAGE/'requirements-runtime.txt').write_bytes(b'# Python >=3.11; the frozen runtime_entry uses the standard library.\n# Optional runtime_trace/workload plotting modules require matplotlib.\n')
    (PACKAGE/'.gitattributes').write_bytes(b'* -text whitespace=blank-at-eol,blank-at-eof,space-before-tab,cr-at-eol\n'
        b'runtime_code/** whitespace=-blank-at-eol,blank-at-eof,space-before-tab,cr-at-eol\n')
    save(PACKAGE/'source_manifest.json',dict(source_commit=SOURCE_COMMIT,files=source_files,pinned_experiment_evidence=evidence,
        original_interface_sha256=original_interface_sha,source_run='QHA_s91832',
        source_path_policy='repository-relative names; raw measurement provenance paths are origin text, never loader dependencies'))
    wanted={
        'model.py':['Node.minimum_occupancy_time','Task.compute_est','Task.compute_lst','Task.compute_node_windows'],
        'hard_rta.py':['analyze_hard_task_set','compute_lp_blocking'],
        'hard_schedule.py':['generate_static_hard_schedule','_submit_one_hard_fpga_node','_dispatch_hard_npu_nodes'],
        'runtime.py':['RuntimeSimulator.step','renew_hard_jobs_stage','_process_hard_schedule_end_boundaries',
            '_commit_soft_fpga_batch_and_replan_hard_schedule','_extract_existing_cpu_future_workload_for_soft_batch_replan'],
        'unified_admission.py':['waiting_windows','charges','deduct','replan','select_and_commit'],
        'soft_schedule.py':['submit_batch_candidate'],'policy.py':['_job_aoi_gain','select_soft_schedule_actions']}
    implementation=[]
    for filename,names in wanted.items():
        tree=ast.parse((ROOT/'src'/filename).read_text(encoding='utf-8-sig'));found={}
        def visit(nodes,prefix=''):
            for node in nodes:
                if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
                    found[prefix+node.name]=node
                elif isinstance(node,ast.ClassDef):visit(node.body,prefix+node.name+'.')
        visit(tree.body)
        for symbol in names:
            node=found[symbol]
            implementation.append(dict(file='runtime_code/src/'+filename,symbol=symbol,
                line=node.lineno,end_line=node.end_lineno,source_commit=SOURCE_COMMIT))
    save(PACKAGE/'implementation_map.json',implementation)
    save(PACKAGE/'environment.json',dict(python=sys.version,platform=host_platform.platform(),
        installed={n:importlib.metadata.version(n) for n in ('numpy','scipy','pytest')},
        claim='tested build environment, not a cross-platform bit-exact promise'))
    seal(PACKAGE)
    print('BUILT',PACKAGE,'files',len(read(PACKAGE/'manifest.json')['files']))


if __name__=='__main__':
    sys.path.insert(0,str(ROOT));build()
