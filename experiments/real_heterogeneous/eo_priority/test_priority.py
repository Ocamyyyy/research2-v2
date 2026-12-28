from pathlib import Path
import json

import pytest
from ..inputs import Chapter4Input
from ..pilot_scenarios import read, write_config
from ..pilot_validation import covers
from .cases import ROOT, BASE, derive_config, parameter_signature, baseline_mapping, fast_coverage_mapping
from .runner import one_run, matrix, batch


def test_priority_reindexes_ids_and_preserves_frozen_parameters(tmp_path):
    source = read(BASE)
    for deadline in (30000, 60000, 120000):
        config = derive_config(eo_deadline_ms=deadline)
        assert parameter_signature(config) == parameter_signature(source)
        path = tmp_path/f'd{deadline}.json'; write_config(path, config)
        model = Chapter4Input(path)
        assert model.task_names == {0: 'hard_eo', 1: 'hard_sar', 2: 'soft_eo'}
        assert [(t.task_id, t.priority) for t in model.hard_tasks] == [(0,0),(1,1)]
        assert [t.period for t in model.tasks] == [120000,120000,60000]
        assert [t.phase for t in model.tasks] == [0,0,7300]
        assert model.hard_tasks[0].deadline == deadline


def test_prior_mapping_is_remapped_by_external_names(tmp_path):
    path = tmp_path/'input.json'; write_config(path, derive_config())
    model = Chapter4Input(path); mapping = baseline_mapping(model)
    by_name = {(model.task_names[t], n): mapping[(t,i)] for (t,i), n in model.external_ids.items() if t < 2}
    assert by_name[('hard_eo','NMS')] == 10
    assert by_name[('hard_sar','S2_0')] == 10
    assert by_name[('hard_sar','S3_0')] == 11
    assert by_name[('hard_eo','InputUpload')] == 20
    assert len(mapping) == 39


def test_fast_coverage_is_legal_and_not_old_tid_hardcoding(tmp_path):
    for first in (False, True):
        path = tmp_path/f'{first}.json'; write_config(path, derive_config(eo_first=first))
        model = Chapter4Input(path); mapping = fast_coverage_mapping(model)
        assert covers(model, mapping)
        assert all(rid in model.capabilities[k].allowed_resources for k,rid in mapping.items())
        fpga = [(model.task_names[t], model.external_ids[(t,n)]) for (t,n), r in mapping.items() if r == 11]
        assert ('hard_sar', 'S6_0') in fpga


@pytest.mark.parametrize('method', ['QHA','RANDOM','LLH_ONLY'])
def test_tiny_paired_search_budget_and_completed_resume(tmp_path, method, capsys):
    path = tmp_path/'input.json'; write_config(path, derive_config(eo_deadline_ms=30000))
    output = tmp_path/'run'
    result = one_run(path, output, method=method, budget=2, exact_budget=300)
    assert result['unique_candidates'] == 2
    assert result['counts_this_invocation']['new_evaluations'] == 2
    assert result['status'] == 'EXACT'
    before = (output/'candidate_cache.pkl').read_bytes()
    resumed = one_run(path, output, method=method, budget=2, exact_budget=300, resume=True)
    assert resumed == result
    assert before == (output/'candidate_cache.pkl').read_bytes()
    assert 'SKIP' in capsys.readouterr().out


def test_formal_matrix_and_dry_run_are_nonexecuting(tmp_path, capsys):
    config = ROOT/'configs/formal.json'
    assert len(matrix(read(config))) == 72
    output = tmp_path/'not_created'
    batch(config, output, dry_run=True)
    assert not output.exists()
    assert '216 mixed traces' in capsys.readouterr().out


def test_soft_load_preserves_absolute_initial_offset():
    with pytest.raises(ValueError, match='Offset'):
        derive_config(soft_period_ms=3000)
    c = derive_config(soft_period_ms=9000)
    soft = next(t for t in c['tasks'] if t['name'] == 'soft_eo')
    assert (soft['period_ticks'], soft['offset_ticks']) == (9000, 7300)


def test_observed_rta_keeps_failed_30_second_coverage():
    rows = read(ROOT/'results/expanded_rta.json')
    old = next(r for r in rows if r['case'] == 'eo_first_d30' and r['candidate'] == 'previous_coverage_winner')
    fast = next(r for r in rows if r['case'] == 'eo_first_d30' and r['candidate'] == 'fast_coverage_reference')
    assert not old['rta_feasible']
    assert fast['rta_feasible']
    assert fast['tasks'][0]['response_ticks'] == 29419


