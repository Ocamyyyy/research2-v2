from copy import deepcopy
import json
from math import sqrt
from pathlib import Path

import pytest

from . import runner
from .analysis import summary_stats,convergence_stats,read_curve,analyze


def test_plan_has_24_new_and_preserves_paired_seeds():
    c=runner.read(runner.CONFIG);runner.validate_config(c)
    p=runner.plan(c)
    assert (p['total_searches'],p['reused_searches'],p['new_searches'],p['new_search_unique_requests'])==(30,6,24,9216)
    assert p['new_mixed_windows']==0
    assert c['search_seeds']==list(range(91831,91841))


@pytest.mark.parametrize('field,value',[('search_unique_budget',385),('activity_fraction_assumption',.4),
    ('coverage_constraint',True),('deployment_update_allowed',True),('new_mixed_windows',1),('font','SimSun')])
def test_frozen_conditions_cannot_be_silently_changed(field,value):
    c=runner.read(runner.CONFIG);c[field]=value
    with pytest.raises(ValueError):runner.validate_config(c)


def test_sample_statistics_and_alignment_are_not_confidence_intervals():
    assert summary_stats([1,2,3])==dict(n=3,mean=2,std=1,median=2,min=1,max=3)
    assert summary_stats([0])['std'] is None
    assert summary_stats([])['mean'] is None
    rows=convergence_stats([[5,3],[7,5]])
    assert [r['mean'] for r in rows]==[6,4]
    assert rows[0]['std']==pytest.approx(sqrt(2))
    with pytest.raises(ValueError):convergence_stats([[5,3],[7]])


def test_missing_curve_indices_rejected(tmp_path):
    p=tmp_path/'curve.csv';p.write_text('unique_index,score_mw\n1,100\n3,90\n',encoding='utf-8')
    with pytest.raises(ValueError,match='exactly once'):read_curve(p,3)


def test_actual_dry_run_does_not_create_results_or_call_search(tmp_path,monkeypatch):
    c=runner.read(runner.CONFIG);before=runner.deployment_guard(c)
    def forbidden(*a,**k):raise AssertionError('Formal search executed during dry-run')
    monkeypatch.setattr(runner,'search_with_io_retry',forbidden)
    target=tmp_path/'never_created'
    assert runner.run(runner.CONFIG,target,dry_run=True)['new_searches']==24
    assert not target.exists() and runner.deployment_guard(c)==before


def test_old_six_runs_stay_two_of_ten_until_new_searches_complete(tmp_path):
    c=runner.read(runner.CONFIG);runs,baseline,*_=runner.load_previous(c)
    with pytest.raises(ValueError,match='6/30'):
        analyze(runs,baseline,c,tmp_path/'not_final',plots=False)
    result=analyze(runs,baseline,c,tmp_path/'preview',allow_incomplete=True,plots=False)
    assert result['status']=='PREVIEW_INCOMPLETE_SAMPLE_SET' and result['completed']==6
    assert [s['n'] for s in result['statistics']]==[2,2,2]
    assert result['best_observed']['energy_status']=='PARTIAL'
    assert result['best_observed']['exact_mw'] is None
    assert len(result['missing_or_failed_samples'])==24


def test_protected_analysis_output_rejected():
    c=runner.read(runner.CONFIG)
    with pytest.raises(ValueError,match='frozen or historical'):
        analyze([],{},c,runner.resolve(c['deployment_package'])/'bad',allow_incomplete=True,plots=False)


def test_reuse_requires_same_code_budget_and_initials(monkeypatch):
    c=runner.read(runner.CONFIG)
    monkeypatch.setattr(runner,'code_hashes',lambda:{'code':'fixed'})
    s=dict(method='RANDOM',seed=91831,search_unique=384,winner=dict(rta_pass=True))
    m=dict(evaluation_context=dict(code_sha256={'code':'fixed'}),population=16,iterations=12,
        phase_iterations=1,elitism_ratio=.125,operators=['LLH1','LLH2','LLH4','LLH5'],
        operator_selection='fixed_uniform',budget=384,local_candidate_cap=48,coverage_constraint=False,initials=[1,2])
    assert runner.audit_search(s,m,c,[1,2])==[1,2]
    with pytest.raises(ValueError,match='Initial'):runner.audit_search(s,m,c,[1,3])
    bad=deepcopy(m);bad['evaluation_context']['code_sha256']={}
    with pytest.raises(ValueError,match='code differs'):runner.audit_search(s,bad,c,[1,2])


