"""Short software release checks; no searches or full mixed windows."""
from collections import Counter
import csv
from copy import deepcopy
import hashlib
import json
import re
import shutil
import subprocess
import sys

import pytest

from .build_freeze import read, sha, ROOT
from .build_freeze_v2 import PACKAGE, OLD, TAG, seal, build
from .verify_bundle_v2 import verify


def test_candidate_full_hashes_and_old_version_preserved():
    assert verify(PACKAGE)['candidate']=='72ee495fa78ee209'
    assert verify(PACKAGE)['payload_files']==92
    assert read(OLD/'frozen_scenario.json')['selection']['seed']==91832
    assert read(OLD/'parameters/hard_rta_full.json')['task_results']['1']['worst_response_time']==88380
    identity=read(PACKAGE/'candidate_identity.json')
    assert identity['search_seed']==91834 and len(identity['complete_mapping'])==39
    files=read(PACKAGE/'manifest.json')['files']
    assert not any(p['path'].endswith(('.pkl','.pyc')) for p in files)


def test_seven_changes_and_full_grouped_mapping_match_original_winner():
    with (PACKAGE/'parameters/mapping_changes.csv').open(encoding='utf-8-sig') as f:rows=list(csv.DictReader(f))
    assert {r['node']:(r['old_resource'],r['new_resource']) for r in rows}=={
        'S5_0':('10','1'),'S5_2':('1','10'),'S5_3':('10','1'),'S7_0':('1','10'),
        'S9_0':('0','1'),'S9_2':('0','1'),'S9_3':('0','1')}
    groups=read(PACKAGE/'parameters/grouped_mapping.json')
    fpga=next(g for g in groups if g['task']=='hard_sar' and g['resource']==10)
    assert set(fpga['nodes'])=={'S5_1','S5_2','S7_0','S7_1','S7_2','S7_3'}


def test_new_rta_path_budgets_and_energy_five_terms():
    data=read(PACKAGE/'runtime_interface.json')
    assert data['selection_provenance']['search_seed']==91834
    assert data['hard_rta']['0']['response_ticks']==11949
    assert data['hard_rta']['1']['response_ticks']==88384
    assert min(data['hard_rta']['1']['path_slacks_ticks'].values())==1616
    energy=read(PACKAGE/'parameters/energy_summary.json')
    assert energy['status']=='PARTIAL' and energy['exact_average_power_mw'] is None
    assert energy['upper_mw']==pytest.approx(855.7711449115453)
    assert energy['lower_mw']==pytest.approx(848.617730616304)
    assert set(energy['components_mw'])=={'CPU','NPU_PL','RM_RESIDENT','RM_DYNAMIC','FPGA_REC'}
    assert energy['savings_vs_time_first_percent']['lower']==pytest.approx(3.9627634568659476)


def test_source_trace_actual_compute_and_last_soft_in_flight():
    summary=read(PACKAGE/'benchmark/summary.json')
    assert (summary['hard_completed'],summary['hard_misses'],summary['soft_completed'],summary['soft_requests'],summary['soft_dropped'],summary['soft_in_flight'])==(70,0,119,120,0,1)
    assert summary['rm_starts']=={'FFT':60,'NMS':60,'ImageMake':119}
    assert (summary['dpr_events'],summary['same_rm_reloads'],summary['resident_function_changes_excluding_bypass'],summary['soft_reuse_batches'])==(121,59,60,118)
    for tid in ('2','3'):
        rows=[n for t in read(PACKAGE/'runtime_interface.json')['soft_tasks'] if str(t['task_id'])==tid for n in t['nodes']]
        assert next(n for n in rows if n['bitstream']=='ImageMake')['resource']==11


def test_single_job_gate_keeps_periods_and_has_51_nodes():
    a=read(PACKAGE/'single_job_release_plan.json');b=read(PACKAGE/'periodic_release_plan.json')
    assert a['total_compute_nodes']==51 and a['analysis_periods_and_path_budgets_unchanged']
    assert [t['max_releases'] for t in a['tasks']]==[1]*4
    assert [(t['period_ms'],t['offset_ms']) for t in a['tasks']]==[(15001,0),(90001,0),(15000,7300),(15000,14800)]
    assert [t['max_releases'] for t in b['tasks']]==[None]*4 and b['stop_ms']==900001


def test_portable_inputs_and_unchanged_online_algorithms():
    from experiments.real_heterogeneous.inputs import Chapter4Input
    model=Chapter4Input(PACKAGE/'deployment_input.json')
    assert [len(t.nodes) for t in model.tasks]==[8,31,6,6]
    def walk(v):
        if isinstance(v,dict):return [s for x in v.values() for s in walk(x)]
        if isinstance(v,list):return [s for x in v for s in walk(x)]
        return [v] if isinstance(v,str) else []
    for name in ('runtime_interface.json','deployment_input.json'):
        assert not any(re.match(r'^[A-Za-z]:[\\/]',s) for s in walk(read(PACKAGE/name)))
    for p in (PACKAGE/'runtime_code/src').glob('*.py'):
        assert p.read_bytes()==(OLD/'runtime_code/src'/p.name).read_bytes()
        assert p.read_bytes().replace(b'\r\n',b'\n')==(ROOT/'src'/p.name).read_bytes().replace(b'\r\n',b'\n')


def test_detached_loader_checks_every_rta_path(tmp_path):
    dest=tmp_path/'detached';shutil.copytree(PACKAGE,dest,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    r=subprocess.run([sys.executable,'-I',str(dest/'scripts/runtime_entry.py'),'--check-rta','--steps','20'],cwd=tmp_path,
        capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=45)
    assert r.returncode==0,r.stderr
    d=json.loads(r.stdout.strip().splitlines()[-1])
    assert d['response_bounds']=={'0':11949.0,'1':88384.0} and len(d['soft'])==2


def test_standard_library_only_runtime_loading(tmp_path):
    r=subprocess.run([sys.executable,'-I','-S',str(PACKAGE/'scripts/runtime_entry.py'),'--steps','20'],cwd=tmp_path,
        capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=30)
    assert r.returncode==0,r.stderr
    assert json.loads(r.stdout.strip().splitlines()[-1])['steps']==20


@pytest.mark.parametrize('defect',['stale_mapping','stale_rta'])
def test_resealed_but_inconsistent_candidate_is_rejected(tmp_path,defect):
    dest=tmp_path/defect;shutil.copytree(PACKAGE,dest,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    p=dest/'runtime_interface.json';d=read(p)
    if defect=='stale_mapping':d['hard_tasks'][1]['nodes'][8]['map']=10
    else:d['hard_rta']['1']['response_ticks']=88380
    d.pop('input_sha256');d['input_sha256']=hashlib.sha256(json.dumps(d,sort_keys=True).encode()).hexdigest()
    p.write_text(json.dumps(d,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');seal(dest)
    with pytest.raises(ValueError,match='mapping mismatch|Stale RTA'):verify(dest)


def test_builder_never_overwrites_frozen_release():
    before=sha(PACKAGE/'SHA256SUMS')
    with pytest.raises(FileExistsError):build()
    assert sha(PACKAGE/'SHA256SUMS')==before
