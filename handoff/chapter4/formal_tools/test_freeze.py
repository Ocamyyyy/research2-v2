import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

from .build_freeze import PACKAGE,ROOT,completion_metrics,read
from .verify_bundle import verify


def test_complete_payload_hashes_and_schema_fields():
    assert verify(PACKAGE)['status']=='VERIFIED'
    manifest=read(PACKAGE/'manifest.json')
    assert manifest['source_commit'].startswith('935d289f6')
    assert not any(x['path'].endswith(('.pkl','.pyc')) for x in manifest['files'])


def test_frozen_instances_graphs_and_initial_state():
    c=read(PACKAGE/'frozen_scenario.json');d=read(PACKAGE/'runtime_interface.json')
    assert [(t['task_id'],t['period_ms'],t['deadline_ms'],t['offset_ms']) for t in c['task_instances']]==[
        (0,15001,15000,0),(1,90001,90000,0),(2,15000,None,7300),(3,15000,None,14800)]
    assert {t['name']:len(t['nodes']) for t in d['task_contracts']}=={
        'hard_sar':31,'hard_eo':8,'soft_eo_1':6,'soft_eo_2':6}
    assert d['initial_rp_state']=={'10':'Bypass','11':'Bypass'}
    assert c['initial_rp']['10']['idle_mw']==.154 and c['initial_rp']['11']['idle_mw']==.304
    assert d['hard_tasks'][0]['priority']==0 and d['hard_tasks'][1]['priority']==1
    assert [t['max_active_jobs'] for t in c['task_instances'][2:]]==[3,3]


def test_deployment_inputs_need_no_windows_absolute_paths():
    from experiments.real_heterogeneous.inputs import Chapter4Input
    model=Chapter4Input(PACKAGE/'deployment_input.json')
    assert [len(t.nodes) for t in model.tasks]==[8,31,6,6]
    def walk(x):
        if isinstance(x,dict):return [v for value in x.values() for v in walk(value)]
        if isinstance(x,list):return [v for value in x for v in walk(value)]
        return [x] if isinstance(x,str) else []
    for filename in ('deployment_input.json','runtime_interface.json'):
        assert not any(re.match(r'^[A-Za-z]:[\\/]',x) for x in walk(read(PACKAGE/filename)))


def test_actual_reference_and_resident_conservation():
    import csv
    m=read(PACKAGE/'benchmark/summary.json')
    assert (m['hard_completed'],m['soft_completed'],m['soft_requests'])==(70,119,120)
    assert m['hard_misses']==0 and m['energy_status']=='PARTIAL'
    assert m['rm_starts']=={'NMS':60,'ImageMake':119,'FFT':60}
    assert (m['dpr_events'],m['same_rm_reloads'],m['initial_loads'],m['resident_function_changes_excluding_bypass'])==(121,59,2,60)
    rows=list(csv.DictReader((PACKAGE/'benchmark/rp_resident_segments.csv').open(encoding='utf-8-sig')))
    for rp in ('10','11'):
        r=[x for x in rows if x['rp']==rp]
        assert float(r[0]['start_ms'])==0 and r[0]['resident']=='Bypass'
        assert all(float(a['end_ms'])==float(b['start_ms']) for a,b in zip(r,r[1:]))
        assert float(r[-1]['end_ms'])==900001


def test_realized_utility_preserves_unknown_initial_aoi_and_missing_scores():
    mixed=dict(hard_completions=[],ticks=30,
        soft_completions=[dict(task_id=2,job_id=1,release_time=10,completion_time=15),
                          dict(task_id=2,job_id=2,release_time=20,completion_time=25)],
        soft_release_attempts=[dict(task_id=2,dropped=False),dict(task_id=2,dropped=False)])
    _,_,rows=completion_metrics(mixed,dict(hard_tasks=[],soft_tasks=[dict(task_id=2)]))
    r=rows[0]
    assert r['realized_aoi_completion_gain_ms']==10
    assert r['aoi_area_ms_squared']==137.5
    assert r['aoi_mean_after_first_valid_result_ms']==pytest.approx(137.5/15)
    assert r['per_action_policy_score'] is None


def test_runtime_snapshot_is_same_source_and_features_fail_closed():
    for p in (PACKAGE/'runtime_code/src').glob('*.py'):
        assert p.read_bytes().replace(b'\r\n',b'\n')==(ROOT/'src'/p.name).read_bytes().replace(b'\r\n',b'\n')
    flags=read(PACKAGE/'runtime_adaptation_contract.json')['features']
    assert flags['hard_resident_dpr_skip']=='DISABLED'
    assert flags['automatic_early_completion_slack_credit']=='NOT_IMPLEMENTED'
    assert flags['soft_resident_dpr_skip']=='IMPLEMENTED_MODEL_PROTOCOL'


def test_detached_package_initializes_without_repository_imports(tmp_path):
    dest=tmp_path/'detached';shutil.copytree(PACKAGE,dest,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    result=subprocess.run([sys.executable,'-I',str(dest/'scripts/runtime_entry.py'),'--steps','20','--check-rta'],
        cwd=tmp_path,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=30)
    assert result.returncode==0,result.stderr
    d=json.loads(result.stdout.strip().splitlines()[-1])
    assert d['response_bounds']=={'0':11949.0,'1':88380.0}
    assert len(d['soft'])==2 and not d['early_completion_backend_callback']


def test_tampered_mapping_fails_before_runtime(tmp_path):
    dest=tmp_path/'tampered';shutil.copytree(PACKAGE,dest,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    p=dest/'runtime_interface.json';p.write_text(p.read_text(encoding='utf-8')+' ',encoding='utf-8')
    with pytest.raises(ValueError,match='SHA mismatch'):verify(dest)


def test_online_model_needs_only_standard_library(tmp_path):
    result=subprocess.run([sys.executable,'-I','-S',str(PACKAGE/'scripts/runtime_entry.py'),'--steps','20'],
        cwd=tmp_path,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=20)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1])['steps']==20