def test_complete_ten_sample_statistics_with_synthetic_files_only(tmp_path):
    c=runner.read(runner.CONFIG);records=[]
    def details(cpu):
        return dict(cpu_dynamic_mw=cpu,npu_pl_resident_and_activity_mw=50,fpga_dynamic_increment_mw=5,
            rp=[dict(resident_baseline_lower_mw=15,resident_baseline_upper_mw=20,
                     reconfiguration_lp_lower_mw=5,reconfiguration_lp_upper_mw=5)])
    base=tmp_path/'synthetic_baseline';base.mkdir()
    (base/'hard_energy_components.json').write_text(json.dumps(details(60)))
    baseline=dict(mixed_folder=str(base),search=dict(status='BOUND_ONLY',winner=dict(lower_mw=135,upper_mw=140)))
    for mi,method in enumerate(c['methods']):
        for si,seed in enumerate(c['search_seeds']):
            upper=120+5*mi+si*.1;folder=tmp_path/f'UNIT_TEST_{method}_{seed}';folder.mkdir()
            (folder/'incumbent.csv').write_text('unique_index,score_mw\n'+''.join(f'{i},{upper}\n' for i in range(1,385)))
            (folder/'energy_components.json').write_text(json.dumps(details(upper-80)))
            records.append(dict(method=method,seed=seed,run_status='COMPLETE',reused=False,
                search=dict(folder=str(folder),search_unique=384,winner=dict(rta_pass=True,lower_mw=upper-5,upper_mw=upper),
                            status='PARTIAL',seconds=100+si,cycle=dict(average_power_mw=None))))
    before=runner.deployment_guard(c)
    result=analyze(records,baseline,c,tmp_path/'synthetic_analysis',plots=False)
    assert result['status']=='COMPLETE_30_OF_30' and result['completed']==30
    assert [r['n'] for r in result['statistics']]==[10,10,10]
    assert result['statistics'][0]['upper_mw_mean']==pytest.approx(120.45)
    assert result['statistics'][0]['upper_mw_std']==pytest.approx(summary_stats([120+i*.1 for i in range(10)])['std'])
    assert result['deployment_update_allowed'] is False and runner.deployment_guard(c)==before


@pytest.mark.parametrize('fail_once',[False,True])
def test_resume_only_evaluates_unfinished_samples_using_fake_evaluator(tmp_path,monkeypatch,fail_once):
    c=runner.read(runner.CONFIG);config=tmp_path/'config.json';config.write_text(json.dumps(c),encoding='utf-8')
    base=runner.scene(15001,90001,eo_deadline=15000,sar_deadline=90000)
    reused=[dict(method=m,seed=s,run_status='COMPLETE',reused=True,search={}) for m in c['methods'] for s in c['reuse_seeds']]
    monkeypatch.setattr(runner,'load_previous',lambda _: (reused,{}, {}, [],base))
    monkeypatch.setattr(runner,'deployment_guard',lambda _: {'deployment':'unchanged'})
    monkeypatch.setattr(runner,'audit_search',lambda *a,**k: [])
    from . import analysis as stats
    monkeypatch.setattr(stats,'analyze',lambda *a,**k: None)
    fake_folder=tmp_path/'fake_search';fake_folder.mkdir();(fake_folder/'manifest.json').write_text('{}')
    calls=[];failed=False
    def fake(config,output,sid,method,seed,label):
        nonlocal failed
        calls.append((method,seed))
        if fail_once and not failed:
            failed=True;raise RuntimeError('unit-test interruption')
        return dict(folder=str(fake_folder),method=method,seed=seed,status='BOUND_ONLY',search_unique=384,
            winner=dict(rta_pass=True,lower_mw=80,upper_mw=90))
    monkeypatch.setattr(runner,'search_with_io_retry',fake)
    output=tmp_path/'results'
    runner.run(config,output);assert len(calls)==24
    runner.run(config,output,resume=True)
    assert len(calls)==(25 if fail_once else 24)
    result=runner.read(output/'summary.json')
    assert result['complete']==30
