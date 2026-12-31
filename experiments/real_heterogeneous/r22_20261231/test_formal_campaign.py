from pathlib import Path
import pytest
from .formal_campaign import baseline_pool,time_work,call_evaluator,DEFAULT
from .model_suite import load
from .parameters import ROOT
from experiments.real_heterogeneous.inputs import Chapter4Input
from experiments.real_heterogeneous.pilot_scenarios import reference_mapping
from experiments.real_heterogeneous.period_joint_screen.core import key


def test_time_pool_is_legal_and_does_not_consult_energy(monkeypatch):
    c=load(DEFAULT);m=Chapter4Input(ROOT/c['parameter_input'])
    monkeypatch.setattr(m,'search_power',lambda:pytest.fail('Energy must not rank TIME_FIRST'))
    pool=baseline_pool(m)
    assert len(pool)==len({key(v) for v in pool})
    assert key(reference_mapping(m,'time_first')) in {key(v) for v in pool}
    assert all(rid in m.capabilities[k].allowed_resources for v in pool for k,rid in v.items())
    assert any(m.definitions[k]['implementations'][str(rid)].get('rm')=='M2' for v in pool for k,rid in v.items())
    assert time_work(m,pool[0])>0


def test_formal_seeds_and_fixed_rule():
    c=load(DEFAULT)
    assert c['search_seeds']==list(range(93601,93611))
    assert 92511 not in c['search_seeds']
    assert c['unique_budget']==384 and c['preferred_gain_2_percent_is_gate'] is False
    assert c['methods']==['QHA','RANDOM','LLH_ONLY']


def test_io_retry_does_not_generate_another_candidate(monkeypatch):
    import experiments.real_heterogeneous.r22_20261231.formal_campaign as f
    monkeypatch.setattr(f,'sleep',lambda _:None)
    calls=[]
    def ev(name,mapping,*args):
        calls.append((name,mapping))
        if len(calls)==1:raise PermissionError('temporary cache lock')
        return 'same_record'
    mapping={(0,0):1}
    assert call_evaluator(ev,'candidate',mapping)=='same_record'
    assert calls==[('candidate',mapping),('candidate',mapping)]