def test_coprime_profile_preserves_demands_and_constrained_deadlines(tmp_path):
    from math import gcd, lcm
    c = derive_config(eo_deadline_ms=30000, period_profile='COPRIME_MS')
    assert parameter_signature(c) == parameter_signature(read(BASE))
    path = tmp_path/'input.json'; write_config(path,c); model = Chapter4Input(path)
    periods = [t.period for t in model.hard_tasks]
    assert periods == [120007,120011]
    assert gcd(*periods) == 1
    assert lcm(*periods) == 14402160077
    assert all(t.deadline <= t.period for t in model.hard_tasks)
    # A Soft-load variant must not silently reset the large-H profile.
    variant = derive_config(path, eo_deadline_ms=30000, soft_period_ms=9000)
    assert variant['priority_study']['period_profile'] == 'COPRIME_MS'
    assert next(t for t in variant['tasks'] if t['name']=='hard_eo')['period_ticks'] == 120007


def test_large_h_true_continuation_stays_partial(tmp_path):
    from .large_h import diagnose
    path = tmp_path/'input.json'; write_config(path,derive_config(eo_deadline_ms=30000,period_profile='COPRIME_MS'))
    result = diagnose(path,tmp_path/'run',(16,32))
    assert all(s['status']=='PARTIAL' and s['long_term_exact_mw'] is None for s in result['stages'])
    assert result['continuation_equal_to_continuous']
    result2 = diagnose(path,tmp_path/'run',(16,32,64),resume=True)
    assert [s['processed_boundaries'] for s in result2['stages']] == [16,32,64]
    assert result2['continuation_equal_to_continuous']
    assert result2['stages'][-1]['jobs_created'] < result2['jobs_per_H']


def test_postprocess_does_not_replace_missing_exact(tmp_path):
    from .postprocess import summarize
    from ..pilot_scenarios import save
    save(tmp_path/'config.json',{'period_profile':'COPRIME_MS'})
    runs=[]
    for name,lower,upper in (('QHA',698.,714.),('RANDOM',680.,690.)):
        runs.append({'run':name,'priority':'EO_FIRST','eo_deadline_ms':30000,'coverage':True,
            'method':name,'status':'PARTIAL','winner':{'energy':{'lower_mw':lower,'upper_mw':upper}},
            'cycle':{'average_power_mw':None},'search_seconds':1.,'mixed':[]})
    save(tmp_path/'summary.json',runs)
    result=summarize(tmp_path)
    assert all(r['mean_exact_mw'] is None and r['exact_results']==0 for r in result)
    report=read(tmp_path/'analysis.json')
    assert report['strict_dominance'][0]['better']=='RANDOM'


def test_free_search_has_no_rm_constraint_and_selects_actual_minimum(tmp_path):
    import pickle
    path=tmp_path/'input.json'
    write_config(path,derive_config(eo_deadline_ms=15000,period_profile='CUSTOM_COPRIME',
                                   hard_periods_ms={'hard_eo':15007,'hard_sar':120011}))
    result=one_run(path,tmp_path/'run',coverage=False,budget=2,exact_budget=64)
    manifest=read(tmp_path/'run/manifest.json')
    assert manifest['coverage_constraint'] is False and manifest['initial_policy']=='TIME_FIRST'
    assert result['status']=='PARTIAL'
    cache=pickle.loads((tmp_path/'run/candidate_cache.pkl').read_bytes())
    valid=[r.bounds.intersection.upper_mw for r in cache.values() if r.bounds is not None and r.rta_schedulable]
    assert result['winner']['energy']['upper_mw']==min(valid)
    assert result['legal_mapping_count']==39531097362172608
    assert result['optimality_claim']=='BEST_EVALUATED_BOUND_UPPER_NOT_GLOBAL_OPTIMUM'


def test_natural_screen_never_falls_back_to_forced_coverage(tmp_path,monkeypatch):
    from . import natural_screen
    calls=[]
    def absent_winner(*args,**kwargs):
        calls.append(kwargs)
        return {'status':'NO_RTA_PROVEN_MAPPING'}
    monkeypatch.setattr(natural_screen,'one_run',absent_winner)
    natural_screen.run(tmp_path/'screen',budget=2,max_traces=0)
    assert len(calls)==6
    assert all(c['coverage'] is False and c['initial_policy']=='TIME_FIRST' for c in calls)
    assert read(tmp_path/'screen/recommendation.json')['status']=='NOT_FOUND_WITHIN_SCREEN_BUDGET'
