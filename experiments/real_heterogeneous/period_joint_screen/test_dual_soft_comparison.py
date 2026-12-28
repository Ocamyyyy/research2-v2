from copy import deepcopy
import pytest
from .core import code_hashes,scene,write_config,Chapter4Input
from .multiple_soft_eo import workload
from .dual_soft_comparison import audit_reuse,semantic_config


def test_reuse_requires_complete_paired_budget_and_same_code():
    config=dict(search_seeds=[1,2],search_unique_budget=384,local_candidate_cap=48)
    search=dict(method='QHA',seed=1,search_unique=384,winner={'mapping':{}})
    manifest=dict(budget=384,local_candidate_cap=48,evaluation_context=dict(code_sha256=code_hashes()),
        population=16,iterations=12,phase_iterations=1,elitism_ratio=.125,
        operators=['LLH1','LLH2','LLH4','LLH5'],operator_selection='fixed_uniform')
    assert audit_reuse(search,manifest,config)
    bad=deepcopy(search);bad['search_unique']=383
    with pytest.raises(ValueError,match='incomplete'):audit_reuse(bad,manifest,config)
    bad=deepcopy(manifest);bad['evaluation_context']['code_sha256']={}
    with pytest.raises(ValueError,match='code changed'):audit_reuse(search,bad,config)


def test_semantic_input_comparison_ignores_only_relative_path_location(tmp_path):
    c=workload(scene(15001,90001,eo_deadline=15000,sar_deadline=90000),2,15000)
    first=tmp_path/'one.json';second=tmp_path/'nested'/'two.json'
    second.parent.mkdir();write_config(first,c);write_config(second,c)
    a,b=Chapter4Input(first),Chapter4Input(second)
    assert a.config!=b.config
    assert semantic_config(a)==semantic_config(b)
    b.config['tasks'][0]['period_ticks']+=1
    assert semantic_config(a)!=semantic_config(b)


def test_savings_interval_is_conservative_and_missing_baseline_not_zero():
    from .dual_soft_comparison_analysis import saving_interval
    lo,hi=saving_interval(80,90,100,120)
    assert lo==pytest.approx(10)
    assert hi==pytest.approx(100/3)
    for candidate in (80,85,90):
        for baseline in (100,110,120):
            actual=100*(1-candidate/baseline)
            assert lo-1e-10<=actual<=hi+1e-10
    assert saving_interval(80,90,None,120)==(None,None)


def test_io_retry_preserves_method_seed_and_does_not_hide_math_errors(tmp_path,monkeypatch):
    from . import dual_soft_comparison as module
    calls=[]
    def fake(config,output,sid,**kwargs):
        calls.append(kwargs)
        if len(calls)==1:raise PermissionError('temporary scanner lock')
        return {'status':'DONE'}
    monkeypatch.setattr(module,'search_one',fake)
    monkeypatch.setattr(module.time,'sleep',lambda _:None)
    assert module.search_with_io_retry({},tmp_path,'scene','LLH_ONLY',42,'test')=={'status':'DONE'}
    assert calls[0]==calls[1]
    assert (tmp_path/'errors/LLH_ONLY_42_io_attempt1.log').exists()
    monkeypatch.setattr(module,'search_one',lambda *a,**k:(_ for _ in ()).throw(ValueError('bad bound')))
    with pytest.raises(ValueError,match='bad bound'):
        module.search_with_io_retry({},tmp_path,'scene','LLH_ONLY',42,'test')


def test_export_metadata_uses_actual_two_soft_periods_not_template():
    from types import SimpleNamespace as S
    from .dual_soft_comparison_analysis import normalize_workload_metadata
    d={'priority_study':dict(soft_period_ms=60000,period_profile='ALIGNED'),
       'soft_tasks':[{'task_id':2,'period_ticks':15000},{'task_id':3,'period_ticks':15000}]}
    original=deepcopy(d['soft_tasks'])
    model=S(soft_tasks=[S(task_id=2,period=15000,phase=7300),S(task_id=3,period=15000,phase=14800)],
            hard_tasks=[S(period=15001),S(period=90001)])
    normalize_workload_metadata(d,model)
    assert d['priority_study']['soft_period_ms']==15000
    assert d['priority_study']['period_profile']=='CUSTOM_COPRIME'
    assert d['soft_workload']['count']==2
    assert d['soft_tasks']==original
