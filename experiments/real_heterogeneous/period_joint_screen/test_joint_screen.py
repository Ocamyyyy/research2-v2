from types import SimpleNamespace

import pytest

from experiments.real_heterogeneous.inputs import Chapter4Input
from experiments.real_heterogeneous.pilot_scenarios import read,write_config
from experiments.real_heterogeneous.eo_priority.cases import parameter_signature
from experiments.joint_energy_mapping_optimization.batch_suite.qha_search import run_mapping_search
from .core import scene,references,key,SOURCE
from .runner import ranked_scenes,refine,name


def model_at(tmp_path):
    path=tmp_path/'input.json';write_config(path,scene(30000,90000))
    return Chapter4Input(path)


def test_joint_period_deadline_and_offset_preserve_frozen_parameters():
    c=scene(30000,90000,eo_deadline=24000,sar_deadline=75000,soft=15000,offset=0)
    assert parameter_signature(c)==parameter_signature(read(SOURCE))
    tasks={t['name']:t for t in c['tasks']}
    assert tasks['hard_eo']['priority']==0 and tasks['hard_sar']['priority']==1
    assert tasks['hard_eo']['deadline_ticks']==24000 and tasks['hard_sar']['deadline_ticks']==75000
    assert tasks['soft_eo']['period_ticks']==15000 and tasks['soft_eo']['offset_ticks']==0
    for kwargs in ({'eo_deadline':31000},{'sar_deadline':90001},{'soft':9000,'offset':9000}):
        with pytest.raises(ValueError):scene(30000,90000,**kwargs)


def test_all_reference_seeds_are_legal_and_m2_is_not_a_fixed_gene(tmp_path):
    model=model_at(tmp_path);seeds=references(model)
    assert len(seeds)==4
    for _,mapping in seeds:
        assert all(r in model.capabilities[k].allowed_resources for k,r in mapping.items())
    assert any(model.definitions[k]['implementations'][str(r)].get('rm')=='M2' for k,r in seeds[2][1].items())
    assert not any(model.definitions[k]['implementations'][str(r)].get('rm')=='M2' for k,r in seeds[1][1].items())


@pytest.mark.parametrize('method',['QHA','RANDOM','LLH_ONLY'])
def test_multiple_initial_candidates_are_counted_once_with_same_budget(tmp_path,method):
    m=model_at(tmp_path);seeds=[v for _,v in references(m)][:3];calls=[]
    def evaluator(name,mapping,*_):
        calls.append(key(mapping))
        return SimpleNamespace(candidate=name,mapping=dict(mapping),rta_schedulable=True,
                               batch_score=float(sum(mapping.values())),bounds=None,budget_status='UNIT_TEST')
    caps={k:v for k,v in m.capabilities.items() if k[0]<2}
    result=run_mapping_search(method,m.hard_tasks,m.platform,caps,m.search_power(),seeds[0],evaluator,
        seed=1,unique_budget=3,population_size=16,iterations=1,
        operator_names=('LLH1','LLH2','LLH4','LLH5'),operator_selection_mode='fixed',
        additional_initial_mappings=[seeds[1],seeds[2],seeds[2]])
    assert result.unique_candidates==3 and len(calls)==3
    assert set(calls)==set(map(key,seeds))


def test_default_seed_extension_is_backward_compatible(tmp_path):
    m=model_at(tmp_path);initial=references(m)[0][1];caps={k:v for k,v in m.capabilities.items() if k[0]<2}
    def run(extra):
        calls=[]
        def ev(name,mapping,*_):
            calls.append(key(mapping))
            return SimpleNamespace(candidate=name,mapping=dict(mapping),rta_schedulable=True,
                batch_score=float(sum(mapping.values())),bounds=None,budget_status='UNIT_TEST')
        run_mapping_search('QHA',m.hard_tasks,m.platform,caps,m.search_power(),initial,ev,seed=11,
            unique_budget=8,population_size=4,iterations=2,**extra)
        return calls
    assert run({})==run({'additional_initial_mappings':()})


def test_ranking_never_uses_validation_or_nominal_coverage():
    base=dict(eo_ms=30000,sar_ms=90000,rta_pass=True,cpu_cluster_mean_load=.5,has_m2=False,upper_mw=100)
    rows=[dict(base,scene='A'),dict(base,scene='A',has_m2=True,upper_mw=101),
          dict(base,scene='B',validation_mw=1),dict(base,scene='B',has_m2=True,upper_mw=99,validation_mw=999)]
    assert ranked_scenes(rows,1)[0]['scene']=='B'


def test_deadline_refinement_retains_each_previous_case(tmp_path):
    sid=name(30000,90000);folder=tmp_path/'cases'/sid;folder.mkdir(parents=True)
    write_config(folder/'input.json',scene(30000,90000))
    refine({},tmp_path,sid,30000,[90000])
    refine({},tmp_path,sid,25000,[80000])
    rows=read(tmp_path/'deadline_screen.json')
    assert len(rows)==8 and len({r['scene'] for r in rows})==2


def test_formal_dry_run_does_not_create_output(tmp_path):
    from .formal import run
    config=__import__('pathlib').Path(__file__).with_name('selected_candidate')/'formal_config.json'
    target=tmp_path/'never_created'
    run(config,target,dry_run=True)
    assert not target.exists()


def test_balanced_soft_mapping_default_unchanged_with_optional_explicit_id(tmp_path):
    from experiments.real_heterogeneous.pilot_scenarios import evaluate,reference_mapping
    from experiments.real_heterogeneous.pilot_validation import mixed_trace
    from experiments.real_heterogeneous.soft_mapping import choose_soft_mapping
    model=model_at(tmp_path);record=evaluate(model,reference_mapping(model,'time_first'),'baseline')
    assert record.rta_schedulable
    caps={k:v for k,v in model.capabilities.items() if k[0]>=2}
    best,_=choose_soft_mapping(record.mapped_tasks,model.soft_tasks,model.platform,caps)
    default=tmp_path/'default';explicit=tmp_path/'explicit';default.mkdir();explicit.mkdir()
    a,_=mixed_trace(record,model,default,0)
    b,_=mixed_trace(record,model,explicit,0,soft_choice_id=best['id'])
    assert a['soft_choice']==b['soft_choice']==best['id']
    assert a['rm_compute_instances_started']==b['rm_compute_instances_started']=={}
    with pytest.raises(ValueError,match='Unknown legal Soft'):
        mixed_trace(record,model,tmp_path,0,soft_choice_id=-999)
