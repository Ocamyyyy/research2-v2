"""Export the completed parameter/screening phase and explicit stop conditions."""
from dataclasses import asdict
from pathlib import Path

from .parameters import OUT as SOURCES, REVIEW, sha
from .screen import OUT,resource_gate
from experiments.real_heterogeneous.period_joint_screen.core import read,save,Chapter4Input,Evaluation,key
from experiments.real_heterogeneous.pilot_scenarios import reference_mapping
from experiments.real_heterogeneous.eo_priority.runner import csv_rows


def generate():
    param=OUT/'r22_parameter_review';budget=read(param/'execution_budget_final.json')['parameters']
    original=read(REVIEW/'parameters_for_reanalysis.json')
    old={x['parameter_key']:x['original_r4_reserved_ns'] for x in original['parameter_classes']+original['DPR']}
    comparisons=[dict(original_r4_reserved_ns=old[x['parameter_key']],previous_2x3x_reserved_ns=x['old_reserved_ns'],**x) for x in budget]
    csv_rows(param/'parameter_comparison.csv',comparisons)
    save(param/'execution_budget_provenance_extended.json',comparisons)
    node_activity=[];path_rows=[]
    for t in read(param/'input_A.json')['tasks']:
        for n in t['nodes']:
            for resource,i in n['implementations'].items():
                node_activity.append(dict(task=t['name'],node=n['id'],resource=resource,parameter_key=i['parameter_key'],
                    reserved_ticks=i['execution_upper'],energy_api_ticks=i['activity']['api_ticks'],
                    compute_active_ticks=sum(b-a for a,b in i['activity']['compute_intervals']),
                    activity_is_measured_pure_ip=i['kind']=='cpu',device_activity_fraction_assumed=None if i['kind']=='cpu' else .5))
    csv_rows(param/'node_energy_reference.csv',node_activity)
    frontier=read(OUT/'targeted_frontier.json');rta_ok=[]
    for case in frontier['cases']:
        folder=OUT/'scene_screen'/case['case'];model=Chapter4Input(folder/'input.json');ev=Evaluation(model,folder/'eval')
        f=case['best_after_targeted_expansion'];mapping={tuple(map(int,k.split(':'))):v for k,v in f['mapping'].items()}
        record=ev.cache[key(mapping)]
        save(folder/'reference_rta_results.json',dict(scope='IDEAL_INDEPENDENT_RESOURCE_CONTROL_NOT_BACKEND_RTA',
            input_sha256=model.input_sha256,mapping=f['mapping'],rta=asdict(record.rta_result)))
        save(folder/'reference_initial_path_slack.json',dict(scope='CONTROL_ONLY_NOT_FOR_RUNTIME_IMPORT',
            mapping_id=f['mapping_id'],path_slack={str(tid):tr.delta_base for tid,tr in record.rta_result.task_results.items()}))
        save(folder/'reference_mapping.json',dict(scope='REFERENCE_POOL_NOT_384_SEARCH_WINNER',**f))
        for tid,tr in record.rta_result.task_results.items():
            for pid,p in tr.path_results.items():
                path_rows.append(dict(case=case['case'],task=model.task_names[tid],path_id=pid,
                    response=p.response_time,initial_path_slack=tr.delta_base[pid],
                    source='fresh formal RTA per mapping, not imported zero/job-level slack',backend_certified=False))
        rta_ok.append(dict(case=case['case'],time_first_equals_cpu_first=reference_mapping(model,'time_first')==reference_mapping(model,'cpu_first')))
    csv_rows(OUT/'reference_path_slack.csv',path_rows);save(OUT/'time_first_baseline_check.json',rta_ok)
    code=SOURCES/'evidence/runtime_source'
    save(OUT/'runtime_source_audit.json',dict(repository='Ocamyyyy/hc_dag_runtime_CPU_preempt',
        commit='7ac549d7fb10bcb3d375e522e13b4fd5c402367d',source_sha256={str(p.relative_to(code)):sha(p) for p in code.rglob('*') if p.is_file()},
        verified_constructor='src/runtime/experiment.cpp:82 FormalScheduler(execution_contract)',
        mode='include/scheduling/formal_scheduler.h:52,116 Mode::Baseline is a mode, not BaselineScheduler concrete type',
        callback='src/runtime/formal_runtime.cpp formal_completed/formal_progress/formal_configured',
        feedback='src/scheduling/formal_scheduler.cpp record_saving/record_overrun/assess/commit; feedback_envelope.cpp',
        record_saving_requires_matching_completed_node=True,phase_debit_retained=True,
        python_parity_verified=False,actual_elf_to_git_build_identity_proven=False,
        r12_concrete_type_remains_unconfirmed=True))
    zipfile=Path('D:/Workspace/SARTest/DPR_references/r22_postboard_review_20261230.zip')
    save(OUT/'phase_manifest.json',dict(phase='PARAMETER_REVIEW_AND_TARGETED_REFERENCE_SCREEN_ONLY',
        review_zip_sha256=sha(zipfile),review_zip_external_sidecar_available=False,
        raw_A=read(SOURCES/'evidence/A/inventory.json')['source'],raw_B=read(SOURCES/'evidence/B/inventory.json')['source'],
        A_parameter_input_sha256=sha(param/'input_A.json'),code_sha256={p.name:sha(p) for p in Path(__file__).parent.glob('*.py')},
        old_deployment_manifest_sha256=sha(Path('handoff/chapter4/calibrated_r4_four_rm_single_job_20261230/manifest.json')),
        caches_context_isolated_by_input_and_core_code=True,formal_searches_run=0,new_384_searches=0,
        new_board_runs=0,deployment_frozen=False,pushed_to_cloud=False))
    wait=read(OUT/'board_trace_review/soft_npu_wait_statistics.json')
    long=next(x for x in wait if x['group']=='B' and x['job']=='soft_eo_2_job1')
    save(OUT/'summary.json',dict(parameter_keys=63,node_parameter_keys=57,r22_node_keys=25,
        r22_dpr_keys=5,ideal_scenes=8,initial_reference_evaluations=216,
        additional_targeted_evaluations=len(frontier['candidates']),soft_pairs=32,
        best_references_use_hard_fpga=False,qualified_deployment_scenes=0,
        soft_npu_long_wait_us=long['ready_to_submit_us'],wait_accounting=long['last_reason_accounting_us'],
        wait_causes_are_last_observed_primary_reason_not_causal_bounds=True,
        actual_feedback_simulation_completed=False,backend_rta_completed=False,
        formal30_started=False,freeze_or_publish_performed=False,
        gate=resource_gate(),next_phase='DO_NOT_START_FORMAL30_OR_REPLACE_DEPLOYMENT'))
    print('R22 REPORT EXPORT complete; no deployment recommendation or formal batch',flush=True)


if __name__=='__main__':generate()
